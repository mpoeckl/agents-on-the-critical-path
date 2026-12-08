from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.records import AuditRecord
from critical_path.exchange import dispatcher
from critical_path.exchange.catalogue import load_message_types
from critical_path.exchange.envelope import EnvelopeRefused
from critical_path.exchange.release import ReleaseRefused

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
PARTNER_REQUEST = "org.example.exchange.partner-request.v1"
CANDIDATE_EVENT = "org.example.exchange.candidate-event.v1"
ROOT = Path(__file__).parents[3]
CATALOGUE = load_message_types(
    ROOT / "config/exchange/message-types.yaml",
    ROOT / "contracts",
)


class FakeCursor:
    def __init__(self, store: FakeStore) -> None:
        self.store = store
        self.sql = ""
        self.parameters: tuple[object, ...] = ()
        self.rowcount = 1

    def execute(self, sql: str, *parameters: object) -> FakeCursor:
        self.sql = sql
        self.parameters = parameters
        self.rowcount = 1
        self.store.operations.append((sql, parameters))
        if "UPDATE ops.outbox_entry SET status = N'refused'" in sql:
            message_id = str(parameters[2])
            row = self.store.entries[message_id]
            if row["status"] != "pending":
                self.rowcount = 0
            else:
                row["status"] = "refused"
                row["outcome"] = str(parameters[0])
        elif "UPDATE ops.outbox_entry SET status = N'pending'" in sql:
            cutoff = datetime.fromisoformat(str(parameters[2]))
            now = datetime.fromisoformat(str(parameters[3]))
            self.rowcount = 0
            for message_id in json.loads(str(parameters[4])):
                row = self.store.entries[str(message_id)]
                sent_at = row["sent_at"]
                if row["status"] == "sent" and cutoff <= sent_at <= now:
                    row["status"] = "pending"
                    row["next_attempt_at"] = datetime.fromisoformat(str(parameters[0]))
                    row["outcome"] = "replayed"
                    row["updated_at"] = datetime.fromisoformat(str(parameters[1]))
                    self.rowcount += 1
        elif "UPDATE ops.outbox_entry SET status" in sql:
            message_id = str(parameters[5])
            row = self.store.entries[message_id]
            if row["status"] != "pending":
                self.rowcount = 0
            else:
                status = str(parameters[0])
                row["status"] = status
                row["outcome"] = status
                if status == "sent":
                    row["sent_at"] = parameters[3]
        elif "UPDATE ops.outbox_entry SET attempts" in sql:
            message_id = str(parameters[2])
            row = self.store.entries[message_id]
            row["attempts"] += 1
            row["next_attempt_at"] = datetime.fromisoformat(str(parameters[0]))
            row["outcome"] = "exchange-unavailable"
        elif "UPDATE ops.outbox_lease SET expires_at" in sql:
            if self.store.lease is None or self.store.lease[0] != parameters[1]:
                self.rowcount = 0
            else:
                self.store.lease = (
                    self.store.lease[0],
                    datetime.fromisoformat(str(parameters[0])),
                )
        elif "INSERT INTO ops.outbox_lease" in sql or "UPDATE ops.outbox_lease SET holder" in sql:
            self.store.lease = (str(parameters[0]), datetime.fromisoformat(str(parameters[1])))
        elif (
            "DELETE FROM ops.outbox_lease" in sql
            and self.store.lease
            and self.store.lease[0] == parameters[0]
        ):
            self.store.lease = None
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if "SELECT holder, expires_at" in self.sql:
            return self.store.lease
        if "SELECT TOP (1)" in self.sql:
            now = datetime.fromisoformat(str(self.parameters[0]))
            source = self.parameters[1]
            eligible = []
            for entry in self.store.entries.values():
                key = entry["session_id"] or entry["message_id"]
                if (
                    entry["status"] != "pending"
                    or entry["next_attempt_at"] > now
                    or (source is not None and entry["source"] != source)
                ):
                    continue
                earlier = any(
                    previous["status"] in {"pending", "refused"}
                    and (previous["session_id"] or previous["message_id"]) == key
                    and (previous["created_at"], previous["message_id"])
                    < (entry["created_at"], entry["message_id"])
                    for previous in self.store.entries.values()
                )
                if not earlier:
                    eligible.append(entry)
            eligible.sort(key=lambda entry: (entry["created_at"], entry["message_id"]))
            if not eligible:
                return None
            entry = eligible[0]
            return (
                entry["message_id"],
                entry["source"],
                entry["message_type"],
                entry["recipient"],
                entry["session_id"],
                json.dumps(entry["envelope"]),
                entry["expires_at"],
                entry["attempts"],
                entry["created_at"],
            )
        if "SELECT MIN(created_at)" in self.sql:
            source = self.parameters[0]
            pending = [
                entry["created_at"]
                for entry in self.store.entries.values()
                if entry["status"] == "pending" and (source is None or entry["source"] == source)
            ]
            return (min(pending),) if pending else (None,)
        return None

    def close(self) -> None:
        pass


