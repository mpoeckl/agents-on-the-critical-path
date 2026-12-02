"""Exercise the cloud relay across the zone boundary under sections 7.5 to 7.10."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from azure.servicebus.exceptions import OperationTimeoutError, SessionCannotBeLockedError
from critical_path.core.canonical import canonical_json, digest
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, envelope, inbox, outbox
from critical_path.exchange.receiver import ReceiveResult, receive_pass
from critical_path.exchange.servicebus import ServiceBusTransport
from exchange_relay import app as relay_app
from exchange_relay.apply import apply_next_entry
from fastapi.testclient import TestClient

from tests.integration.exchange_config_support import ExchangeConfiguration, exchange_configuration
from tests.integration.exchange_test_support import drain_queue, new_partner, new_source

pytestmark = pytest.mark.integration
REQUEST = "org.example.exchange.partner-request.v1"
NOTIFICATION = "org.example.exchange.notification-request.v1"
CANDIDATE = "org.example.exchange.candidate-event.v1"
REQUEST_QUEUE = "l2c-partner-request"
NOTIFICATION_QUEUE = "l2c-notification-request"
CANDIDATE_QUEUE = "c2l-candidate-event"
Factory = Callable[[], mssql_python.Connection]
Connections = dict[str, Factory]


@dataclass
class RelayCase:
    config: ExchangeConfiguration
    local_source: str
    cloud_source: str
    clock: ManualClock
    holder: str
    local: ServiceBusTransport
    cloud: ServiceBusTransport
    queues: dict[tuple[str, str | None], set[str]] = field(default_factory=dict)

    def track(self, queue: str, message_id: str, session: str | None = None) -> None:
        self.queues.setdefault((queue, session), set()).add(message_id)


def _cleanup_queue(connection_string: str, queue: str, session: str | None, ids: set[str]) -> None:
    with ServiceBusClient.from_connection_string(connection_string) as client:
        for subqueue in (None, ServiceBusSubQueue.DEAD_LETTER):
            try:
                with client.get_queue_receiver(
                    queue,
                    session_id=session if subqueue is None else None,
                    sub_queue=subqueue,
                    max_wait_time=1,
                ) as receiver:
                    while messages := receiver.receive_messages(
                        max_message_count=100, max_wait_time=1
                    ):
                        own = False
                        for message in messages:
                            if str(message.message_id) in ids:
                                receiver.complete_message(message)
                                own = True
                            else:
                                receiver.abandon_message(message)
                        if not own:
                            break
            except (OperationTimeoutError, SessionCannotBeLockedError):
                pass


@pytest.fixture
def relay_case(
    tmp_path: Path,
    inner_loop_settings: dict[str, str],
    exchange_transport: Callable[[str], ServiceBusTransport],
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    sql_connections: Factory,
    cloud_admin_sql_connections: Factory,
) -> Iterator[RelayCase]:
    """Isolate messages and remove only this test's artefacts and leases."""
    case = RelayCase(
        exchange_configuration(tmp_path, partner=new_partner()),
        new_source("local"),
        new_source("cloud"),
        ManualClock(datetime.now(UTC).replace(microsecond=0)),
        new_id(IdPrefix.CORRELATION),
        exchange_transport("local"),
        exchange_transport("cloud"),
    )
    try:
        yield case
    finally:
        now = case.clock.now() + timedelta(days=1)
        with ExitStack() as cleanup:
            cleanup.callback(_cleanup_effects, cloud_admin_sql_connections, case)
            cleanup.callback(_finish_inbox, cloud_sql_connections["exchange-relay"], case, now)
            cleanup.callback(
                _finish_outbox,
                sql_connections,
                unit_sql_connections["boundary-gateway"],
                case.local_source,
                now,
            )
            cleanup.callback(
                _finish_outbox,
                cloud_admin_sql_connections,
                cloud_sql_connections["exchange-relay"],
                case.cloud_source,
                now,
            )
            cleanup.callback(_release_inbox_lease, cloud_admin_sql_connections, case)
            cleanup.callback(
                dispatcher.release_lease, unit_sql_connections["boundary-gateway"], case.holder
            )
            cleanup.callback(
                dispatcher.release_lease, cloud_sql_connections["exchange-relay"], case.holder
            )
            for (queue, session), ids in case.queues.items():
                cleanup.callback(
                    _cleanup_queue, inner_loop_settings["servicebus"], queue, session, ids
                )
            cleanup.callback(case.local.close)
            cleanup.callback(case.cloud.close)


