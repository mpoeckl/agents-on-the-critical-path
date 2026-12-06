"""Verify the operational decision store with real SQL roles (sections 5.2 and 15.7)."""

import copy
import importlib.util
import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from connector_host.app import create as create_connector_app
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import (
    approvals,
    cases,
    events,
    expiry,
    proposals,
    readback,
    recheck,
    reconciliation_commands,
    runs,
    supersession,
    switches,
    transitions,
)
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.user_tokens import UserIdentity
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from tests.integration.decision_test_support import (
    ConnectorServiceValidator,
    agent_specifications,
    record_run_label,
    seed_protocol_record,
)

pytestmark = pytest.mark.integration
NOW = datetime(2026, 11, 30, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
ACTOR = {"type": "workload", "ref": "decision-service"}


class Cancellations:
    """Record action cancellations requested by the decision service."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def cancel_decision(
        self, cursor: Any, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        self.calls.append(("decision", decision_id, reason))

    def cancel_version(self, cursor: Any, decision_id: str, version: int, *, reason: str) -> None:
        self.calls.append(("version", decision_id, reason))

    def cancel_case(self, cursor: Any, case_id: str, *, reason: str) -> None:
        self.calls.append(("case", case_id, reason))

    def cancel_decision_type(self, cursor: Any, decision_type_id: str, *, reason: str) -> None:
        self.calls.append(("decision-type", decision_type_id, reason))


def _new_case(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    *,
    requesters: list[tuple[str, str]] | None = None,
    now: datetime = NOW,
) -> str:
    connection = unit_sql_connections["workflow-host"]()
    clock = ManualClock(now)
    case_id = cases.open_case(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        "hello-decision@1",
        "unit-7",
        new_id("cor"),
        requesters if requesters is not None else [("opener-1", "opener")],
        {"type": "workload", "ref": "workflow-host"},
    )
    connection.commit()
    return case_id


def _open_run(
    connection: mssql_python.Connection,
    case_id: str,
    decision_type: dict[str, Any],
    *,
    request_id: str | None = None,
    decision_types: dict[tuple[str, int], dict[str, Any]] | None = None,
    now: datetime = NOW,
) -> str:
    clock = ManualClock(now)
    if decision_types is None:
        decision_types = {(decision_type["id"], decision_type["version"]): decision_type}
    run_id, _ = runs.open_run(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        LocalRunTokenKeys.generate("test", "test-key"),
        case_id,
        decision_type,
        "hello-request@1",
        "hello-explorer@1",
        {},
        ACTOR,
        request_id=request_id,
        decision_types=decision_types,
    )
    connection.commit()
    return run_id


def _submit(
    connection: mssql_python.Connection,
    run_id: str,
    submission: dict[str, Any],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    cancellations: Cancellations,
    *,
    now: datetime = NOW,
) -> dict[str, Any]:
    _ensure_citation_evidence(connection, run_id, submission)
    clock = ManualClock(now)
    return proposals.submit(
        connection,
        run_id=run_id,
        submission=submission,
        decision_types=decision_types,
        agents=agent_specifications(),
        contracts_dir=CONTRACTS,
        writer=AuditWriter(clock),
        clock=clock,
        cancellations=cancellations,
    )


def _ensure_citation_evidence(
    connection: mssql_python.Connection, run_id: str, submission: dict[str, Any]
) -> None:
    cursor = connection.cursor()
    run = cursor.execute(
        "SELECT r.case_id, c.organisational_unit, c.decision_type "
        "FROM ops.run r JOIN ops.[case] c ON c.case_id = r.case_id WHERE r.run_id = ?",
        run_id,
    ).fetchone()
    citations = submission.get("citations")
    if run is None or not isinstance(citations, list):
        return
    for citation in citations:
        if not isinstance(citation, dict) or not isinstance(citation.get("hash"), str):
            continue
        if evidence.get(cursor, citation["hash"]) is None:
            citation["hash"] = evidence.put(
                cursor,
                content={"source": citation.get("source")},
                kind="cited-excerpt",
                data_class="DC1",
                access_attributes={"unit": str(run[1]), "restrictions": []},
                case_id=str(run[0]),
                decision_type=str(run[2]).split("@", 1)[0],
                retention_rule="integration-retention",
                retain_until=datetime.now(UTC) + timedelta(days=3650),
            )


def _proposal() -> dict[str, Any]:
    return json.loads((CONTRACTS / "decision" / "examples" / "proposal-version.json").read_text())


def _case_event(cursor: object, case_id: str, *, at: datetime = NOW) -> AuditRecord:
    record = AuditRecord(
        chain_id=case_id,
        event_type="case.opened",
        zone="local",
        correlation_id=new_id("cor"),
        case_id=case_id,
        actor={"type": "workload", "ref": "workflow-host"},
        to_state="Open",
        versions={},
        evidence=(),
        outcome="opened",
    )
    return events.record(cursor, AuditWriter(ManualClock(at)), record, unit="workflow-host")


@pytest.mark.parametrize(
    "table",
    ["run", "decision", "proposal_version", "approval", "run_request"],
)
def test_workflow_host_cannot_write_authoritative_tables(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    table: str,
) -> None:
    """Only the decision service writes authoritative records (section 4.6)."""
    connection = unit_sql_connections["workflow-host"]()
    cursor = connection.cursor()
    permissions = cursor.execute(
        "SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', 'INSERT'), HAS_PERMS_BY_NAME(?, 'OBJECT', 'UPDATE')",
        f"ops.{table}",
        f"ops.{table}",
    ).fetchone()
    assert tuple(permissions) == (0, 0)
    with pytest.raises(mssql_python.Error, match="(?i)permission"):
        cursor.execute(f"INSERT INTO ops.[{table}] DEFAULT VALUES")
    connection.rollback()

    insert = (
        "INSERT INTO ops.[case] "
        "(case_id, decision_type, organisational_unit, correlation_id, state, outcome, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    )
    for state, outcome in (
        ("Escalated", None),
        ("Closed", None),
        ("Open ", None),
        ("open", None),
        ("Open", "closed"),
    ):
        with pytest.raises(mssql_python.Error):
            cursor.execute(
                insert,
                new_id("case"),
                "hello-decision@1",
                "unit-7",
                new_id("cor"),
                state,
                outcome,
                NOW.isoformat(),
                NOW.isoformat(),
            )
        connection.rollback()

    valid_id, invalid_id = new_id("case"), new_id("case")
    with pytest.raises(mssql_python.Error, match="refused:case-initial-state"):
        cursor.execute(
            "INSERT INTO ops.[case] "
            "(case_id, decision_type, organisational_unit, correlation_id, state, outcome, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?), (?, ?, ?, ?, ?, ?, ?, ?)",
            valid_id,
            "hello-decision@1",
            "unit-7",
            new_id("cor"),
            "Open",
            None,
            NOW.isoformat(),
            NOW.isoformat(),
            invalid_id,
            "hello-decision@1",
            "unit-7",
            new_id("cor"),
            "Open",
            "closed",
            NOW.isoformat(),
            NOW.isoformat(),
        )
    connection.rollback()
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM ops.[case] WHERE case_id IN (?, ?)", valid_id, invalid_id
        ).fetchone()[0]
        == 0
    )
    cursor.execute(
        insert,
        valid_id,
        "hello-decision@1",
        "unit-7",
        new_id("cor"),
        "Open",
        None,
        NOW.isoformat(),
        NOW.isoformat(),
    )
    assert tuple(
        cursor.execute(
            "SELECT state, outcome FROM ops.[case] WHERE case_id = ?", valid_id
        ).fetchone()
    ) == ("Open", None)
    connection.rollback()


@pytest.mark.parametrize("unit", ["workflow-host", "decision-service"])
def test_writers_cannot_forge_positioned_event(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    unit: str,
) -> None:
    """Only the sequencer may assign stream positions (section 15.4)."""
    connection = unit_sql_connections[unit]()
    case_id = new_id("case")
    decision_id = new_id("dec") if unit == "decision-service" else None
    event_type = "decision.queued" if decision_id else "case.opened"
    record = AuditWriter(ManualClock(NOW)).append(
        connection.cursor(),
        AuditRecord(
            chain_id=decision_id or case_id,
            event_type=event_type,
            zone="local",
            correlation_id=new_id("cor"),
            case_id=case_id,
            decision_id=decision_id,
            actor={"type": "workload", "ref": unit},
            to_state="AwaitingDecision" if decision_id else "Open",
            versions={},
            evidence=(),
            outcome="queued" if decision_id else "opened",
        ),
    )
    with pytest.raises(mssql_python.Error):
        connection.cursor().execute(
            "INSERT INTO ops.decision_event "
            "(event_id, event_type, source, occurred_at, case_id, decision_id, "
            "state, state_sequence, position) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 999999999)",
            record.record_id,
            event_type,
            f"urn:{unit}",
            NOW.isoformat(),
            case_id,
            decision_id,
            "AwaitingDecision" if decision_id else "Open",
            1 if decision_id else None,
        )
    connection.rollback()
    cursor = sql_connections().cursor()
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM ops.decision_event WHERE event_id = ?", record.record_id
        ).fetchone()[0]
        == 0
    )


@pytest.mark.parametrize("forgery", ["no-audit", "source", "event-type", "case"])
def test_workflow_host_cannot_forge_event_metadata(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    forgery: str,
) -> None:
    """Bind event metadata to its writer and transactional audit (sections 5.2 and 6.4)."""
    connection = unit_sql_connections["workflow-host"]()
    case_id = new_id("case")
    event_id = new_id("ar")
    if forgery != "no-audit":
        record = AuditWriter(ManualClock(NOW)).append(
            connection.cursor(),
            AuditRecord(
                chain_id=case_id,
                event_type="case.opened",
                zone="local",
                correlation_id=new_id("cor"),
                case_id=case_id,
                actor={"type": "workload", "ref": "workflow-host"},
                to_state="Open",
                versions={},
                evidence=(),
                outcome="opened",
            ),
        )
        event_id = record.record_id
    with pytest.raises(mssql_python.Error):
        connection.cursor().execute(
            "INSERT INTO ops.decision_event "
            "(event_id, event_type, source, occurred_at, case_id, state) "
            "VALUES (?, ?, ?, ?, ?, 'Open')",
            event_id,
            "decision.queued" if forgery == "event-type" else "case.opened",
            "urn:decision-service" if forgery == "source" else "urn:workflow-host",
            NOW.isoformat(),
            new_id("case") if forgery == "case" else case_id,
        )
    connection.rollback()


def test_submission_cannot_downgrade_run_decision_type(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Bind the proposal to the decision type version of its run (section 5.2)."""
    case_id = _new_case(unit_sql_connections)
    newer = copy.deepcopy(decision_types[("hello-decision", 1)])
    newer["version"] = 2
    decision_types[("hello-decision", 2)] = newer
    service = unit_sql_connections["decision-service"]()
    run_id = _open_run(service, case_id, newer)
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    submission = _proposal()
    with pytest.raises(ContentFreeError, match="validation|state-conflict"):
        _submit(service, run_id, submission, decision_types, Cancellations())
    submission["versions"]["decisionType"] = "hello-decision@2"
    accepted = _submit(service, run_id, submission, decision_types, Cancellations())
    assert accepted["versions"]["decisionType"] == "hello-decision@2"


def test_current_release_switches_apply_to_older_run_version(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Apply current switch defaults even to an older run version (section 13.4)."""
    case_id = _new_case(unit_sql_connections)
    service = unit_sql_connections["decision-service"]()
    older = decision_types[("hello-decision", 1)]
    run_id = _open_run(service, case_id, older)
    newer = copy.deepcopy(older)
    newer["version"] = 2
    newer["switches"]["suspended"] = True
    decision_types[("hello-decision", 2)] = newer
    with pytest.raises(ContentFreeError) as exc:
        _open_run(service, case_id, older, decision_types=decision_types)
    assert exc.value.code == "refused:suspended"
    service.rollback()
    with pytest.raises(ContentFreeError) as exc:
        _submit(service, run_id, _proposal(), decision_types, Cancellations())
    assert exc.value.code == "refused:suspended"


def test_case_settlement_waits_for_taken_inflight_run(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Do not settle while a taken run request is still in flight (section 5.6)."""
    case_id = _new_case(unit_sql_connections)
    service = unit_sql_connections["decision-service"]()
    clock = ManualClock(NOW)
    request_id = runs.request_run(service.cursor(), clock, case_id, "supersession")
    service.commit()
    run_id = _open_run(
        service, case_id, decision_types[("hello-decision", 1)], request_id=request_id
    )
    assert not cases.settle(
        service.cursor(),
        AuditWriter(clock),
        clock,
        case_id,
        "Escalated",
        "no-supported-option",
        ACTOR,
    )
    service.commit()
    admin = sql_connections()
    assert (
        admin.cursor()
        .execute("SELECT state FROM ops.[case] WHERE case_id = ?", case_id)
        .fetchone()[0]
        == "Open"
    )
    admin.rollback()
    workflow = unit_sql_connections["workflow-host"]()
    workflow.cursor().execute(
        "INSERT INTO ops.run_outcome (run_id, outcome, ended_at, input_snapshot_hash) "
        "VALUES (?, 'completed', ?, NULL)",
        run_id,
        NOW.isoformat(),
    )
    workflow.commit()
    assert cases.settle(
        service.cursor(),
        AuditWriter(clock),
        clock,
        case_id,
        "Escalated",
        "no-supported-option",
        ACTOR,
    )
    service.commit()


def test_case_and_both_records_roll_back_together(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """A state change, audit record and event share a transaction (section 5.2)."""
    connection = unit_sql_connections["workflow-host"]()
    clock = ManualClock(NOW)
    case_id = cases.open_case(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        "hello-decision@1",
        "unit-7",
        new_id("cor"),
        [("opener-1", "opener")],
        {"type": "workload", "ref": "workflow-host"},
    )
    connection.rollback()
    cursor = sql_connections().cursor()
    for query in (
        "SELECT COUNT(*) FROM ops.[case] WHERE case_id = ?",
        "SELECT COUNT(*) FROM log.audit_record WHERE case_id = ?",
        "SELECT COUNT(*) FROM ops.decision_event WHERE case_id = ?",
    ):
        assert cursor.execute(query, case_id).fetchone()[0] == 0


def test_sequencer_skips_open_transaction_and_assigns_later_position(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    """A late commit cannot appear behind a position already read (section 15.4)."""
    pending = unit_sql_connections["workflow-host"]()
    committed = unit_sql_connections["workflow-host"]()
    sequencer = unit_sql_connections["decision-service"]()
    for connection in (pending, committed, sequencer):
        connection.cursor().execute("SET LOCK_TIMEOUT 5000")
    initial_watermark = (
        sequencer.cursor()
        .execute("SELECT purge_watermark FROM ops.stream_state WHERE stream_id = 1")
        .fetchone()[0]
    )
    committed_records = [_case_event(committed.cursor(), new_id("case")) for _ in range(40)]
    committed.commit()
    pending_record = _case_event(pending.cursor(), new_id("case"))

    events.assign_positions(sequencer)
    first_head = events.head(sequencer.cursor())
    sequencer.rollback()
    first_events = events.read_after(sequencer.cursor(), initial_watermark, first_head + 1)
    assert {record.record_id for record in committed_records} <= {
        item.event["id"] for item in first_events
    }
    assert pending_record.record_id not in [item.event["id"] for item in first_events]
    sequencer.rollback()

    pending.commit()
    events.assign_positions(sequencer)
    later = events.read_after(sequencer.cursor(), first_head, 100)
    assert [item.event["id"] for item in later] == [pending_record.record_id]
    assert later[0].position > first_head
    sequencer.rollback()


def test_purged_stream_cursor_is_refused(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    """An event cursor below the purge watermark expires (section 10.5)."""
    producer = unit_sql_connections["workflow-host"]()
    sequencer = unit_sql_connections["decision-service"]()
    event = _case_event(producer.cursor(), new_id("case"))
    producer.commit()
    events.assign_positions(sequencer)
    head = events.head(sequencer.cursor())
    sequencer.rollback()
    assert events.purge(sequencer, NOW + timedelta(days=1)) >= 1
    with pytest.raises(ContentFreeError, match="cursor-expired"):
        events.read_after(sequencer.cursor(), head - 1, 100)
    assert events.read_after(sequencer.cursor(), head, 100) == []
    assert event.record_id
    sequencer.rollback()


def test_purge_removes_old_events_even_when_times_are_interleaved(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Purge by event time even when commit positions have different times (section 15.4)."""
    producer = unit_sql_connections["workflow-host"]()
    sequencer = unit_sql_connections["decision-service"]()
    old_first = _case_event(producer.cursor(), new_id("case"), at=NOW - timedelta(days=1))
    producer.commit()
    newer = _case_event(producer.cursor(), new_id("case"), at=NOW + timedelta(days=1))
    producer.commit()
    old_last = _case_event(producer.cursor(), new_id("case"), at=NOW - timedelta(hours=1))
    producer.commit()
    events.assign_positions(sequencer)
    assert events.purge(sequencer, NOW) >= 2
    cursor = sql_connections().cursor()
    for record, expected_count in ((old_first, 0), (newer, 1), (old_last, 0)):
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.decision_event WHERE event_id = ?", record.record_id
            ).fetchone()[0]
            == expected_count
        )


def test_no_supported_option_escalates_and_cancels(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Escalate a decision and its case without a feasible option (section 5.6)."""
    case_id = _new_case(unit_sql_connections)
    connection = unit_sql_connections["decision-service"]()
    run_id = _open_run(connection, case_id, decision_types[("hello-decision", 1)])
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    submission = _proposal()
    submission["options"] = [submission["options"][1]]
    cancellations = Cancellations()
    proposal = _submit(connection, run_id, submission, decision_types, cancellations)

    cursor = sql_connections().cursor()
    decision = cursor.execute(
        "SELECT state FROM ops.decision WHERE decision_id = ?", proposal["decisionId"]
    ).fetchone()
    case = cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", case_id).fetchone()
    assert decision[0] == "Escalated"
    assert case[0] == "Escalated"
    assert cancellations.calls == [("decision", proposal["decisionId"], "no-supported-option")]
    assert {
        row[0]
        for row in cursor.execute(
            "SELECT event_type FROM ops.decision_event WHERE case_id = ?", case_id
        ).fetchall()
    } >= {"proposal.versioned", "decision.escalated", "case.escalated"}


def test_proposal_versions_and_trusted_labels(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Accept one latest-run proposal with the combined input label (sections 4.13 and 5.2)."""
    case_id = _new_case(unit_sql_connections)
    connection = unit_sql_connections["decision-service"]()
    run_id = _open_run(connection, case_id, decision_types[("hello-decision", 1)])
    gateway = unit_sql_connections["tool-gateway"]()
    gateway.cursor().execute(
        "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) VALUES (?, ?, ?)",
        run_id,
        "DC2",
        '["restricted-a"]',
    )
    gateway.cursor().execute(
        "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) VALUES (?, ?, ?)",
        run_id,
        "DC3",
        '["restricted-b"]',
    )
    gateway.commit()
    submission = _proposal()
    submission["label"] = {"dataClass": "DC1", "restrictions": []}
    cancellations = Cancellations()
    proposal = _submit(connection, run_id, submission, decision_types, cancellations)
    assert proposal["label"] == {
        "dataClass": "DC3",
        "restrictions": ["restricted-a", "restricted-b"],
    }
    assert proposal["runId"] == run_id
    assert proposal["version"] == 1
    assert _submit(connection, run_id, submission, decision_types, cancellations) == proposal
    changed = _proposal()
    changed["rankingObjective"] = "different-objective"
    with pytest.raises(ContentFreeError, match="state-conflict"):
        _submit(connection, run_id, changed, decision_types, cancellations)

    cursor = sql_connections().cursor()
    row = cursor.execute(
        "SELECT evidence_hash FROM ops.proposal_version WHERE run_id = ?", run_id
    ).fetchone()
    item = evidence.get(connection.cursor(), row[0])
    assert item is not None
    assert item.kind == "decision-record"
    assert item.content == proposal
    connection.rollback()
    resources = []
    for path in CONTRACTS.rglob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    schema = json.loads((CONTRACTS / "decision" / "proposal-version.schema.json").read_text())
    Draft202012Validator(schema, registry=Registry().with_resources(resources)).validate(proposal)

    # M2-3b owns supersession; seed its resulting Proposed state to exercise old run refusal.
    cursor.execute(
        "UPDATE ops.decision SET state = 'Proposed' WHERE decision_id = ?", proposal["decisionId"]
    )
    cursor.connection.commit()
    first_request = runs.request_run(
        connection.cursor(),
        ManualClock(NOW),
        case_id,
        "supersession",
        decision_id=proposal["decisionId"],
    )
    connection.commit()
    old_run = _open_run(
        connection, case_id, decision_types[("hello-decision", 1)], request_id=first_request
    )
    second_request = runs.request_run(
        connection.cursor(),
        ManualClock(NOW),
        case_id,
        "supersession",
        decision_id=proposal["decisionId"],
    )
    connection.commit()
    _open_run(connection, case_id, decision_types[("hello-decision", 1)], request_id=second_request)
    with pytest.raises(ContentFreeError, match="state-conflict"):
        _submit(connection, old_run, submission, decision_types, cancellations)


def test_switches_cancel_r3_and_suspended_run_is_refused(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Switch R3 off atomically and refuse suspended runs (sections 5.5 and 13.4)."""
    case_id = _new_case(unit_sql_connections)
    connection = unit_sql_connections["decision-service"]()
    config = decision_types[("hello-decision", 1)]
    clock = ManualClock(NOW)
    cancellations = Cancellations()
    try:
        switches.set(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            config,
            switches.Switches(True, False, True, True),
            cancellations,
            ACTOR,
            new_id("cor"),
        )
        connection.commit()
        assert cancellations.calls == [("decision-type", "hello-decision", "r3-switched-off")]
        admin = sql_connections()
        audit = (
            admin.cursor()
            .execute(
                "SELECT versions FROM log.audit_record WHERE event_type = 'config.switched' "
                "AND chain_id = 'unit:decision-service' ORDER BY record_sequence DESC"
            )
            .fetchone()
        )
        assert json.loads(audit[0])["decisionType"] == "hello-decision@1"
        admin.rollback()
        with pytest.raises(ContentFreeError) as exc:
            _open_run(connection, case_id, config)
        assert exc.value.code == "refused:suspended"
        connection.rollback()
    finally:
        admin = sql_connections()
        admin.cursor().execute("DELETE FROM ops.[switch] WHERE decision_type_id = ?", config["id"])
        admin.commit()


def _reject(
    connection: mssql_python.Connection,
    case_id: str,
    decision_id: str,
) -> int:
    clock = ManualClock(NOW)
    return transitions.transition_command(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        Cancellations(),
        case_id=case_id,
        decision_id=decision_id,
        target=transitions.DecisionState.REJECTED,
        event_type="decision.rejected",
        outcome="rejected",
        guard=lambda cursor, decision: None,
        actor=ACTOR,
        expected_sequence=2,
    )


def _queued_decision(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    requesters: list[tuple[str, str]] | None = None,
    submission: dict[str, Any] | None = None,
    input_label: str | None = None,
    now: datetime = NOW,
) -> tuple[str, str]:
    case_id = _new_case(unit_sql_connections, requesters=requesters, now=now)
    connection = unit_sql_connections["decision-service"]()
    run_id = _open_run(connection, case_id, decision_types[("hello-decision", 1)], now=now)
    record_run_label(unit_sql_connections["tool-gateway"], run_id, data_class=input_label or "DC1")
    proposal = _submit(
        connection, run_id, submission or _proposal(), decision_types, Cancellations(), now=now
    )
    return case_id, proposal["decisionId"]


def _person(
    object_id: str,
    role: str = "HelloApprover",
    *,
    unit: str = "unit-7",
    clearance: str = "DC2",
) -> UserIdentity:
    return UserIdentity(
        object_id,
        frozenset({role}),
        {"unit": unit, "clearance": clearance},
    )


def _approval_request(proposal: dict[str, Any], *, option: str = "OPT-1") -> dict[str, Any]:
    return {
        "version": proposal["version"],
        "contentHash": proposal["contentHash"],
        "selectedOption": option,
        "acknowledgements": [],
        "reason": "The selected option is appropriate.",
    }


def _approve(
    connection: mssql_python.Connection,
    decision_id: str,
    proposal: dict[str, Any],
    identity: UserIdentity,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    now: datetime = NOW,
    request: dict[str, Any] | None = None,
    kind: str = "approval",
) -> dict[str, Any]:
    command = approvals.consent if kind == "consent" else approvals.approve
    return command(
        connection,
        decision_id=decision_id,
        request=request or _approval_request(proposal),
        identity=identity,
        decision_types=decision_types,
        contracts_dir=CONTRACTS,
        writer=AuditWriter(ManualClock(now)),
        clock=ManualClock(now),
        cancellations=Cancellations(),
    )


def test_decision_transition_audit_and_event_roll_back_together(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Roll back the decision, its audit and stream event together (section 5.2)."""
    case_id, decision_id = _queued_decision(unit_sql_connections, decision_types)
    connection = unit_sql_connections["decision-service"]()
    assert _reject(connection, case_id, decision_id) == 3
    connection.rollback()
    cursor = sql_connections().cursor()
    row = cursor.execute(
        "SELECT state, state_sequence FROM ops.decision WHERE decision_id = ?", decision_id
    ).fetchone()
    assert tuple(row) == ("AwaitingDecision", 2)
    for query in (
        "SELECT COUNT(*) FROM log.audit_record WHERE decision_id = ? AND event_type = ?",
        "SELECT COUNT(*) FROM ops.decision_event WHERE decision_id = ? AND event_type = ?",
    ):
        assert (
            cursor.execute(
                query,
                decision_id,
                "decision.rejected",
            ).fetchone()[0]
            == 0
        )


def test_decision_commands_are_serialised(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """A concurrent command waits, then rejects the stale state (section 5.2)."""
    case_id, decision_id = _queued_decision(unit_sql_connections, decision_types)
    first = unit_sql_connections["decision-service"]()
    second = unit_sql_connections["decision-service"]()
    for connection in (first, second):
        connection.cursor().execute("SET LOCK_TIMEOUT 5000")
    assert _reject(first, case_id, decision_id) == 3
    started = threading.Event()

    def competing_command() -> None:
        started.set()
        try:
            with pytest.raises(ContentFreeError, match="state-conflict"):
                _reject(second, case_id, decision_id)
        finally:
            second.rollback()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(competing_command)
        try:
            assert started.wait(2)
            done, _ = wait([future], timeout=0.3)
            assert not done
        finally:
            first.commit()
        future.result(timeout=10)


def test_approval_is_bound_to_current_version_hash_and_option(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Only approve the current proposal version and content hash (ADR-0008)."""
    _case_id, decision_id = _queued_decision(unit_sql_connections, decision_types)
    connection = unit_sql_connections["decision-service"]()
    initial = _queued_proposal(connection, decision_id)
    request_id = supersession.supersede(
        connection,
        decision_id=decision_id,
        reason="supersession",
        writer=AuditWriter(ManualClock(NOW)),
        clock=ManualClock(NOW),
        cancellations=Cancellations(),
    )
    run_id = _open_run(
        connection,
        _case_id,
        decision_types[("hello-decision", 1)],
        request_id=request_id,
    )
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    revised = _proposal()
    revised["rankingObjective"] = "revised-objective"
    current = _submit(connection, run_id, revised, decision_types, Cancellations())

    identity = _person("approver-version")
    with pytest.raises(ContentFreeError) as error:
        _approve(
            connection,
            decision_id,
            current,
            identity,
            decision_types,
            request=_approval_request(initial),
        )
    assert error.value.code == "superseded"
    wrong_hash = _approval_request(current)
    wrong_hash["contentHash"] = "sha256:" + "0" * 64
    with pytest.raises(ContentFreeError) as error:
        _approve(
            connection,
            decision_id,
            current,
            identity,
            decision_types,
            request=wrong_hash,
        )
    assert error.value.code == "hash-mismatch"
    recorded = _approve(connection, decision_id, current, identity, decision_types)
    assert recorded["version"] == current["version"] == 2
    assert recorded["contentHash"] == current["contentHash"]
    cursor = sql_connections().cursor()
    state = cursor.execute(
        "SELECT state FROM ops.decision WHERE decision_id = ?", decision_id
    ).fetchone()[0]
    assert state == "Approved"


def test_approval_quorum_is_option_bound_and_replaces_the_actor_record(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Build quorum only from one option and distinct people (section 5.2)."""
    config = decision_types[("hello-decision", 1)]
    config["approverMapping"]["consents"] = [
        {"ruleReason": "review-required", "role": "HelloReviewer"}
    ]
    proposal = _proposal()
    option_a = copy.deepcopy(proposal["options"][0])
    option_b = copy.deepcopy(option_a)
    option_b["optionId"] = "OPT-2"
    option_b["rank"] = 2
    for option in (option_a, option_b):
        option["ruleResults"].append(
            {
                "ruleSet": "hello-limits@1.2.0",
                "rule": "review",
                "result": "warning",
                "reason": "review-required",
            }
        )
    proposal["options"] = [option_a, option_b]
    _case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, submission=proposal
    )
    connection = unit_sql_connections["decision-service"]()
    first = _queued_proposal(connection, decision_id)
    acknowledgement = _approval_request(first)
    acknowledgement["acknowledgements"] = ["review-required"]
    _approve(
        connection,
        decision_id,
        first,
        _person("approver-a"),
        decision_types,
        request=acknowledgement,
    )
    consent_other = _approval_request(first, option="OPT-2")
    consent_other["acknowledgements"] = ["review-required"]
    _approve(
        connection,
        decision_id,
        first,
        _person("reviewer-b", "HelloReviewer"),
        decision_types,
        request=consent_other,
        kind="consent",
    )
    cursor = sql_connections().cursor()
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", decision_id
        ).fetchone()[0]
        == "AwaitingDecision"
    )
    consent_first = _approval_request(first)
    consent_first["acknowledgements"] = ["review-required"]
    _approve(
        connection,
        decision_id,
        first,
        _person("reviewer-b", "HelloReviewer"),
        decision_types,
        request=consent_first,
        kind="consent",
    )
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", decision_id
        ).fetchone()[0]
        == "Approved"
    )
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM ops.decision_event WHERE decision_id = ? "
            "AND event_type = 'decision.consented' AND state = 'Approved'",
            decision_id,
        ).fetchone()[0]
        == 1
    )
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM ops.approval WHERE decision_id = ? AND actor_ref = "
            "(SELECT actor_ref FROM ops.approval WHERE decision_id = ? "
            "AND selected_option = 'OPT-1' "
            "AND kind = 'consent' AND replaced_at IS NULL) AND replaced_at IS NOT NULL",
            decision_id,
            decision_id,
        ).fetchone()[0]
        == 1
    )


def _queued_proposal(connection: mssql_python.Connection, decision_id: str) -> dict[str, Any]:
    row = (
        connection.cursor()
        .execute(
            "SELECT evidence_hash FROM ops.proposal_version WHERE decision_id = ? "
            "AND status = 'current'",
            decision_id,
        )
        .fetchone()
    )
    item = evidence.get(connection.cursor(), row[0])
    assert item is not None and isinstance(item.content, dict)
    return item.content


class ProtocolRules:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: Any
    ) -> list[dict[str, object]]:
        result = copy.deepcopy(options)
        if self.fail:
            result[0]["feasible"] = False
        return result


def _protocol_submission(object_id: str, *, value: int = 6, version: str = "1") -> dict[str, Any]:
    proposal = _proposal()
    proposal["citations"] = []
    proposal["inputSnapshot"]["baseVersions"] = [{"object": object_id, "version": version}]
    proposal["options"][0]["values"][0]["value"] = value
    return proposal


def _sample_commit(
    connection_factory: Callable[[], mssql_python.Connection],
    *,
    object_id: str,
    value: int,
    handoff_id: str | None,
) -> str:
    script = ROOT / "samples/hello-world/commit_sample_change.py"
    spec = importlib.util.spec_from_file_location("m25_sample_committer", script)
    if spec is None or spec.loader is None:
        raise RuntimeError("Sample committer unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.commit_sample_change(
        connection_factory(), changes={object_id: {"plannedEffort": value}}, handoff_id=handoff_id
    )


def _approve_and_hand_off(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    object_id: str,
    now: datetime,
    submission: dict[str, Any],
    connectors: ConnectorClient,
    rules: ProtocolRules | None = None,
    recheck_decision_types: dict[tuple[str, int], dict[str, Any]] | None = None,
) -> tuple[str, str, dict[str, Any], dict[str, Any], Cancellations]:
    case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, submission=submission, now=now
    )
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    _approve(
        connection,
        decision_id,
        proposal,
        _person(f"approver-{uuid4().hex}"),
        decision_types,
        now=now,
    )
    cancellations = Cancellations()
    handoff = recheck.recheck_and_hand_off(
        connection,
        AuditWriter(ManualClock(now)),
        decision_id,
        decision_types=(
            decision_types if recheck_decision_types is None else recheck_decision_types
        ),
        connectors=connectors,
        rules=rules or ProtocolRules(),
        cancellations=cancellations,
        now=now,
    )
    assert handoff is not None
    return case_id, decision_id, proposal, handoff, cancellations


def test_recheck_uses_supplied_decision_type_for_handoff_validity(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    supplied_types = copy.deepcopy(decision_types)
    supplied_types[("hello-decision", 1)]["handoffValiditySeconds"] = 123
    _, _, _, handoff, _ = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
        recheck_decision_types=supplied_types,
    )

    assert handoff["validUntil"] == utc_timestamp(now + timedelta(seconds=123))


@pytest.mark.parametrize(
    ("outcome", "expected_state"),
    [
        ("approved", "Closed"),
        ("deviation", "CommittedWithDeviation"),
        ("conflict", "Conflict"),
        ("unknown", "OutcomeUnknown"),
    ],
)
def test_recheck_readback_and_reconciliation_use_committer_evidence(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
    outcome: str,
    expected_state: str,
) -> None:
    """Reconcile only database change evidence, sections 5.3 and 5.4."""
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    _case_id, decision_id, _proposal_body, handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
    )
    if outcome == "conflict":
        _sample_commit(
            sample_committer_sql_connections,
            object_id=object_id,
            value=5,
            handoff_id=None,
        )
    if outcome != "unknown":
        value = 8 if outcome == "deviation" else 6
        _sample_commit(
            sample_committer_sql_connections,
            object_id=object_id,
            value=value,
            handoff_id=handoff["handoffId"],
        )
    connection = unit_sql_connections["decision-service"]()
    next_poll_at = (
        connection.cursor()
        .execute(
            "SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?",
            handoff["handoffId"],
        )
        .fetchone()[0]
    )
    poll_time = next_poll_at + timedelta(seconds=1)
    if outcome == "unknown":
        deadline = (
            connection.cursor()
            .execute(
                "SELECT readback_deadline FROM ops.handoff WHERE handoff_id = ?",
                handoff["handoffId"],
            )
            .fetchone()[0]
        )
        poll_time = deadline + timedelta(seconds=1)
    clock = ManualClock(poll_time)
    processed = readback.poll_due(
        connection,
        AuditWriter(clock),
        decision_types=decision_types,
        connectors=protocol_connectors,
        cancellations=cancellations,
        now=clock.now(),
    )
    assert processed == 1
    state = (
        connection.cursor()
        .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
    )
    assert state == expected_state
    assert (
        connection.cursor()
        .execute("SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?", handoff["handoffId"])
        .fetchone()[0]
        is None
    )
    assert (
        readback.poll_due(
            connection,
            AuditWriter(clock),
            decision_types=decision_types,
            connectors=protocol_connectors,
            cancellations=cancellations,
            now=clock.now() + timedelta(minutes=1),
        )
        == 0
    )
    if outcome == "approved":
        audit_versions = (
            sql_connections()
            .cursor()
            .execute(
                "SELECT event_type, versions FROM log.audit_record WHERE decision_id = ? "
                "AND event_type IN ('decision.rechecked', 'handoff.invalidated', "
                "'readback.observed')",
                decision_id,
            )
            .fetchall()
        )
        assert {row[0] for row in audit_versions} >= {
            "decision.rechecked",
            "handoff.invalidated",
            "readback.observed",
        }
        assert all(json.loads(row[1]) == _proposal_body["versions"] for row in audit_versions)


@pytest.mark.parametrize("failure", ["changed-base", "rules", "unreachable"])
def test_recheck_failure_supersedes_or_leaves_approval_pending(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
    tmp_path: Path,
    failure: str,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    case_id, decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(object_id),
        now=now,
    )
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    _approve(
        connection,
        decision_id,
        proposal,
        _person(f"approver-{uuid4().hex}"),
        decision_types,
        now=now,
    )
    if failure == "changed-base":
        admin = sql_connections()
        admin.cursor().execute(
            "UPDATE sample.record SET version = 2 WHERE object_id = ?", object_id
        )
        admin.commit()
    rules: ProtocolRules = ProtocolRules(fail=failure == "rules")
    connectors = protocol_connectors
    if failure == "unreachable":

        class Unavailable:
            def read(self, query: Any, scope: Any) -> Any:
                raise ContentFreeError("source-unavailable")

            def read_back(self, match: Any) -> Any:
                raise ContentFreeError("source-unavailable")

            def changes(self, since: Any) -> Any:
                raise ContentFreeError("source-unavailable")

        app = create_connector_app(
            connector=Unavailable(), service_validator=ConnectorServiceValidator()
        )
        client = TestClient(app, base_url="https://connector-host", raise_server_exceptions=False)
        token_file = tmp_path / "unavailable-connector-token"
        token_file.write_text("service-token", encoding="utf-8")
        connectors = ConnectorClient("https://connector-host", token_file, client=client)
    try:
        result = recheck.recheck_and_hand_off(
            connection,
            AuditWriter(ManualClock(now)),
            decision_id,
            decision_types=decision_types,
            connectors=connectors,
            rules=rules,
            cancellations=Cancellations(),
            now=now,
        )
    finally:
        if connectors is not protocol_connectors:
            connectors.close()
            client.close()
            token_file.unlink(missing_ok=True)
    state = (
        connection.cursor()
        .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
    )
    assert result is None
    assert state == ("Approved" if failure == "unreachable" else "Proposed")
    if failure != "unreachable":
        assert (
            connection.cursor()
            .execute("SELECT reason FROM ops.run_request WHERE decision_id = ?", decision_id)
            .fetchone()[0]
            == "supersession"
        )


def test_correction_creates_a_new_version_after_deviation(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    case_id, decision_id, _proposal_body, handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
    )
    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=8,
        handoff_id=handoff["handoffId"],
    )
    connection = unit_sql_connections["decision-service"]()
    clock = ManualClock(now + timedelta(seconds=61))
    readback.poll_due(
        connection,
        AuditWriter(clock),
        decision_types=decision_types,
        connectors=protocol_connectors,
        cancellations=cancellations,
        now=clock.now(),
    )
    version_before = (
        connection.cursor()
        .execute("SELECT current_version FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
    )
    sequence = (
        connection.cursor()
        .execute("SELECT state_sequence FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
    )
    reconciliation_commands.dispose(
        connection,
        AuditWriter(clock),
        decision_id,
        handoff_id=handoff["handoffId"],
        request={"handoffId": handoff["handoffId"], "outcome": "correction"},
        identity=_person(f"approver-{uuid4().hex}"),
        decision_types=decision_types,
        contracts_dir=CONTRACTS,
        clock=clock,
        cancellations=cancellations,
        rules=ProtocolRules(),
        expected_sequence=sequence,
    )
    row = (
        connection.cursor()
        .execute(
            "SELECT state, current_version FROM ops.decision WHERE decision_id = ?", decision_id
        )
        .fetchone()
    )
    assert tuple(row) == ("Proposed", version_before)
    assert (
        connection.cursor()
        .execute(
            "SELECT invalidation_reason FROM ops.handoff WHERE handoff_id = ?",
            handoff["handoffId"],
        )
        .fetchone()[0]
        == "superseded"
    )
    request_id = (
        connection.cursor()
        .execute(
            "SELECT run_request_id FROM ops.run_request "
            "WHERE decision_id = ? AND reason = 'correction'",
            decision_id,
        )
        .fetchone()[0]
    )
    run_id = _open_run(
        connection,
        case_id,
        decision_types[("hello-decision", 1)],
        request_id=str(request_id),
        decision_types=decision_types,
        now=clock.now(),
    )
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    corrected = _submit(
        connection,
        run_id,
        _protocol_submission(object_id, version="2", value=7),
        decision_types,
        cancellations,
        now=clock.now(),
    )
    assert corrected["version"] == version_before + 1
    assert corrected["inputSnapshot"]["baseVersions"] == [{"object": object_id, "version": "2"}]


def test_committer_confirmation_schedules_one_readback(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    _case_id, decision_id, _proposal_body, handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
    )
    connection = unit_sql_connections["decision-service"]()
    deadline = (
        connection.cursor()
        .execute(
            "SELECT readback_deadline FROM ops.handoff WHERE handoff_id = ?",
            handoff["handoffId"],
        )
        .fetchone()[0]
    )
    clock = ManualClock(deadline + timedelta(seconds=1))
    readback.poll_due(
        connection,
        AuditWriter(clock),
        decision_types=decision_types,
        connectors=protocol_connectors,
        cancellations=cancellations,
        now=clock.now(),
    )
    sequence = (
        connection.cursor()
        .execute("SELECT state_sequence FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
    )
    reconciliation_commands.confirm(
        connection,
        AuditWriter(clock),
        decision_id,
        handoff_id=handoff["handoffId"],
        request={
            "handoffId": handoff["handoffId"],
            "outcome": "committed",
            "recordRef": object_id,
        },
        identity=_person("committer-1", "HelloCommitter"),
        decision_types=decision_types,
        contracts_dir=CONTRACTS,
        clock=clock,
        cancellations=cancellations,
        expected_sequence=sequence,
    )
    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=6,
        handoff_id=handoff["handoffId"],
    )
    assert (
        readback.poll_due(
            connection,
            AuditWriter(clock),
            decision_types=decision_types,
            connectors=protocol_connectors,
            cancellations=cancellations,
            now=clock.now(),
        )
        == 1
    )
    assert (
        connection.cursor()
        .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
        == "Closed"
    )
    assert (
        readback.poll_due(
            connection,
            AuditWriter(clock),
            decision_types=decision_types,
            connectors=protocol_connectors,
            cancellations=cancellations,
            now=clock.now() + timedelta(minutes=1),
        )
        == 0
    )


def test_observed_commit_supersedes_dependent_open_decision(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    _case_id, decision_id, _proposal_body, handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
    )
    _case_id, dependent_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(object_id),
        now=now,
    )
    dependent_proposal = _queued_proposal(unit_sql_connections["decision-service"](), dependent_id)
    assert dependent_proposal["inputSnapshot"]["baseVersions"] == [
        {"object": object_id, "version": "1"}
    ]
    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=6,
        handoff_id=handoff["handoffId"],
    )
    clock = ManualClock(now + timedelta(seconds=61))
    connection = unit_sql_connections["decision-service"]()
    assert (
        readback.poll_due(
            connection,
            AuditWriter(clock),
            decision_types=decision_types,
            connectors=protocol_connectors,
            cancellations=cancellations,
            now=clock.now(),
        )
        == 1
    )
    cursor = connection.cursor()
    dependent_version = cursor.execute(
        "SELECT status FROM ops.proposal_version WHERE decision_id = ? AND version = 1",
        dependent_id,
    ).fetchone()[0]
    assert dependent_version == "superseded"
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM ops.run_request WHERE decision_id = ? "
            "AND reason = 'supersession'",
            dependent_id,
        ).fetchone()[0]
        == 1
    )


def test_late_commit_conflicts_with_superseded_handoff_and_supersedes_current_version(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: ConnectorClient,
) -> None:
    now = datetime.now(UTC)
    object_id = f"m25:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    case_id, decision_id, _proposal_body, earlier_handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id, value=6),
        connectors=protocol_connectors,
    )
    connection = unit_sql_connections["decision-service"]()
    request_id = supersession.supersede(
        connection,
        decision_id=decision_id,
        reason="correction",
        writer=AuditWriter(ManualClock(now)),
        clock=ManualClock(now),
        cancellations=cancellations,
    )
    assert (
        connection.cursor()
        .execute(
            "SELECT invalidation_reason FROM ops.handoff WHERE handoff_id = ?",
            earlier_handoff["handoffId"],
        )
        .fetchone()[0]
        == "superseded"
    )
    run_id = _open_run(
        connection,
        case_id,
        decision_types[("hello-decision", 1)],
        request_id=request_id,
        decision_types=decision_types,
        now=now,
    )
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    current_proposal = _submit(
        connection,
        run_id,
        _protocol_submission(object_id, value=7),
        decision_types,
        cancellations,
        now=now,
    )
    _approve(
        connection,
        decision_id,
        current_proposal,
        _person(f"approver-{uuid4().hex}"),
        decision_types,
        now=now,
    )
    current_handoff = recheck.recheck_and_hand_off(
        connection,
        AuditWriter(ManualClock(now)),
        decision_id,
        decision_types=decision_types,
        connectors=protocol_connectors,
        rules=ProtocolRules(),
        cancellations=cancellations,
        now=now,
    )
    assert current_handoff is not None
    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=6,
        handoff_id=None,
    )
    next_poll_at = (
        connection.cursor()
        .execute(
            "SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?",
            current_handoff["handoffId"],
        )
        .fetchone()[0]
    )
    poll_time = next_poll_at + timedelta(seconds=1)
    window_config = copy.deepcopy(decision_types[("hello-decision", 1)])
    window_config["readBack"] = {
        "matchingRule": "object-user-time-window",
        "pollingIntervalSeconds": 60,
        "deadlineSeconds": 7200,
    }
    window_types = copy.deepcopy(decision_types)
    window_types[("hello-decision", 1)] = window_config
    assert readback.poll_due(
        connection,
        AuditWriter(ManualClock(poll_time)),
        decision_types=window_types,
        connectors=protocol_connectors,
        cancellations=cancellations,
        now=poll_time,
    ) in {1, 2}
    assert (
        connection.cursor()
        .execute(
            "SELECT outcome FROM ops.reconciliation WHERE handoff_id = ?",
            earlier_handoff["handoffId"],
        )
        .fetchone()[0]
        == "conflict"
    )
    assert (
        connection.cursor()
        .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()[0]
        == "Proposed"
    )
    assert (
        connection.cursor()
        .execute(
            "SELECT status FROM ops.proposal_version WHERE decision_id = ? AND version = 2",
            decision_id,
        )
        .fetchone()[0]
        == "superseded"
    )


@pytest.mark.parametrize("requester_kind", ["opener", "trigger"])
def test_self_approval_of_case_requester_is_audited_without_state_change(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    requester_kind: str,
) -> None:
    """Refuse and audit both requester types without advancing state (section 5.2)."""
    requesters = [("approver-self", requester_kind)]
    if requester_kind == "trigger":
        requesters.append(("opener-1", "opener"))
    _case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, requesters=requesters
    )
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    with pytest.raises(ContentFreeError) as error:
        _approve(
            connection,
            decision_id,
            proposal,
            _person("approver-self"),
            decision_types,
        )
    assert error.value.code == "self-approval"
    cursor = sql_connections().cursor()
    assert tuple(
        cursor.execute(
            "SELECT state, state_sequence FROM ops.decision WHERE decision_id = ?",
            decision_id,
        ).fetchone()
    ) == ("AwaitingDecision", 2)
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM log.audit_record WHERE decision_id = ? "
            "AND event_type = 'self-approval.refused'",
            decision_id,
        ).fetchone()[0]
        == 1
    )
    assert (
        cursor.execute(
            "SELECT JSON_VALUE(versions, '$.decisionType') FROM log.audit_record "
            "WHERE decision_id = ? AND event_type = 'self-approval.refused'",
            decision_id,
        ).fetchone()[0]
        == "hello-decision@1"
    )


@pytest.mark.parametrize(
    "identity",
    [
        _person("reader-only", "Reader"),
        _person("wrong-unit", unit="unit-8"),
        _person("low-clearance", clearance="DC1"),
    ],
)
def test_approval_requires_role_unit_and_label_clearance(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    identity: UserIdentity,
) -> None:
    """Record an access denial for each ineligible approval request (section 6.4)."""
    _case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, input_label="DC2"
    )
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    with pytest.raises(ContentFreeError) as error:
        _approve(connection, decision_id, proposal, identity, decision_types)
    assert error.value.code == "not-eligible"
    cursor = sql_connections().cursor()
    assert (
        cursor.execute(
            "SELECT COUNT(*) FROM log.audit_record WHERE decision_id = ? "
            "AND event_type = 'access.denied'",
            decision_id,
        ).fetchone()[0]
        == 1
    )
    assert (
        cursor.execute(
            "SELECT JSON_VALUE(versions, '$.decisionType') FROM log.audit_record "
            "WHERE decision_id = ? AND event_type = 'access.denied'",
            decision_id,
        ).fetchone()[0]
        == "hello-decision@1"
    )


def test_expired_decisions_and_approvals_are_settled(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Expire decisions on deadline and approvals after their validity (section 5.2)."""
    _case_id, waiting_id = _queued_decision(unit_sql_connections, decision_types)
    waiting_connection = unit_sql_connections["decision-service"]()
    waiting = _queued_proposal(waiting_connection, waiting_id)
    with pytest.raises(ContentFreeError) as error:
        _approve(
            waiting_connection,
            waiting_id,
            waiting,
            _person("late-approver"),
            decision_types,
            now=NOW + timedelta(days=2),
        )
    assert error.value.code == "expired"
    cursor = sql_connections().cursor()
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", waiting_id
        ).fetchone()[0]
        == "Expired"
    )

    _case_id, approved_id = _queued_decision(unit_sql_connections, decision_types)
    approved_connection = unit_sql_connections["decision-service"]()
    approved = _queued_proposal(approved_connection, approved_id)
    _approve(
        approved_connection,
        approved_id,
        approved,
        _person("valid-approver"),
        decision_types,
    )
    assert (
        expiry.expire_due(
            approved_connection,
            AuditWriter(ManualClock(NOW + timedelta(hours=2))),
            NOW + timedelta(hours=2),
            Cancellations(),
        )
        >= 1
    )
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", approved_id
        ).fetchone()[0]
        == "Expired"
    )

    _case_id, proposed_id = _queued_decision(unit_sql_connections, decision_types)
    proposed_connection = unit_sql_connections["decision-service"]()
    supersession.supersede(
        proposed_connection,
        decision_id=proposed_id,
        reason="supersession",
        writer=AuditWriter(ManualClock(NOW)),
        clock=ManualClock(NOW),
        cancellations=Cancellations(),
    )
    assert (
        expiry.expire_due(
            proposed_connection,
            AuditWriter(ManualClock(NOW + timedelta(days=2))),
            NOW + timedelta(days=2),
            Cancellations(),
        )
        >= 1
    )
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", proposed_id
        ).fetchone()[0]
        == "Expired"
    )
    assert (
        cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", _case_id).fetchone()[0]
        == "Escalated"
    )
    assert runs.open_requests(cursor, _case_id) == []


def test_expiry_pages_past_not_due_approved_candidate(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Continue paging when an expired extra approval does not break quorum."""
    first_case, first_id = _queued_decision(unit_sql_connections, decision_types)
    service = unit_sql_connections["decision-service"]()
    first_proposal = _queued_proposal(service, first_id)
    first_approval = _approve(
        service, first_id, first_proposal, _person("still-valid"), decision_types
    )
    first_row = (
        service.cursor()
        .execute(
            "SELECT decision_id, version, content_hash, selected_option, kind, requirement, "
            "actor_ref, access_scope, recorded_at, evidence_hash FROM ops.approval "
            "WHERE approval_id = ?",
            first_approval["approvalId"],
        )
        .fetchone()
    )
    assert first_row is not None
    service.cursor().execute(
        "UPDATE ops.decision SET deadline = ? WHERE decision_id = ?",
        (NOW - timedelta(days=2)).isoformat(),
        first_id,
    )
    service.cursor().execute(
        "UPDATE ops.approval SET valid_until = ? WHERE approval_id = ?",
        (NOW + timedelta(days=1)).isoformat(),
        first_approval["approvalId"],
    )
    service.cursor().execute(
        "INSERT INTO ops.approval (approval_id, decision_id, version, content_hash, "
        "selected_option, kind, requirement, actor_ref, access_scope, recorded_at, valid_until, "
        "replaced_at, evidence_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
        new_id("apr"),
        *first_row[:9],
        (NOW - timedelta(minutes=1)).isoformat(),
        first_row[9],
    )
    service.commit()

    second_case, second_id = _queued_decision(unit_sql_connections, decision_types)
    second_proposal = _queued_proposal(service, second_id)
    _approve(service, second_id, second_proposal, _person("expires"), decision_types)
    service.cursor().execute(
        "UPDATE ops.decision SET deadline = ? WHERE decision_id = ?",
        (NOW - timedelta(days=1)).isoformat(),
        second_id,
    )
    service.commit()

    assert (
        expiry.expire_due(
            service,
            AuditWriter(ManualClock(NOW + timedelta(hours=2))),
            NOW + timedelta(hours=2),
            Cancellations(),
            limit=1,
        )
        == 1
    )
    cursor = sql_connections().cursor()
    assert (
        cursor.execute("SELECT state FROM ops.decision WHERE decision_id = ?", first_id).fetchone()[
            0
        ]
        == "Approved"
    )
    assert (
        cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", second_id
        ).fetchone()[0]
        == "Expired"
    )
    assert (
        cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", second_case).fetchone()[0]
        == "Escalated"
    )
    assert (
        cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", first_case).fetchone()[0]
        == "Open"
    )


def test_missing_warning_acknowledgement_is_refused(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Require acknowledgement of every warning reason for the selected option."""
    submission = _proposal()
    submission["options"][0]["ruleResults"].append(
        {
            "ruleSet": "hello-limits@1.2.0",
            "rule": "review",
            "result": "warning",
            "reason": "review-required",
        }
    )
    _case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, submission=submission
    )
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    with pytest.raises(ContentFreeError) as error:
        _approve(connection, decision_id, proposal, _person("missing-ack"), decision_types)
    assert error.value.code == "validation"
    cursor = sql_connections().cursor()
    assert tuple(
        cursor.execute(
            "SELECT state, state_sequence FROM ops.decision WHERE decision_id = ?",
            decision_id,
        ).fetchone()
    ) == ("AwaitingDecision", 2)


def test_concurrent_approvals_are_serialised(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Serialise concurrent approval commands on the decision row (section 5.2)."""
    _case_id, decision_id = _queued_decision(unit_sql_connections, decision_types)
    read_connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(read_connection, decision_id)
    barrier = threading.Barrier(2)

    def command(object_id: str) -> str:
        connection = unit_sql_connections["decision-service"]()
        barrier.wait()
        try:
            _approve(connection, decision_id, proposal, _person(object_id), decision_types)
            return "approved"
        except ContentFreeError as error:
            return error.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(command, ("approver-concurrent-a", "approver-concurrent-b")))
    assert sorted(results) == ["approved", "state-conflict"]


@pytest.mark.parametrize(
    ("outcome", "request_new_run", "case_state"),
    [
        ("rejected", False, "Escalated"),
        ("rejected", True, "Open"),
        ("no-change-needed", False, "Closed"),
    ],
)
def test_rejection_settles_case_or_records_run_request(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    outcome: str,
    request_new_run: bool,
    case_state: str,
) -> None:
    """Reject or close a decision and settle its case under sections 5.2 and 5.6."""
    case_id, decision_id = _queued_decision(unit_sql_connections, decision_types)
    connection = unit_sql_connections["decision-service"]()
    proposal = _queued_proposal(connection, decision_id)
    approvals.reject(
        connection,
        decision_id=decision_id,
        request={
            "version": proposal["version"],
            "contentHash": proposal["contentHash"],
            "outcome": outcome,
            "reason": "No further change is required.",
            "requestNewRun": request_new_run,
        },
        identity=_person("eligible-rejector"),
        decision_types=decision_types,
        contracts_dir=CONTRACTS,
        writer=AuditWriter(ManualClock(NOW)),
        clock=ManualClock(NOW),
        cancellations=Cancellations(),
    )
    cursor = sql_connections().cursor()
    assert (
        cursor.execute("SELECT state FROM ops.[case] WHERE case_id = ?", case_id).fetchone()[0]
        == case_state
    )
    assert cursor.execute(
        "SELECT COUNT(*) FROM ops.run_request WHERE case_id = ?", case_id
    ).fetchone()[0] == int(request_new_run)
    if request_new_run:
        request = runs.open_requests(connection.cursor(), case_id)[0]
        assert request.decision_id is None
        run_id = _open_run(
            connection,
            case_id,
            decision_types[("hello-decision", 1)],
            request_id=request.request_id,
        )
        record_run_label(unit_sql_connections["tool-gateway"], run_id)
        new_proposal = _submit(
            connection,
            run_id,
            _proposal(),
            decision_types,
            Cancellations(),
        )
        assert new_proposal["decisionId"] != decision_id
        assert new_proposal["version"] == 1
        assert (
            cursor.execute(
                "SELECT case_id FROM ops.decision WHERE decision_id = ?",
                new_proposal["decisionId"],
            ).fetchone()[0]
            == case_id
        )


@pytest.mark.parametrize("outcome_first", [False, True])
@pytest.mark.parametrize("other_hash", ["same", "different", "null"])
def test_run_and_outcome_snapshot_hashes_agree_when_present(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    outcome_first: bool,
    other_hash: str,
) -> None:
    """Keep the outcome and proposal input snapshots consistent (sections 4.4 and 4.6)."""
    case_id = _new_case(unit_sql_connections)
    service = unit_sql_connections["decision-service"]()
    workflow = unit_sql_connections["workflow-host"]()
    run_id = _open_run(service, case_id, decision_types[("hello-decision", 1)])
    first_hash = "sha256:" + "1" * 64
    second_hash = {
        "same": first_hash,
        "different": "sha256:" + "2" * 64,
        "null": None,
    }[other_hash]

    def update_run(value: str | None) -> None:
        service.cursor().execute(
            "UPDATE ops.run SET input_snapshot_hash = ? WHERE run_id = ?", value, run_id
        )

    def insert_outcome(value: str | None) -> None:
        workflow.cursor().execute(
            "INSERT INTO ops.run_outcome (run_id, outcome, ended_at, input_snapshot_hash) "
            "VALUES (?, ?, ?, ?)",
            run_id,
            "completed",
            NOW.isoformat(),
            value,
        )

    if outcome_first:
        insert_outcome(first_hash)
        workflow.commit()
        second_connection = service
    else:
        update_run(first_hash)
        service.commit()
        second_connection = workflow

    def second_write() -> None:
        if outcome_first:
            update_run(second_hash)
        else:
            insert_outcome(second_hash)

    if other_hash == "different":
        with pytest.raises(mssql_python.Error):
            second_write()
        second_connection.rollback()
    else:
        second_write()
        second_connection.commit()


def test_submission_waits_for_inflight_tool_label(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Include a label committed before proposal submission (sections 4.13 and 5.2)."""
    case_id = _new_case(unit_sql_connections)
    service = unit_sql_connections["decision-service"]()
    gateway = unit_sql_connections["tool-gateway"]()
    for connection in (service, gateway):
        connection.cursor().execute("SET LOCK_TIMEOUT 5000")
    run_id = _open_run(service, case_id, decision_types[("hello-decision", 1)])
    gateway.cursor().execute(
        "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) VALUES (?, ?, ?)",
        run_id,
        "DC3",
        '["restricted-a"]',
    )
    started = threading.Event()

    def submit() -> dict[str, Any]:
        started.set()
        return _submit(service, run_id, _proposal(), decision_types, Cancellations())

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(submit)
        try:
            assert started.wait(2)
            done, _ = wait([future], timeout=0.3)
            assert not done
        finally:
            gateway.commit()
        result = future.result(timeout=10)
    assert result["label"] == {"dataClass": "DC3", "restrictions": ["restricted-a"]}


@pytest.mark.parametrize("commit", [True, False])
def test_tool_label_waits_for_submission_and_follows_transaction_outcome(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    commit: bool,
) -> None:
    """Refuse a late label after commit, but allow it after rollback (section 4.13)."""
    case_id = _new_case(unit_sql_connections)
    service = unit_sql_connections["decision-service"]()
    gateway = unit_sql_connections["tool-gateway"]()
    for connection in (service, gateway):
        connection.cursor().execute("SET LOCK_TIMEOUT 5000")
    run_id = _open_run(service, case_id, decision_types[("hello-decision", 1)])
    record_run_label(unit_sql_connections["tool-gateway"], run_id)
    clock = ManualClock(NOW)
    submission = _proposal()
    _ensure_citation_evidence(service, run_id, submission)
    proposal = proposals._submit(
        service.cursor(),
        run_id,
        submission,
        decision_types,
        CONTRACTS,
        AuditWriter(clock),
        clock,
        Cancellations(),
        agent_specifications(),
    )
    started = threading.Event()

    def insert_label() -> None:
        started.set()
        try:

            def insert() -> None:
                gateway.cursor().execute(
                    "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
                    "VALUES (?, ?, ?)",
                    run_id,
                    "DC3",
                    "[]",
                )

            if commit:
                with pytest.raises(mssql_python.Error):
                    insert()
            else:
                insert()
                gateway.commit()
        finally:
            gateway.rollback()

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(insert_label)
        try:
            assert started.wait(2)
            done, _ = wait([future], timeout=0.3)
            assert not done
        finally:
            if commit:
                service.commit()
            else:
                service.rollback()
        future.result(timeout=10)
    assert proposal["label"] == {"dataClass": "DC1", "restrictions": []}