class FakeConnection:
    def __init__(self, store: FakeStore) -> None:
        self.cursor_value = FakeCursor(store)
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self) -> FakeCursor:
        return self.cursor_value

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True


class FakeStore:
    def __init__(self, entries: list[dict[str, Any]] | None = None) -> None:
        self.entries = {entry["message_id"]: entry for entry in entries or []}
        self.lease: tuple[str, datetime] | None = None
        self.operations: list[tuple[str, tuple[object, ...]]] = []

    def connection(self) -> FakeConnection:
        return FakeConnection(self)


class FakeWriter:
    def __init__(self) -> None:
        self.records: list[AuditRecord] = []

    def append(self, cursor: object, record: AuditRecord) -> AuditRecord:
        del cursor
        self.records.append(record)
        return record


class FakeTransport:
    def __init__(self, *, fail_sessions: set[str] | None = None) -> None:
        self.fail_sessions = fail_sessions or set()
        self.sent: list[tuple[str, dict[str, object]]] = []
        self.attempted: list[tuple[str, dict[str, object]]] = []
        self.on_send: Callable[[], None] | None = None

    def send(self, queue: str, **kwargs: object) -> None:
        self.attempted.append((queue, kwargs))
        session_id = kwargs.get("session_id")
        if session_id in self.fail_sessions:
            raise ContentFreeError("exchange-unavailable")
        self.sent.append((queue, kwargs))
        if self.on_send is not None:
            self.on_send()


def _entry(
    message_id: str,
    *,
    message_type: str = PARTNER_REQUEST,
    source: str = "urn:zone:local:test",
    session_id: str | None = "partner-a",
    created_at: datetime = NOW,
    expires_at: datetime | None = NOW + timedelta(hours=1),
    attempts: int = 0,
) -> dict[str, Any]:
    return {
        "message_id": message_id,
        "source": source,
        "message_type": message_type,
        "recipient": session_id or "partner-a",
        "session_id": session_id,
        "envelope": {"id": message_id, "correlationid": "correlation-1"},
        "expires_at": expires_at,
        "status": "pending",
        "outcome": None,
        "attempts": attempts,
        "next_attempt_at": NOW,
        "created_at": created_at,
        "sent_at": None,
    }


def _dispatch(
    store: FakeStore,
    transport: FakeTransport,
    writer: FakeWriter,
    clock: ManualClock,
    *,
    source: str | None = "urn:zone:local:test",
    holder: str = "dispatcher-a",
    contracts: dict[str, Any] | None = None,
    on_security_event: Callable[[str, str], None] | None = None,
) -> dispatcher.DispatchResult:
    return dispatcher.dispatch_pass(
        store.connection,
        transport,  # type: ignore[arg-type]
        CATALOGUE,
        zone="local",
        unit="boundary-gateway",
        holder=holder,
        writer=writer,  # type: ignore[arg-type]
        clock=clock,
        contracts=contracts,
        on_security_event=on_security_event,
        source=source,
    )