def _cleanup_effects(factory: Factory, case: RelayCase) -> None:
    connection = factory()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "EXEC sys.sp_set_session_context @key=N'partner', @value=?", case.config.partner
        )
        cursor.execute(
            "DELETE FROM xs.partner_request WHERE partner = ? AND message_id IN "
            "(SELECT message_id FROM ops.inbox_entry WHERE source = ?)",
            case.config.partner,
            case.local_source,
        )
        cursor.execute(
            "DELETE FROM xs.notification_request WHERE message_id IN "
            "(SELECT message_id FROM ops.inbox_entry WHERE source = ?)",
            case.local_source,
        )
        connection.commit()
    finally:
        connection.close()


def _release_inbox_lease(factory: Factory, case: RelayCase) -> None:
    connection = factory()
    try:
        connection.cursor().execute("DELETE FROM ops.inbox_lease WHERE holder = ?", case.holder)
        connection.commit()
    finally:
        connection.close()


def _finish_outbox(admin: Factory, factory: Factory, source: str, now: datetime) -> None:
    for row in _rows(
        admin,
        "SELECT message_id FROM ops.outbox_entry WHERE source = ? "
        "AND status IN (N'pending', N'refused')",
        source,
    ):
        connection = factory()
        try:
            outbox.close(connection, row[0], outcome="closed:test", now=now)
        finally:
            connection.close()


def _finish_inbox(factory: Factory, case: RelayCase, now: datetime) -> None:
    connection = factory()
    try:
        while entry := inbox.claim(
            connection, holder=case.holder, source=case.local_source, now=now
        ):
            inbox.complete(connection.cursor(), entry, status="rejected", now=now)
            connection.commit()
    finally:
        connection.close()


def _rows(factory: Factory, sql: str, *parameters: object) -> list:
    connection = factory()
    try:
        return connection.cursor().execute(sql, *parameters).fetchall()
    finally:
        connection.close()


def _produce(
    case: RelayCase,
    factory: Factory,
    *,
    notification: bool = False,
    seconds: int = 3600,
    with_key: bool = True,
) -> outbox.OutboxEntry:
    now = case.clock.now()
    reference = new_id(IdPrefix.DECISION if notification else IdPrefix.REFERENCE)
    if notification:
        record = {
            "decision": {
                "notificationRecipient": "notification-service",
                "approverRole": "HelloApprover",
                "decisionId": reference,
                "deadline": utc_timestamp(now + timedelta(days=1)),
            }
        }
    else:
        record = {
            "request": {
                "requestRef": reference,
                "partner": case.config.partner,
                "code": "C-12",
                "quantity": 2,
                "dueDate": (now + timedelta(days=1)).date().isoformat(),
            }
        }
    connection = factory()
    try:
        entry = outbox.produce(
            connection.cursor(),  # type: ignore[arg-type]
            catalogue=case.config.catalogue,
            contracts=case.config.contracts,
            message_type=NOTIFICATION if notification else REQUEST,
            record=record,
            local_objects={reference: reference if notification else new_id(IdPrefix.ACTION)},
            source=case.local_source,
            correlation_id=new_id(IdPrefix.CORRELATION),
            now=now,
            idempotency_key=(new_id(IdPrefix.ACTION) if not notification and with_key else None),
            expires_at=now + timedelta(seconds=seconds),
        )
        connection.commit()
    finally:
        connection.close()
    case.track(
        NOTIFICATION_QUEUE if notification else REQUEST_QUEUE, entry.message_id, entry.session_id
    )
    return entry


