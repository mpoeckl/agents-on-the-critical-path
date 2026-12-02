"""Bind section 11.1 channel qualification checks to the real log adapter."""

import importlib.util
import logging
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from types import ModuleType

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from notification_service.channels import LogChannel, Notification
from notification_service.delivery import deliver_next

ROOT = Path(__file__).resolve().parents[3]


def _load_template(name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "templates/notification-channel" / filename
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


template = _load_template("notification_channel_template_tests", "test_notification_channel.py")
implementation = _load_template("notification_channel_template", "channel.py")


class _Capture(logging.Handler):
    def __init__(self, payloads: list[dict[str, str]]) -> None:
        super().__init__()
        self.payloads = payloads

    def emit(self, record: logging.LogRecord) -> None:
        standard = logging.makeLogRecord({}).__dict__.keys()
        payload = {key: value for key, value in vars(record).items() if key not in standard}
        payload["text"] = record.getMessage()
        self.payloads.append(payload)


class _RequestStore:
    """Model only the worker's request SQL, retaining state between retries (15.7)."""

    def __init__(self, notification: Notification, now: datetime) -> None:
        self.notification = notification
        self.status = "pending"
        self.attempts = 0
        self.next_attempt_at = now
        self._row: tuple[object, ...] | None = None

    def cursor(self) -> "_RequestStore":
        return self

    def execute(self, statement: str, *parameters: object) -> "_RequestStore":
        self._row = None
        if "sys.sp_getapplock" in statement:
            self._row = (0,)
        elif statement.startswith("SELECT TOP (1)"):
            now = datetime.fromisoformat(str(parameters[0]))
            if self.status == "pending" and self.next_attempt_at <= now:
                request = self.notification
                assert parameters[1:] == (request.message_id,)
                self._row = (
                    request.message_id,
                    request.recipient,
                    request.decision_id,
                    request.deadline,
                    request.deadline,
                    self.attempts,
                )
        elif statement.startswith("UPDATE xs.notification_request"):
            if "status = N'expired'" in statement:
                self.status = "expired"
            else:
                self.status = str(parameters[0])
                if "next_attempt_at" in statement:
                    self.attempts = int(str(parameters[1]))
                    self.next_attempt_at = datetime.fromisoformat(str(parameters[2]))
        elif "sys.sp_releaseapplock" not in statement:
            raise AssertionError(f"Unexpected worker SQL: {statement}")
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self._row

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


class _LogHarness:
    log_only = True

    def __init__(self) -> None:
        self.adapter = self
        self.payloads: list[dict[str, str]] = []
        self.attempts: list[Notification] = []
        self.fail_next = False
        self._channel = LogChannel()
        self._store: _RequestStore | None = None

    def send(self, notification: Notification) -> None:
        """Capture attempts and invoke the real log channel under section 11.1."""
        self.attempts.append(notification)
        if self.fail_next:
            self.fail_next = False
            raise ContentFreeError("channel-unavailable")
        self._channel.send(notification)

    def deliver(self, notification: Notification, *, now: datetime) -> str | None:
        """Drive the real delivery worker with controlled persistence (15.7)."""
        if self._store is None:
            self._store = _RequestStore(notification, now)
        assert self._store.notification == notification
        return deliver_next(
            connection_factory=lambda: self._store,
            channel=self,
            clock=ManualClock(now),
            link_base="https://notifications.example.test",
            message_ids=[notification.message_id],
        )


@pytest.fixture
def channel(monkeypatch: pytest.MonkeyPatch) -> Iterator[_LogHarness]:
    """Capture real log records, with a fresh worker harness per test (11.1)."""
    harness = _LogHarness()
    logger = logging.getLogger("notification_service.channels")
    capture = _Capture(harness.payloads)
    monkeypatch.setattr(logger, "level", logging.INFO)
    logger.addHandler(capture)
    try:
        yield harness
    finally:
        logger.removeHandler(capture)


class TestLogChannelContract(template.TestNotificationChannelContract):
    """Apply the reusable channel contract to the real log channel (11.1)."""


def test_graph_template_fails_closed() -> None:
    """The optional Graph stub has no send effect before qualification (15.7)."""
    with pytest.raises(ContentFreeError) as error:
        implementation.GraphChannel().send(template.notification())
    assert error.value.code == "channel-unavailable"
    assert dict(error.value.identifiers) == {}
