"""Exercise run registration against decision-service under section 10.7."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.workflow import TraceStep
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.exchange import inbox
from critical_path.security.run_tokens import LocalRunTokenKeys
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import (
    UnitServiceValidator,
    record_run_label,
    seed_hello_record,
)
from tests.integration.test_operational_decisions import _ensure_citation_evidence

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
_SNAPSHOT_HASH = "sha256:" + "a" * 64


def _triggered_case(
    units: dict[str, Callable[[], mssql_python.Connection]],
) -> str:
    source = f"urn:test:registration:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"messageId": message_id}
    received_at = datetime.now(UTC)
    boundary = units["boundary-gateway"]()
    try:
        inbox.receive(
            boundary.cursor(),
            source=source,
            message_id=message_id,
            message_hash=content_hash(message),
            message_type="example.received",
            data_class="DC2",
            restrictions=(),
            session_id=None,
            message=message,
            now=received_at,
        )
        boundary.commit()
    finally:
        boundary.close()

    workflow = units["workflow-host"]()
    try:
        entry = inbox.claim(workflow, holder="registration-test", source=source, now=received_at)
        assert entry is not None
        clock = SystemClock()
        cursor = workflow.cursor()
        case_id = cases.open_case(
            cursor,
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-7",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        cases.record_trigger(cursor, case_id, source=source, message_id=message_id)
        inbox.complete(cursor, entry, status="applied", now=datetime.now(UTC))
        workflow.commit()
        return case_id
    except Exception:
        workflow.rollback()
        raise
    finally:
        workflow.close()


@pytest.mark.integration
def test_registration_client_and_run_outcomes(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    tmp_path: Path,
) -> None:
    case_id = _triggered_case(unit_sql_connections)
    run_keys = LocalRunTokenKeys.generate("local", "registration-test")
    service = TestClient(decision_service_app.create(), base_url="https://decision-service")
    service.app.state.connection_factory = unit_sql_connections["decision-service"]
    service.app.state.service_validator = UnitServiceValidator()
    service.app.state.run_token_keys = run_keys
    service.app.state.decision_types = decision_types
    service.app.state.contracts_dir = ROOT / "contracts"
    token_file = tmp_path / "workflow-token"
    token_file.write_text("workflow-host", encoding="utf-8")
    registration = RunRegistrationClient("https://decision-service", token_file, client=service)

    try:
        run_id, token = registration.open_run(
            case_id=case_id,
            decision_type="hello-decision@1",
            workflow="hello-request@1",
            idempotency_key="registration-" + uuid4().hex,
        )
        assert token
        assert registration.renew_token(run_id)
        record_run_label(unit_sql_connections["tool-gateway"], run_id, data_class="DC2")
        label = sql_connections()
        try:
            copied_labels = (
                label.cursor()
                .execute("SELECT data_class FROM ops.run_input_label WHERE run_id = ?", run_id)
                .fetchall()
            )
            assert tuple(row[0] for row in copied_labels) == ("DC2", "DC2")
        finally:
            label.close()

        object_id = "sample-record:" + uuid4().hex
        seed_hello_record(sql_connections, object_id)
        submission_path = ROOT / "contracts" / "decision" / "examples" / "proposal-version.json"
        submission = json.loads(submission_path.read_text(encoding="utf-8"))
        for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
            submission.pop(field, None)
        submission["versions"].pop("agent", None)
        submission["versions"].pop("prompt", None)
        submission["versions"].pop("model", None)
        submission["inputSnapshot"] = {
            "hash": _SNAPSHOT_HASH,
            "baseVersions": [{"object": object_id, "version": "1"}],
        }
        evidence = unit_sql_connections["decision-service"]()
        try:
            _ensure_citation_evidence(evidence, run_id, submission)
            evidence.commit()
        finally:
            evidence.close()

        accepted = registration.submit(run_id, submission)
        decision_id = accepted["decisionId"]
        outcome_connection = unit_sql_connections["workflow-host"]()
        try:
            trace = [
                TraceStep("context", "2026-01-02T03:04:05.123Z", 1.4, "ok", [_SNAPSHOT_HASH]),
                TraceStep("rank", "2026-01-02T03:04:06.123Z", 2.6, "ok", []),
                TraceStep("submit", "2026-01-02T03:04:07.123Z", 0.6, "ok", []),
            ]
            record_outcome(
                outcome_connection.cursor(),
                AuditWriter(SystemClock()),
                SystemClock(),
                run_id=run_id,
                case_id=case_id,
                decision_id=decision_id,
                decision_type="hello-decision@1",
                workflow="hello-request@1",
                outcome="proposal",
                input_snapshot_hash=_SNAPSHOT_HASH,
                trace=trace,
            )
            outcome_connection.commit()
        finally:
            outcome_connection.close()

        assert registration.report_object_changes({object_id: "2"}) == 1
        requests = registration.open_requests(case_id)
        assert len(requests) == 1
        assert requests[0]["reason"] == "supersession"
        assert requests[0]["decisionId"] == decision_id

        pending_run, _ = registration.open_run(
            case_id=case_id,
            decision_type="hello-decision@1",
            workflow="hello-request@1",
            request_id=requests[0]["requestId"],
            idempotency_key="registration-" + uuid4().hex,
        )
        stopped_connection = unit_sql_connections["workflow-host"]()
        try:
            record_outcome(
                stopped_connection.cursor(),
                AuditWriter(SystemClock()),
                SystemClock(),
                run_id=pending_run,
                case_id=case_id,
                decision_id=decision_id,
                decision_type="hello-decision@1",
                workflow="hello-request@1",
                outcome="output-invalid",
                input_snapshot_hash=None,
                trace=[
                    TraceStep("validate", "2026-01-02T03:04:08.123Z", 1.0, "output-invalid", [])
                ],
            )
            stopped_connection.commit()
            with pytest.raises(ContentFreeError) as raised:
                record_outcome(
                    stopped_connection.cursor(),
                    AuditWriter(SystemClock()),
                    SystemClock(),
                    run_id=pending_run,
                    case_id=case_id,
                    decision_id=decision_id,
                    decision_type="hello-decision@1",
                    workflow="hello-request@1",
                    outcome="output-invalid",
                    input_snapshot_hash=None,
                    trace=[],
                )
            assert raised.value.code == "state-conflict"
        finally:
            stopped_connection.rollback()
            stopped_connection.close()

        records = sql_connections()
        try:
            cursor = records.cursor()
            assert (
                cursor.execute(
                    "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
                ).fetchone()[0]
                == "proposal"
            )
            assert (
                cursor.execute(
                    "SELECT COUNT(*) FROM ops.run_trace_step WHERE run_id = ?", run_id
                ).fetchone()[0]
                == 3
            )
            assert (
                cursor.execute(
                    "SELECT COUNT(*) FROM log.audit_record "
                    "WHERE run_id = ? AND event_type = 'run.completed'",
                    run_id,
                ).fetchone()[0]
                == 1
            )
            assert (
                cursor.execute(
                    "SELECT COUNT(*) FROM ops.decision_event "
                    "WHERE run_id IN (?, ?) AND event_type IN ('run.completed', 'run.stopped')",
                    run_id,
                    pending_run,
                ).fetchone()[0]
                == 0
            )
            assert (
                cursor.execute(
                    "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", pending_run
                ).fetchone()[0]
                == "output-invalid"
            )
            assert (
                cursor.execute(
                    "SELECT COUNT(*) FROM log.audit_record "
                    "WHERE run_id = ? AND event_type = 'run.stopped'",
                    pending_run,
                ).fetchone()[0]
                == 1
            )
        finally:
            records.close()
    finally:
        registration.close()
        service.close()