def _dispatch(case: RelayCase, factory: Factory, *, cloud: bool = False) -> None:
    result = dispatcher.dispatch_pass(
        factory,
        case.cloud if cloud else case.local,
        case.config.catalogue,
        zone="cloud" if cloud else "local",
        unit="exchange-relay" if cloud else "boundary-gateway",
        holder=case.holder,
        writer=AuditWriter(case.clock),
        clock=case.clock,
        contracts=None if cloud else case.config.contracts,
        source=case.cloud_source if cloud else case.local_source,
    )
    assert result.sent == 1
    assert (result.expired, result.refused, result.failed) == (0, 0, 0)


def _receive(case: RelayCase, factory: Factory, queue: str, session: str | None) -> ReceiveResult:
    return receive_pass(
        factory,
        case.cloud,
        case.config.catalogue,
        zone="cloud",
        unit="exchange-relay",
        queue=queue,
        writer=AuditWriter(case.clock),
        clock=case.clock,
        session_id=session,
    )


def _apply(case: RelayCase, factory: Factory) -> str | None:
    return apply_next_entry(
        connection_factory=factory,  # type: ignore[arg-type]
        writer=AuditWriter(case.clock),
        catalogue=case.config.catalogue,
        clock=case.clock,
        holder=case.holder,
        source=case.local_source,
    )


def test_request_receipt_apply_partition_and_duplicate(
    relay_case: RelayCase,
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    cloud_unit_logins: dict[str, tuple[str, str]],
) -> None:
    case = relay_case
    entry = _produce(case, unit_sql_connections["workflow-host"])
    _dispatch(case, unit_sql_connections["boundary-gateway"])
    relay = cloud_sql_connections["exchange-relay"]
    assert _receive(case, relay, REQUEST_QUEUE, case.config.partner) == ReceiveResult(1, 0, 0, 0)
    rows = _rows(
        cloud_admin_sql_connections,
        "SELECT received_by, status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        case.local_source,
        entry.message_id,
    )
    assert rows == [[cloud_unit_logins["exchange-relay"][0], "received"]]
    audit = _rows(
        cloud_admin_sql_connections,
        "SELECT zone, chain_id, evidence, outcome FROM log.audit_record "
        "WHERE message_id = ? AND event_type = N'exchange.received'",
        entry.message_id,
    )
    assert len(audit) == 1
    assert tuple(audit[0][:2]) == ("cloud", "unit:exchange-relay")
    evidence_hash = json.loads(audit[0][2])[0]
    stored = _rows(
        cloud_admin_sql_connections,
        "SELECT salt, kind, data_class, content FROM log.evidence_item WHERE hash = ?",
        evidence_hash,
    )
    assert len(stored) == 1
    salt, kind, data_class, content = stored[0]
    assert json.loads(content) == entry.envelope
    assert digest(bytes(salt) + canonical_json(json.loads(content))) == evidence_hash
    assert (kind, data_class) == ("exchange-message", "DC2")
    assert _apply(case, relay) == "applied"
    partner = cloud_sql_connections["partner-exchange"]()
    try:
        for partition, expected in ((case.config.partner, 1), (new_partner(), 0), (None, 0)):
            partner.cursor().execute(
                "EXEC sys.sp_set_session_context @key=N'partner', @value=?", partition
            )
            rows = (
                partner.cursor()
                .execute(
                    "SELECT request_ref, state, value FROM xs.partner_request WHERE message_id = ?",
                    entry.message_id,
                )
                .fetchall()
            )
            assert len(rows) == expected
            if expected:
                assert tuple(rows[0]) == (entry.envelope["data"]["requestRef"], "Requested", 2)
    finally:
        partner.close()

    duplicate_id = f"resubmitted-{uuid4().hex}"
    case.track(REQUEST_QUEUE, duplicate_id, case.config.partner)
    case.local.send(
        REQUEST_QUEUE,
        message_id=duplicate_id,
        body=envelope.encode(entry.envelope),
        session_id=case.config.partner,
        correlation_id=entry.envelope["correlationid"],
    )
    assert _receive(case, relay, REQUEST_QUEUE, case.config.partner) == ReceiveResult(0, 1, 0, 0)
    assert _apply(case, relay) is None
    assert (
        _rows(
            cloud_admin_sql_connections,
            "SELECT COUNT(*) FROM log.audit_record WHERE message_id = ? "
            "AND event_type = N'exchange.duplicate'",
            entry.message_id,
        )[0][0]
        == 1
    )
    assert (
        _rows(
            relay,
            "SELECT COUNT(*) FROM xs.partner_request WHERE message_id = ?",
            entry.message_id,
        )[0][0]
        == 1
    )
    _cleanup_effects(cloud_admin_sql_connections, case)
    assert (
        _rows(
            relay,
            "SELECT COUNT(*) FROM xs.partner_request WHERE message_id = ?",
            entry.message_id,
        )[0][0]
        == 0
    )


