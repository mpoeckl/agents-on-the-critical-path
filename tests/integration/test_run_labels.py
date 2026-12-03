"""Verify the provenance of run labels against SQL and the internal API."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.actions import cancel_for_run, request_action
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock, SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.exchange import inbox
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import record_run_label
from tests.integration.test_action_executor import _executor
from tests.integration.test_operational_decisions import _ensure_citation_evidence

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


class _Services:
    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity("workflow-host", "local", "workflow-host")


class _Users:
    def validate(self, token: str) -> UserIdentity:
        return UserIdentity(
            "auditor",
            frozenset({"Auditor"}),
            {"unit": ("unit-7",), "clearance": "DC4", "restrictions": ("r-1", "r-2")},
            datetime.now(UTC) + timedelta(minutes=2),
        )


def _client(
    units: Connections, decision_types: dict[tuple[str, int], dict[str, Any]]
) -> TestClient:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = units["decision-service"]
    client.app.state.decision_types = decision_types
    client.app.state.contracts_dir = ROOT / "contracts"
    client.app.state.service_validator = _Services()
    client.app.state.user_validator = _Users()
    client.app.state.run_token_keys = LocalRunTokenKeys.generate("local", "integration")
    return client


def _open_case(cursor: Any) -> str:
    clock = SystemClock()
    return cases.open_case(
        cursor,
        AuditWriter(clock),
        clock,
        "hello-decision@1",
        "unit-7",
        new_id(IdPrefix.CORRELATION),
        (),
        {"type": "workload", "ref": "workflow-host"},
    )


def _plain_case(units: Connections) -> str:
    connection = units["workflow-host"]()
    try:
        case_id = _open_case(connection.cursor())
        connection.commit()
        return case_id
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _receive(units: Connections, receiver: str) -> tuple[str, str]:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"value": message_id}
    connection = units[receiver]()
    try:
        assert (
            inbox.receive(
                connection.cursor(),
                source=source,
                message_id=message_id,
                message_hash=content_hash(message),
                message_type="example.received",
                data_class="DC2",
                restrictions=("r-1",),
                session_id=None,
                message=message,
                now=datetime.now(UTC),
            )
            == "received"
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return source, message_id


def _claim(units: Connections, source: str) -> inbox.InboxEntry:
    connection = units["workflow-host"]()
    try:
        entry = inbox.claim(
            connection, holder="run-label-test", source=source, now=datetime.now(UTC)
        )
        assert entry is not None
        return entry
    finally:
        connection.close()


def _finish(units: Connections, entry: inbox.InboxEntry, status: str) -> None:
    connection = units["workflow-host"]()
    try:
        inbox.complete(connection.cursor(), entry, status=status, now=datetime.now(UTC))
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _reject_unfinished(units: Connections, source: str, message_id: str) -> None:
    connection = units["workflow-host"]()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE ops.inbox_entry SET status = 'rejected', updated_at = ? "
            "WHERE source = ? AND message_id = ? AND status = 'received'",
            datetime.now(UTC),
            source,
            message_id,
        )
        cursor.execute(
            "DELETE FROM ops.inbox_lease WHERE session_key = ?", source + " " + message_id
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@pytest.fixture
def triggered_case(unit_sql_connections: Connections) -> tuple[str, str, str]:
    source, message_id = _receive(unit_sql_connections, "boundary-gateway")
    complete = False
    try:
        entry = _claim(unit_sql_connections, source)
        connection = unit_sql_connections["workflow-host"]()
        try:
            cursor = connection.cursor()
            case_id = _open_case(cursor)
            cases.record_trigger(cursor, case_id, source=source, message_id=message_id)
            inbox.complete(cursor, entry, status="applied", now=datetime.now(UTC))
            connection.commit()
            complete = True
            return case_id, source, message_id
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
    finally:
        if not complete:
            _reject_unfinished(unit_sql_connections, source, message_id)


def _register(client: TestClient, case_id: str, **extra: Any) -> Any:
    return client.post(
        "/internal/v1/runs",
        headers={
            "Authorization": "Bearer " + "workflow-test",
            "Idempotency-Key": "run-label-" + uuid4().hex,
        },
        json={
            "caseId": case_id,
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
            **extra,
        },
    )


def _submission() -> dict[str, Any]:
    path = ROOT / "contracts" / "decision" / "examples" / "proposal-version.json"
    submission = json.loads(path.read_text())
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    submission["versions"].pop("agent", None)
    submission["versions"].pop("prompt", None)
    submission["versions"].pop("model", None)
    return submission


def test_trigger_copies_label_and_refuses_host_changes(
    unit_sql_connections: Connections,
    triggered_case: tuple[str, str, str],
) -> None:
    case_id, source, message_id = triggered_case
    service = unit_sql_connections["decision-service"]()
    try:
        row = (
            service.cursor()
            .execute(
                "SELECT source, message_id, data_class, restrictions FROM ops.case_trigger "
                "WHERE case_id = ?",
                case_id,
            )
            .fetchone()
        )
        assert row is not None
        assert tuple(row[:3]) == (source, message_id, "DC2")
        assert json.loads(row[3]) == ["r-1"]
    finally:
        service.close()

    for query, value in (
        (
            "INSERT INTO ops.case_trigger (case_id, source, message_id, data_class) "
            "VALUES (?, ?, ?, ?)",
            "DC1",
        ),
        (
            "INSERT INTO ops.case_trigger (case_id, source, message_id, restrictions) "
            "VALUES (?, ?, ?, ?)",
            "[]",
        ),
    ):
        connection = unit_sql_connections["workflow-host"]()
        try:
            with pytest.raises(mssql_python.Error, match="refused:trigger-label"):
                connection.cursor().execute(
                    query,
                    _plain_case(unit_sql_connections),
                    source,
                    message_id,
                    value,
                )
            connection.rollback()
        finally:
            connection.close()

    connection = unit_sql_connections["workflow-host"]()
    try:
        with pytest.raises(mssql_python.Error):
            connection.cursor().execute(
                "UPDATE ops.case_trigger SET data_class = 'DC1' WHERE case_id = ?", case_id
            )
        connection.rollback()
        with pytest.raises(mssql_python.Error):
            cases.record_trigger(connection.cursor(), case_id, source=source, message_id=message_id)
        connection.rollback()
    finally:
        connection.close()


def test_unknown_and_late_triggers_are_refused(
    unit_sql_connections: Connections,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    triggered_case: tuple[str, str, str],
) -> None:
    _, source, message_id = triggered_case
    case_id = _plain_case(unit_sql_connections)
    connection = unit_sql_connections["workflow-host"]()
    try:
        for invalid_source, invalid_id in (
            (f"urn:test:{uuid4().hex}", message_id),
            (source, message_id + " "),
            (source.upper(), message_id),
        ):
            with pytest.raises(ContentFreeError, match="refused:unknown-trigger"):
                cases.record_trigger(
                    connection.cursor(), case_id, source=invalid_source, message_id=invalid_id
                )
            connection.rollback()
    finally:
        connection.close()
    response = _register(_client(unit_sql_connections, decision_types), case_id)
    assert response.status_code == 201, response.text
    connection = unit_sql_connections["workflow-host"]()
    try:
        with pytest.raises(ContentFreeError, match="refused:case-has-runs"):
            cases.record_trigger(connection.cursor(), case_id, source=source, message_id=message_id)
        connection.rollback()
    finally:
        connection.close()


def test_workflow_receipt_and_receiver_spoofing_cannot_trigger_case(
    unit_sql_connections: Connections,
) -> None:
    source, message_id = _receive(unit_sql_connections, "workflow-host")
    try:
        entry = _claim(unit_sql_connections, source)
        case_id = _plain_case(unit_sql_connections)
        connection = unit_sql_connections["workflow-host"]()
        try:
            with pytest.raises(ContentFreeError, match="refused:unknown-trigger"):
                cases.record_trigger(
                    connection.cursor(), case_id, source=source, message_id=message_id
                )
            connection.rollback()
        finally:
            connection.close()
        _finish(unit_sql_connections, entry, "rejected")
    finally:
        _reject_unfinished(unit_sql_connections, source, message_id)

    gateway = unit_sql_connections["boundary-gateway"]()
    try:
        login = gateway.cursor().execute("SELECT ORIGINAL_LOGIN()").fetchone()[0]
    finally:
        gateway.close()
    connection = unit_sql_connections["workflow-host"]()
    try:
        with pytest.raises(mssql_python.Error):
            connection.cursor().execute(
                "UPDATE ops.inbox_entry SET received_by = ? WHERE source = ? AND message_id = ?",
                login,
                source,
                message_id,
            )
        connection.rollback()
    finally:
        connection.close()
    connection = unit_sql_connections["workflow-host"]()
    now = datetime.now(UTC)
    try:
        with pytest.raises(mssql_python.Error, match="refused:inbox-receiver"):
            connection.cursor().execute(
                "INSERT INTO ops.inbox_entry "
                "(source, message_id, message_hash, message_type, data_class, restrictions, "
                "message, status, attempts, next_attempt_at, received_at, updated_at, received_by) "
                "VALUES (?, ?, ?, 'example.received', 'DC2', '[]', '{}', 'received', 0, "
                "?, ?, ?, ?)",
                f"urn:test:{uuid4().hex}",
                new_id(IdPrefix.MESSAGE),
                content_hash({}),
                now,
                now,
                now,
                login,
            )
        connection.rollback()
    finally:
        connection.close()


def test_registration_and_submission_combine_trusted_labels(
    unit_sql_connections: Connections,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    triggered_case: tuple[str, str, str],
) -> None:
    case_id, _, _ = triggered_case
    client = _client(unit_sql_connections, decision_types)
    refused = _register(client, case_id, inputLabel={"dataClass": "DC1", "restrictions": []})
    assert refused.status_code == 400
    assert refused.json()["type"] == "urn:problem:validation"
    response = _register(client, case_id)
    assert response.status_code == 201, response.text
    run_id = response.json()["runId"]
    connection = unit_sql_connections["decision-service"]()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT data_class, restrictions FROM ops.run_input_label WHERE run_id = ?", run_id
            )
            .fetchall()
        )
        assert [(row[0], json.loads(row[1])) for row in rows] == [("DC2", ["r-1"])]
    finally:
        connection.close()

    workflow = unit_sql_connections["workflow-host"]()
    try:
        for statement in (
            "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
            "VALUES (?, 'DC1', '[]')",
            "UPDATE ops.run_input_label SET data_class = 'DC1' WHERE run_id = ?",
        ):
            with pytest.raises(mssql_python.Error):
                workflow.cursor().execute(statement, run_id)
            workflow.rollback()
    finally:
        workflow.close()

    record_run_label(
        unit_sql_connections["tool-gateway"], run_id, data_class="DC3", restrictions=("r-2",)
    )
    submission = _submission()
    connection = unit_sql_connections["decision-service"]()
    try:
        _ensure_citation_evidence(connection, run_id, submission)
        connection.commit()
    finally:
        connection.close()
    proposal = client.post(
        f"/internal/v1/runs/{run_id}/proposals",
        headers={"Authorization": "Bearer " + "workflow-test"},
        json=submission,
    )
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["label"] == {"dataClass": "DC3", "restrictions": ["r-1", "r-2"]}


def test_unlabelled_submission_has_no_effect_and_action_parameters_are_withheld(
    unit_sql_connections: Connections,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    case_id = _plain_case(unit_sql_connections)
    client = _client(unit_sql_connections, decision_types)
    response = _register(client, case_id)
    assert response.status_code == 201, response.text
    run_id = response.json()["runId"]

    connection = unit_sql_connections["decision-service"]()
    try:
        cursor = connection.cursor()
        before = cursor.execute(
            "SELECT COUNT(*) FROM log.audit_record WHERE case_id = ?", case_id
        ).fetchone()[0]
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.run_input_label WHERE run_id = ?", run_id
            ).fetchone()[0]
            == 0
        )
    finally:
        connection.close()
    refused = client.post(
        f"/internal/v1/runs/{run_id}/proposals",
        headers={"Authorization": "Bearer " + "workflow-test"},
        json=_submission(),
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["type"] == "urn:problem:refused:unlabelled-run"
    connection = unit_sql_connections["decision-service"]()
    try:
        cursor = connection.cursor()
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.proposal_version WHERE run_id = ?", run_id
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.decision WHERE case_id = ?", case_id
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE case_id = ?", case_id
            ).fetchone()[0]
            == before
        )
    finally:
        connection.close()

    connection = unit_sql_connections["workflow-host"]()
    clock = SystemClock()
    try:
        action = request_action(
            connection.cursor(),
            AuditWriter(clock),
            run_id=run_id,
            option_id="label-test",
            action_type="sample-hold",
            parameters={"quantity": 1},
            expires_at=clock.now() + timedelta(minutes=5),
            clock=clock,
            correlation_id=new_id(IdPrefix.CORRELATION),
        )
        connection.commit()
    finally:
        connection.close()
    try:
        headers = {"Authorization": "Bearer " + "auditor-test"}
        detail = client.get(f"/api/v1/actions/{action.action_id}", headers=headers)
        assert detail.status_code == 200, detail.text
        assert "parameters" not in detail.json()
        listed = client.get(f"/api/v1/cases/{case_id}/actions", headers=headers)
        assert listed.status_code == 200, listed.text
        item = next(item for item in listed.json()["items"] if item["actionId"] == action.action_id)
        assert "parameters" not in item
    finally:
        connection = unit_sql_connections["workflow-host"]()
        try:
            cancel_for_run(
                connection.cursor(), AuditWriter(clock), run_id=run_id, reason="run-ended"
            )
            connection.commit()
        finally:
            connection.close()
        executor, _ = _executor(
            unit_sql_connections["action-executor"], decision_types, ManualClock(clock.now())
        )
        assert executor._claim(action.action_id) is None
        connection = unit_sql_connections["action-executor"]()
        try:
            row = (
                connection.cursor()
                .execute("SELECT state FROM ops.action WHERE action_id = ?", action.action_id)
                .fetchone()
            )
            assert row is not None and row[0] == "Cancelled"
        finally:
            connection.close()
