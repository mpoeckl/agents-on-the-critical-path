"""Verify evaluation runner database identity and isolation, sections 6.4 and 9.3."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.workflow import TraceStep
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.digests import FileDigestStore, generate_digest
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.verification import verify
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.exchange import inbox
from critical_path.security.run_tokens import LocalRunTokenKeys

pytestmark = pytest.mark.integration
Connections = Callable[[], mssql_python.Connection]


def test_evaluation_case_and_outcomes(
    evaluation_runner_sql_connections: Connections,
    decision_service_sql_connections: Connections,
    sql_connections: Connections,
    verifier_sql_connection: mssql_python.Connection,
    decision_log_writers: dict[str, tuple[str, str]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    tmp_path: Path,
) -> None:
    clock = SystemClock()
    now = datetime.now(UTC)
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"messageId": message_id}
    message_hash = content_hash(message)
    entry = inbox.InboxEntry(
        source,
        message_id,
        message_hash,
        "example.received",
        "DC1",
        (),
        None,
        message,
        "received",
        0,
        now,
        now,
        now,
    )
    evaluation = evaluation_runner_sql_connections()
    try:
        cursor = evaluation.cursor()
        assert (
            inbox.receive(
                cursor,
                source=source,
                message_id=message_id,
                message_hash=message_hash,
                message_type=entry.message_type,
                data_class="DC1",
                restrictions=(),
                session_id=None,
                message=message,
                now=now,
            )
            == "received"
        )
        case_id = cases.open_case(
            cursor,
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-7",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "evaluation-runner"},
        )
        cases.record_trigger(cursor, case_id, source=source, message_id=message_id)
        inbox.complete(cursor, entry, status="applied", now=now)
        evaluation.commit()
    except Exception:
        evaluation.rollback()
        raise

    decision = decision_service_sql_connections()
    keys = LocalRunTokenKeys.generate("local", "evaluation-test")
    run_ids = []
    for outcome in ("proposal", "output-invalid"):
        run_id, _ = runs.open_run(
            decision.cursor(),
            AuditWriter(clock),
            clock,
            keys,
            case_id,
            decision_types[("hello-decision", 1)],
            "hello-request@1",
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        decision.commit()
        run_ids.append(run_id)
        record_outcome(
            evaluation.cursor(),
            AuditWriter(clock),
            clock,
            unit="evaluation-runner",
            run_id=run_id,
            case_id=case_id,
            decision_id=None,
            decision_type="hello-decision@1",
            workflow="hello-request@1",
            outcome=outcome,
            input_snapshot_hash=None,
            trace=[TraceStep("evaluate", "2026-01-02T03:04:05.123Z", 1.0, outcome, [])],
        )
        evaluation.commit()

    admin = sql_connections()
    cursor = admin.cursor()
    assert tuple(
        cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", case_id).fetchone()
    ) == ("Open",)
    trigger = cursor.execute(
        "SELECT source, message_id, data_class, restrictions FROM ops.case_trigger "
        "WHERE case_id = ?",
        case_id,
    ).fetchone()
    assert tuple(trigger[:3]) == (source, message_id, "DC1")
    assert json.loads(trigger[3]) == []
    assert (
        cursor.execute(
            "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
            source,
            message_id,
        ).fetchone()[0]
        == "applied"
    )
    assert (
        cursor.execute(
            "SELECT source FROM ops.decision_event WHERE case_id = ? "
            "AND event_type = 'case.opened'",
            case_id,
        ).fetchone()[0]
        == "urn:evaluation-runner"
    )
    for run_id, outcome in zip(run_ids, ("proposal", "output-invalid"), strict=True):
        label = cursor.execute(
            "SELECT data_class, restrictions FROM ops.run_input_label WHERE run_id = ?", run_id
        ).fetchone()
        assert label[0] == "DC1" and json.loads(label[1]) == []
        assert (
            cursor.execute(
                "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
            ).fetchone()[0]
            == outcome
        )
        assert tuple(
            cursor.execute(
                "SELECT name, outcome FROM ops.run_trace_step WHERE run_id = ?", run_id
            ).fetchone()
        ) == ("evaluate", outcome)

    rows = cursor.execute(
        "SELECT a.event_type, a.actor, t.principal_name FROM log.audit_record AS a "
        "JOIN sys.database_ledger_transactions AS t "
        "ON t.transaction_id = a.ledger_start_transaction_id "
        "WHERE a.case_id = ? AND a.event_type IN ('case.opened', 'run.completed', 'run.stopped')",
        case_id,
    ).fetchall()
    assert {row[0] for row in rows} == {"case.opened", "run.completed", "run.stopped"}
    assert len(rows) == 3
    assert all(
        json.loads(row[1]) == {"type": "workload", "ref": "evaluation-runner"} for row in rows
    )
    assert all(row[2] == decision_log_writers["evaluation-runner"][0] for row in rows)
    store = FileDigestStore(tmp_path / "digests")
    store.put(generate_digest(cursor))
    result = verify(verifier_sql_connection.cursor(), store, clock)
    assert result.passed, result.failure_codes


@pytest.mark.parametrize(
    "event_type", ["run.started", "candidate.validated", "tool.called", "proposal.versioned"]
)
def test_evaluation_runner_cannot_append_other_events(
    evaluation_runner_sql_connections: Connections, event_type: str
) -> None:
    connection = evaluation_runner_sql_connections()
    case_id = new_id(IdPrefix.CASE)
    with pytest.raises(ContentFreeError, match="refused:event-type"):
        AuditWriter(SystemClock()).append(
            connection.cursor(),
            AuditRecord(
                chain_id=case_id,
                event_type=event_type,
                zone="local",
                correlation_id=new_id(IdPrefix.CORRELATION),
                case_id=case_id,
                actor={"type": "workload", "ref": "evaluation-runner"},
                versions={},
                evidence=(),
                outcome="started",
            ),
        )
    connection.rollback()


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
        "VALUES ('x', 'DC1', '[]')",
        "INSERT INTO ops.action_request DEFAULT VALUES",
        "UPDATE ops.run SET workflow = workflow",
        "UPDATE ops.decision SET state = state",
        "SELECT * FROM sample.record",
        "UPDATE ops.inbox_entry SET message = message",
        "UPDATE ops.inbox_entry SET message_hash = message_hash",
        "UPDATE ops.inbox_entry SET data_class = data_class",
        "UPDATE ops.inbox_entry SET restrictions = restrictions",
    ],
)
def test_evaluation_runner_lacks_forbidden_permissions(
    evaluation_runner_sql_connections: Connections, statement: str
) -> None:
    connection = evaluation_runner_sql_connections()
    with pytest.raises(mssql_python.Error, match="(?i)(permission|229)"):
        connection.cursor().execute(statement)
    connection.rollback()


def test_evaluation_event_cannot_impersonate_workflow_host(
    evaluation_runner_sql_connections: Connections,
) -> None:
    connection = evaluation_runner_sql_connections()
    cursor = connection.cursor()
    case_id = new_id(IdPrefix.CASE)
    record = AuditWriter(SystemClock()).append(
        cursor,
        AuditRecord(
            chain_id=case_id,
            event_type="case.opened",
            zone="local",
            correlation_id=new_id(IdPrefix.CORRELATION),
            case_id=case_id,
            actor={"type": "workload", "ref": "evaluation-runner"},
            to_state="Open",
            versions={},
            evidence=(),
            outcome="opened",
        ),
    )
    with pytest.raises(mssql_python.Error, match="refused:event-record"):
        cursor.execute(
            "INSERT INTO ops.decision_event "
            "(event_id, event_type, source, occurred_at, case_id, state) "
            "VALUES (?, ?, 'urn:workflow-host', ?, ?, 'Open')",
            record.record_id,
            record.event_type,
            record.recorded_at,
            case_id,
        )
    connection.rollback()
