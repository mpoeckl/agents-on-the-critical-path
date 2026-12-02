"""Exercise actor references, evidence and holds against SQL (sections 6.3 and 6.5)."""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.canonical import canonical_json, digest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import is_generated_id, new_id
from critical_path.decision_log import actors, evidence, holds
from critical_path.decision_log.records import AuditRecord, record_hash
from critical_path.decision_log.writer import AuditWriter

pytestmark = pytest.mark.integration
NOW = datetime(2026, 11, 30, tzinfo=UTC)
DECISION_ACTOR = {"type": "workload", "ref": "decision-service"}


def writer() -> AuditWriter:
    return AuditWriter(ManualClock(NOW))


def action(
    cursor: object,
    actor_ref: str,
    *,
    case_id: str,
    decision_id: str,
    decision_type: str = "hello-decision@1",
    evidence_hashes: tuple[str, ...] = (),
) -> AuditRecord:
    return writer().append(
        cursor,
        AuditRecord(
            chain_id=decision_id,
            event_type="decision.approved",
            zone="local",
            correlation_id=new_id("cor"),
            case_id=case_id,
            decision_id=decision_id,
            actor={"type": "person", "ref": actor_ref},
            versions={"decisionType": decision_type},
            evidence=evidence_hashes,
            outcome="approved",
        ),
    )


def store(cursor: object, *, case_id: str | None, decision_type: str, due: datetime) -> str:
    return evidence.put(
        cursor,
        content={"message": "synthetic evidence", "values": [2, 1]},
        kind="tool-result",
        data_class="DC2",
        access_attributes={"unit": "example"},
        case_id=case_id,
        decision_type=decision_type,
        retention_rule="example-rule",
        retain_until=due,
    )


def chain_records(connection: mssql_python.Connection, chain_id: str) -> list[AuditRecord]:
    rows = (
        connection.cursor()
        .execute(
            "SELECT record_id, record_sequence, chain_id, recorded_at, occurred_at, late_entry, "
            "event_type, zone, correlation_id, case_id, run_id, decision_id, version, action_id, "
            "message_id, subject_ref, actor, from_state, to_state, versions, evidence, outcome, "
            "report_sequence, previous_hash, record_hash FROM log.audit_record "
            "WHERE chain_id = ? ORDER BY record_sequence",
            chain_id,
        )
        .fetchall()
    )
    return [
        AuditRecord(
            record_id=row[0],
            record_sequence=row[1],
            chain_id=row[2],
            recorded_at=row[3],
            occurred_at=row[4],
            late_entry=None if row[5] is None else bool(row[5]),
            event_type=row[6],
            zone=row[7],
            correlation_id=row[8],
            case_id=row[9],
            run_id=row[10],
            decision_id=row[11],
            version=row[12],
            action_id=row[13],
            message_id=row[14],
            subject_ref=row[15],
            actor=json.loads(row[16]),
            from_state=row[17],
            to_state=row[18],
            versions=json.loads(row[19]),
            evidence=tuple(json.loads(row[20])),
            outcome=row[21],
            report_sequence=row[22],
            previous_hash=row[23],
            record_hash=row[24],
        )
        for row in rows
    ]


def assert_chain(records: list[AuditRecord]) -> None:
    previous = None
    for record in records:
        assert record.previous_hash == previous
        assert record.record_hash == record_hash(record)
        previous = record.record_hash


