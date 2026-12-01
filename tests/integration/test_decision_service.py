"""Decision service SQL foundations for sections 10.1 and 10.5."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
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
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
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
    monkeypatch: pytest.MonkeyPatch,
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
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "person",
                frozenset({"Reader"}),
                {"unit": ("unit-a",)},
                datetime.now(UTC) + timedelta(minutes=2),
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
    resumed = read_stream(streamed[0][0], 1)
    assert resumed == [streamed[1]]

    def expired_position(*args: object, **kwargs: object) -> list[object]:
        raise ContentFreeError("cursor-expired")

    monkeypatch.setattr(events, "read_after", expired_position)
    expired = client.get(
        "/api/v1/events",
        headers={**headers, "Last-Event-ID": str(start)},
    )
    assert expired.status_code == 410
    assert expired.json()["type"] == "urn:problem:cursor-expired"
