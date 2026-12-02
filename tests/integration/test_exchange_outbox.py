"""Verify producer transactions and refusals under sections 7.5 and 15.7."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from typing import Any
from unittest.mock import patch

import mssql_python
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import envelope, outbox
from critical_path.telemetry import logging as telemetry_logging
from critical_path.telemetry.allowlist import Allowlist
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from tests.integration.exchange_config_support import ExchangeConfiguration, exchange_configuration
from tests.integration.exchange_test_support import new_partner, new_source

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
EXPIRES = NOW + timedelta(days=1, microseconds=123456)
PARTNER_TYPE = "org.example.exchange.partner-request.v1"
NOTIFICATION_TYPE = "org.example.exchange.notification-request.v1"
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def exchange_case(
    tmp_path: Path,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[tuple[ExchangeConfiguration, str]]:
    """Isolate a partner and source, then close every entry created by the test."""
    config = exchange_configuration(tmp_path, partner=new_partner())
    source = new_source("local")
    yield config, source
    admin = sql_connections()
    rows = (
        admin.cursor()
        .execute(
            "SELECT message_id FROM ops.outbox_entry "
            "WHERE source = ? AND status IN ('pending', 'refused')",
            source,
        )
        .fetchall()
    )
    admin.rollback()
    for row in rows:
        connection = unit_sql_connections["boundary-gateway"]()
        try:
            outbox.close(connection, row[0], outcome="closed:test", now=NOW)
        finally:
            connection.close()


def _record(partner: str, reference: str, *, value: int = 2, due: str = "2026-12-02") -> dict:
    return {
        "request": {
            "requestRef": reference,
            "partner": partner,
            "code": "C-12",
            "quantity": value,
            "dueDate": due,
        }
    }


def _produce(
    connection: mssql_python.Connection,
    config: ExchangeConfiguration,
    source: str,
    reference: str,
    *,
    correlation: str,
    record: dict[str, Any] | None = None,
    local_object: str | None = None,
    **kwargs: Any,
) -> outbox.OutboxEntry:
    return outbox.produce(
        connection.cursor(),  # type: ignore[arg-type]
        catalogue=config.catalogue,
        contracts=config.contracts,
        message_type=PARTNER_TYPE,
        record=record or _record(config.partner, reference),
        local_objects={reference: local_object or new_id(IdPrefix.ACTION)},
        source=source,
        correlation_id=correlation,
        now=NOW,
        expires_at=EXPIRES,
        **kwargs,
    )


def _count(connection: mssql_python.Connection, table: str, column: str, value: str) -> int:
    queries = {
        ("ops.outbox_entry", "message_id"): (
            "SELECT COUNT(*) FROM ops.outbox_entry WHERE message_id = ?"
        ),
        ("ops.outbox_entry", "source"): "SELECT COUNT(*) FROM ops.outbox_entry WHERE source = ?",
        ("ops.released_reference", "reference"): (
            "SELECT COUNT(*) FROM ops.released_reference WHERE reference = ?"
        ),
        ("log.audit_record", "correlation_id"): (
            "SELECT COUNT(*) FROM log.audit_record WHERE correlation_id = ?"
        ),
    }
    row = connection.cursor().execute(queries[table, column], value).fetchone()
    assert row is not None
    return int(row[0])


def _refusal(
    connection: mssql_python.Connection,
    factory: Callable[[], mssql_python.Connection],
    config: ExchangeConfiguration,
    source: str,
    reference: str,
    code: str,
    admin: mssql_python.Connection,
    *,
    record: dict[str, Any],
) -> None:
    correlation = new_id(IdPrefix.CORRELATION)
    with pytest.raises(ContentFreeError) as refusal:
        _produce(connection, config, source, reference, correlation=correlation, record=record)
    assert refusal.value.code == code
    connection.rollback()
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    try:
        with patch.object(
            telemetry_logging._logs, "get_logger", return_value=provider.get_logger("test")
        ):
            outbox.record_release_refusal(
                factory,
                AuditWriter(ManualClock(NOW)),
                unit="workflow-host",
                outcome=code,
                correlation_id=correlation,
            )
        logs = exporter.get_finished_logs()
        assert len(logs) == 1
        signal = logs[0].log_record
        assert signal.body == "cp.event"
        assert dict(signal.attributes or {}) == {
            "cp.event_type": "release.refused",
            "cp.outcome": code,
        }
        policy = Allowlist(Path(__file__).resolve().parents[2] / "config/telemetry/allowlist.yaml")
        assert signal.body in policy.log_bodies
        assert all(policy.allows(name, value) for name, value in (signal.attributes or {}).items())
    finally:
        provider.shutdown()
    row = (
        admin.cursor()
        .execute(
            "SELECT chain_id, zone, actor, outcome FROM log.audit_record "
            "WHERE event_type = 'release.refused' AND correlation_id = ?",
            correlation,
        )
        .fetchone()
    )
    assert row is not None
    assert row[0] == "unit:workflow-host"
    assert row[1] == "local"
    assert json.loads(row[2]) == {"type": "workload", "ref": "workflow-host"}
    assert row[3] == code
    admin.rollback()


def test_produce_and_audit_commit_or_rollback_together(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    admin = sql_connections()
    connection = unit_sql_connections["workflow-host"]()
    writer = AuditWriter(ManualClock(NOW))
    for commit in (False, True):
        reference = new_id(IdPrefix.REFERENCE)
        local_object = new_id(IdPrefix.ACTION)
        correlation = new_id(IdPrefix.CORRELATION)
        entry = _produce(
            connection,
            config,
            source,
            reference,
            correlation=correlation,
            local_object=local_object,
            idempotency_key="test-key",
        )
        writer.append(
            connection.cursor(),  # type: ignore[arg-type]
            AuditRecord(
                chain_id="unit:workflow-host",
                event_type="candidate.created",
                zone="local",
                correlation_id=correlation,
                actor={"type": "workload", "ref": "workflow-host"},
                versions={},
                evidence=(),
                outcome="created",
            ),
        )
        (connection.commit if commit else connection.rollback)()
        assert _count(admin, "ops.outbox_entry", "message_id", entry.message_id) == int(commit)
        assert _count(admin, "ops.released_reference", "reference", reference) == int(commit)
        assert _count(admin, "log.audit_record", "correlation_id", correlation) == int(commit)
        if commit:
            row = (
                admin.cursor()
                .execute(
                    "SELECT recipient, session_id, envelope, message_hash, status "
                    "FROM ops.outbox_entry WHERE message_id = ?",
                    entry.message_id,
                )
                .fetchone()
            )
            assert row is not None
            message = json.loads(row[2])
            assert tuple(row[0:2]) == (config.partner, config.partner)
            assert row[3] == envelope.message_hash(message)
            assert row[4] == "pending"
            assert message["type"] == PARTNER_TYPE
            assert message["source"] == source
            assert message["correlationid"] == correlation
            assert message["idempotencykey"] == "test-key"
            assert message["expiresat"] == "2026-12-02T12:00:00.123456Z"
            assert message["releasecontract"] == "partner-request@1"
            assert message["data"] == {
                "requestRef": reference,
                "partner": config.partner,
                "code": "C-12",
                "value": 2,
                "dueDate": "2026-12-02",
            }
            row = (
                admin.cursor()
                .execute(
                    "SELECT local_object, recipient, message_type FROM ops.released_reference "
                    "WHERE reference = ?",
                    reference,
                )
                .fetchone()
            )
            assert row is not None
            assert tuple(row) == (local_object, config.partner, PARTNER_TYPE)
            row = (
                admin.cursor()
                .execute(
                    "SELECT expires_at FROM ops.outbox_entry WHERE message_id = ?", entry.message_id
                )
                .fetchone()
            )
            assert row is not None
            assert row[0] == EXPIRES
        admin.rollback()


@pytest.mark.parametrize(
    ("due", "value", "code"),
    [("not-a-date", 2, "refused:schema"), ("2026-12-02", 101, "refused:release-value")],
)
def test_producer_refusal_is_rolled_back_and_audited(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    due: str,
    value: int,
    code: str,
) -> None:
    config, source = exchange_case
    reference = new_id(IdPrefix.REFERENCE)
    factory = unit_sql_connections["workflow-host"]
    admin = sql_connections()
    _refusal(
        factory(),
        factory,
        config,
        source,
        reference,
        code,
        admin,
        record=_record(config.partner, reference, due=due, value=value),
    )
    assert _count(admin, "ops.outbox_entry", "source", source) == 0
    assert _count(admin, "ops.released_reference", "reference", reference) == 0
    admin.rollback()


def test_reference_of_another_partner_is_refused(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    factory = unit_sql_connections["workflow-host"]
    connection = factory()
    reference = new_id(IdPrefix.REFERENCE)
    _produce(connection, config, source, reference, correlation=new_id(IdPrefix.CORRELATION))
    connection.commit()
    other = new_partner()
    different = ExchangeConfiguration(config.catalogue, config.contracts, other)
    admin = sql_connections()
    _refusal(
        connection,
        factory,
        different,
        source,
        reference,
        "refused:release-reference",
        admin,
        record=_record(other, reference),
    )
    assert _count(admin, "ops.outbox_entry", "source", source) == 1
    assert _count(admin, "ops.released_reference", "reference", reference) == 1
    admin.rollback()


def test_reference_reuse_requires_the_same_local_object(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    factory = unit_sql_connections["workflow-host"]
    connection = factory()
    admin = sql_connections()
    reference = new_id(IdPrefix.REFERENCE)
    local_object = new_id(IdPrefix.ACTION)
    for _ in range(2):
        _produce(
            connection,
            config,
            source,
            reference,
            correlation=new_id(IdPrefix.CORRELATION),
            local_object=local_object,
        )
        connection.commit()
    assert _count(admin, "ops.outbox_entry", "source", source) == 2
    assert _count(admin, "ops.released_reference", "reference", reference) == 1
    admin.rollback()
    _refusal(
        connection,
        factory,
        config,
        source,
        reference,
        "refused:release-reference",
        admin,
        record=_record(config.partner, reference),
    )
    assert _count(admin, "ops.outbox_entry", "source", source) == 2
    admin.rollback()


def test_missing_reference_mapping_is_refused(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    connection = unit_sql_connections["workflow-host"]()
    reference = new_id(IdPrefix.REFERENCE)
    with pytest.raises(ContentFreeError) as refusal:
        outbox.produce(
            connection.cursor(),  # type: ignore[arg-type]
            catalogue=config.catalogue,
            contracts=config.contracts,
            message_type=PARTNER_TYPE,
            record=_record(config.partner, reference),
            local_objects={},
            source=source,
            correlation_id=new_id(IdPrefix.CORRELATION),
            now=NOW,
            expires_at=EXPIRES,
        )
    assert refusal.value.code == "refused:release-reference"
    connection.rollback()
    admin = sql_connections()
    assert _count(admin, "ops.outbox_entry", "source", source) == 0
    assert _count(admin, "ops.released_reference", "reference", reference) == 0
    admin.rollback()


def test_produced_by_cannot_be_forged(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    connection = unit_sql_connections["workflow-host"]()
    entry = _produce(
        connection,
        config,
        source,
        new_id(IdPrefix.REFERENCE),
        correlation=new_id(IdPrefix.CORRELATION),
    )
    connection.commit()
    forged_id = new_id(IdPrefix.MESSAGE)
    with pytest.raises(mssql_python.Error):
        connection.cursor().execute(
            "INSERT INTO ops.outbox_entry "
            "(message_id, source, message_type, recipient, session_id, envelope, message_hash, "
            "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
            "sent_at, updated_at, produced_by) "
            "SELECT ?, source, message_type, recipient, session_id, envelope, message_hash, "
            "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
            "sent_at, updated_at, ? FROM ops.outbox_entry WHERE message_id = ?",
            forged_id,
            "forged-login",
            entry.message_id,
        )
    connection.rollback()
    admin = sql_connections()
    assert _count(admin, "ops.outbox_entry", "message_id", forged_id) == 0
    admin.rollback()


def test_daily_volume_limit(
    tmp_path: Path,
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    original, source = exchange_case
    config = exchange_configuration(tmp_path / "limited", partner=original.partner, volume_limit=2)
    factory = unit_sql_connections["workflow-host"]
    connection = factory()
    for _ in range(2):
        _produce(
            connection,
            config,
            source,
            new_id(IdPrefix.REFERENCE),
            correlation=new_id(IdPrefix.CORRELATION),
        )
        connection.commit()
    reference = new_id(IdPrefix.REFERENCE)
    admin = sql_connections()
    _refusal(
        connection,
        factory,
        config,
        source,
        reference,
        "refused:release-volume",
        admin,
        record=_record(config.partner, reference),
    )
    assert _count(admin, "ops.outbox_entry", "source", source) == 2
    assert _count(admin, "ops.released_reference", "reference", reference) == 0
    admin.rollback()


@pytest.mark.parametrize("race", ["volume", "reference"])
def test_competing_producers_are_serialised(
    race: str,
    tmp_path: Path,
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    original, source = exchange_case
    config = exchange_configuration(
        tmp_path / "racing", partner=original.partner, volume_limit=1 if race == "volume" else 2
    )
    factory = unit_sql_connections["workflow-host"]
    barrier = Barrier(2)
    shared = new_id(IdPrefix.REFERENCE)

    def produce_one() -> str:
        connection = factory()
        reference = shared if race == "reference" else new_id(IdPrefix.REFERENCE)
        try:
            barrier.wait(timeout=15)
            _produce(
                connection, config, source, reference, correlation=new_id(IdPrefix.CORRELATION)
            )
            connection.commit()
            return "produced"
        except ContentFreeError as error:
            connection.rollback()
            return error.code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(produce_one) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]
    assert sorted(results) == sorted(
        ["produced", "refused:release-volume" if race == "volume" else "refused:release-reference"]
    )
    admin = sql_connections()
    assert _count(admin, "ops.outbox_entry", "source", source) == 1
    admin.rollback()


@pytest.mark.parametrize("scenario", ["volume", "reference-conflict", "reference-reuse"])
def test_snapshot_producer_observes_commits_after_its_snapshot(
    scenario: str,
    tmp_path: Path,
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    config = exchange_configuration(
        tmp_path / "snapshot",
        partner=config.partner,
        volume_limit=1 if scenario == "volume" else 2,
    )
    factory = unit_sql_connections["workflow-host"]
    snapshot = factory()
    current = factory()
    try:
        snapshot.cursor().execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
        snapshot.commit()
        assert _count(snapshot, "ops.outbox_entry", "source", source) == 0

        reference = new_id(IdPrefix.REFERENCE)
        local_object = new_id(IdPrefix.ACTION)
        _produce(
            current,
            config,
            source,
            reference,
            local_object=local_object,
            correlation=new_id(IdPrefix.CORRELATION),
        )
        current.commit()
        assert _count(snapshot, "ops.outbox_entry", "source", source) == 0

        attempted_reference = new_id(IdPrefix.REFERENCE) if scenario == "volume" else reference
        attempted_object = (
            local_object if scenario == "reference-reuse" else new_id(IdPrefix.ACTION)
        )
        if scenario == "reference-reuse":
            _produce(
                snapshot,
                config,
                source,
                attempted_reference,
                local_object=attempted_object,
                correlation=new_id(IdPrefix.CORRELATION),
            )
            snapshot.commit()
        else:
            with pytest.raises(ContentFreeError) as refusal:
                _produce(
                    snapshot,
                    config,
                    source,
                    attempted_reference,
                    local_object=attempted_object,
                    correlation=new_id(IdPrefix.CORRELATION),
                )
            assert refusal.value.code == (
                "refused:release-volume" if scenario == "volume" else "refused:release-reference"
            )
            snapshot.rollback()

        admin = sql_connections()
        assert _count(admin, "ops.outbox_entry", "source", source) == (
            2 if scenario == "reference-reuse" else 1
        )
        assert _count(admin, "ops.released_reference", "reference", reference) == 1
        if scenario == "volume":
            assert _count(admin, "ops.released_reference", "reference", attempted_reference) == 0
        admin.rollback()
    finally:
        try:
            try:
                snapshot.rollback()
            finally:
                snapshot.close()
        finally:
            try:
                current.rollback()
            finally:
                current.close()


def test_local_producer_refuses_cloud_source(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, _ = exchange_case
    source = new_source("cloud")
    reference = new_id(IdPrefix.REFERENCE)
    connection = unit_sql_connections["workflow-host"]()
    with pytest.raises(ContentFreeError) as refusal:
        _produce(connection, config, source, reference, correlation=new_id(IdPrefix.CORRELATION))
    assert refusal.value.code == "refused:invalid-arguments"
    connection.rollback()
    admin = sql_connections()
    assert _count(admin, "ops.outbox_entry", "source", source) == 0
    assert _count(admin, "ops.released_reference", "reference", reference) == 0
    admin.rollback()


def test_notification_permissions_and_close(
    exchange_case: tuple[ExchangeConfiguration, str],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source = exchange_case
    decision_id = new_id(IdPrefix.DECISION)
    connection = unit_sql_connections["decision-service"]()
    entry = outbox.produce(
        connection.cursor(),  # type: ignore[arg-type]
        catalogue=config.catalogue,
        contracts=config.contracts,
        message_type=NOTIFICATION_TYPE,
        record={
            "decision": {
                "notificationRecipient": "notification-service",
                "approverRole": "HelloApprover",
                "decisionId": decision_id,
                "deadline": "2026-12-02T12:00:00Z",
            }
        },
        local_objects={decision_id: decision_id},
        source=source,
        correlation_id=new_id(IdPrefix.CORRELATION),
        now=NOW,
        expires_at=EXPIRES,
    )
    connection.commit()
    admin = sql_connections()
    row = (
        admin.cursor()
        .execute(
            "SELECT recipient, session_id, status FROM ops.outbox_entry WHERE message_id = ?",
            entry.message_id,
        )
        .fetchone()
    )
    assert row is not None
    assert tuple(row) == ("notification-service", None, "pending")
    admin.rollback()
    for unit, table, permission, statement, argument in (
        (
            "boundary-gateway",
            "ops.outbox_entry",
            "INSERT",
            "INSERT INTO ops.outbox_entry (message_id) VALUES (?)",
            entry.message_id,
        ),
        (
            "boundary-gateway",
            "ops.released_reference",
            "INSERT",
            "INSERT INTO ops.released_reference (reference) VALUES (?)",
            decision_id,
        ),
        (
            "workflow-host",
            "ops.outbox_entry",
            "UPDATE",
            "UPDATE ops.outbox_entry SET status = 'sent' WHERE message_id = ?",
            entry.message_id,
        ),
        *(
            (
                unit,
                "ops.outbox_entry",
                "DELETE",
                "DELETE FROM ops.outbox_entry WHERE message_id = ?",
                entry.message_id,
            )
            for unit in unit_sql_connections
        ),
        *(
            (
                unit,
                "ops.released_reference",
                "DELETE",
                "DELETE FROM ops.released_reference WHERE reference = ?",
                decision_id,
            )
            for unit in unit_sql_connections
        ),
    ):
        attempted = unit_sql_connections[unit]()
        permission_row = (
            attempted.cursor()
            .execute("SELECT HAS_PERMS_BY_NAME(?, 'OBJECT', ?)", table, permission)
            .fetchone()
        )
        assert permission_row is not None and permission_row[0] == 0
        with pytest.raises(mssql_python.Error):
            attempted.cursor().execute(statement, argument)
        attempted.rollback()
    gateway = unit_sql_connections["boundary-gateway"]()
    outbox.close(gateway, entry.message_id, outcome="closed:test", now=NOW)
    row = (
        admin.cursor()
        .execute(
            "SELECT status, outcome FROM ops.outbox_entry WHERE message_id = ?", entry.message_id
        )
        .fetchone()
    )
    assert row is not None
    assert tuple(row) == ("closed", "closed:test")
    admin.rollback()