def test_reference_is_reused_and_issued_with_first_record_transactionally(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    directory_id = str(uuid4())
    case_id, decision_id = new_id("case"), new_id("dec")
    actor_ref = actors.reference_for(cursor, directory_id)
    first = action(cursor, actor_ref, case_id=case_id, decision_id=decision_id)
    connection.commit()
    assert actors.reference_for(cursor, directory_id) == actor_ref
    assert actors.resolve(cursor, actor_ref) == directory_id
    action(cursor, actor_ref, case_id=case_id, decision_id=decision_id)
    connection.commit()

    rolled_back_id = str(uuid4())
    rolled_back_ref = actors.reference_for(cursor, rolled_back_id)
    rolled_back_record = action(
        cursor, rolled_back_ref, case_id=new_id("case"), decision_id=new_id("dec")
    )
    connection.rollback()
    admin = sql_connections()
    assert (
        admin.cursor()
        .execute(
            "SELECT actor_ref FROM log.actor_mapping WHERE directory_object_id = ?", rolled_back_id
        )
        .fetchone()
        is None
    )
    assert (
        admin.cursor()
        .execute(
            "SELECT record_id FROM log.audit_record WHERE record_id = ?",
            rolled_back_record.record_id,
        )
        .fetchone()
        is None
    )
    assert len(chain_records(admin, decision_id)) == 2
    assert first.actor["ref"] == actor_ref


def test_erasure_removes_mapping_and_preserves_every_affected_chain(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    actor_ref = actors.reference_for(cursor, str(uuid4()))
    decisions = [new_id("dec"), new_id("dec")]
    for decision_id in decisions:
        action(cursor, actor_ref, case_id=new_id("case"), decision_id=decision_id)
    connection.commit()
    admin = sql_connections()
    before = [chain_records(admin, decision_id) for decision_id in decisions]
    admin.commit()

    erased = actors.erase(
        cursor, writer(), actor_ref, "person-period", DECISION_ACTOR, new_id("cor")
    )
    connection.commit()
    assert actors.resolve(cursor, actor_ref) is None
    assert erased.event_type == "actor-reference.erased"
    assert erased.subject_ref == actor_ref
    assert erased.outcome == "erased:person-period"
    for decision_id, original in zip(decisions, before, strict=True):
        stored = chain_records(admin, decision_id)
        assert stored == original
        assert_chain(stored)
    erasure_chain = chain_records(admin, erased.chain_id)
    assert erased in erasure_chain
    assert_chain(erasure_chain)


@pytest.mark.parametrize("scope_type", ["case", "decision-type"])
def test_hold_blocks_erasure_and_release_restores_it(
    scope_type: str,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    actor_ref = actors.reference_for(cursor, str(uuid4()))
    case_id, decision_id = new_id("case"), new_id("dec")
    decision_type = f"hello-{uuid4().hex}"
    action(
        cursor,
        actor_ref,
        case_id=case_id,
        decision_id=decision_id,
        decision_type=f"{decision_type}@2",
    )
    scope = case_id if scope_type == "case" else decision_type
    hold_id, set_record = holds.set_hold(
        cursor, writer(), scope_type, scope, DECISION_ACTOR, new_id("cor")
    )
    connection.commit()
    assert set_record.event_type == "legal-hold.set"
    assert is_generated_id(hold_id, "lh")
    assert set_record.subject_ref == hold_id
    assert set_record.versions == (
        {"decisionType": decision_type} if scope_type == "decision-type" else {}
    )
    assert set_record.case_id == (case_id if scope_type == "case" else None)
    with pytest.raises(ContentFreeError, match="refused:legal-hold"):
        actors.erase(cursor, writer(), actor_ref, "person-period", DECISION_ACTOR, new_id("cor"))
    connection.rollback()
    assert actors.resolve(cursor, actor_ref) is not None
    released = holds.release_hold(cursor, writer(), hold_id, DECISION_ACTOR, new_id("cor"))
    assert released.event_type == "legal-hold.released"
    assert released.subject_ref == hold_id
    assert released.versions == set_record.versions
    actors.erase(cursor, writer(), actor_ref, "person-period", DECISION_ACTOR, new_id("cor"))
    connection.commit()
    assert actors.resolve(cursor, actor_ref) is None
    admin = sql_connections()
    assert_chain(chain_records(admin, decision_id))
    assert_chain(chain_records(admin, set_record.chain_id))
    ledger_type = (
        admin.cursor()
        .execute("SELECT ledger_type FROM sys.tables WHERE object_id = OBJECT_ID('log.legal_hold')")
        .fetchone()
    )
    assert ledger_type is not None and ledger_type[0] == 2
    history = (
        admin.cursor()
        .execute(
            "SELECT released_at FROM log.legal_hold_history WHERE hold_id = ?",
            hold_id,
        )
        .fetchall()
    )
    assert len(history) == 1 and history[0][0] is None
    for record in (set_record, released):
        assert (
            admin.cursor()
            .execute(
                "SELECT t.transaction_id FROM log.audit_record AS a "
                "JOIN sys.database_ledger_transactions AS t "
                "ON t.transaction_id = a.ledger_start_transaction_id WHERE a.record_id = ?",
                record.record_id,
            )
            .fetchone()
            is not None
        )


def test_reference_use_serialises_with_erasure_under_a_hold(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    eraser = unit_sql_connections["decision-service"]()
    cursor = decision.cursor()
    directory_id, case_id = str(uuid4()), new_id("case")
    actor_ref = actors.reference_for(cursor, directory_id)
    hold_id, _ = holds.set_hold(cursor, writer(), "case", case_id, DECISION_ACTOR, new_id("cor"))
    decision.commit()
    assert actors.reference_for(cursor, directory_id) == actor_ref
    eraser.cursor().execute("SET LOCK_TIMEOUT 5000")
    started = Event()

    def erase() -> AuditRecord:
        started.set()
        return actors.erase(
            eraser.cursor(), writer(), actor_ref, "person-period", DECISION_ACTOR, new_id("cor")
        )

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(erase)
        try:
            assert started.wait(5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.5)
            action(cursor, actor_ref, case_id=case_id, decision_id=new_id("dec"))
        finally:
            decision.commit()
        with pytest.raises(ContentFreeError, match="refused:legal-hold"):
            future.result(timeout=10)
    eraser.rollback()
    assert actors.resolve(cursor, actor_ref) == directory_id
    holds.release_hold(cursor, writer(), hold_id, DECISION_ACTOR, new_id("cor"))
    decision.commit()


def test_salted_evidence_read_and_deletion_leave_audit_intact(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    case_id, decision_id = new_id("case"), new_id("dec")
    first = store(cursor, case_id=case_id, decision_type="hello", due=NOW - timedelta(days=1))
    second = store(cursor, case_id=case_id, decision_type="hello", due=NOW + timedelta(days=1))
    assert first != second
    item = evidence.get(cursor, first)
    assert item is not None
    assert item.content == {"message": "synthetic evidence", "values": [2, 1]}
    actor_ref = actors.reference_for(cursor, str(uuid4()))
    cited = action(
        cursor, actor_ref, case_id=case_id, decision_id=decision_id, evidence_hashes=(first,)
    )
    connection.commit()
    admin = sql_connections()
    row = (
        admin.cursor()
        .execute("SELECT salt, content FROM log.evidence_item WHERE hash = ?", first)
        .fetchone()
    )
    assert row is not None
    assert digest(bytes(row[0]) + canonical_json(json.loads(row[1]))) == first
    before = chain_records(admin, decision_id)
    admin.commit()
    retention = unit_sql_connections["retention-job"]()
    assert evidence.delete_due(retention, writer(), NOW, 100) >= 1
    assert evidence.get(cursor, first) is None
    assert evidence.get(cursor, second) is not None
    assert chain_records(admin, decision_id) == before == [cited]
    assert_chain(before)
    deleted = (
        admin.cursor()
        .execute(
            "SELECT evidence, outcome FROM log.audit_record "
            "WHERE event_type = 'evidence.deleted' AND evidence = ?",
            json.dumps([first], separators=(",", ":")),
        )
        .fetchone()
    )
    assert deleted is not None
    assert json.loads(deleted[0]) == [first]
    assert deleted[1] == "deleted:example-rule"


@pytest.mark.parametrize("scope_type", ["case", "decision-type"])
def test_deletion_refuses_early_and_held_items(
    scope_type: str,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    retention = unit_sql_connections["retention-job"]()
    cursor = decision.cursor()
    case_id, decision_type = new_id("case"), f"hello-{uuid4().hex}"
    held = store(cursor, case_id=case_id, decision_type=decision_type, due=NOW - timedelta(days=1))
    early = store(
        cursor, case_id=new_id("case"), decision_type="other", due=NOW + timedelta(days=1)
    )
    scope = case_id if scope_type == "case" else decision_type
    hold_id, _ = holds.set_hold(cursor, writer(), scope_type, scope, DECISION_ACTOR, new_id("cor"))
    decision.commit()
    for hash_value, code in ((early, "refused:retention"), (held, "refused:legal-hold")):
        with pytest.raises(mssql_python.Error, match=code):
            retention.cursor().execute("EXEC log.delete_evidence ?, ?", hash_value, NOW.isoformat())
        retention.rollback()
    assert evidence.delete_due(retention, writer(), NOW, 100) == 0
    assert evidence.get(cursor, held) is not None
    assert evidence.get(cursor, early) is not None
    holds.release_hold(cursor, writer(), hold_id, DECISION_ACTOR, new_id("cor"))
    decision.commit()
    assert evidence.delete_due(retention, writer(), NOW, 100) == 1
    assert evidence.get(cursor, held) is None


def test_decision_type_hold_matches_only_the_exact_name_and_version_separator(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    name = f"hello-{uuid4().hex}_part"
    protected_refs = []
    for version in ("", "@1", "@2.0"):
        ref = actors.reference_for(cursor, str(uuid4()))
        action(
            cursor,
            ref,
            case_id=new_id("case"),
            decision_id=new_id("dec"),
            decision_type=f"{name}{version}",
        )
        protected_refs.append(ref)
    other_refs = []
    for other in (f"{name}-extra@1", f"{name}@", name.replace("_", "x") + "@1"):
        ref = actors.reference_for(cursor, str(uuid4()))
        action(cursor, ref, case_id=new_id("case"), decision_id=new_id("dec"), decision_type=other)
        other_refs.append(ref)
    hold_id, _ = holds.set_hold(
        cursor, writer(), "decision-type", name, DECISION_ACTOR, new_id("cor")
    )
    connection.commit()
    for ref in protected_refs:
        with pytest.raises(ContentFreeError, match="refused:legal-hold"):
            actors.erase(cursor, writer(), ref, "person-period", DECISION_ACTOR, new_id("cor"))
        connection.rollback()
    for ref in other_refs:
        actors.erase(cursor, writer(), ref, "person-period", DECISION_ACTOR, new_id("cor"))
        connection.commit()
    holds.release_hold(cursor, writer(), hold_id, DECISION_ACTOR, new_id("cor"))
    connection.commit()


@pytest.mark.parametrize("event_type", ["legal-hold.set", "legal-hold.released"])
@pytest.mark.parametrize("subject_ref", [None, "per-00000000000000000000000000"])
def test_hold_records_refuse_missing_or_wrong_subject(
    event_type: str,
    subject_ref: str | None,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    with pytest.raises(ContentFreeError, match="refused:invalid-record"):
        writer().append(
            connection.cursor(),
            AuditRecord(
                chain_id="unit:decision-service",
                event_type=event_type,
                zone="local",
                correlation_id=new_id("cor"),
                subject_ref=subject_ref,
                actor=DECISION_ACTOR,
                versions={},
                evidence=(),
                outcome="set" if event_type == "legal-hold.set" else "released",
            ),
        )
    connection.rollback()


@pytest.mark.parametrize(
    "candidate",
    [None, "invalid", "lh-00000000000000000000000000", "per-0000000000000000000000000I"],
)
def test_actor_reference_rejects_invalid_candidate(
    candidate: str | None,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    with pytest.raises(mssql_python.Error, match="refused:invalid-arguments"):
        connection.cursor().execute("EXEC log.issue_actor_reference ?, ?", str(uuid4()), candidate)
    connection.rollback()


def test_deletions_use_case_chain_and_one_correlation_per_run(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    cursor = decision.cursor()
    case_id = new_id("case")
    hashes = [
        store(cursor, case_id=case_id, decision_type="hello", due=NOW - timedelta(days=1)),
        store(cursor, case_id=case_id, decision_type="hello", due=NOW - timedelta(days=1)),
        store(cursor, case_id=None, decision_type="hello", due=NOW - timedelta(days=1)),
    ]
    decision.commit()
    retention = unit_sql_connections["retention-job"]()
    assert evidence.delete_due(retention, writer(), NOW, 100) == 3
    admin = sql_connections()
    case_records = chain_records(admin, case_id)
    assert len(case_records) == 2
    assert_chain(case_records)
    assert {record.evidence[0] for record in case_records} == set(hashes[:2])
    assert all(record.case_id == case_id for record in case_records)
    fallback = [
        record
        for record in chain_records(admin, "unit:retention-job")
        if record.event_type == "evidence.deleted" and record.evidence == (hashes[2],)
    ]
    assert len(fallback) == 1
    assert fallback[0].case_id is None
    assert len({record.correlation_id for record in [*case_records, *fallback]}) == 1


def test_retention_extension_never_shortens_and_missing_is_refused(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    cursor = decision.cursor()
    original = NOW + timedelta(seconds=2)
    later = NOW + timedelta(seconds=4)
    hash_value = store(cursor, case_id=new_id("case"), decision_type="hello", due=original)
    evidence.extend_retention(cursor, hash_value, NOW + timedelta(seconds=1))
    decision.commit()
    retention = unit_sql_connections["retention-job"]()
    assert evidence.delete_due(retention, writer(), original - timedelta(seconds=1), 100) == 0
    evidence.extend_retention(cursor, hash_value, later)
    decision.commit()
    assert evidence.delete_due(retention, writer(), original, 100) == 0
    with pytest.raises(ContentFreeError) as missing:
        evidence.extend_retention(cursor, "sha256:" + "0" * 64, later)
    assert missing.value.code == "not-found"
    decision.rollback()
    assert evidence.delete_due(retention, writer(), later, 100) == 1
    assert evidence.get(cursor, hash_value) is None


def test_committed_retention_extension_blocks_concurrent_old_expiry_deletion(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    retention = unit_sql_connections["retention-job"]()
    cursor = decision.cursor()
    hash_value = store(cursor, case_id=new_id("case"), decision_type="hello", due=NOW)
    decision.commit()
    evidence.extend_retention(cursor, hash_value, NOW + timedelta(days=1))
    retention.cursor().execute("SET LOCK_TIMEOUT 5000")
    started = Event()

    def delete() -> object:
        started.set()
        return retention.cursor().execute(
            "EXEC log.delete_evidence ?, ?", hash_value, NOW.isoformat()
        )

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(delete)
        try:
            assert started.wait(5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.5)
        finally:
            decision.commit()
        with pytest.raises(mssql_python.Error, match="refused:retention"):
            future.result(timeout=10)
    retention.rollback()
    assert evidence.get(cursor, hash_value) is not None


def test_only_authorised_units_can_access_actor_and_evidence_procedures(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    actor_ref = actors.reference_for(decision.cursor(), str(uuid4()))
    hash_value = store(
        decision.cursor(),
        case_id=new_id("case"),
        decision_type="hello",
        due=NOW + timedelta(days=1),
    )
    decision.commit()
    actor_operations = (
        ("EXEC log.issue_actor_reference ?, ?", (str(uuid4()), new_id("per"))),
        ("EXEC log.resolve_actor_reference ?", (actor_ref,)),
        ("EXEC log.erase_actor_reference ?", (actor_ref,)),
        ("EXEC log.read_evidence ?", (hash_value,)),
    )
    for unit in (
        "workflow-host",
        "tool-gateway",
        "action-executor",
        "boundary-gateway",
        "retention-job",
    ):
        connection = unit_sql_connections[unit]()
        for operation, parameters in actor_operations:
            with pytest.raises(mssql_python.Error):
                connection.cursor().execute(operation, *parameters)
            connection.rollback()

    for unit in (
        "workflow-host",
        "tool-gateway",
        "decision-service",
        "action-executor",
        "boundary-gateway",
    ):
        connection = unit_sql_connections[unit]()
        store(
            connection.cursor(),
            case_id=new_id("case"),
            decision_type="hello",
            due=NOW + timedelta(days=1),
        )
        connection.commit()
        with pytest.raises(mssql_python.Error):
            connection.cursor().execute(
                "EXEC log.delete_evidence ?, ?", hash_value, NOW.isoformat()
            )
        connection.rollback()
    retention = unit_sql_connections["retention-job"]()
    with pytest.raises(mssql_python.Error):
        store(
            retention.cursor(),
            case_id=new_id("case"),
            decision_type="hello",
            due=NOW + timedelta(days=1),
        )
    retention.rollback()

    for unit in ("decision-service", "retention-job"):
        connection = unit_sql_connections[unit]()
        for statement in (
            "SELECT * FROM log.actor_mapping",
            "SELECT * FROM log.evidence_item",
            "SELECT * FROM log.legal_hold",
        ):
            with pytest.raises(mssql_python.Error):
                connection.cursor().execute(statement)
            connection.rollback()


def test_retention_extension_permissions(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    deadline = NOW + timedelta(days=1)
    hash_value = store(
        decision.cursor(), case_id=new_id("case"), decision_type="hello", due=deadline
    )
    decision.commit()
    for unit in (
        "workflow-host",
        "tool-gateway",
        "decision-service",
        "action-executor",
        "boundary-gateway",
    ):
        connection = unit_sql_connections[unit]()
        evidence.extend_retention(connection.cursor(), hash_value, deadline)
        connection.commit()
    retention = unit_sql_connections["retention-job"]()
    with pytest.raises(mssql_python.Error):
        evidence.extend_retention(retention.cursor(), hash_value, deadline)
    retention.rollback()


def test_sql_invalid_retention_arguments_are_content_free(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    with pytest.raises(mssql_python.Error, match="refused:invalid-arguments"):
        decision.cursor().execute(
            "EXEC log.store_evidence ?, ?, ?, ?, ?, ?, ?, ?, ?, ?",
            "sha256:" + "0" * 64,
            bytes(16),
            "tool-result",
            "DC2",
            "{}",
            "{}",
            new_id("case"),
            "hello@1",
            "example-rule",
            NOW.isoformat(),
        )
    decision.rollback()
    with pytest.raises(mssql_python.Error, match="refused:invalid-arguments"):
        decision.cursor().execute(
            "EXEC log.extend_evidence_retention ?, ?", "sha256:" + "0" * 64, None
        )
    decision.rollback()
    retention = unit_sql_connections["retention-job"]()
    with pytest.raises(mssql_python.Error, match="refused:invalid-arguments"):
        retention.cursor().execute("EXEC log.list_due_evidence ?, ?", NOW.isoformat(), 0)
    retention.rollback()


def test_submillisecond_retention_does_not_expire_early(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    retention = unit_sql_connections["retention-job"]()
    due = NOW + timedelta(microseconds=500)
    hash_value = store(decision.cursor(), case_id=new_id("case"), decision_type="hello", due=due)
    decision.commit()
    assert evidence.delete_due(retention, writer(), NOW + timedelta(microseconds=499), 100) == 0
    assert evidence.get(decision.cursor(), hash_value) is not None
    assert evidence.delete_due(retention, writer(), due, 100) == 1
    assert evidence.get(decision.cursor(), hash_value) is None


def test_corrupt_evidence_is_never_returned(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    hash_value = store(
        decision.cursor(),
        case_id=new_id("case"),
        decision_type="hello",
        due=NOW + timedelta(days=1),
    )
    decision.commit()
    admin = sql_connections()
    admin.cursor().execute(
        "UPDATE log.evidence_item SET content = ? WHERE hash = ?", '{"changed":true}', hash_value
    )
    admin.commit()
    with pytest.raises(ContentFreeError, match="evidence-corrupt"):
        evidence.get(decision.cursor(), hash_value)


def test_sensitive_changes_refuse_autocommit(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    connection = unit_sql_connections["decision-service"]()
    cursor = connection.cursor()
    actor_ref = actors.reference_for(cursor, str(uuid4()))
    connection.commit()
    connection.autocommit = True
    operations = (
        ("EXEC log.issue_actor_reference ?, ?", (str(uuid4()), new_id("per"))),
        ("EXEC log.erase_actor_reference ?", (actor_ref,)),
        ("EXEC log.set_legal_hold ?, ?, ?", (new_id("lh"), "case", new_id("case"))),
        ("EXEC log.release_legal_hold ?", (new_id("lh"),)),
    )
    for statement, parameters in operations:
        with pytest.raises(mssql_python.Error, match="refused:transaction-required"):
            cursor.execute(statement, *parameters)
    retention = unit_sql_connections["retention-job"]()
    retention.autocommit = True
    with pytest.raises(mssql_python.Error, match="refused:transaction-required"):
        retention.cursor().execute(
            "EXEC log.delete_evidence ?, ?", "sha256:" + "0" * 64, NOW.isoformat()
        )


def test_rollback_restores_hold_and_erasure_changes(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    decision = unit_sql_connections["decision-service"]()
    cursor = decision.cursor()
    actor_ref = actors.reference_for(cursor, str(uuid4()))
    decision.commit()
    hold_id, hold_record = holds.set_hold(
        cursor, writer(), "case", new_id("case"), DECISION_ACTOR, new_id("cor")
    )
    decision.rollback()
    admin = sql_connections()
    assert (
        admin.cursor()
        .execute("SELECT hold_id FROM log.legal_hold WHERE hold_id = ?", hold_id)
        .fetchone()
        is None
    )
    assert (
        admin.cursor()
        .execute(
            "SELECT record_id FROM log.audit_record WHERE record_id = ?", hold_record.record_id
        )
        .fetchone()
        is None
    )
    erased = actors.erase(
        cursor, writer(), actor_ref, "person-period", DECISION_ACTOR, new_id("cor")
    )
    decision.rollback()
    assert actors.resolve(cursor, actor_ref) is not None
    assert (
        admin.cursor()
        .execute("SELECT record_id FROM log.audit_record WHERE record_id = ?", erased.record_id)
        .fetchone()
        is None
    )


def test_audit_failure_rolls_back_evidence_deletion(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    class FailingWriter(AuditWriter):
        def append(self, cursor: object, draft: AuditRecord) -> AuditRecord:
            raise ContentFreeError("audit-failed")

    decision = unit_sql_connections["decision-service"]()
    hash_value = store(
        decision.cursor(),
        case_id=new_id("case"),
        decision_type="hello",
        due=NOW - timedelta(days=1),
    )
    decision.commit()
    retention = unit_sql_connections["retention-job"]()
    with pytest.raises(ContentFreeError, match="audit-failed"):
        evidence.delete_due(retention, FailingWriter(ManualClock(NOW)), NOW, 100)
    assert evidence.get(decision.cursor(), hash_value) is not None
    admin = sql_connections()
    assert (
        admin.cursor()
        .execute(
            "SELECT record_id FROM log.audit_record WHERE event_type = 'evidence.deleted' "
            "AND evidence = ?",
            json.dumps([hash_value], separators=(",", ":")),
        )
        .fetchone()
        is None
    )
    assert evidence.delete_due(retention, writer(), NOW, 100) == 1
