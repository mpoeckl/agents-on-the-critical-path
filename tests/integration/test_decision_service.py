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
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events
from critical_path.security.run_tokens import LocalRunTokenKeys, verify
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from decision_service.paging import encode_cursor, filter_digest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from tests.integration.decision_test_support import record_run_label

ROOT = Path(__file__).resolve().parents[2]


def _validate_contract(name: str, value: object) -> None:
    resources = []
    for path in (ROOT / "contracts").rglob("*.schema.json"):
        schema = json.loads(path.read_text(encoding="utf-8"))
        resources.append((schema["$id"], Resource.from_contents(schema)))
    schema = json.loads((ROOT / "contracts" / "decision" / f"{name}.schema.json").read_text())
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    assert validator.is_valid(value)


@pytest.mark.integration
@pytest.mark.parametrize("other_key", ["key-n000", "key-h000"])
def test_idempotency_claim_replay_conflict_and_in_progress(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    other_key: str,
) -> None:
    scope = IdempotencyScope(
        caller_hash(f"workflow-host:{uuid4()}"),
        "/internal/v1/runs",
        "key-m000",
    )
    digest = request_hash("POST", scope.resource, {"caseId": "case"})
    first = decision_service_sql_connections()
    concurrent = decision_service_sql_connections()
    try:
        for key in ("key-a000", "key-z000"):
            assert (
                claim(first.cursor(), IdempotencyScope(scope.caller, scope.resource, key), digest)
                is None
            )
        first.commit()

        assert claim(first.cursor(), scope, digest) is None
        other_scope = IdempotencyScope(scope.caller, scope.resource, other_key)
        assert claim(concurrent.cursor(), other_scope, digest) is None
        concurrent.rollback()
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
        concurrent.close()
        try:
            first.rollback()
            first.cursor().execute(
                "DELETE FROM ops.idempotency_key WHERE caller_hash = ? AND resource = ?",
                scope.caller,
                scope.resource,
            )
            first.commit()
        finally:
            first.close()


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
        events.assign_positions(service_connection)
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
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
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
    approver_id = str(uuid4())
    self_approver_id = str(uuid4())
    reviewer_id = str(uuid4())

    class FakeUserValidator:
        def validate(self, bearer: str) -> UserIdentity:
            is_owner = bearer == "owner"
            is_approver = bearer in {"approver", "low-approver"}
            is_operator = bearer == "operator"
            is_self_approver = bearer == "self-approver"
            is_reviewer = bearer == "reviewer"
            object_id = (
                owner_id
                if is_owner
                else approver_id
                if is_approver
                else self_approver_id
                if is_self_approver
                else reviewer_id
                if is_reviewer
                else reader_id
            )
            roles = (
                {"UseCaseOwner"}
                if is_owner
                else {"HelloApprover"}
                if is_approver or is_self_approver
                else {"HelloReviewer"}
                if is_reviewer
                else {"Operator"}
                if is_operator
                else {"Reader"}
            )
            clearance = "DC1" if bearer == "low-approver" else "DC2"
            return UserIdentity(
                object_id,
                frozenset(roles),
                {"unit": ("unit-a",), "clearance": clearance},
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
    hello_type = client.app.state.decision_types[("hello-decision", 1)]
    hello_type["approverMapping"]["consents"] = [
        {"ruleReason": "needs-consent", "role": "HelloReviewer"}
    ]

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

    record_run_label(tool_gateway_sql_connections, run_id, data_class="DC2")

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
    submission["versions"].pop("prompt", None)
    submission["versions"].pop("model", None)
    evidence_connection = decision_service_sql_connections()
    try:
        submission["citations"][0]["hash"] = evidence.put(
            evidence_connection.cursor(),
            content={"source": "integration"},
            kind="cited-excerpt",
            data_class="DC1",
            access_attributes={"unit": "unit-a", "restrictions": []},
            case_id=case_id,
            decision_type="hello-decision",
            retention_rule="integration-retention",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        )
        evidence_connection.commit()
    finally:
        evidence_connection.close()
    submission["options"][0]["ruleResults"].append(
        {
            "ruleSet": "hello-limits@1.2.0",
            "rule": "consent-test",
            "result": "warning",
            "reason": "needs-consent",
        }
    )
    proposal_url = f"/internal/v1/runs/{run_id}/proposals"
    proposal_headers = {"Authorization": "Bearer " + "workflow-token"}
    proposal = client.post(proposal_url, headers=proposal_headers, json=submission)
    repeated_proposal = client.post(proposal_url, headers=proposal_headers, json=submission)
    assert proposal.status_code == 200
    assert repeated_proposal.status_code == 200
    assert repeated_proposal.json() == proposal.json()

    decision_id = proposal.json()["decisionId"]
    decision_path = f"/api/v1/decisions/{decision_id}"
    approval_path = f"{decision_path}/approvals"
    approver_headers = {"Authorization": "Bearer " + "approver"}
    decision = client.get(decision_path, headers=approver_headers)
    assert decision.status_code == 200
    _validate_contract("decision", decision.json())
    initial_etag = decision.headers["ETag"]
    assert initial_etag == (
        f'"{proposal.json()["version"]}:{proposal.json()["contentHash"]}:'
        f'{decision.json()["stateSequence"]}"'
    )
    assigned = client.get("/api/v1/decisions?assignedTo=me", headers=approver_headers)
    assert decision_id in {item["decisionId"] for item in assigned.json()["items"]}
    hidden_version = client.get(
        f"{decision_path}/versions/{proposal.json()['version']}",
        headers={"Authorization": "Bearer " + "low-approver"},
    )
    assert hidden_version.status_code == 200
    assert hidden_version.json()["options"] == [
        {"optionId": "OPT-1", "withheld": True},
        {"optionId": "OPT-2", "withheld": True},
    ]
    hidden_source = client.get(
        f"{decision_path}/versions/{proposal.json()['version']}",
        headers=approver_headers,
    )
    assert hidden_source.status_code == 200
    assert hidden_source.json()["citations"] == [
        {
            "source": "src:guidance-12",
            "version": "4",
            "hash": submission["citations"][0]["hash"],
        }
    ]

    approval_body = {
        "version": proposal.json()["version"],
        "contentHash": proposal.json()["contentHash"],
        "selectedOption": "OPT-1",
        "acknowledgements": ["needs-consent"],
        "reason": "Selected the feasible option.",
    }
    unknown_correlation = new_id(IdPrefix.CORRELATION)
    unknown_decision = client.post(
        f"/api/v1/decisions/{new_id(IdPrefix.DECISION)}/approvals",
        headers={
            **approver_headers,
            "Idempotency-Key": "decision-unknown-12345678",
            "If-Match": initial_etag,
            "X-Correlation-Id": unknown_correlation,
        },
        json=approval_body,
    )
    assert unknown_decision.status_code == 404
    unknown_audit = sql_connections()
    try:
        assert (
            unknown_audit.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE event_type = 'access.denied' "
                "AND correlation_id = ?",
                unknown_correlation,
            )
            .fetchone()
            is None
        )
    finally:
        unknown_audit.close()

    low_eligibility = client.get(
        "/api/v1/decisions?assignedTo=me",
        headers={"Authorization": "Bearer " + "low-approver"},
    )
    assert decision_id not in {item["decisionId"] for item in low_eligibility.json()["items"]}

    self_requester = sql_connections()
    try:
        self_requester.cursor().execute(
            "INSERT INTO ops.case_requester (case_id, directory_object_id, kind) "
            "VALUES (?, ?, 'opener')",
            case_id,
            self_approver_id,
        )
        self_requester.commit()
    finally:
        self_requester.close()
    self_refusal = client.post(
        approval_path,
        headers={
            "Authorization": "Bearer " + "self-approver",
            "Idempotency-Key": "decision-self-12345678",
            "If-Match": initial_etag,
        },
        json=approval_body,
    )
    assert self_refusal.status_code == 403
    assert self_refusal.json()["type"] == "urn:problem:self-approval"
    audit = sql_connections()
    try:
        assert (
            audit.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE event_type = 'self-approval.refused' "
                "AND decision_id = ?",
                decision_id,
            )
            .fetchone()
            is not None
        )
    finally:
        audit.close()
    self_requester = sql_connections()
    try:
        self_requester.cursor().execute(
            "DELETE FROM ops.case_requester WHERE case_id = ? AND directory_object_id = ?",
            case_id,
            self_approver_id,
        )
        self_requester.commit()
    finally:
        self_requester.close()

    ineligible = client.post(
        approval_path,
        headers={
            "Authorization": "Bearer " + "low-approver",
            "Idempotency-Key": "decision-ineligible-12345678",
            "If-Match": initial_etag,
        },
        json=approval_body,
    )
    assert ineligible.status_code == 403
    assert ineligible.json()["type"] == "urn:problem:not-eligible"
    audit = sql_connections()
    try:
        assert (
            audit.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE event_type = 'access.denied' "
                "AND decision_id = ? AND outcome = 'not-eligible'",
                decision_id,
            )
            .fetchone()
            is not None
        )
    finally:
        audit.close()

    consent_body = {**approval_body, "reason": "Acknowledged the consent requirement."}
    consent = client.post(
        f"{decision_path}/consents",
        headers={
            "Authorization": "Bearer " + "reviewer",
            "Idempotency-Key": "decision-consent-12345678",
            "If-Match": initial_etag,
        },
        json=consent_body,
    )
    assert consent.status_code == 200
    _validate_contract("decision", consent.json())
    consent_etag = consent.headers["ETag"]

    approval_headers = {
        **approver_headers,
        "Idempotency-Key": "decision-approve-12345678",
        "If-Match": consent_etag,
    }
    approved = client.post(approval_path, headers=approval_headers, json=approval_body)
    assert approved.status_code == 200, approved.json()
    _validate_contract("decision", approved.json())
    assert approved.headers["ETag"] != consent_etag
    retry = client.post(approval_path, headers=approval_headers, json=approval_body)
    assert retry.status_code == approved.status_code
    assert retry.headers["ETag"] == approved.headers["ETag"]
    assert retry.json() == approved.json()

    stale = client.post(
        approval_path,
        headers={
            **approval_headers,
            "Idempotency-Key": "decision-stale-12345678",
        },
        json=approval_body,
    )
    assert stale.status_code == 412
    assert stale.json()["type"] == "urn:problem:state-conflict"
    audit = sql_connections()
    try:
        assert (
            audit.cursor()
            .execute(
                "SELECT COUNT(*) FROM ops.approval WHERE decision_id = ? AND kind = 'approval'",
                decision_id,
            )
            .fetchone()[0]
            == 1
        )
        current = client.get(decision_path, headers=approver_headers)
        assert current.headers["ETag"] == approved.headers["ETag"]
        assert current.json() == approved.json()
    finally:
        audit.close()
    missing_precondition = client.post(
        approval_path,
        headers={
            "Authorization": "Bearer " + "approver",
            "Idempotency-Key": "decision-missing-12345678",
        },
        json=approval_body,
    )
    assert missing_precondition.status_code == 428
    assert missing_precondition.json()["type"] == "urn:problem:precondition-required"

    rejection = client.post(
        f"{decision_path}/rejections",
        headers={
            **approver_headers,
            "Idempotency-Key": "decision-reject-12345678",
            "If-Match": approved.headers["ETag"],
        },
        json={
            "version": proposal.json()["version"],
            "contentHash": proposal.json()["contentHash"],
            "outcome": "rejected",
            "reason": "Already approved state.",
        },
    )
    assert rejection.status_code == 412

    requesters_before = sql_connections()
    try:
        requester_count = (
            requesters_before.cursor()
            .execute("SELECT COUNT(*) FROM ops.case_requester WHERE case_id = ?", case_id)
            .fetchone()[0]
        )
        assert requester_count == 0
    finally:
        requesters_before.close()
    run_request = client.post(
        f"/api/v1/cases/{case_id}/runs",
        headers={
            "Authorization": "Bearer " + "owner",
            "Idempotency-Key": "decision-runreq-12345678",
        },
        json={},
    )
    assert run_request.status_code == 202
    _validate_contract("case", run_request.json())
    assert run_request.json()["caseId"] == case_id
    requesters_after = sql_connections()
    try:
        requester_count = (
            requesters_after.cursor()
            .execute("SELECT COUNT(*) FROM ops.case_requester WHERE case_id = ?", case_id)
            .fetchone()[0]
        )
        assert requester_count == 0
    finally:
        requesters_after.close()

    trace_writer = workflow_host_sql_connections()
    try:
        trace_writer.cursor().execute(
            "INSERT INTO ops.run_trace_step "
            "(run_id, step, name, started_at, duration_ms, outcome, evidence_hashes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            run_id,
            1,
            "proposal",
            datetime.now(UTC),
            1,
            "completed",
            '["sha256:' + "1" * 64 + '"]',
        )
        trace_writer.commit()
    finally:
        trace_writer.close()
    trace = client.get(
        f"/api/v1/runs/{run_id}/trace",
        headers={"Authorization": "Bearer " + "operator"},
    )
    assert trace.status_code == 200
    assert trace.json()["steps"][0]["evidenceReferences"] == []

    pending_requests = client.get(
        f"/internal/v1/cases/{case_id}/run-requests",
        headers={"Authorization": "Bearer " + "workflow-token"},
    )
    assert pending_requests.status_code == 200
    run_request_id = pending_requests.json()[0]["requestId"]
    expiry_run = client.post(
        "/internal/v1/runs",
        headers={
            "Authorization": "Bearer " + "workflow-token",
            "Idempotency-Key": "decision-expiry-run-12345678",
        },
        json={
            "caseId": case_id,
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
            "requestId": run_request_id,
        },
    )
    assert expiry_run.status_code == 201
    record_run_label(tool_gateway_sql_connections, expiry_run.json()["runId"])
    expiry_proposal = client.post(
        f"/internal/v1/runs/{expiry_run.json()['runId']}/proposals",
        headers=proposal_headers,
        json=submission,
    )
    assert expiry_proposal.status_code == 200
    expiry_decision_id = expiry_proposal.json()["decisionId"]
    expired_deadline = sql_connections()
    try:
        expired_deadline.cursor().execute(
            "UPDATE ops.decision SET deadline = ? WHERE decision_id = ?",
            datetime.now(UTC) - timedelta(seconds=1),
            expiry_decision_id,
        )
        expired_deadline.commit()
    finally:
        expired_deadline.close()
    decision_service_app._run_background_pass(client.app, "decision-expiry")
    expired_state = sql_connections()
    try:
        state = (
            expired_state.cursor()
            .execute(
                "SELECT state FROM ops.decision WHERE decision_id = ?",
                expiry_decision_id,
            )
            .fetchone()
        )
        assert state is not None and state[0] == "Expired"
    finally:
        expired_state.close()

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


