from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.envelope import build, encode
from critical_path.exchange.receiver import receive_pass
from critical_path.exchange.servicebus import ReceivedMessage

ROOT = Path(__file__).parents[3]
CATALOGUE: MessageCatalogue = load_message_types(
    ROOT / "config/exchange/message-types.yaml", ROOT / "contracts"
)
NOW = datetime(2026, 12, 2, 6, 0, tzinfo=UTC)


class FakeCursor:
    def __init__(self, events: list[str]) -> None:
        self.events = events

    def execute(self, operation: str, *parameters: object) -> FakeCursor:
        self.events.append(f"sql:{operation}")
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return None

    def close(self) -> None:
        pass


class FakeConnection:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self._cursor = FakeCursor(events)

    def cursor(self) -> FakeCursor:
        return self._cursor

    def commit(self) -> None:
        self.events.append("commit")

    def rollback(self) -> None:
        self.events.append("rollback")

    def close(self) -> None:
        self.events.append("close")


class FakeTransport:
    def __init__(self, message: ReceivedMessage, events: list[str]) -> None:
        self.message = message
        self.events = events

    def receive(
        self,
        queue: str,
        *,
        session_id: str | None = None,
        max_messages: int = 10,
    ) -> list[ReceivedMessage]:
        self.events.append("receive")
        return [self.message]

    def complete(self, message: ReceivedMessage) -> None:
        self.events.append("complete")

    def dead_letter(self, message: ReceivedMessage, *, reason: str) -> None:
        self.events.append(f"dead-letter:{reason}")


class FakeWriter:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.records: list[AuditRecord] = []

    def append(self, cursor: FakeCursor, record: AuditRecord) -> AuditRecord:
        self.events.append(f"audit:{record.event_type}")
        self.records.append(record)
        return record


def _message(
    body: bytes,
    *,
    queue: str = "c2l-candidate-event",
    message_id: str = "service-bus-id",
    session_id: str | None = None,
) -> ReceivedMessage:
    return ReceivedMessage(
        queue=queue,
        body=body,
        message_id=message_id,
        session_id=session_id,
        correlation_id=None,
        delivery_count=1,
        enqueued_at=None,
        _receiver=object(),  # type: ignore[arg-type]
        _message=object(),  # type: ignore[arg-type]
    )


