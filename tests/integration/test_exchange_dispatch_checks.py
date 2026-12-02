"""Verify gateway boundary checks and replay under sections 7.5 and 15.7."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, envelope, outbox
from critical_path.exchange.release import ReleaseContract
from critical_path.exchange.servicebus import ServiceBusTransport

from tests.integration.exchange_config_support import (
    ExchangeConfiguration,
    exchange_configuration,
)
from tests.integration.exchange_test_support import new_partner, new_source, receive_own

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
EXPIRES = NOW + timedelta(days=1)
PARTNER_TYPE = "org.example.exchange.partner-request.v1"
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def exchange_case(
    tmp_path: Path,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[tuple[ExchangeConfiguration, str, ManualClock]]:
    config = exchange_configuration(tmp_path, partner=new_partner())
    source = new_source("local")
    clock = ManualClock(NOW)
    yield config, source, clock
    admin = sql_connections()
    try:
        lease = (
            admin.cursor()
            .execute("SELECT holder FROM ops.outbox_lease WHERE lease_name = N'dispatcher'")
            .fetchone()
        )
        admin.rollback()
        if lease is not None:
            dispatcher.release_lease(unit_sql_connections["boundary-gateway"], lease[0])
        rows = (
            admin.cursor()
            .execute(
                "SELECT message_id FROM ops.outbox_entry "
                "WHERE source = ? AND status IN (N'pending', N'refused')",
                source,
            )
            .fetchall()
        )
        admin.rollback()
        for (message_id,) in rows:
            connection = unit_sql_connections["boundary-gateway"]()
            try:
                outbox.close(connection, message_id, outcome="closed:test", now=clock.now())
            finally:
                connection.close()
    finally:
        admin.close()


def _record(partner: str, reference: str, *, value: object = 2) -> dict[str, Any]:
    return {
        "request": {
            "requestRef": reference,
            "partner": partner,
            "code": "C-12",
            "quantity": value,
            "dueDate": "2026-12-10",
        }
    }


def _message_data(partner: str, reference: str, *, value: object = 2) -> dict[str, Any]:
    return {
        "requestRef": reference,
        "partner": partner,
        "code": "C-12",
        "value": value,
        "dueDate": "2026-12-10",
    }


def _produce(
    factory: Callable[[], mssql_python.Connection],
    config: ExchangeConfiguration,
    source: str,
    clock: ManualClock,
    *,
    value: int = 2,
    expires_at: datetime = EXPIRES,
) -> outbox.OutboxEntry:
    reference = new_id(IdPrefix.REFERENCE)
    connection = factory()
    try:
        entry = outbox.produce(
            connection.cursor(),  # type: ignore[arg-type]
            catalogue=config.catalogue,
            contracts=config.contracts,
            message_type=PARTNER_TYPE,
            record=_record(config.partner, reference, value=value),
            local_objects={reference: new_id(IdPrefix.ACTION)},
            source=source,
            correlation_id=new_id(IdPrefix.CORRELATION),
            now=clock.now(),
            expires_at=expires_at,
        )
        connection.commit()
        return entry
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _insert_bypassing_producer(
    factory: Callable[[], mssql_python.Connection],
    config: ExchangeConfiguration,
    source: str,
    recipient: str,
    clock: ManualClock,
    data: dict[str, Any],
    *,
    expires_at: datetime = EXPIRES,
) -> dict[str, Any]:
    item = config.catalogue.type(PARTNER_TYPE)
    message = envelope.build(
        item,
        catalogue=config.catalogue,
        source=source,
        data=data,
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=clock.now(),
        expires_at=expires_at,
    )
    timestamp = clock.now().astimezone(UTC).isoformat(timespec="microseconds")
    connection = factory()
    try:
        connection.cursor().execute(
            "INSERT INTO ops.outbox_entry "
            "(message_id, source, message_type, recipient, session_id, envelope, message_hash, "
            "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
            "sent_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, N'pending', NULL, 0, ?, "
            "?, NULL, ?)",
            message["id"],
            source,
            item.type,
            recipient,
            recipient,
            envelope.encode(message).decode("utf-8"),
            envelope.message_hash(message),
            item.data_class,
            expires_at,
            timestamp,
            timestamp,
            timestamp,
            timestamp,
        )
        connection.commit()
        return message
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _multi_recipient_contracts(
    config: ExchangeConfiguration, *partners: str
) -> dict[str, ReleaseContract]:
    contracts = dict(config.contracts)
    reference = "partner-request@1"
    original = contracts[reference]
    recipients = tuple(dict.fromkeys((*original.recipients, *partners)))
    code_lists = dict(original.code_lists)
    code_lists["released-partners"] = tuple(
        dict.fromkeys((*code_lists["released-partners"], *partners))
    )
    contracts[reference] = replace(
        original,
        recipients=recipients,
        code_lists=code_lists,
    )
    return contracts


def _dispatch(
    factory: Callable[[], mssql_python.Connection],
    transport: ServiceBusTransport,
    config: ExchangeConfiguration,
    source: str,
    clock: ManualClock,
    holder: str,
    *,
    contracts: dict[str, ReleaseContract] | None = None,
    on_security_event: Callable[[str, str], None] | None = None,
) -> dispatcher.DispatchResult:
    return dispatcher.dispatch_pass(
        factory,
        transport,
        config.catalogue,
        zone="local",
        unit="boundary-gateway",
        holder=holder,
        writer=AuditWriter(clock),
        clock=clock,
        contracts=config.contracts if contracts is None else contracts,
        on_security_event=on_security_event,
        source=source,
    )


def _query(
    connection_factory: Callable[[], mssql_python.Connection],
    statement: str,
    *parameters: object,
) -> list[tuple[object, ...]]:
    connection = connection_factory()
    try:
        rows = connection.cursor().execute(statement, *parameters).fetchall()
        connection.rollback()
        return [tuple(row) for row in rows]
    finally:
        connection.close()


def _close(
    factory: Callable[[], mssql_python.Connection], message_id: str, clock: ManualClock
) -> None:
    connection = factory()
    try:
        outbox.close(connection, message_id, outcome="closed:test", now=clock.now())
    finally:
        connection.close()


def _assert_empty(
    transport: ServiceBusTransport,
    partner: str,
) -> None:
    messages = transport.receive(
        "l2c-partner-request",
        session_id=partner,
        max_messages=1,
        max_wait_seconds=1,
    )
    try:
        assert not messages
    finally:
        for message in messages:
            transport.complete(message)


def test_schema_refusal_blocks_only_its_session_and_closing_unblocks_it(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock],
    tmp_path: Path,
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock = exchange_case
    other_partner = new_partner()
    other_config = exchange_configuration(tmp_path / "other", partner=other_partner)
    contracts = _multi_recipient_contracts(config, other_partner)
    invalid = _insert_bypassing_producer(
        unit_sql_connections["workflow-host"],
        config,
        source,
        config.partner,
        clock,
        _message_data(
            config.partner,
            new_id(IdPrefix.REFERENCE),
            value="not-an-integer",
        ),
    )
    clock.advance(timedelta(seconds=1))
    following = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    clock.advance(timedelta(seconds=1))
    independent = _produce(
        unit_sql_connections["workflow-host"],
        other_config,
        source,
        clock,
    )
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    security_events: list[tuple[str, str]] = []
    holder = new_id(IdPrefix.CORRELATION)

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
        contracts=contracts,
        on_security_event=lambda event, code: security_events.append((event, code)),
    )

    assert result.refused == 1
    assert result.sent == 1
    assert security_events == [("exchange.refused", "refused:schema")]
    statuses = _query(
        sql_connections,
        "SELECT message_id, status, outcome FROM ops.outbox_entry WHERE message_id IN (?, ?, ?)",
        invalid["id"],
        following.message_id,
        independent.message_id,
    )
    assert {tuple(row) for row in statuses} == {
        (invalid["id"], "refused", "refused:schema"),
        (following.message_id, "pending", None),
        (independent.message_id, "sent", "sent"),
    }
    audit = _query(
        sql_connections,
        "SELECT event_type, outcome, zone, chain_id, actor FROM log.audit_record "
        "WHERE message_id = ? ORDER BY event_type",
        invalid["id"],
    )
    assert len(audit) == 1
    assert audit[0][0:4] == ("exchange.refused", "refused:schema", "local", "unit:boundary-gateway")
    assert audit[0][4] == '{"ref":"boundary-gateway","type":"workload"}'
    receive_own(
        cloud,
        "l2c-partner-request",
        message_ids=[independent.message_id],
        session_id=other_partner,
    )
    _assert_empty(cloud, config.partner)

    _close(unit_sql_connections["boundary-gateway"], invalid["id"], clock)
    unblocked = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
        contracts=contracts,
    )
    assert unblocked.sent == 1
    receive_own(
        cloud,
        "l2c-partner-request",
        message_ids=[following.message_id],
        session_id=config.partner,
    )


def test_release_refusals_cover_references_recipients_and_values(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock],
    tmp_path: Path,
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock = exchange_case
    other_partners = (new_partner(), new_partner())
    partner_b, partner_c = other_partners
    partner_configs = {
        partner: exchange_configuration(tmp_path / partner, partner=partner)
        for partner in (config.partner, partner_b, partner_c)
    }
    contracts = _multi_recipient_contracts(config, partner_b, partner_c)
    references: dict[str, str] = {}
    for partner, partner_config in partner_configs.items():
        seed = _produce(
            unit_sql_connections["workflow-host"],
            partner_config,
            source,
            clock,
        )
        references[partner] = seed.envelope["data"]["requestRef"]
        _close(unit_sql_connections["boundary-gateway"], seed.message_id, clock)
        clock.advance(timedelta(seconds=1))

    mismatched_reference = _insert_bypassing_producer(
        unit_sql_connections["workflow-host"],
        config,
        source,
        config.partner,
        clock,
        _message_data(config.partner, references[partner_b]),
    )
    wrong_partner = _insert_bypassing_producer(
        unit_sql_connections["workflow-host"],
        config,
        source,
        partner_b,
        clock,
        _message_data(partner_c, references[partner_b]),
    )
    excessive_value = _insert_bypassing_producer(
        unit_sql_connections["workflow-host"],
        config,
        source,
        partner_c,
        clock,
        _message_data(partner_c, references[partner_c], value=101),
    )
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    security_events: list[tuple[str, str]] = []

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
        contracts=contracts,
        on_security_event=lambda event, code: security_events.append((event, code)),
    )

    expected = {
        mismatched_reference["id"]: "refused:release-reference",
        wrong_partner["id"]: "refused:release-recipient",
        excessive_value["id"]: "refused:release-value",
    }
    assert result.refused == 3
    assert result.sent == 0
    assert sorted(security_events) == sorted(
        ("release.refused", code) for code in expected.values()
    )
    for message_id, code in expected.items():
        rows = _query(
            sql_connections,
            "SELECT status, outcome FROM ops.outbox_entry WHERE message_id = ?",
            message_id,
        )
        assert rows == [("refused", code)]
        audit = _query(
            sql_connections,
            "SELECT event_type, outcome, zone, chain_id, actor FROM log.audit_record "
            "WHERE message_id = ? ORDER BY event_type",
            message_id,
        )
        assert {tuple(row[:4]) for row in audit} == {
            ("exchange.refused", code, "local", "unit:boundary-gateway"),
            ("release.refused", code, "local", "unit:boundary-gateway"),
        }
        assert all(row[4] == '{"ref":"boundary-gateway","type":"workload"}' for row in audit)
        _close(unit_sql_connections["boundary-gateway"], message_id, clock)
    for partner in (config.partner, partner_b, partner_c):
        _assert_empty(cloud, partner)


def test_missing_release_contract_is_refused(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock = exchange_case
    entry = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    events: list[tuple[str, str]] = []

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
        contracts={},
        on_security_event=lambda event, code: events.append((event, code)),
    )

    assert result.refused == 1
    assert events == [("release.refused", "refused:release-contract")]
    status = _query(
        sql_connections,
        "SELECT status, outcome FROM ops.outbox_entry WHERE message_id = ?",
        entry.message_id,
    )
    assert status == [("refused", "refused:release-contract")]
    audit = _query(
        sql_connections,
        "SELECT event_type FROM log.audit_record WHERE message_id = ? ORDER BY event_type",
        entry.message_id,
    )
    assert audit == [("exchange.refused",), ("release.refused",)]
    _close(unit_sql_connections["boundary-gateway"], entry.message_id, clock)
    _assert_empty(cloud, config.partner)


def test_dispatch_enforces_volume_limit_using_sent_entries(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock = exchange_case
    contracts = dict(config.contracts)
    reference = "partner-request@1"
    contracts[reference] = replace(contracts[reference], per_recipient_per_day=1)
    first = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    clock.advance(timedelta(seconds=1))
    second = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    events: list[tuple[str, str]] = []

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
        contracts=contracts,
        on_security_event=lambda event, code: events.append((event, code)),
    )

    assert result.sent == 1
    assert result.refused == 1
    assert events == [("release.refused", "refused:release-volume")]
    statuses = _query(
        sql_connections,
        "SELECT message_id, status, outcome FROM ops.outbox_entry WHERE message_id IN (?, ?)",
        first.message_id,
        second.message_id,
    )
    assert {tuple(row) for row in statuses} == {
        (first.message_id, "sent", "sent"),
        (second.message_id, "refused", "refused:release-volume"),
    }
    receive_own(
        cloud,
        "l2c-partner-request",
        message_ids=[first.message_id],
        session_id=config.partner,
    )
    _close(unit_sql_connections["boundary-gateway"], second.message_id, clock)


def test_valid_entry_is_checked_sent_and_replay_obeys_window_and_expiry(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock],
    tmp_path: Path,
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock = exchange_case
    partners = (config.partner, new_partner(), new_partner())
    partner_configs = {
        partner: exchange_configuration(tmp_path / partner, partner=partner) for partner in partners
    }
    contracts = _multi_recipient_contracts(config, *partners[1:])
    entries = []
    for index, partner in enumerate(partners):
        entry = _produce(
            unit_sql_connections["workflow-host"],
            partner_configs[partner],
            source,
            clock,
            expires_at=NOW + timedelta(days=1 if index == 2 else 7),
        )
        entries.append(entry)
        clock.advance(timedelta(seconds=1))
    recent, old, expires = entries
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    holder = new_id(IdPrefix.CORRELATION)

    first_pass = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
        contracts=contracts,
    )
    assert first_pass.sent == 3
    for partner, entry in zip(partners, entries, strict=True):
        receive_own(
            cloud,
            "l2c-partner-request",
            message_ids=[entry.message_id],
            session_id=partner,
        )

    connection = unit_sql_connections["boundary-gateway"]()
    try:
        connection.cursor().execute(
            "UPDATE ops.outbox_entry SET sent_at = ? WHERE message_id = ?",
            (NOW - timedelta(days=8)).isoformat(timespec="microseconds"),
            old.message_id,
        )
        connection.commit()
    finally:
        connection.close()
    clock.advance(timedelta(days=2))
    replayed = dispatcher.replay(
        unit_sql_connections["boundary-gateway"],
        message_ids=[entry.message_id for entry in entries],
        now=clock.now(),
    )
    assert replayed == 2

    second_pass = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
        contracts=contracts,
    )

    assert second_pass.sent == 1
    assert second_pass.expired == 1
    statuses = _query(
        sql_connections,
        "SELECT message_id, status FROM ops.outbox_entry WHERE message_id IN (?, ?, ?)",
        recent.message_id,
        old.message_id,
        expires.message_id,
    )
    assert {tuple(row) for row in statuses} == {
        (recent.message_id, "sent"),
        (old.message_id, "sent"),
        (expires.message_id, "expired"),
    }
    counts = _query(
        sql_connections,
        "SELECT message_id, event_type, COUNT(*) FROM log.audit_record "
        "WHERE message_id IN (?, ?, ?) AND event_type IN (N'exchange.sent', N'exchange.expired') "
        "GROUP BY message_id, event_type",
        recent.message_id,
        old.message_id,
        expires.message_id,
    )
    assert {tuple(row) for row in counts} == {
        (recent.message_id, "exchange.sent", 2),
        (old.message_id, "exchange.sent", 1),
        (expires.message_id, "exchange.sent", 1),
        (expires.message_id, "exchange.expired", 1),
    }
    for partner in partners:
        _assert_empty(cloud, partner)
