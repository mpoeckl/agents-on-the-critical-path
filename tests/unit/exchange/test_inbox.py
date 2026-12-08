from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.records import AuditRecord
from critical_path.exchange import inbox

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
HASH = "sha256:" + "a" * 64


class FakeCursor:
    def __init__(
        self,
        *,
        row: tuple[object, ...] | None = None,
        attempts: int = 0,
        status: str = "received",
        rowcount: int = 1,
        lease: tuple[object, ...] | None = None,
    ) -> None:
        self.row = row
        self.attempts = attempts
        self.status = status
        self.rowcount = rowcount
        self.lease = lease
        self.operation = ""
        self.parameters: tuple[object, ...] = ()
        self.operations: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, operation: str, *parameters: object) -> FakeCursor:
        self.operation = operation
        self.parameters = parameters
        self.operations.append((operation, parameters))
        if operation.startswith("INSERT INTO ops.inbox_entry") and self.row is not None:
            raise RuntimeError("SQL error 2627")
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if "SELECT TOP (1)" in self.operation:
            return self.row
        if "SELECT attempts, status" in self.operation:
            return self.attempts, self.status
        if "SELECT holder" in self.operation:
            return self.lease
        if "SELECT message_hash" in self.operation:
            return (HASH,)
        if "chain_head" in self.operation:
            return None
        if "append_audit_record" in self.operation:
            return (7,)
        return None

    def fetchall(self) -> list[tuple[object, ...]]:
        return []

    def close(self) -> None:
        pass


class FakeConnection:
    def __init__(self, cursor: FakeCursor) -> None:
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return self._cursor

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class FakeAuditWriter:
    def __init__(self) -> None:
        self.records: list[AuditRecord] = []

    def append(self, cursor: FakeCursor, record: AuditRecord) -> AuditRecord:
        self.records.append(record)
        return record


def inbox_row(
    *,
    source: str = "urn:test:one",
    message_id: str = "message-1",
    session_id: str | None = None,
) -> tuple[object, ...]:
    return (
        source,
        message_id,
        HASH,
        "sample.message",
        "DC2",
        '["restriction-a"]',
        session_id,
        '{"value":1}',
        "received",
        0,
        NOW,
        NOW,
        NOW,
    )


def test_receive_rejects_unknown_class_and_empty_restriction() -> None:
    arguments = {
        "source": "urn:test:one",
        "message_id": "message-1",
        "message_hash": HASH,
        "message_type": "sample.message",
        "data_class": "DC5",
        "restrictions": [],
        "session_id": None,
        "message": {"value": 1},
        "now": NOW,
    }

    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        inbox.receive(FakeCursor(), **arguments)  # type: ignore[arg-type]

    arguments["data_class"] = "DC2"
    arguments["restrictions"] = [""]
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        inbox.receive(FakeCursor(), **arguments)  # type: ignore[arg-type]


def test_claim_uses_source_and_message_id_for_sessionless_key() -> None:
    cursor = FakeCursor(row=inbox_row())
    connection = FakeConnection(cursor)

    entry = inbox.claim(connection, holder="processor", now=NOW)

    assert entry is not None
    assert entry.session_key == "urn:test:one message-1"
    assert entry.restrictions == ("restriction-a",)
    assert entry.message == {"value": 1}
    assert connection.commits == 1
    assert any("INSERT INTO ops.inbox_lease" in sql for sql, _ in cursor.operations)


def test_claim_parameterises_message_type_filter_and_keeps_session_ordering() -> None:
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    hostile = "sample') OR 1=1 --"
    assert inbox.claim(connection, holder="processor", now=NOW, message_types=[hostile]) is None
    sql, parameters = cursor.operations[0]
    assert "SELECT 1 FROM OPENJSON(?) AS accepted" in sql
    assert "entry.message_type COLLATE Latin1_General_100_BIN2" in sql
    assert "DATALENGTH(entry.message_type) = DATALENGTH(accepted.value)" in sql
    assert hostile not in sql
    assert json.loads(str(parameters[3])) == [hostile]
    assert "earlier.message_type" not in sql
    assert connection.commits == 1


@pytest.mark.parametrize("message_types", ["sample", [""], [1], ["a" * 256], {"": "a"}])
def test_claim_rejects_invalid_message_types(message_types: object) -> None:
    cursor = FakeCursor()
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        inbox.claim(
            FakeConnection(cursor), holder="processor", now=NOW, message_types=message_types
        )  # type: ignore[arg-type]
    assert not cursor.operations


