"""Verify decision-log digests, writer identities and audit exports."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import ManualClock
from critical_path.core.ids import new_id
from critical_path.decision_log import evidence, holds
from critical_path.decision_log.digests import FileDigestStore, generate_digest
from critical_path.decision_log.export import Ed25519Signer, export_bundle, verify_bundle
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.verification import latest_result, store_result, verify
from critical_path.decision_log.verification_job import run
from critical_path.decision_log.writer import AuditWriter
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytestmark = pytest.mark.integration


def _append(
    cursor: Any,
    writer: AuditWriter,
    *,
    unit: str,
    event_type: str,
    case_id: str,
    action_id: str | None = None,
    decision_id: str | None = None,
) -> AuditRecord:
    return writer.append(
        cursor,
        AuditRecord(
            chain_id=action_id or decision_id or case_id,
            event_type=event_type,
            zone="local",
            correlation_id=new_id("cor"),
            case_id=case_id,
            action_id=action_id,
            decision_id=decision_id,
            actor={"type": "workload", "ref": unit},
            versions={},
            evidence=(),
            outcome="accepted",
        ),
    )


def _store_latest_digest(
    sql_connections: Callable[[], mssql_python.Connection], directory: Path
) -> FileDigestStore:
    connection = sql_connections()
    store = FileDigestStore(directory)
    store.put(generate_digest(connection.cursor()))
    return store


def test_verification_job_stores_results_and_detects_changed_digest(
    verifier_sql_connection: mssql_python.Connection,
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    tmp_path: Path,
) -> None:
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    store = FileDigestStore(tmp_path)
    cursor = verifier_sql_connection.cursor()
    result, count = run(cursor, store, clock)
    assert result.passed and count == 1
    service = decision_service_sql_connections()
    assert latest_result(service.cursor()) == result

    workflow = unit_sql_connections["workflow-host"]()
    _append(
        workflow.cursor(),
        AuditWriter(clock),
        unit="workflow-host",
        event_type="case.opened",
        case_id=new_id("case"),
    )
    workflow.commit()
    result, count = run(cursor, store, clock)
    assert result.passed and count == 2
    assert latest_result(service.cursor()) == result

    digest_file = next(tmp_path.glob("*.json"))
    digest_file.write_text("{}", encoding="utf-8")
    result, _ = run(cursor, store, clock)
    assert not result.passed
    assert latest_result(service.cursor()) == result


def test_digest_and_verifier_check_chains_and_writer_rights(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    decision_log_writers: dict[str, tuple[str, str]],
    verifier_sql_connection: mssql_python.Connection,
    tmp_path: Path,
) -> None:
    case_id = new_id("case")
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    writer = AuditWriter(clock)
    workflow = unit_sql_connections["workflow-host"]()
    _append(
        workflow.cursor(),
        writer,
        unit="workflow-host",
        event_type="case.opened",
        case_id=case_id,
    )
    workflow.commit()
    decision = unit_sql_connections["decision-service"]()
    decision_id = new_id("dec")
    decision_record = _append(
        decision.cursor(),
        writer,
        unit="decision-service",
        event_type="decision.queued",
        case_id=case_id,
        decision_id=decision_id,
    )
    decision.commit()

    digest_store = _store_latest_digest(sql_connections, tmp_path / "digests")
    digest = digest_store.all()[0]
    with pytest.raises(FileExistsError):
        digest_store.put({key: value for key, value in digest.items() if key != "location"})
    verification = verify(verifier_sql_connection.cursor(), digest_store, clock)
    assert verification.passed
    assert verification.verified_at == "2026-11-30T00:00:00.000Z"
    assert verification.record_count >= 2
    assert verification.chain_count >= 1
    store_result(verifier_sql_connection.cursor(), verification)
    service_connection = decision_service_sql_connections()
    try:
        assert latest_result(service_connection.cursor()) == verification
    finally:
        service_connection.close()

    login = decision_log_writers["decision-service"][0]
    admin = sql_connections()
    admin.cursor().execute(
        "UPDATE log.unit_principal SET unit = ? WHERE login_name = ?",
        "workflow-host",
        login,
    )
    admin.commit()
    try:
        failed = verify(verifier_sql_connection.cursor(), digest_store, clock)
        assert not failed.passed
        assert "invalid-writer" in failed.failure_codes
        assert decision_record.chain_id in failed.failed_chains
    finally:
        admin.cursor().execute(
            "UPDATE log.unit_principal SET unit = ? WHERE login_name = ?",
            "decision-service",
            login,
        )
        admin.commit()


def test_case_export_contains_all_chains_anchor_and_verification(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    verifier_sql_connection: mssql_python.Connection,
    tmp_path: Path,
) -> None:
    case_id = new_id("case")
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    writer = AuditWriter(clock)
    workflow = unit_sql_connections["workflow-host"]()
    _append(
        workflow.cursor(),
        writer,
        unit="workflow-host",
        event_type="case.opened",
        case_id=case_id,
    )
    workflow.commit()
    action_id = new_id("act")
    action = unit_sql_connections["action-executor"]()
    _append(
        action.cursor(),
        writer,
        unit="action-executor",
        event_type="action.requested",
        case_id=case_id,
        action_id=action_id,
    )
    action.commit()

    digest_store = _store_latest_digest(sql_connections, tmp_path / "digests")
    verification = verify(verifier_sql_connection.cursor(), digest_store, clock)
    private_key = Ed25519PrivateKey.generate()
    signer = Ed25519Signer("inner-loop-key", private_key)
    bundle = export_bundle(
        sql_connections().cursor(),
        {"caseId": case_id},
        datetime(2026, 12, 1, tzinfo=UTC),
        signer,
        digest_store,
        verification,
    )

    assert {chain["chainId"] for chain in bundle["chains"]} == {case_id, action_id}
    assert bundle["ledgerAnchor"]["location"]
    assert bundle["verification"]["passed"]
    assert verify_bundle(bundle, private_key.public_key()) == []


def test_verification_covers_legal_holds_and_evidence_retention(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    verifier_sql_connection: mssql_python.Connection,
    decision_log_writers: dict[str, tuple[str, str]],
    tmp_path: Path,
) -> None:
    case_id = new_id("case")
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    writer = AuditWriter(clock)
    decision = unit_sql_connections["decision-service"]()
    cursor = decision.cursor()
    hold_id, hold_record = holds.set_hold(
        cursor,
        writer,
        "case",
        case_id,
        {"type": "workload", "ref": "decision-service"},
        new_id("cor"),
    )
    release_record = holds.release_hold(
        cursor,
        writer,
        hold_id,
        {"type": "workload", "ref": "decision-service"},
        new_id("cor"),
    )
    evidence_hash = evidence.put(
        cursor,
        content={"message": "synthetic retention test"},
        kind="tool-result",
        data_class="DC2",
        access_attributes={"unit": "decision-service"},
        case_id=case_id,
        decision_type="verification-test",
        retention_rule="verification-test",
        retain_until=datetime(2026, 11, 29, tzinfo=UTC),
    )
    decision.commit()

    retention = unit_sql_connections["retention-job"]()
    assert evidence.delete_due(retention, writer, clock.now(), 100) == 1

    digest_store = _store_latest_digest(sql_connections, tmp_path / "digests")
    verification = verify(verifier_sql_connection.cursor(), digest_store, clock)

    assert verification.passed
    assert hold_record.event_type == "legal-hold.set"
    assert release_record.event_type == "legal-hold.released"
    admin = sql_connections()
    written_events = (
        admin.cursor()
        .execute(
            "SELECT a.event_type, t.principal_name, up.unit "
            "FROM log.audit_record AS a "
            "JOIN sys.database_ledger_transactions AS t "
            "ON t.transaction_id = a.ledger_start_transaction_id "
            "JOIN log.unit_principal AS up ON up.login_name = t.principal_name "
            "WHERE a.subject_ref = ? OR (a.event_type = 'evidence.deleted' AND a.evidence = ?)",
            hold_id,
            canonical_json([evidence_hash]).decode("utf-8"),
        )
        .fetchall()
    )
    assert len(written_events) == 3
    assert {row[0] for row in written_events} == {
        "legal-hold.set",
        "legal-hold.released",
        "evidence.deleted",
    }
    assert all(
        row[2] == ("retention-job" if row[0] == "evidence.deleted" else "decision-service")
        for row in written_events
    )
    assert decision_log_writers["decision-service"][0] != decision_log_writers["retention-job"][0]


def test_verification_reports_snapshot_isolation_off(
    verifier_connection_without_snapshot: mssql_python.Connection,
    tmp_path: Path,
) -> None:
    result = verify(
        verifier_connection_without_snapshot.cursor(),
        FileDigestStore(tmp_path / "empty-digests"),
        ManualClock(datetime(2026, 11, 30, tzinfo=UTC)),
    )
    assert not result.passed
    assert "snapshot-isolation-off" in result.failure_codes
    assert "ledger-verification-failed" not in result.failure_codes
    assert "ledger-digests-missing" not in result.failure_codes