def _candidate() -> dict[str, Any]:
    return build(
        CATALOGUE.type("org.example.exchange.candidate-event.v1"),
        catalogue=CATALOGUE,
        source="urn:zone:cloud:test",
        data={
            "references": ["ref-00000000000000000000000000"],
            "sender": "partner-017",
            "reportedAt": "2026-12-02T06:00:00Z",
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=NOW,
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    message: ReceivedMessage,
    inbox_result: str = "received",
    inbox_error: Exception | None = None,
    events: list[str] | None = None,
    callback: Callable[[str, str], None] | None = None,
    zone: str = "local",
    unit: str = "boundary-gateway",
) -> tuple[Any, list[str], FakeWriter]:
    import critical_path.exchange.receiver as receiver

    ordered = [] if events is None else events
    writer = FakeWriter(ordered)
    transport = FakeTransport(message, ordered)
    monkeypatch.setattr(
        receiver,
        "put",
        lambda cursor, **kwargs: ordered.append("evidence") or "sha256:" + "a" * 64,
    )

    def inbox_receive(cursor: FakeCursor, **kwargs: object) -> str:
        ordered.append("inbox")
        if inbox_error is not None:
            raise inbox_error
        return inbox_result

    monkeypatch.setattr(receiver.inbox, "receive", inbox_receive)

    def connection_factory() -> FakeConnection:
        ordered.append("connection")
        return FakeConnection(ordered)

    result = receive_pass(
        connection_factory,  # type: ignore[arg-type]
        transport,  # type: ignore[arg-type]
        CATALOGUE,
        zone=zone,
        unit=unit,
        queue=message.queue,
        writer=writer,  # type: ignore[arg-type]
        clock=ManualClock(NOW),
        on_security_event=callback,
    )
    return result, ordered, writer


def test_received_receipt_commits_before_completing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = _message(encode(_candidate()), session_id="partner-own")
    result, events, writer = _run(monkeypatch, message=message)

    assert result.received == 1
    assert result.duplicates == result.refused == result.expired == 0
    assert events.index("commit") < events.index("complete")
    received = next(record for record in writer.records if record.event_type == "exchange.received")
    assert received.actor == {"type": "workload", "ref": "boundary-gateway"}
    assert received.message_id is not None
    assert received.evidence == ("sha256:" + "a" * 64,)
    assert "evidence" in events


def test_cloud_records_use_the_exchange_relay_workload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = _message(encode(_candidate()))
    result, _, writer = _run(
        monkeypatch,
        message=message,
        zone="cloud",
        unit="exchange-relay",
    )

    assert result.received == 1
    assert writer.records[0].zone == "cloud"
    assert writer.records[0].actor == {"type": "workload", "ref": "exchange-relay"}


def test_duplicate_is_audited_and_completed_without_security_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = _message(encode(_candidate()))
    security_events: list[tuple[str, str]] = []
    result, events, writer = _run(
        monkeypatch,
        message=message,
        inbox_result="duplicate",
        callback=lambda event, code: security_events.append((event, code)),
    )

    assert result.duplicates == 1
    assert not security_events
    assert [record.event_type for record in writer.records] == ["exchange.duplicate"]
    assert "evidence" not in events
    assert events.index("commit") < events.index("complete")


def test_refusal_commits_before_security_event_and_dead_letter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    security_events: list[tuple[str, str]] = []
    message = _message(b'{"private":"not-for-records"}')
    result, events, writer = _run(
        monkeypatch,
        message=message,
        events=events,
        callback=lambda event, code: (
            events.append(f"security:{event}:{code}"),
            security_events.append((event, code)),
        ),
    )

    assert result.refused == 1
    assert security_events == [("exchange.refused", "refused:envelope")]
    assert [record.event_type for record in writer.records] == ["exchange.refused"]
    refusal = writer.records[0]
    assert refusal.evidence
    assert refusal.message_id is None
    assert "not-for-records" not in repr(refusal)
    assert events.index("commit") < events.index("security:exchange.refused:refused:envelope")
    assert events.index("security:exchange.refused:refused:envelope") < events.index(
        "dead-letter:refused:envelope"
    )


def test_failed_security_signal_does_not_leave_the_refusal_locked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    def fail_security_signal(event: str, code: str) -> None:
        raise RuntimeError("private message content")

    with pytest.raises(ContentFreeError) as error:
        _run(
            monkeypatch,
            message=_message(b"invalid"),
            events=events,
            callback=fail_security_signal,
        )

    assert "private message content" not in str(error.value)
    assert events.index("commit") < events.index("dead-letter:refused:envelope")


def test_conflict_rolls_back_receipt_before_recording_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = _message(encode(_candidate()))
    security_events: list[tuple[str, str]] = []
    result, events, writer = _run(
        monkeypatch,
        message=message,
        inbox_error=ContentFreeError("refused:message-conflict"),
        callback=lambda event, code: security_events.append((event, code)),
    )

    assert result.refused == 1
    assert security_events == [("exchange.refused", "refused:message-conflict")]
    assert events.index("rollback") < events.index("audit:exchange.refused")
    assert events.index("commit") < events.index("dead-letter:refused:message-conflict")
    assert [record.event_type for record in writer.records] == ["exchange.refused"]
    assert writer.records[0].message_id is not None


def test_expired_request_is_recorded_and_completed_without_security_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    envelope = build(
        CATALOGUE.type("org.example.exchange.partner-request.v1"),
        catalogue=CATALOGUE,
        source="urn:zone:local:test",
        data={
            "requestRef": "ref-00000000000000000000000000",
            "partner": "partner-017",
            "code": "C-12",
            "value": 2,
            "dueDate": "2026-12-04",
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=NOW - timedelta(hours=2),
        expires_at=NOW - timedelta(seconds=1),
    )
    message = _message(
        encode(envelope),
        queue="l2c-partner-request",
        message_id=envelope["id"],
    )
    security_events: list[tuple[str, str]] = []
    result, events, writer = _run(
        monkeypatch,
        message=message,
        callback=lambda event, code: security_events.append((event, code)),
    )

    assert result.expired == 1
    assert not security_events
    assert [record.event_type for record in writer.records] == ["exchange.expired"]
    assert events.index("commit") < events.index("complete")
    assert "inbox" not in events


def test_database_failure_does_not_settle_or_expose_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    message = _message(encode(_candidate()))
    events: list[str] = []
    import critical_path.exchange.receiver as receiver

    monkeypatch.setattr(
        receiver.inbox,
        "receive",
        lambda cursor, **kwargs: (_ for _ in ()).throw(RuntimeError("private message content")),
    )

    def connection_factory() -> FakeConnection:
        return FakeConnection(events)

    with pytest.raises(ContentFreeError) as error:
        receive_pass(
            connection_factory,  # type: ignore[arg-type]
            FakeTransport(message, events),  # type: ignore[arg-type]
            CATALOGUE,
            zone="local",
            unit="boundary-gateway",
            queue=message.queue,
            writer=FakeWriter(events),  # type: ignore[arg-type]
            clock=ManualClock(NOW),
        )

    assert "private message content" not in str(error.value)
    assert "complete" not in events
    assert "dead-letter:refused:message-conflict" not in events
    assert "rollback" in events