def test_dispatch_expires_entry_then_sends_next_in_its_session() -> None:
    expired = _entry("message-1", expires_at=NOW)
    next_entry = _entry("message-2", created_at=NOW + timedelta(seconds=1))
    store = FakeStore([expired, next_entry])
    transport = FakeTransport()
    writer = FakeWriter()

    result = _dispatch(store, transport, writer, ManualClock(NOW))

    assert result.sent == 1
    assert result.expired == 1
    assert expired["status"] == "expired"
    assert next_entry["status"] == "sent"
    assert [record.event_type for record in writer.records] == [
        "exchange.expired",
        "exchange.sent",
    ]
    assert [queue for queue, _ in transport.sent] == ["l2c-partner-request"]
    assert transport.sent[0][1]["message_id"] == "message-2"
    assert transport.sent[0][1]["time_to_live"] == timedelta(hours=1)
    selection = next(sql for sql, _ in store.operations if "SELECT TOP (1)" in sql)
    assert "ORDER BY entry.created_at, entry.message_id" in selection
    assert "earlier.status IN (N'pending', N'refused')" in selection


def test_boundary_refusal_blocks_its_session_and_signals_security(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refused = _entry("message-1", session_id="partner-a")
    blocked = _entry("message-2", session_id="partner-a", created_at=NOW + timedelta(seconds=1))
    independent = _entry(
        "message-3",
        session_id="partner-b",
        created_at=NOW + timedelta(seconds=2),
    )
    store = FakeStore([refused, blocked, independent])
    transport = FakeTransport()
    writer = FakeWriter()
    events: list[tuple[str, str]] = []

    def boundary_check(*args: object, **kwargs: object) -> None:
        del kwargs
        entry = args[1]
        if entry.message_id == "message-1":  # type: ignore[attr-defined]
            raise EnvelopeRefused("refused:schema")
        if entry.message_id == "message-3":  # type: ignore[attr-defined]
            raise ReleaseRefused("refused:release-value")

    monkeypatch.setattr(dispatcher, "_check_boundary", boundary_check)
    result = _dispatch(
        store,
        transport,
        writer,
        ManualClock(NOW),
        contracts={},
        on_security_event=lambda event, code: events.append((event, code)),
    )

    assert result.refused == 2
    assert result.sent == 0
    assert refused["status"] == "refused"
    assert refused["outcome"] == "refused:schema"
    assert blocked["status"] == "pending"
    assert independent["status"] == "refused"
    assert [record.event_type for record in writer.records] == [
        "exchange.refused",
        "exchange.refused",
        "release.refused",
    ]
    assert events == [
        ("exchange.refused", "refused:schema"),
        ("release.refused", "refused:release-value"),
    ]


def test_replay_resets_only_sent_entries_within_window() -> None:
    recent = _entry("message-recent")
    recent["status"] = "sent"
    recent["sent_at"] = NOW - timedelta(days=2)
    old = _entry("message-old")
    old["status"] = "sent"
    old["sent_at"] = NOW - timedelta(days=8)
    pending = _entry("message-pending")
    sent = FakeStore([recent, old, pending])

    replayed = dispatcher.replay(
        sent.connection,
        message_ids=["message-recent", "message-old", "message-pending"],
        now=NOW,
    )

    assert replayed == 1
    assert recent["status"] == "pending"
    assert recent["next_attempt_at"] == NOW
    assert recent["outcome"] == "replayed"
    assert old["status"] == "sent"
    assert pending["status"] == "pending"


def test_dispatch_preserves_request_ttl_and_uses_catalogue_ttl_for_other_types() -> None:
    request = _entry("message-request")
    other = _entry(
        "message-event",
        message_type=CANDIDATE_EVENT,
        session_id=None,
        expires_at=None,
        created_at=NOW + timedelta(seconds=1),
    )
    store = FakeStore([request, other])
    transport = FakeTransport()

    result = _dispatch(store, transport, FakeWriter(), ManualClock(NOW))

    assert result.sent == 2
    request_send = next(
        kwargs for _, kwargs in transport.sent if kwargs["message_id"] == "message-request"
    )
    event_send = next(
        kwargs for _, kwargs in transport.sent if kwargs["message_id"] == "message-event"
    )
    assert request_send["time_to_live"] == timedelta(hours=1)
    assert event_send["time_to_live"] == timedelta(
        seconds=CATALOGUE.type(CANDIDATE_EVENT).time_to_live_seconds
    )


def test_dispatch_backs_off_failed_session_and_reports_pending_age(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _entry("message-1")
    second = _entry("message-2", created_at=NOW + timedelta(seconds=1))
    store = FakeStore([first, second])
    transport = FakeTransport(fail_sessions={"partner-a"})
    monkeypatch.setattr(dispatcher, "retry_delay_seconds", lambda attempt: 5.0)
    clock = ManualClock(NOW)

    first_result = _dispatch(store, transport, FakeWriter(), clock)

    assert first_result.failed == 1
    assert first_result.sent == 0
    assert first["attempts"] == 1
    assert first["next_attempt_at"] == NOW + timedelta(seconds=5)
    assert second["status"] == "pending"
    clock.advance(timedelta(seconds=1))
    waiting_result = _dispatch(store, transport, FakeWriter(), clock)
    assert waiting_result.failed == 0
    assert waiting_result.oldest_pending_seconds == 1.0
    assert not transport.sent


def test_dispatch_stops_after_first_unavailable_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = _entry("message-1", session_id="partner-a")
    independent = _entry(
        "message-2",
        session_id="partner-b",
        created_at=NOW + timedelta(seconds=1),
    )
    store = FakeStore([failed, independent])
    transport = FakeTransport(fail_sessions={"partner-a"})
    monkeypatch.setattr(dispatcher, "retry_delay_seconds", lambda attempt: 5.0)

    result = _dispatch(store, transport, FakeWriter(), ManualClock(NOW))

    assert result.failed == 1
    assert result.sent == 0
    assert failed["status"] == "pending"
    assert independent["status"] == "pending"
    assert [kwargs["message_id"] for _, kwargs in transport.attempted] == ["message-1"]


def test_dispatch_stops_when_lease_is_taken_during_pass() -> None:
    first = _entry("message-1", session_id="partner-a")
    second = _entry(
        "message-2",
        session_id="partner-b",
        created_at=NOW + timedelta(seconds=1),
    )
    store = FakeStore([first, second])
    transport = FakeTransport()
    store.lease = ("dispatcher-a", NOW + timedelta(seconds=30))

    def take_lease() -> None:
        store.lease = ("dispatcher-b", NOW + timedelta(seconds=30))

    transport.on_send = take_lease

    result = _dispatch(store, transport, FakeWriter(), ManualClock(NOW))

    assert result.sent == 1
    assert [kwargs["message_id"] for _, kwargs in transport.sent] == ["message-1"]
    assert second["status"] == "pending"


def test_another_holder_cannot_dispatch_and_release_is_fenced() -> None:
    entry = _entry("message-1")
    store = FakeStore([entry])
    store.lease = ("dispatcher-b", NOW + timedelta(seconds=30))
    transport = FakeTransport()

    result = _dispatch(store, transport, FakeWriter(), ManualClock(NOW), holder="dispatcher-a")

    assert result == dispatcher.DispatchResult(0, 0, 0, 0, None)
    assert entry["status"] == "pending"
    dispatcher.release_lease(store.connection, "dispatcher-a")
    assert store.lease == ("dispatcher-b", NOW + timedelta(seconds=30))
    dispatcher.release_lease(store.connection, "dispatcher-b")
    assert store.lease is None
