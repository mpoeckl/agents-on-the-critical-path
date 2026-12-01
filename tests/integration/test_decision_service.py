"""Decision service SQL foundations for sections 10.1 and 10.5."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.idempotency import (
    IdempotencyScope,
    StoredResponse,
    caller_hash,
    claim,
    purge,
    request_hash,
    store_response,
)
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events
from critical_path.security.run_tokens import LocalRunTokenKeys, verify
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from decision_service.paging import encode_cursor, filter_digest
from fastapi.testclient import TestClient


@pytest.mark.integration
def test_idempotency_claim_replay_conflict_and_in_progress(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    scope = IdempotencyScope(
        caller_hash(f"workflow-host:{uuid4()}"),
        "/internal/v1/runs",
        "key-" + uuid4().hex,
    )
    digest = request_hash("POST", scope.resource, {"caseId": "case"})
    first = decision_service_sql_connections()
    concurrent = decision_service_sql_connections()
    try:
        assert claim(first.cursor(), scope, digest) is None
        with pytest.raises(ContentFreeError, match="request-in-progress"):
            claim(concurrent.cursor(), scope, digest)
        concurrent.rollback()

        response = StoredResponse(201, None, {"runId": "run"})
        store_response(first.cursor(), scope, response)
        first.commit()

        replay = decision_service_sql_connections()
        try:
            assert claim(replay.cursor(), scope, digest) == response
            replay.rollback()
        finally:
            replay.close()

        conflict = decision_service_sql_connections()
        try:
            conflicting_digest = request_hash("POST", scope.resource, {"caseId": "other"})
            with pytest.raises(ContentFreeError, match="idempotency-conflict"):
                claim(conflict.cursor(), scope, conflicting_digest)
            conflict.rollback()
        finally:
            conflict.close()
    finally:
        first.rollback()
        first.close()
        concurrent.close()


@pytest.mark.integration
def test_refused_idempotency_claim_can_be_retried_and_unlinked_keys_purge(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    scope = IdempotencyScope(
        caller_hash(f"workflow-host:{uuid4()}"),
        "/internal/v1/runs",
        "key-" + uuid4().hex,
    )
    digest = request_hash("POST", scope.resource, {"caseId": "case"})
    refused = decision_service_sql_connections()
    try:
        assert claim(refused.cursor(), scope, digest) is None
        refused.rollback()
    finally:
        refused.close()

    retried = decision_service_sql_connections()
    try:
        assert claim(retried.cursor(), scope, digest) is None
        retried.cursor().execute(
            "UPDATE ops.idempotency_key SET created_at = ? "
            "WHERE caller_hash = ? AND resource = ? AND idempotency_key = ?",
            datetime.now(UTC) - timedelta(hours=25),
            scope.caller,
            scope.resource,
            scope.key,
        )
        retried.commit()
        purge(retried)
        row = (
            retried.cursor()
            .execute(
                "SELECT 1 FROM ops.idempotency_key WHERE caller_hash = ? "
                "AND resource = ? AND idempotency_key = ?",
                scope.caller,
                scope.resource,
                scope.key,
            )
            .fetchone()
        )
        assert row is None
    finally:
        retried.close()


@pytest.mark.integration
def test_event_stream_resumes_filters_scope_and_rejects_purged_position(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    service_connection = decision_service_sql_connections()
    try:
        start = events.head(service_connection.cursor())
    finally:
        service_connection.close()

    workflow_connection = workflow_host_sql_connections()
    try:
        cursor = workflow_connection.cursor()
        writer = AuditWriter(SystemClock())
        first_visible = cases.open_case(
            cursor,
            writer,
            SystemClock(),
            "hello-decision@1",
            "unit-a",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        hidden_id = cases.open_case(
            cursor,
            writer,
            SystemClock(),
            "hello-decision@1",
            "unit-b",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        second_visible = cases.open_case(
            cursor,
            writer,
            SystemClock(),
            "hello-decision@1",
            "unit-a",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        workflow_connection.commit()
    finally:
        workflow_connection.close()

    service_connection = decision_service_sql_connections()
    try:
        events.assign_positions(service_connection)
    finally:
        service_connection.close()

    class FakeUserValidator:
        expiry_seconds = 120

        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "person",
                frozenset({"Reader"}),
                {"unit": ("unit-a",)},
                datetime.now(UTC) + timedelta(seconds=self.expiry_seconds),
            )

    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = FakeUserValidator()
    headers = {"Authorization": "Bearer " + "test-token"}

    def read_stream(last_position: int, count: int) -> list[tuple[int, dict[str, object]]]:
        values = []
        with client.stream(
            "GET",
            "/api/v1/events",
            headers={**headers, "Last-Event-ID": str(last_position)},
        ) as response:
            assert response.status_code == 200
            current_id = None
            for line in response.iter_lines():
                if line.startswith("id: "):
                    current_id = int(line[4:])
                elif line.startswith("data: ") and current_id is not None:
                    values.append((current_id, json.loads(line[6:])))
                    current_id = None
                    if len(values) == count:
                        break
        return values

    streamed = read_stream(start, 2)
    assert [value[1]["data"]["caseId"] for value in streamed] == [
        first_visible,
        second_visible,
    ]
    assert hidden_id not in [value[1]["data"]["caseId"] for value in streamed]
    hidden = client.get(f"/api/v1/cases/{hidden_id}", headers=headers)
    assert hidden.status_code == 404
    unknown = client.get("/api/v1/unknown-path", headers=headers)
    assert unknown.status_code == 404
    page = client.get("/api/v1/cases?state=Open&limit=1", headers=headers)
    assert page.status_code == 200
    next_cursor = page.json()["next"].split("cursor=", 1)[1]
    changed_filter = client.get(
        f"/api/v1/cases?state=Closed&limit=1&cursor={next_cursor}", headers=headers
    )
    assert changed_filter.status_code == 410
    digest = filter_digest(
        {"state": "Open", "decisionType": None, "from": None, "to": None},
        "created_at,case_id",
    )
    expired_cursor = encode_cursor(
        "2026-01-01T00:00:00+00:00|case-00000000000000000000000001",
        digest,
        now=datetime.now(UTC) - timedelta(minutes=20),
    )
    expired_page = client.get(f"/api/v1/cases?state=Open&cursor={expired_cursor}", headers=headers)
    assert expired_page.status_code == 410
    resumed = read_stream(streamed[0][0], 1)
    assert resumed == [streamed[1]]

    service_connection = decision_service_sql_connections()
    try:
        events.purge(service_connection, datetime.now(UTC) + timedelta(days=1))
        watermark_row = (
            service_connection.cursor()
            .execute("SELECT purge_watermark FROM ops.stream_state WHERE stream_id = 1")
            .fetchone()
        )
        assert watermark_row is not None
        watermark = int(watermark_row[0])
    finally:
        service_connection.close()
    assert watermark >= streamed[-1][0]
    expired = client.get(
        "/api/v1/events",
        headers={**headers, "Last-Event-ID": str(start)},
    )
    assert expired.status_code == 410
    assert expired.json()["type"] == "urn:problem:cursor-expired"

    client.app.state.user_validator.expiry_seconds = 1
    with client.stream(
        "GET",
        "/api/v1/events",
        headers={**headers, "Last-Event-ID": str(watermark)},
    ) as response:
        assert response.status_code == 200
        lines = list(response.iter_lines())
    assert ": heartbeat" in lines
    assert not any(line.startswith("data: ") for line in lines)


@pytest.mark.integration
def test_authorisation_run_registration_and_proposal_replay(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    correlation_id = new_id(IdPrefix.CORRELATION)
    workflow_connection = workflow_host_sql_connections()
    try:
        case_id = cases.open_case(
            workflow_connection.cursor(),
            AuditWriter(SystemClock()),
            SystemClock(),
            "hello-decision@1",
            "unit-a",
            correlation_id,
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        workflow_connection.commit()
    finally:
        workflow_connection.close()

    reader_id = str(uuid4())
    owner_id = str(uuid4())

    class FakeUserValidator:
        def validate(self, bearer: str) -> UserIdentity:
            is_owner = bearer == "owner"
            return UserIdentity(
                owner_id if is_owner else reader_id,
                frozenset({"UseCaseOwner"} if is_owner else {"Reader"}),
                {"unit": ("unit-a",), "clearance": "DC1"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    class WorkflowHostValidator:
        def validate(self, token: str) -> ServiceIdentity:
            return ServiceIdentity("workflow-host", "local", "workflow-host")

    run_keys = LocalRunTokenKeys.generate("local", "integration")
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = FakeUserValidator()
    client.app.state.service_validator = WorkflowHostValidator()
    client.app.state.run_token_keys = run_keys

    switch_path = "/api/v1/decision-types/hello-decision/switches"
    state_connection = sql_connections()
    try:
        original_switch_row = (
            state_connection.cursor()
            .execute(
                "SELECT agent_step, r3, intake, suspended FROM ops.[switch] "
                "WHERE decision_type_id = ?",
                "hello-decision",
            )
            .fetchone()
        )
    finally:
        state_connection.close()
    reader_headers = {"Authorization": "Bearer " + "reader"}
    current_switches = client.get(
        "/api/v1/decision-types/hello-decision", headers=reader_headers
    ).json()["switches"]
    original_switches = dict(current_switches)
    owner_headers = {
        "Authorization": "Bearer " + "owner",
        "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
    }
    if current_switches["suspended"]:
        unsuspended = client.put(
            switch_path,
            headers=owner_headers,
            json={**current_switches, "suspended": False},
        )
        assert unsuspended.status_code == 200
        current_switches = {**current_switches, "suspended": False}
    switch_body = {**current_switches, "suspended": True}
    request_correlation = new_id(IdPrefix.CORRELATION)
    denied = client.put(
        switch_path,
        headers={
            "Authorization": "Bearer " + "reader-token",
            "X-Correlation-Id": request_correlation,
        },
        json=switch_body,
    )
    assert denied.status_code == 403
    audit = sql_connections()
    try:
        denied_record = (
            audit.cursor()
            .execute(
                "SELECT correlation_id, actor FROM log.audit_record "
                "WHERE event_type = 'access.denied' AND correlation_id = ?",
                request_correlation,
            )
            .fetchone()
        )
        assert denied_record is not None
        assert str(denied_record[0]) == request_correlation
        assert json.loads(denied_record[1])["ref"].startswith("per-")
    finally:
        audit.close()

    owner_headers = {
        **owner_headers,
        "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
    }
    opened = client.post(
        "/internal/v1/runs",
        headers={
            "Authorization": "Bearer " + "workflow-token",
            "Idempotency-Key": "integration-open-12345678",
        },
        json={
            "caseId": case_id,
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
        },
    )
    assert opened.status_code == 201, opened.json()
    run_id = opened.json()["runId"]
    claims = verify(opened.json()["runToken"], run_keys, now=datetime.now(UTC))
    assert claims.run_id == run_id

    replay = client.post(
        "/internal/v1/runs",
        headers={
            "Authorization": "Bearer " + "workflow-token",
            "Idempotency-Key": "integration-open-12345678",
        },
        json={
            "caseId": case_id,
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
        },
    )
    assert replay.status_code == 201
    assert replay.json()["runId"] == run_id

    proposal_path = (
        Path(__file__).resolve().parents[2]
        / "contracts"
        / "decision"
        / "examples"
        / "proposal-version.json"
    )
    submission = json.loads(proposal_path.read_text())
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    submission["versions"].pop("agent", None)
    proposal_url = f"/internal/v1/runs/{run_id}/proposals"
    proposal_headers = {"Authorization": "Bearer " + "workflow-token"}
    proposal = client.post(proposal_url, headers=proposal_headers, json=submission)
    repeated_proposal = client.post(proposal_url, headers=proposal_headers, json=submission)
    assert proposal.status_code == 200
    assert repeated_proposal.status_code == 200
    assert repeated_proposal.json() == proposal.json()

    owner_switch = client.put(switch_path, headers=owner_headers, json=switch_body)
    assert owner_switch.status_code == 200
    try:
        audit = sql_connections()
        try:
            switched = (
                audit.cursor()
                .execute(
                    "SELECT 1 FROM log.audit_record WHERE event_type = 'config.switched' "
                    "AND correlation_id = ?",
                    owner_headers["X-Correlation-Id"],
                )
                .fetchone()
            )
            assert switched is not None
        finally:
            audit.close()

        suspended = client.post(
            "/internal/v1/runs",
            headers={
                "Authorization": "Bearer " + "workflow-token",
                "Idempotency-Key": "integration-suspended-12345678",
            },
            json={
                "caseId": case_id,
                "decisionType": "hello-decision@1",
                "workflow": "hello-request@1",
            },
        )
        assert suspended.status_code == 409
        assert suspended.json()["type"] == "urn:problem:refused:suspended"
    finally:
        restore = client.put(
            switch_path,
            headers={
                **owner_headers,
                "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
            },
            json={**switch_body, "suspended": original_switches["suspended"]},
        )
        assert restore.status_code == 200
        if original_switch_row is None:
            state_connection = sql_connections()
            try:
                state_connection.cursor().execute(
                    "DELETE FROM ops.[switch] WHERE decision_type_id = ?",
                    "hello-decision",
                )
                state_connection.commit()
            finally:
                state_connection.close()