def test_claim_empty_filter_matches_nothing() -> None:
    cursor = FakeCursor()
    inbox.claim(FakeConnection(cursor), holder="processor", now=NOW, message_types=[])
    assert cursor.operations[0][1][3] == "[]"


@pytest.mark.parametrize("message_types", [{"b", "a"}, frozenset({"b", "a"}), ("b", "a")])
def test_claim_accepts_message_type_collections(message_types: object) -> None:
    cursor = FakeCursor()
    inbox.claim(FakeConnection(cursor), holder="processor", now=NOW, message_types=message_types)  # type: ignore[arg-type]
    assert json.loads(str(cursor.operations[0][1][3])) == ["a", "b"]


def test_complete_fence_refuses_when_entry_is_no_longer_received() -> None:
    cursor = FakeCursor(rowcount=0)

    with pytest.raises(ContentFreeError, match="state-conflict"):
        inbox.complete(cursor, inbox._entry(inbox_row()), status="applied", now=NOW)

    assert not any("DELETE FROM ops.inbox_lease" in sql for sql, _ in cursor.operations)


def test_fail_retries_with_backoff_before_the_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = FakeCursor(attempts=2)
    connection = FakeConnection(cursor)
    monkeypatch.setattr(inbox, "retry_delay_seconds", lambda attempt: 9.5)

    status = inbox.fail(
        connection,
        inbox._entry(inbox_row()),
        writer=pytest.fail,  # type: ignore[arg-type]
        unit="workflow-host",
        now=NOW,
    )

    update = next(
        parameters for sql, parameters in cursor.operations if "UPDATE ops.inbox_entry" in sql
    )
    assert status == "received"
    assert update[:4] == (
        "received",
        3,
        "2026-12-01T12:00:09.500Z",
        "2026-12-01T12:00:00.000Z",
    )
    assert connection.commits == 1


def test_fifth_failure_dead_letters_and_appends_audit() -> None:
    cursor = FakeCursor(attempts=4)
    connection = FakeConnection(cursor)
    writer = FakeAuditWriter()
    status = inbox.fail(
        connection,
        inbox._entry(inbox_row(message_id="msg-00000000000000000000000000")),
        writer=writer,  # type: ignore[arg-type]
        unit="workflow-host",
        now=NOW,
    )

    updates = [
        parameters for sql, parameters in cursor.operations if "UPDATE ops.inbox_entry" in sql
    ]
    assert status == "dead-lettered"
    assert updates[0][0:2] == ("dead-lettered", 5)
    assert len(writer.records) == 1
    assert writer.records[0].event_type == "exchange.dead-lettered"
    assert writer.records[0].chain_id == "unit:workflow-host"
    assert writer.records[0].zone == "local"
    assert writer.records[0].actor == {"type": "workload", "ref": "workflow-host"}
    assert connection.commits == 1


def test_cloud_failure_records_workload_actor() -> None:
    cursor = FakeCursor()
    connection = FakeConnection(cursor)
    writer = FakeAuditWriter()
    assert (
        inbox.fail(
            connection,
            inbox._entry(inbox_row()),
            writer=writer,  # type: ignore[arg-type]
            unit="exchange-relay",
            now=NOW,
            max_attempts=1,
            zone="cloud",
        )
        == "dead-lettered"
    )
    assert writer.records[0].zone == "cloud"
    assert writer.records[0].actor == {"type": "workload", "ref": "exchange-relay"}
    assert connection.commits == 1


def test_fail_rejects_unknown_zone() -> None:
    cursor = FakeCursor()
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        inbox.fail(
            FakeConnection(cursor),
            inbox._entry(inbox_row()),
            writer=pytest.fail,  # type: ignore[arg-type]
            unit="exchange-relay",
            now=NOW,
            zone="other",
        )
    assert not cursor.operations


@pytest.mark.parametrize("lease_seconds", [0, -1, True])
def test_claim_rejects_invalid_lease_duration(lease_seconds: int) -> None:
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        inbox.claim(
            FakeConnection(FakeCursor()),
            holder="processor",
            now=NOW,
            lease_seconds=lease_seconds,
        )
