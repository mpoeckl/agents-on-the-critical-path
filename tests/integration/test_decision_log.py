"""Verify transactional audit appends, permissions and ledger identity."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log.catalogue import EVENT_TYPE_WRITERS
from critical_path.decision_log.records import AuditRecord, record_hash
from critical_path.decision_log.writer import AuditWriter
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
UNITS = (
    "workflow-host",
    "tool-gateway",
    "decision-service",
    "action-executor",
    "boundary-gateway",
    "retention-job",
)


def new_record(
    *,
    event_type: str = "decision.approved",
    decision_id: str | None = None,
    chain_id: str | None = None,
    actor: dict[str, str] | None = None,
    zone: str = "local",
    subject_ref: str | None = None,
    outcome: str = "approved",
) -> AuditRecord:
    actual_decision_id = decision_id or new_id("dec")
    return AuditRecord(
        chain_id=chain_id or actual_decision_id,
        event_type=event_type,
        zone=zone,
        correlation_id=new_id("cor"),
        decision_id=actual_decision_id,
        subject_ref=subject_ref,
        actor=actor or {"type": "workload", "ref": "decision-service"},
        versions={},
        evidence=(),
        outcome=outcome,
    )


def append_parameters(record: AuditRecord) -> tuple[object, ...]:
    return (
        record.record_id,
        record.chain_id,
        record.recorded_at,
        record.occurred_at,
        record.late_entry,
        record.event_type,
        record.zone,
        record.correlation_id,
        record.case_id,
        record.run_id,
        record.decision_id,
        record.version,
        record.action_id,
        record.message_id,
        record.subject_ref,
        canonical_json(record.actor).decode("utf-8"),
        record.from_state,
        record.to_state,
        canonical_json(record.versions).decode("utf-8"),
        canonical_json(record.evidence).decode("utf-8"),
        record.outcome,
        record.report_sequence,
        record.previous_hash,
        record.record_hash,
    )


def make_writer() -> AuditWriter:
    return AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC)))


def contract_validator() -> Draft202012Validator:
    contract_root = ROOT / "contracts"
    audit = json.loads((contract_root / "decision-log/audit-record.schema.json").read_text())
    common = json.loads((contract_root / "common.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    return Draft202012Validator(audit, registry=registry)


def test_decision_chain_records_validate_and_match_their_hashes(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_log_writers: dict[str, tuple[str, str]],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    decision_id = new_id("dec")
    actor = {"type": "person", "ref": new_id("per")}
    audit_writer = make_writer()
    records = [
        audit_writer.append(
            connection.cursor(),
            new_record(
                event_type=event,
                decision_id=decision_id,
                actor=actor,
            ),
        )
        for event in ("decision.queued", "decision.approved", "decision.closed")
    ]
    connection.commit()

    validator = contract_validator()
    for index, record in enumerate(records):
        assert record.previous_hash == (records[index - 1].record_hash if index else None)
        assert record.record_hash == record_hash(record)
        assert validator.is_valid(record.to_contract())
    login = decision_log_writers["decision-service"][0]
    admin = sql_connections()
    for record in records:
        principal = (
            admin.cursor()
            .execute(
                "SELECT ledger_txn.principal_name "
                "FROM log.audit_record AS audit "
                "JOIN sys.database_ledger_transactions AS ledger_txn "
                "ON ledger_txn.transaction_id = audit.ledger_start_transaction_id "
                "WHERE audit.record_sequence = ?",
                record.record_sequence,
            )
            .fetchone()
        )
        assert principal is not None
        assert principal[0] == login


def test_state_change_and_audit_append_commit_or_rollback_together(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    admin = sql_connections()
    admin.cursor().execute(
        "CREATE TABLE dbo.audit_state (state_id nvarchar(36) NOT NULL PRIMARY KEY, "
        "state nvarchar(32) NOT NULL)"
    )
    admin.cursor().execute("GRANT INSERT, SELECT ON dbo.audit_state TO [decision-service]")
    admin.commit()
    connection = unit_sql_connections["decision-service"]()
    audit_writer = make_writer()

    committed_id = new_id("dec")
    cursor = connection.cursor()
    cursor.execute(
        "INSERT INTO dbo.audit_state (state_id, state) VALUES (?, ?)",
        committed_id,
        "Approved",
    )
    committed_record = audit_writer.append(cursor, new_record(decision_id=committed_id))
    connection.commit()
    state = cursor.execute(
        "SELECT state FROM dbo.audit_state WHERE state_id = ?", committed_id
    ).fetchone()
    assert state is not None and state[0] == "Approved"
    stored = (
        admin.cursor()
        .execute(
            "SELECT record_sequence FROM log.audit_record WHERE record_id = ?",
            committed_record.record_id,
        )
        .fetchone()
    )
    assert stored is not None and stored[0] == committed_record.record_sequence

    rolled_back_id = new_id("dec")
    cursor.execute(
        "INSERT INTO dbo.audit_state (state_id, state) VALUES (?, ?)",
        rolled_back_id,
        "Rejected",
    )
    rolled_back_record = audit_writer.append(
        cursor, new_record(decision_id=rolled_back_id, event_type="decision.rejected")
    )
    connection.rollback()
    assert (
        cursor.execute(
            "SELECT state FROM dbo.audit_state WHERE state_id = ?", rolled_back_id
        ).fetchone()
        is None
    )
    assert (
        admin.cursor()
        .execute(
            "SELECT record_sequence FROM log.audit_record WHERE record_id = ?",
            rolled_back_record.record_id,
        )
        .fetchone()
        is None
    )


def test_append_rights_chain_rules_and_direct_table_access_are_refused(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    workflow_connection = unit_sql_connections["workflow-host"]()
    with pytest.raises(ContentFreeError, match="refused:event-type"):
        make_writer().append(workflow_connection.cursor(), new_record())
    workflow_connection.rollback()
    with pytest.raises(ContentFreeError, match="refused:cloud-writer"):
        make_writer().append(
            workflow_connection.cursor(),
            new_record(zone="cloud", event_type="decision.approved"),
        )
    workflow_connection.rollback()

    decision_connection = unit_sql_connections["decision-service"]()
    wrong_chain = new_record(chain_id="unit:decision-service")
    with pytest.raises(ContentFreeError, match="refused:chain-id"):
        make_writer().append(decision_connection.cursor(), wrong_chain)
    decision_connection.rollback()

    person = {"type": "person", "ref": new_id("per")}
    other_unit = new_record(
        event_type="case.opened",
        actor=person,
    )
    with pytest.raises(ContentFreeError, match="refused:person-actor"):
        make_writer().append(workflow_connection.cursor(), other_unit)
    workflow_connection.rollback()

    with pytest.raises(ContentFreeError, match="refused:workload-actor"):
        make_writer().append(
            workflow_connection.cursor(),
            new_record(
                event_type="case.opened",
                actor={"type": "workload", "ref": "tool-gateway"},
            ),
        )
    workflow_connection.rollback()
    with pytest.raises(ContentFreeError, match="refused:workload-actor"):
        make_writer().append(
            workflow_connection.cursor(),
            new_record(
                event_type="case.opened",
                actor={"type": "workload", "ref": "decision-service"},
            ),
        )
    workflow_connection.rollback()

    for actor in (
        {"type": "person", "ref": "person@example.invalid"},
        {"type": "system", "ref": "decision-service", "email": "person@example.invalid"},
        {"type": "workload", "ref": "x" * 5000},
        {"type": "person ", "ref": new_id("per")},
    ):
        with pytest.raises(ContentFreeError, match="refused:invalid-record") as error:
            make_writer().append(
                decision_connection.cursor(),
                new_record(event_type="decision.queued", actor=actor),
            )
        assert "person@example.invalid" not in str(error.value)
        decision_connection.rollback()

    decision_id = new_id("dec")
    with pytest.raises(ContentFreeError, match="refused:invalid-record"):
        make_writer().append(
            decision_connection.cursor(),
            new_record(decision_id=decision_id, chain_id=f"{decision_id} "),
        )
    decision_connection.rollback()

    with pytest.raises(ContentFreeError, match="refused:invalid-record"):
        make_writer().append(
            decision_connection.cursor(),
            new_record(
                event_type="decision.approved",
                subject_ref="per-00000000000000000000000000",
            ),
        )
    decision_connection.rollback()

    unmapped_connection = sql_connections()
    with pytest.raises(ContentFreeError, match="refused:unmapped-login"):
        make_writer().append(unmapped_connection.cursor(), new_record())
    unmapped_connection.rollback()

    record = make_writer().append(
        decision_connection.cursor(),
        new_record(event_type="decision.queued"),
    )
    decision_connection.commit()
    for statement, values in (
        (
            "INSERT INTO log.audit_record (record_id) VALUES (?)",
            ("ar-11111111111111111111111111",),
        ),
        (
            "UPDATE log.audit_record SET outcome = N'changed' WHERE record_id = ?",
            (record.record_id,),
        ),
        ("DELETE FROM log.audit_record WHERE record_id = ?", (record.record_id,)),
    ):
        with pytest.raises(mssql_python.Error):
            workflow_connection.cursor().execute(statement, *values)
        workflow_connection.rollback()


def test_second_successor_is_refused_then_writer_retries_on_new_head(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    decision_id = new_id("dec")
    audit_writer = make_writer()
    first = audit_writer.append(
        connection.cursor(), new_record(event_type="decision.queued", decision_id=decision_id)
    )
    connection.commit()

    second = audit_writer.append(
        connection.cursor(),
        new_record(event_type="decision.approved", decision_id=decision_id),
    )
    connection.commit()

    class StaleHeadCursor:
        def __init__(self, cursor: Any) -> None:
            self.cursor = cursor
            self.stale = False

        def execute(self, operation: str, *parameters: object) -> StaleHeadCursor:
            if "log.chain_head" in operation:
                self.stale = True
                return self
            self.stale = False
            self.cursor.execute(operation, *parameters)
            return self

        def fetchone(self) -> tuple[object, ...] | None:
            return (first.record_hash,) if self.stale else self.cursor.fetchone()

    with pytest.raises(ContentFreeError, match="chain-conflict"):
        audit_writer.append(
            StaleHeadCursor(connection.cursor()),
            new_record(event_type="decision.closed", decision_id=decision_id),
        )
    connection.rollback()

    retried = audit_writer.append(
        connection.cursor(), new_record(event_type="decision.closed", decision_id=decision_id)
    )
    connection.commit()
    assert retried.previous_hash == second.record_hash

    duplicate = append_parameters(second)
    duplicate = (new_id("ar"), *duplicate[1:])
    direct_insert = sql_connections()
    with pytest.raises(mssql_python.Error) as error:
        direct_insert.cursor().execute(
            "INSERT INTO log.audit_record (record_id, chain_id, recorded_at, occurred_at, "
            "late_entry, event_type, zone, correlation_id, case_id, run_id, decision_id, "
            "version, action_id, message_id, subject_ref, actor, from_state, to_state, "
            "versions, evidence, outcome, report_sequence, previous_hash, record_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            *duplicate,
        )
    assert "UX_audit_record_chain_previous" in str(error.value)
    direct_insert.rollback()


def test_subject_reference_events_and_cloud_report_validate(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    validator = contract_validator()
    decision_connection = unit_sql_connections["decision-service"]()
    erased = make_writer().append(
        decision_connection.cursor(),
        new_record(
            event_type="actor-reference.erased",
            subject_ref=new_id("per"),
            actor={"type": "workload", "ref": "decision-service"},
            outcome="erased:person-reference-period",
        ),
    )
    decision_connection.commit()
    assert validator.is_valid(erased.to_contract())

    boundary_connection = unit_sql_connections["boundary-gateway"]()
    cloud_report = make_writer().append(
        boundary_connection.cursor(),
        AuditRecord(
            chain_id="unit:boundary-gateway",
            event_type="injection.detected",
            zone="cloud",
            correlation_id=new_id("cor"),
            actor={"type": "workload", "ref": "workflow-host"},
            versions={},
            evidence=(),
            outcome="detected",
        ),
    )
    boundary_connection.commit()
    assert validator.is_valid(cloud_report.to_contract())
    stored = (
        sql_connections()
        .cursor()
        .execute(
            "SELECT record_sequence, record_hash, chain_id, subject_ref "
            "FROM log.audit_record WHERE record_id = ?",
            cloud_report.record_id,
        )
        .fetchone()
    )
    assert stored is not None
    assert stored[0] == cloud_report.record_sequence
    assert stored[1] == cloud_report.record_hash
    assert stored[2] == "unit:boundary-gateway"
    assert stored[3] is None


def test_catalogue_assignments_match_database_and_ledger_records_name_writer(
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    admin = sql_connections()
    rows = (
        admin.cursor()
        .execute("SELECT event_type, unit FROM log.event_type_writer ORDER BY event_type, unit")
        .fetchall()
    )
    database_assignments = {event_type: set() for event_type in EVENT_TYPE_WRITERS}
    for event_type, unit in rows:
        database_assignments[str(event_type)].add(str(unit))
    assert database_assignments == {
        event_type: set(units) for event_type, units in EVENT_TYPE_WRITERS.items()
    }


def test_catalogue_contains_empty_writer_set_for_cloud_only_event() -> None:
    assert EVENT_TYPE_WRITERS["injection.detected"] == frozenset()
