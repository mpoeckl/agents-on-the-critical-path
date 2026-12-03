"""Exercise candidate intake and the hello workflow under sections 4.11 and 15.7."""

import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
import yaml
from critical_path.agents import runtime
from critical_path.agents.definitions import active
from critical_path.agents.intake import _existing_case, process_next_entry, resume_unfinished
from critical_path.agents.outcomes import record_outcome
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock, SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
Connections = dict[str, Callable[[], mssql_python.Connection]]
TRIGGER = "org.example.exchange.candidate-event.v1"


def _receive(
    units: Connections,
    source: str,
    data: dict[str, Any],
    clock: ManualClock,
    *,
    correlation: str | None = None,
) -> str:
    message_id = new_id(IdPrefix.MESSAGE)
    message = {
        "id": message_id,
        "correlationid": correlation or new_id(IdPrefix.CORRELATION),
        "data": data,
    }
    connection = units["boundary-gateway"]()
    try:
        inbox.receive(
            connection.cursor(),
            source=source,
            message_id=message_id,
            message_hash=content_hash(message),
            message_type=TRIGGER,
            data_class="DC2",
            restrictions=("r-intake",),
            session_id=None,
            message=message,
            now=clock.now(),
        )
        connection.commit()
    finally:
        connection.close()
    return message_id


def _process(
    services: WorkflowServices, source: str, clock: ManualClock, gateway: Any = None
) -> str | None:
    return process_next_entry(
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=gateway or services.gateway,
        definitions=services.definitions,
        decision_types=services.decision_types,
        clock=clock,
        holder=f"intake-{uuid4().hex}",
        source=source,
    )


def _data(subjects: list[str], reported: str, sender: str = "partner-017") -> dict[str, Any]:
    return {"references": subjects, "sender": sender, "reportedAt": reported}


def _rows(factory: Callable[[], mssql_python.Connection], query: str, *args: object) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(query, *args).fetchall()
    finally:
        connection.close()


def test_candidate_opens_ranked_proposal_and_updates_same_subjects(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    correlation = new_id(IdPrefix.CORRELATION)
    seed_hello_record(sql_connections, subject)
    first = _receive(
        unit_sql_connections,
        source,
        _data([subject], "2026-01-15T10:00:00.123456Z"),
        clock,
        correlation=correlation,
    )
    assert _process(services, source, clock) == "applied"
    case = _rows(
        sql_connections,
        "SELECT c.case_id, c.correlation_id FROM ops.[case] c "
        "JOIN ops.case_trigger t ON t.case_id = c.case_id WHERE t.source = ? AND t.message_id = ?",
        source,
        first,
    )[0]
    case_id = str(case[0])
    assert case[1] == correlation
    trigger = _rows(
        sql_connections,
        "SELECT data_class, restrictions FROM ops.case_trigger WHERE case_id = ?",
        case_id,
    )[0]
    assert trigger[0] == "DC2"
    assert json.loads(trigger[1]) == ["r-intake"]
    audits = _rows(
        sql_connections,
        "SELECT event_type, correlation_id FROM log.audit_record WHERE case_id = ?",
        case_id,
    )
    assert {row[0] for row in audits} >= {
        "candidate.validated",
        "case.opened",
        "run.started",
        "tool.called",
        "rules.evaluated",
        "proposal.versioned",
        "decision.queued",
        "run.completed",
    }
    assert all(row[1] == correlation for row in audits)
    outcome = _rows(
        sql_connections,
        "SELECT o.outcome FROM ops.run_outcome o JOIN ops.run r ON r.run_id = o.run_id "
        "WHERE r.case_id = ?",
        case_id,
    )
    assert [row[0] for row in outcome] == ["proposal"]
    proposal_rows = _rows(
        sql_connections,
        "SELECT p.evidence_hash FROM ops.proposal_version p "
        "JOIN ops.run r ON r.run_id = p.run_id WHERE r.case_id = ?",
        case_id,
    )
    from critical_path.decision_log import evidence

    connection = sql_connections()
    try:
        proposal = evidence.get(connection.cursor(), str(proposal_rows[0][0]))
        tool_records = _rows(
            sql_connections,
            "SELECT evidence FROM log.audit_record WHERE case_id = ? "
            "AND event_type = 'tool.called'",
            case_id,
        )
        tools = {
            evidence.get(connection.cursor(), json.loads(row[0])[0]).content["tool"]
            for row in tool_records
        }
    finally:
        connection.close()
    assert tools == {"get_reference_record", "list_hello_options"}
    assert proposal is not None
    options = {item["optionId"]: item for item in proposal.content["options"]}
    assert options["OPT-1"]["rank"] == 1
    assert options["OPT-2"]["rank"] == 2
    assert any(item.get("reason") == "near-limit" for item in options["OPT-2"]["ruleResults"])
    assert any(item.get("reason") == "over-limit" for item in options["OPT-3"]["ruleResults"])
    assert options["OPT-3"]["feasible"] is False
    for option in options.values():
        assert all(
            value["source"] == "list_hello_options" and value["sourceVersion"] == "1"
            for value in option["values"]
        )
    assert "r-intake" in proposal.content["label"]["restrictions"]

    later = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00.123457Z"), clock
    )
    assert _process(services, source, clock) == "applied"
    stale = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00.123456Z"), clock
    )
    assert _process(services, source, clock) == "rejected"
    assert [
        row[0]
        for row in _rows(
            sql_connections,
            "SELECT outcome FROM log.audit_record WHERE message_id IN (?, ?) "
            "ORDER BY record_sequence",
            later,
            stale,
        )
    ] == ["validated", "stale"]
    assert len(_rows(sql_connections, "SELECT run_id FROM ops.run WHERE case_id = ?", case_id)) == 1
    assert (
        len(
            _rows(
                sql_connections,
                "SELECT record_id FROM log.audit_record WHERE case_id = ? "
                "AND event_type = 'case.updated'",
                case_id,
            )
        )
        == 1
    )


