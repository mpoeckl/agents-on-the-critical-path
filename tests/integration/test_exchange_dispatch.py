"""Verify outbox dispatch, ordering and retries under sections 7.5 and 15.7."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, envelope, outbox
from critical_path.exchange.servicebus import ServiceBusTransport

from tests.integration.exchange_config_support import (
    ExchangeConfiguration,
    exchange_configuration,
)
from tests.integration.exchange_test_support import new_partner, new_source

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
) -> Iterator[tuple[ExchangeConfiguration, str, ManualClock, set[str]]]:
    config = exchange_configuration(tmp_path, partner=new_partner())
    source = new_source("local")
    clock = ManualClock(NOW)
    sources = {source}
    yield config, source, clock, sources
    admin = sql_connections()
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
            "SELECT message_id, source FROM ops.outbox_entry "
            "WHERE status IN (N'pending', N'refused')"
        )
        .fetchall()
    )
    admin.rollback()
    for message_id, row_source in rows:
        if row_source not in sources:
            continue
        connection = unit_sql_connections["boundary-gateway"]()
        try:
            outbox.close(connection, message_id, outcome="closed:test", now=clock.now())
        finally:
            connection.close()


def _record(partner: str, reference: str) -> dict[str, Any]:
    return {
        "request": {
            "requestRef": reference,
            "partner": partner,
            "code": "C-12",
            "quantity": 2,
            "dueDate": "2026-12-02",
        }
    }


def _produce(
    factory: Callable[[], mssql_python.Connection],
    config: ExchangeConfiguration,
    source: str,
    clock: ManualClock,
    *,
    partner: str | None = None,
    expires_at: datetime = EXPIRES,
) -> outbox.OutboxEntry:
    reference = new_id(IdPrefix.REFERENCE)
    recipient = partner or config.partner
    connection = factory()
    entry = outbox.produce(
        connection.cursor(),  # type: ignore[arg-type]
        catalogue=config.catalogue,
        contracts=config.contracts,
        message_type=PARTNER_TYPE,
        record=_record(recipient, reference),
        local_objects={reference: new_id(IdPrefix.ACTION)},
        source=source,
        correlation_id=new_id(IdPrefix.CORRELATION),
        now=clock.now(),
        expires_at=expires_at,
    )
    connection.commit()
    return entry


def _dispatch(
    factory: Callable[[], mssql_python.Connection],
    transport: ServiceBusTransport,
    config: ExchangeConfiguration,
    source: str,
    clock: ManualClock,
    holder: str,
    *,
    writer: AuditWriter | None = None,
) -> dispatcher.DispatchResult:
    return dispatcher.dispatch_pass(
        factory,
        transport,
        config.catalogue,
        zone="local",
        unit="boundary-gateway",
        holder=holder,
        writer=writer or AuditWriter(clock),
        clock=clock,
        contracts=config.contracts,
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
        return rows
    finally:
        connection.close()


def _receive(
    transport: ServiceBusTransport,
    entries: list[outbox.OutboxEntry],
    partner: str,
) -> list[Any]:
    messages = transport.receive(
        "l2c-partner-request",
        session_id=partner,
        max_messages=max(len(entries), 1),
        max_wait_seconds=5,
    )
    try:
        assert [message.message_id for message in messages] == [
            entry.message_id for entry in entries
        ]
        return [
            {
                "body": message.body,
                "message_id": message.message_id,
                "session_id": message.session_id,
                "correlation_id": message.correlation_id,
            }
            for message in messages
        ]
    finally:
        for message in messages:
            transport.complete(message)


def test_dispatch_sends_envelope_and_records_exchange_sent(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock, _ = exchange_case
    entry = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    holder = new_id(IdPrefix.CORRELATION)

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
    )

    assert result.sent == 1
    rows = _query(
        sql_connections,
        "SELECT status, sent_at, envelope FROM ops.outbox_entry WHERE message_id = ?",
        entry.message_id,
    )
    assert rows[0][0] == "sent"
    assert isinstance(rows[0][1], datetime)
    assert rows[0][2] == envelope.encode(entry.envelope).decode("utf-8")
    audit = _query(
        sql_connections,
        "SELECT event_type, zone, chain_id, message_id, correlation_id, actor, outcome "
        "FROM log.audit_record WHERE message_id = ?",
        entry.message_id,
    )
    assert len(audit) == 1
    assert tuple(audit[0][:5]) == (
        "exchange.sent",
        "local",
        "unit:boundary-gateway",
        entry.message_id,
        entry.envelope["correlationid"],
    )
    assert audit[0][5] == '{"ref":"boundary-gateway","type":"workload"}'
    assert audit[0][6] == "sent"
    received = _receive(cloud, [entry], config.partner)
    assert received == [
        {
            "body": envelope.encode(entry.envelope),
            "message_id": entry.message_id,
            "session_id": config.partner,
            "correlation_id": entry.envelope["correlationid"],
        }
    ]


def test_dispatch_sends_same_partner_requests_in_production_order(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
) -> None:
    config, source, clock, _ = exchange_case
    entries = []
    for _ in range(3):
        entries.append(_produce(unit_sql_connections["workflow-host"], config, source, clock))
        clock.advance(timedelta(seconds=1))
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
    )

    assert result.sent == 3
    _receive(cloud, entries, config.partner)


def test_expired_request_is_recorded_and_next_session_entry_is_sent(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock, _ = exchange_case
    expired = _produce(
        unit_sql_connections["workflow-host"],
        config,
        source,
        clock,
        expires_at=NOW + timedelta(seconds=1),
    )
    clock.advance(timedelta(seconds=1))
    following = _produce(
        unit_sql_connections["workflow-host"],
        config,
        source,
        clock,
        expires_at=NOW + timedelta(minutes=1),
    )
    clock.advance(timedelta(seconds=1))
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
    )

    assert result.expired == 1
    assert result.sent == 1
    rows = _query(
        sql_connections,
        "SELECT message_id, status, outcome FROM ops.outbox_entry WHERE message_id IN (?, ?)",
        expired.message_id,
        following.message_id,
    )
    assert {tuple(row) for row in rows} == {
        (expired.message_id, "expired", "expired"),
        (following.message_id, "sent", "sent"),
    }
    audit = _query(
        sql_connections,
        "SELECT event_type, message_id, outcome FROM log.audit_record "
        "WHERE message_id IN (?, ?) ORDER BY message_id",
        expired.message_id,
        following.message_id,
    )
    assert {tuple(row) for row in audit} == {
        ("exchange.expired", expired.message_id, "expired"),
        ("exchange.sent", following.message_id, "sent"),
    }
    _receive(cloud, [following], config.partner)


class _UnavailableTransport:
    def send(self, *args: object, **kwargs: object) -> None:
        del args, kwargs
        raise ContentFreeError("exchange-unavailable")


def test_link_loss_retries_in_order_and_reports_outbox_age(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    tmp_path: Path,
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config, source, clock, _ = exchange_case
    first = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    clock.advance(timedelta(seconds=1))
    other_partner = new_partner()
    config = exchange_configuration(
        tmp_path / "multiple-partners",
        partner=config.partner,
        more_partners=(other_partner,),
    )
    second = _produce(
        unit_sql_connections["workflow-host"],
        config,
        source,
        clock,
        partner=other_partner,
    )
    monkeypatch.setattr(dispatcher, "retry_delay_seconds", lambda attempt: 5.0)
    holder = new_id(IdPrefix.CORRELATION)

    failed = _dispatch(
        unit_sql_connections["boundary-gateway"],
        _UnavailableTransport(),  # type: ignore[arg-type]
        config,
        source,
        clock,
        holder,
    )

    assert failed.failed == 1
    assert failed.oldest_pending_seconds == 1.0
    rows = _query(
        sql_connections,
        "SELECT message_id, status, attempts, outcome, next_attempt_at "
        "FROM ops.outbox_entry WHERE message_id = ?",
        first.message_id,
    )
    assert rows[0][0:4] == [first.message_id, "pending", 1, "exchange-unavailable"]
    assert rows[0][4] == NOW + timedelta(seconds=6)
    other = _query(
        sql_connections,
        "SELECT status, attempts FROM ops.outbox_entry WHERE message_id = ?",
        second.message_id,
    )
    assert other == [["pending", 0]]

    clock.advance(timedelta(seconds=5))
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    retried = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        holder,
    )
    assert retried.sent == 2
    _receive(cloud, [first], config.partner)
    _receive(cloud, [second], other_partner)


class _CommitFailure:
    def __init__(self) -> None:
        self.fail_status_commit = True


class _CursorDouble:
    def __init__(self, cursor: Any, state: _CommitFailure) -> None:
        self._cursor = cursor
        self._state = state
        self._status_update = False

    def execute(self, sql: str, *parameters: object) -> Any:
        if "UPDATE ops.outbox_entry SET status" in sql:
            self._status_update = True
        self._cursor.execute(sql, *parameters)
        return self

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cursor, name)


class _ConnectionDouble:
    def __init__(self, connection: Any, state: _CommitFailure) -> None:
        self._connection = connection
        self._state = state
        self._cursor: _CursorDouble | None = None

    def cursor(self) -> _CursorDouble:
        self._cursor = _CursorDouble(self._connection.cursor(), self._state)
        return self._cursor

    def commit(self) -> None:
        if (
            self._state.fail_status_commit
            and self._cursor is not None
            and self._cursor._status_update
        ):
            self._state.fail_status_commit = False
            raise RuntimeError("simulated commit failure")
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()


def test_crash_after_send_retries_with_same_message_id(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock, _ = exchange_case
    entry = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    state = _CommitFailure()

    def factory() -> _ConnectionDouble:
        return _ConnectionDouble(unit_sql_connections["boundary-gateway"](), state)

    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    holder = new_id(IdPrefix.CORRELATION)

    with pytest.raises(RuntimeError, match="simulated commit failure"):
        _dispatch(factory, local, config, source, clock, holder)  # type: ignore[arg-type]

    status = _query(
        sql_connections,
        "SELECT status FROM ops.outbox_entry WHERE message_id = ?",
        entry.message_id,
    )
    assert status == [["pending"]]
    retried = _dispatch(factory, local, config, source, clock, holder)  # type: ignore[arg-type]
    assert retried.sent == 1
    _receive(cloud, [entry], config.partner)
    assert not cloud.receive(
        "l2c-partner-request",
        session_id=config.partner,
        max_wait_seconds=1,
    )


def test_dispatch_lease_is_exclusive_until_released(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    config, source, clock, _ = exchange_case
    first_holder = new_id(IdPrefix.CORRELATION)
    second_holder = new_id(IdPrefix.CORRELATION)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        first_holder,
    )
    entry = _produce(unit_sql_connections["workflow-host"], config, source, clock)

    blocked = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        second_holder,
    )
    assert blocked == dispatcher.DispatchResult(0, 0, 0, 0, None)
    dispatcher.release_lease(unit_sql_connections["boundary-gateway"], first_holder)
    sent = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        second_holder,
    )
    assert sent.sent == 1
    _receive(cloud, [entry], config.partner)


def test_dispatch_filters_entries_from_other_sources(
    exchange_case: tuple[ExchangeConfiguration, str, ManualClock, set[str]],
    tmp_path: Path,
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
) -> None:
    config, source, clock, sources = exchange_case
    other_source = new_source("local")
    sources.add(other_source)
    other_config = exchange_configuration(tmp_path / "other", partner=new_partner())
    other = _produce(
        unit_sql_connections["workflow-host"],
        other_config,
        other_source,
        clock,
    )
    own = _produce(unit_sql_connections["workflow-host"], config, source, clock)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")

    result = _dispatch(
        unit_sql_connections["boundary-gateway"],
        local,
        config,
        source,
        clock,
        new_id(IdPrefix.CORRELATION),
    )

    assert result.sent == 1
    status = _query(
        unit_sql_connections["boundary-gateway"],
        "SELECT message_id, status FROM ops.outbox_entry "
        "WHERE message_id IN (?, ?) ORDER BY message_id",
        other.message_id,
        own.message_id,
    )
    assert {tuple(row) for row in status} == {
        (other.message_id, "pending"),
        (own.message_id, "sent"),
    }
    _receive(cloud, [own], config.partner)
