"""Verify notification delivery and cloud rights under sections 7.8, 9.3 and 15.5."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from fastapi.testclient import TestClient
from notification_service import app as notification_app
from notification_service import channels
from notification_service.channels import LogChannel, Notification
from notification_service.delivery import deliver_next

pytestmark = pytest.mark.integration
Factory = Callable[[], Any]
BASE = "https://notifications.example.test"


@dataclass
class RecordingChannel:
    """Record only test notifications, or simulate an unavailable channel."""

    failing: bool = False
    sent: list[Notification] = field(default_factory=list)

    def send(self, notification: Notification) -> None:
        if self.failing:
            raise ContentFreeError("channel-unavailable")
        self.sent.append(notification)


@pytest.fixture
def request_row(
    cloud_sql_connections: dict[str, Factory],
) -> Iterator[tuple[str, str, ManualClock]]:
    """Insert through the relay identity and leave every request terminal."""
    message_id, decision_id = f"msg-{uuid4()}", f"dec-{uuid4()}"
    clock = ManualClock(datetime.now(UTC))
    connection = cloud_sql_connections["exchange-relay"]()
    try:
        connection.cursor().execute(
            "INSERT INTO xs.notification_request "
            "(message_id, recipient, decision_id, deadline, expires_at, status, attempts, "
            "next_attempt_at, received_at) VALUES (?, ?, ?, CAST(? AS datetimeoffset), "
            "CAST(? AS datetimeoffset), N'pending', 0, CAST(? AS datetimeoffset), "
            "CAST(? AS datetimeoffset))",
            message_id,
            "approver",
            decision_id,
            (clock.now() + timedelta(hours=1)).isoformat(),
            (clock.now() + timedelta(hours=1)).isoformat(),
            clock.now().isoformat(),
            clock.now().isoformat(),
        )
        connection.commit()
    finally:
        connection.close()
    try:
        yield message_id, decision_id, clock
    finally:
        connection = cloud_sql_connections["notification-service"]()
        try:
            connection.cursor().execute(
                "UPDATE xs.notification_request SET status = N'failed' "
                "WHERE message_id = ? AND status = N'pending'",
                message_id,
            )
            connection.commit()
        finally:
            connection.close()


def _read(factory: Factory, message_id: str) -> tuple[Any, ...]:
    connection = factory()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT status, attempts, next_attempt_at, delivered_at "
                "FROM xs.notification_request WHERE message_id = ?",
                message_id,
            )
            .fetchone()
        )
        assert row is not None
        return tuple(row)
    finally:
        connection.close()


def test_delivered_once(
    cloud_sql_connections: dict[str, Factory], request_row: tuple[str, str, ManualClock]
) -> None:
    """Deliver once with the locally composed link and commit before sending."""
    message_id, decision_id, clock = request_row
    factory = cloud_sql_connections["notification-service"]
    channel = RecordingChannel()

    class ReentrantChannel:
        def send(self, notification: Notification) -> None:
            # Another worker must not send this still-pending request.
            assert (
                deliver_next(
                    connection_factory=factory,
                    channel=channel,
                    clock=clock,
                    link_base=BASE,
                    message_ids=[message_id],
                )
                is None
            )
            channel.send(notification)

    assert (
        deliver_next(
            connection_factory=factory,
            channel=ReentrantChannel(),
            clock=clock,
            link_base=BASE + "/",
            message_ids=[message_id],
        )
        == "delivered"
    )
    assert len(channel.sent) == 1
    notification = channel.sent[0]
    assert notification.link == f"{BASE}/decisions/{decision_id}"
    assert notification.recipient == "approver"
    assert notification.message_id == message_id
    assert notification.deadline == clock.now() + timedelta(hours=1)
    assert _read(factory, message_id) == ("delivered", 0, clock.now(), clock.now())
    assert (
        deliver_next(
            connection_factory=factory,
            channel=channel,
            clock=clock,
            link_base=BASE,
            message_ids=[message_id],
        )
        is None
    )
    assert len(channel.sent) == 1


def test_expired(
    cloud_sql_connections: dict[str, Factory], request_row: tuple[str, str, ManualClock]
) -> None:
    """Expiry at the current instant is final and never sent."""
    message_id, _, clock = request_row
    clock.advance(timedelta(hours=1))
    channel = RecordingChannel()
    factory = cloud_sql_connections["notification-service"]
    assert (
        deliver_next(
            connection_factory=factory,
            channel=channel,
            clock=clock,
            link_base=BASE,
            message_ids=[message_id],
        )
        == "expired"
    )
    assert not channel.sent
    assert _read(factory, message_id)[0] == "expired"


def test_retry_limit(
    cloud_sql_connections: dict[str, Factory], request_row: tuple[str, str, ManualClock]
) -> None:
    """Five failed sends exhaust retries, with no attempt before the next due time."""
    message_id, _, clock = request_row
    factory = cloud_sql_connections["notification-service"]
    for attempt in range(1, 6):
        assert deliver_next(
            connection_factory=factory,
            channel=RecordingChannel(failing=True),
            clock=clock,
            link_base=BASE,
            message_ids=[message_id],
        ) == ("failed" if attempt == 5 else "waiting")
        status, attempts, due, delivered = _read(factory, message_id)
        assert status == ("failed" if attempt == 5 else "pending")
        assert attempts == attempt
        assert due == clock.now() + timedelta(seconds=60)
        assert delivered is None
        assert (
            deliver_next(
                connection_factory=factory,
                channel=RecordingChannel(),
                clock=clock,
                link_base=BASE,
                message_ids=[message_id],
            )
            is None
        )
        clock.advance(timedelta(seconds=60))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE xs.notification_request SET message_id = message_id WHERE message_id = ?",
        "UPDATE xs.notification_request SET recipient = recipient WHERE message_id = ?",
        "UPDATE xs.notification_request SET decision_id = decision_id WHERE message_id = ?",
        "UPDATE xs.notification_request SET deadline = deadline WHERE message_id = ?",
        "UPDATE xs.notification_request SET expires_at = expires_at WHERE message_id = ?",
        "UPDATE xs.notification_request SET received_at = received_at WHERE message_id = ?",
        "DELETE FROM xs.notification_request WHERE message_id = ?",
        "INSERT INTO xs.notification_request SELECT * FROM xs.notification_request "
        "WHERE message_id = ? AND 1 = 0",
    ],
)
def test_delivery_rights(
    cloud_sql_connections: dict[str, Factory],
    request_row: tuple[str, str, ManualClock],
    statement: str,
) -> None:
    """The notification identity cannot rewrite routing/content, insert or delete (9.3)."""
    connection = cloud_sql_connections["notification-service"]()
    try:
        with pytest.raises(mssql_python.Error):
            connection.cursor().execute(statement, request_row[0])
        connection.rollback()
    finally:
        connection.close()


def test_migration_is_idempotent(cloud_admin_sql_connections: Factory) -> None:
    """Reapplying the column grant leaves the same restricted rights (section 9.3)."""
    connection = cloud_admin_sql_connections()
    try:
        path = Path(__file__).resolve().parents[2] / "db/cloud/0004_notification_delivery.sql"
        script = path.read_text().split("\nGO")[0]
        connection.cursor().execute(script)
        connection.commit()
        connection.cursor().execute(script)
        connection.commit()
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("NOTIFICATION_CHANNEL", "graph"),
        ("NOTIFICATION_LINK_BASE", "http://notifications.example.test"),
        ("NOTIFICATION_LINK_BASE", BASE + "?private=value"),
        ("NOTIFICATION_LINK_BASE", BASE + "#private"),
        ("NOTIFICATION_LINK_BASE", "https://person@notifications.example.test"),
        ("NOTIFICATION_LINK_BASE", BASE + "\n"),
        ("DELIVERY_INTERVAL_SECONDS", "0"),
        ("DELIVERY_INTERVAL_SECONDS", "nan"),
        ("DELIVERY_INTERVAL_SECONDS", "inf"),
        ("DATABASE_CONNECTION_STRING", ""),
    ],
)
def test_invalid_settings_are_not_ready(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    """Unsupported channels and invalid settings fail closed without starting work."""
    for setting in notification_app._SETTINGS:
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "not-used")
    monkeypatch.setenv("NOTIFICATION_LINK_BASE", BASE)
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(notification_app, "_database_ready", lambda: True)
    with TestClient(notification_app.create()) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        assert client.app.state.settings is None


def test_without_settings_starts_no_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unconfigured service remains health-only, as in the other worker skeletons."""
    for setting in notification_app._SETTINGS:
        monkeypatch.delenv(setting, raising=False)

    def unexpected_connection() -> None:
        pytest.fail("Unconfigured worker attempted database access")

    monkeypatch.setattr(notification_app, "_database_connection", unexpected_connection)
    with TestClient(notification_app.create()) as client:
        assert client.get("/readyz").status_code == 200
        assert client.app.state.settings is None