@pytest.mark.parametrize(
    ("expire_before_receive", "with_key"), [(True, True), (False, True), (False, False)]
)
def test_request_expiry_after_dispatch(
    relay_case: RelayCase,
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    expire_before_receive: bool,
    with_key: bool,
) -> None:
    case = relay_case
    entry = _produce(case, unit_sql_connections["workflow-host"], seconds=60, with_key=with_key)
    _dispatch(case, unit_sql_connections["boundary-gateway"])
    relay = cloud_sql_connections["exchange-relay"]
    if not expire_before_receive:
        assert _receive(case, relay, REQUEST_QUEUE, case.config.partner) == ReceiveResult(
            1, 0, 0, 0
        )
    case.clock.advance(timedelta(seconds=61))
    if expire_before_receive:
        assert _receive(case, relay, REQUEST_QUEUE, case.config.partner) == ReceiveResult(
            0, 0, 0, 1
        )
    else:
        assert _apply(case, relay) == "rejected"
    rows = _rows(
        cloud_admin_sql_connections,
        "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        case.local_source,
        entry.message_id,
    )
    assert rows == ([] if expire_before_receive else [["rejected"]])
    assert (
        _rows(
            relay, "SELECT COUNT(*) FROM xs.partner_request WHERE message_id = ?", entry.message_id
        )[0][0]
        == 0
    )
    assert _rows(
        cloud_admin_sql_connections,
        "SELECT outcome FROM log.audit_record WHERE message_id = ? "
        "AND event_type = N'exchange.expired'",
        entry.message_id,
    ) == [["expired"]]


def test_notification_is_applied_pending(
    relay_case: RelayCase,
    inner_loop_settings: dict[str, str],
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
) -> None:
    case = relay_case
    drain_queue(inner_loop_settings["servicebus"], NOTIFICATION_QUEUE)
    entry = _produce(case, unit_sql_connections["decision-service"], notification=True)
    _dispatch(case, unit_sql_connections["boundary-gateway"])
    relay = cloud_sql_connections["exchange-relay"]
    assert _receive(case, relay, NOTIFICATION_QUEUE, None) == ReceiveResult(1, 0, 0, 0)
    assert _apply(case, relay) == "applied"
    assert _rows(
        cloud_admin_sql_connections,
        "SELECT recipient, decision_id, status, attempts FROM xs.notification_request "
        "WHERE message_id = ?",
        entry.message_id,
    ) == [["HelloApprover", entry.envelope["data"]["decisionId"], "pending", 0]]
    _cleanup_effects(cloud_admin_sql_connections, case)
    assert (
        _rows(
            cloud_admin_sql_connections,
            "SELECT COUNT(*) FROM xs.notification_request WHERE message_id = ?",
            entry.message_id,
        )[0][0]
        == 0
    )