def test_existing_case_is_locked_until_intake_transaction_ends(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    seed_hello_record(sql_connections, subject)
    message_id = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00Z"), clock
    )
    assert _process(services, source, clock) == "applied"
    case_id = str(
        _rows(
            sql_connections,
            "SELECT case_id FROM ops.case_trigger WHERE source = ? AND message_id = ?",
            source,
            message_id,
        )[0][0]
    )
    definition = active(services.definitions, TRIGGER)
    assert definition is not None
    intake_connection = services.connection_factory()
    closer = sql_connections()
    try:
        selected = _existing_case(intake_connection.cursor(), definition, [subject])
        assert selected is not None and selected[0] == case_id
        cursor = closer.cursor()
        cursor.execute("SET LOCK_TIMEOUT 500")
        with pytest.raises(Exception, match="(?i)lock request time out"):
            cursor.execute("UPDATE ops.[case] SET state = 'Closed' WHERE case_id = ?", case_id)
        closer.rollback()
        intake_connection.commit()
        cursor.execute("UPDATE ops.[case] SET state = 'Closed' WHERE case_id = ?", case_id)
        assert cursor.rowcount == 1
        closer.rollback()
    finally:
        intake_connection.rollback()
        intake_connection.close()
        closer.rollback()
        closer.close()


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("invalid", "invalid-message"),
        ("blank", "invalid-message"),
        ("sender", "sender-refused"),
        ("missing", "not-found"),
        ("units", "units-differ"),
    ],
)
def test_rejected_candidates(
    kind: str,
    expected: str,
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    if kind != "missing":
        seed_hello_record(sql_connections, subject)
    subjects = [subject]
    if kind == "units":
        second = f"intake:{uuid4().hex}"
        seed_hello_record(sql_connections, second, unit="unit-8")
        subjects.append(second)
    sender = "wrong" if kind == "sender" else " " if kind == "blank" else "partner-017"
    data = _data(subjects, "2026-01-15T10:00:00Z", sender)
    if kind == "invalid":
        data["reportedAt"] = "2026-02-30T10:00:00Z"
    message_id = _receive(unit_sql_connections, source, data, clock)
    assert _process(services, source, clock) == "rejected"
    records = _rows(
        sql_connections,
        "SELECT event_type, outcome, chain_id, versions FROM log.audit_record WHERE message_id = ?",
        message_id,
    )
    assert len(records) == 1
    assert tuple(records[0][:3]) == ("candidate.rejected", expected, "unit:workflow-host")
    assert json.loads(records[0][3])["workflow"] == "hello-request@1"


@pytest.mark.parametrize("malformed", [False, True])
def test_gateway_unavailable_retries_and_dead_letters(
    malformed: bool,
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    message_id = _receive(
        unit_sql_connections, source, _data(["not-used"], "2026-01-15T10:00:00Z"), clock
    )

    class Unavailable:
        def validate(self, *_args: Any) -> Any:
            if malformed:
                return {"valid": True, "objects": [None]}
            raise ContentFreeError("validation-unavailable")

    for attempt in range(5):
        assert _process(services, source, clock, Unavailable()) == (
            "dead-lettered" if attempt == 4 else "received"
        )
        clock.advance(timedelta(hours=1))
    rows = _rows(
        sql_connections,
        "SELECT event_type FROM log.audit_record WHERE message_id = ?",
        message_id,
    )
    assert [row[0] for row in rows] == ["exchange.dead-lettered"]


def test_empty_options_escalate(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(SystemClock().now())
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    seed_hello_record(sql_connections, subject, options=())
    message_id = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00Z"), clock
    )
    assert _process(services, source, clock) == "applied"
    rows = _rows(
        sql_connections,
        "SELECT o.outcome FROM ops.run_outcome o JOIN ops.run r ON r.run_id = o.run_id "
        "JOIN ops.case_trigger t ON t.case_id = r.case_id "
        "WHERE t.source = ? AND t.message_id = ?",
        source,
        message_id,
    )
    assert [row[0] for row in rows] == ["no-supported-option"]
    decisions = _rows(
        sql_connections,
        "SELECT d.state, p.version, c.state, p.evidence_hash, c.case_id FROM ops.case_trigger t "
        "JOIN ops.decision d ON d.case_id = t.case_id "
        "JOIN ops.[case] c ON c.case_id = t.case_id "
        "JOIN ops.proposal_version p ON p.decision_id = d.decision_id "
        "WHERE t.source = ? AND t.message_id = ?",
        source,
        message_id,
    )
    assert [(row[0], row[1]) for row in decisions] == [("Escalated", 1)]
    assert decisions[0][2] == "Escalated"
    connection = sql_connections()
    try:
        proposal = evidence.get(connection.cursor(), str(decisions[0][3]))
        assert proposal is not None
        assert proposal.content["options"] == []
    finally:
        connection.close()
    assert [
        tuple(row)
        for row in _rows(
            sql_connections,
            "SELECT event_type, outcome FROM log.audit_record "
            "WHERE case_id = ? AND event_type = 'decision.escalated'",
            decisions[0][4],
        )
    ] == [("decision.escalated", "no-supported-option")]
    later = _receive(unit_sql_connections, source, _data([subject], "2026-01-15T10:00:01Z"), clock)
    assert _process(services, source, clock) == "applied"
    case_id = str(decisions[0][4])
    assert (
        len(
            _rows(
                sql_connections,
                "SELECT record_id FROM log.audit_record WHERE case_id = ? "
                "AND event_type = 'case.updated'",
                case_id,
            )
        )
        == 1
    )
    assert not _rows(
        sql_connections,
        "SELECT case_id FROM ops.case_trigger WHERE source = ? AND message_id = ?",
        source,
        later,
    )
    assert len(_rows(sql_connections, "SELECT run_id FROM ops.run WHERE case_id = ?", case_id)) == 1


@pytest.mark.parametrize(
    ("changed_version", "crash_after_submit"), [(False, False), (True, False), (False, True)]
)
def test_abandoned_intake_run_is_resumed_or_stopped(
    changed_version: bool,
    crash_after_submit: bool,
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    seed_hello_record(sql_connections, subject)
    message_id = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00Z"), clock
    )
    original_submit = services.registration.submit

    def crash(*args: Any, **kwargs: Any) -> Any:
        if crash_after_submit:
            original_submit(*args, **kwargs)
        raise RuntimeError("Simulated worker stop")

    original_step = runtime.execute_step

    def stop_after_rank(step: Any, *args: Any) -> Any:
        if step.__name__ == "explain":
            raise RuntimeError("Simulated worker stop")
        return original_step(step, *args)

    if crash_after_submit:
        monkeypatch.setattr(services.registration, "submit", crash)
    else:
        monkeypatch.setattr(runtime, "execute_step", stop_after_rank)
    run_id = None
    case_id = None
    try:
        with pytest.raises(RuntimeError, match="Simulated worker stop"):
            _process(services, source, clock)
        rows = _rows(
            sql_connections,
            "SELECT r.run_id, r.case_id FROM ops.run r "
            "JOIN ops.case_trigger t ON t.case_id = r.case_id "
            "WHERE t.source = ? AND t.message_id = ?",
            source,
            message_id,
        )
        run_id, case_id = str(rows[0][0]), str(rows[0][1])
        assert _rows(
            sql_connections,
            "SELECT checkpoint_id FROM ops.workflow_checkpoint WHERE run_id = ?",
            run_id,
        )
        assert not _rows(
            sql_connections, "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
        )
        tool_calls = _rows(
            sql_connections,
            "SELECT evidence FROM log.audit_record WHERE run_id = ? AND event_type = 'tool.called'",
            run_id,
        )
        connection = sql_connections()
        try:
            names = [
                evidence.get(connection.cursor(), json.loads(row[0])[0]).content["tool"]
                for row in tool_calls
            ]
        finally:
            connection.close()
        assert names.count("get_reference_record") == 1
        monkeypatch.setattr(services.registration, "submit", original_submit)
        monkeypatch.setattr(runtime, "execute_step", original_step)
        active_services = services
        if changed_version:
            config = tmp_path / "config"
            shutil.copytree(Path("config"), config)
            (config / "workflows" / "hello-request-3.yaml").unlink()
            (config / "workflows" / "hello-request-4.yaml").unlink()
            (config / "workflows" / "hello-request-5.yaml").unlink()
            (config / "workflows" / "hello-request-6.yaml").unlink()
            workflow_file = config / "workflows" / "hello-request-1.yaml"
            document = yaml.safe_load(workflow_file.read_text())
            document["version"] = 2
            (config / "workflows" / "hello-request-2.yaml").write_text(yaml.safe_dump(document))
            active_services = workflow_services("workflow-host", config)
        clock.advance(timedelta(minutes=2))
        resume_unfinished(
            connection_factory=active_services.connection_factory,
            registration=active_services.registration,
            gateway=active_services.gateway,
            definitions=active_services.definitions,
            decision_types=active_services.decision_types,
            clock=clock,
        )
        assert _rows(
            sql_connections, "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
        )[0][0] == ("workflow-version-changed" if changed_version else "proposal")
        assert not _rows(
            sql_connections,
            "SELECT checkpoint_id FROM ops.workflow_checkpoint WHERE run_id = ?",
            run_id,
        )
        assert len(
            _rows(
                sql_connections,
                "SELECT evidence FROM log.audit_record WHERE run_id = ? "
                "AND event_type = 'tool.called'",
                run_id,
            )
        ) == len(tool_calls)
    finally:
        if run_id is None:
            rows = _rows(
                sql_connections,
                "SELECT r.run_id, r.case_id FROM ops.run r JOIN ops.case_trigger t "
                "ON t.case_id = r.case_id WHERE t.source = ? AND t.message_id = ?",
                source,
                message_id,
            )
            if rows:
                run_id, case_id = str(rows[0][0]), str(rows[0][1])
        if (
            run_id
            and case_id
            and not _rows(
                sql_connections, "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
            )
        ):
            connection = services.connection_factory()
            try:
                record_outcome(
                    connection.cursor(),
                    AuditWriter(clock),
                    clock,
                    run_id=run_id,
                    case_id=case_id,
                    decision_id=None,
                    decision_type="hello-decision@1",
                    workflow="hello-request@1",
                    outcome="source-unavailable",
                    input_snapshot_hash=None,
                    trace=[],
                )
                connection.commit()
            finally:
                connection.close()


def test_intake_switch_waits_and_resumes(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:{uuid4().hex}"
    subject = f"intake:{uuid4().hex}"
    seed_hello_record(sql_connections, subject)
    message_id = _receive(
        unit_sql_connections, source, _data([subject], "2026-01-15T10:00:00Z"), clock
    )
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        original = cursor.execute(
            "SELECT agent_step, r3, intake, suspended, updated_at FROM ops.[switch] "
            "WHERE decision_type_id = 'hello-decision'"
        ).fetchone()
        if original is None:
            defaults = services.decision_types[("hello-decision", 1)]["switches"]
            cursor.execute(
                "INSERT INTO ops.[switch] "
                "(decision_type_id, agent_step, r3, intake, suspended, updated_at) "
                "VALUES ('hello-decision', ?, ?, 0, ?, ?)",
                defaults["agentStep"],
                defaults["r3"],
                defaults["suspended"],
                clock.now().isoformat(),
            )
        else:
            cursor.execute(
                "UPDATE ops.[switch] SET intake = 0 WHERE decision_type_id = ?", "hello-decision"
            )
        connection.commit()
        try:
            assert _process(services, source, clock) is None
            assert (
                _rows(
                    sql_connections,
                    "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                    source,
                    message_id,
                )[0][0]
                == "received"
            )
        finally:
            cursor.execute(
                "UPDATE ops.[switch] SET intake = 1 WHERE decision_type_id = ?", "hello-decision"
            )
            connection.commit()
            assert _process(services, source, clock) == "applied"
    finally:
        if original is None:
            connection.cursor().execute(
                "DELETE FROM ops.[switch] WHERE decision_type_id = ?", "hello-decision"
            )
        else:
            connection.cursor().execute(
                "UPDATE ops.[switch] SET agent_step = ?, r3 = ?, intake = ?, suspended = ?, "
                "updated_at = ? WHERE decision_type_id = 'hello-decision'",
                *original,
            )
        connection.commit()
        connection.close()