def test_configured_worker_drains_and_checks_database(
    monkeypatch: pytest.MonkeyPatch, cloud_sql_connections: dict[str, Factory]
) -> None:
    """A configured worker drains one pass and database unavailability fails readiness."""
    from threading import Event

    for setting in notification_app._SETTINGS:
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "not-used")
    monkeypatch.setenv("NOTIFICATION_LINK_BASE", BASE)
    monkeypatch.setenv("DELIVERY_INTERVAL_SECONDS", "60")
    monkeypatch.setattr(
        notification_app, "_database_connection", cloud_sql_connections["notification-service"]
    )
    drained = Event()
    outcomes = iter(["delivered", "expired", "waiting", "failed", None])
    calls = []

    def deliver(**kwargs: object) -> str | None:
        calls.append(kwargs)
        outcome = next(outcomes)
        if outcome is None:
            drained.set()
        return outcome

    monkeypatch.setattr(notification_app, "deliver_next", deliver)
    with TestClient(notification_app.create()) as client:
        assert drained.wait(timeout=5)
        assert len(calls) == 5
        assert all(call["link_base"] == BASE for call in calls)
        assert client.get("/readyz").status_code == 200
        monkeypatch.setattr(notification_app, "_database_ready", lambda: False)

        # Readiness holds the original check, which resolves this factory on each call.
        def unavailable() -> None:
            raise ContentFreeError("database-unavailable")

        monkeypatch.setattr(notification_app, "_database_connection", unavailable)
        assert client.get("/readyz").status_code == 503


def test_log_channel_uses_configured_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The log delivery effect reaches telemetry without URL or recipient values (6.7)."""
    records: list[dict[str, object]] = []

    class Logger:
        def emit(self, **fields: object) -> None:
            records.append(fields)

    monkeypatch.setattr(channels._logs, "get_logger", lambda _: Logger())
    LogChannel().send(
        Notification(
            "msg-test",
            "private-recipient",
            "dec-test",
            datetime.now(UTC),
            BASE + "/decisions/dec-test",
        )
    )
    assert len(records) == 1
    assert records[0]["body"] == "cp.event"
    assert records[0]["attributes"] == {
        "cp.message_id": "msg-test",
        "cp.decision_id": "dec-test",
    }