def test_apply_uses_one_instant_during_processing(
    relay_case: RelayCase,
    inner_loop_settings: dict[str, str],
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
) -> None:
    case = relay_case
    drain_queue(inner_loop_settings["servicebus"], NOTIFICATION_QUEUE)
    entry = _produce(case, unit_sql_connections["decision-service"], notification=True, seconds=60)
    _dispatch(case, unit_sql_connections["boundary-gateway"])
    relay = cloud_sql_connections["exchange-relay"]
    assert _receive(case, relay, NOTIFICATION_QUEUE, None) == ReceiveResult(1, 0, 0, 0)
    applied_at = case.clock.now()
    advanced = False

    class AdvancingCursor:
        def __init__(self, cursor: Any) -> None:
            self.cursor = cursor

        def execute(self, sql: str, *parameters: object) -> Any:
            nonlocal advanced
            if "INSERT INTO xs.notification_request" in sql:
                case.clock.advance(timedelta(seconds=61))
                advanced = True
            return self.cursor.execute(sql, *parameters)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.cursor, name)

    class AdvancingConnection:
        def __init__(self) -> None:
            self.connection = relay()

        def cursor(self) -> AdvancingCursor:
            return AdvancingCursor(self.connection.cursor())

        def __getattr__(self, name: str) -> Any:
            return getattr(self.connection, name)

    assert _apply(case, AdvancingConnection) == "applied"  # type: ignore[arg-type]
    assert advanced
    rows = _rows(
        cloud_admin_sql_connections,
        "SELECT notification.received_at, notification.next_attempt_at, entry.updated_at "
        "FROM xs.notification_request AS notification JOIN ops.inbox_entry AS entry "
        "ON entry.message_id = notification.message_id WHERE entry.source = ? "
        "AND entry.message_id = ?",
        case.local_source,
        entry.message_id,
    )
    assert len(rows) == 1
    assert tuple(rows[0]) == (applied_at, applied_at, applied_at)


def test_cloud_outbox_dispatches_candidate_to_local(
    relay_case: RelayCase,
    inner_loop_settings: dict[str, str],
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
) -> None:
    case = relay_case
    drain_queue(inner_loop_settings["servicebus"], CANDIDATE_QUEUE)
    workflow = cloud_sql_connections["workflow-host"]()
    try:
        entry = outbox.enqueue(
            workflow.cursor(),  # type: ignore[arg-type]
            catalogue=case.config.catalogue,
            message_type=CANDIDATE,
            data={
                "references": [new_id(IdPrefix.REFERENCE)],
                "sender": case.config.partner,
                "reportedAt": utc_timestamp(case.clock.now()),
            },
            source=case.cloud_source,
            correlation_id=new_id(IdPrefix.CORRELATION),
            now=case.clock.now(),
        )
        workflow.commit()
    finally:
        workflow.close()
    case.track(CANDIDATE_QUEUE, entry.message_id)
    _dispatch(case, cloud_sql_connections["exchange-relay"], cloud=True)
    assert _rows(
        cloud_admin_sql_connections,
        "SELECT status FROM ops.outbox_entry WHERE message_id = ?",
        entry.message_id,
    ) == [["sent"]]
    assert _rows(
        cloud_admin_sql_connections,
        "SELECT zone, chain_id, outcome FROM log.audit_record "
        "WHERE message_id = ? AND event_type = N'exchange.sent'",
        entry.message_id,
    ) == [["cloud", "unit:exchange-relay", "sent"]]
    messages = case.local.receive(CANDIDATE_QUEUE, max_wait_seconds=5)
    try:
        assert len(messages) == 1
        assert messages[0].message_id == entry.message_id
        assert messages[0].body == envelope.encode(entry.envelope)
        assert messages[0].correlation_id == entry.envelope["correlationid"]
    finally:
        for message in messages:
            if message.message_id == entry.message_id:
                case.local.complete(message)
            else:
                case.local.abandon(message)


def test_create_without_settings_is_health_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in relay_app._SETTINGS:
        monkeypatch.delenv(name, raising=False)

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("A health-only relay must not start workers or read local settings")

    monkeypatch.setattr(relay_app, "transport_from_environment", unexpected)
    monkeypatch.setattr(relay_app, "_database_connection", unexpected)
    monkeypatch.setattr(relay_app, "load_message_types", unexpected)
    monkeypatch.setattr(relay_app, "_receive_loop", unexpected)
    monkeypatch.setattr(relay_app, "_apply_loop", unexpected)
    monkeypatch.setattr(relay_app, "_dispatch_loop", unexpected)
    app = relay_app.create()
    assert app.state.settings is None
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200