@pytest.mark.integration
def test_evidence_audit_records_and_idempotent_export(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    clock = SystemClock()
    correlation_id = new_id(IdPrefix.CORRELATION)
    workflow_connection = workflow_host_sql_connections()
    try:
        case_id = cases.open_case(
            workflow_connection.cursor(),
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-a",
            correlation_id,
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        workflow_connection.commit()
    finally:
        workflow_connection.close()

    evidence_connection = decision_service_sql_connections()
    try:
        evidence_hash = evidence.put(
            evidence_connection.cursor(),
            content={"source": "integration"},
            kind="input-snapshot",
            data_class="DC1",
            access_attributes={"unit": "unit-a", "restrictions": []},
            case_id=None,
            decision_type=None,
            retention_rule="integration-retention",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        )
        evidence_connection.commit()
    finally:
        evidence_connection.close()

    class FakeUserValidator:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "auditor",
                frozenset({"Auditor"}),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = FakeUserValidator()
    headers = {"Authorization": "Bearer " + "auditor-token"}

    evidence_response = client.get(f"/api/v1/evidence/{evidence_hash}", headers=headers)
    assert evidence_response.status_code == 200
    assert evidence_response.json()["content"] == {"source": "integration"}

    records_response = client.get(
        "/api/v1/log/records",
        headers=headers,
        params={"caseId": case_id, "eventType": "case.opened"},
    )
    assert records_response.status_code == 200
    assert [record["eventType"] for record in records_response.json()["items"]] == ["case.opened"]

    export_body = {"scope": {"caseId": case_id}}
    export_headers = {
        **headers,
        "Idempotency-Key": "audit-export-" + uuid4().hex,
    }
    export_response = client.post("/api/v1/log/exports", headers=export_headers, json=export_body)
    assert export_response.status_code == 202
    repeated_response = client.post("/api/v1/log/exports", headers=export_headers, json=export_body)
    assert repeated_response.status_code == 202
    assert repeated_response.json() == export_response.json()

    export_id = export_response.json()["exportId"]
    status_response = client.get(f"/api/v1/log/exports/{export_id}", headers=headers)
    assert status_response.status_code == 200
    assert status_response.json() == {"status": "pending"}
