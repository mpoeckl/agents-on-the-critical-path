"""Apply received cloud requests under sections 7.6, 7.9 and 7.10."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Protocol

from critical_path.core.clock import Clock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.reports import PARTNER_REQUEST_TYPE

NOTIFICATION_REQUEST_TYPE = "org.example.exchange.notification-request.v1"


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


def _timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ContentFreeError("refused:schema")
    return parsed.astimezone(UTC)


def _sql_timestamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContentFreeError("refused:invalid-arguments")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _apply(
    cursor: Cursor,
    writer: AuditWriter,
    catalogue: MessageCatalogue,
    entry: inbox.InboxEntry,
    *,
    clock: Clock,
) -> str:
    message = entry.message
    message_type = catalogue.type(entry.message_type)
    data = message.get("data")
    if (
        entry.message_type not in (PARTNER_REQUEST_TYPE, NOTIFICATION_REQUEST_TYPE)
        or message_type.direction != "local-to-cloud"
        or not message_type.request
        or not catalogue.envelope_validator().is_valid(message)
        or message.get("type") != entry.message_type
        or message.get("id") != entry.message_id
        or message.get("source") != entry.source
        or message.get("dataclass") != message_type.data_class
        or message.get("dataschema") != message_type.schema_identifier
        or message.get("releasecontract") != message_type.release_contract
        or not isinstance(data, dict)
        or not catalogue.validator(entry.message_type).is_valid(data)
        or not isinstance(message.get("expiresat"), str)
        or (entry.message_type == PARTNER_REQUEST_TYPE and entry.session_id != data.get("partner"))
    ):
        raise ContentFreeError("refused:schema")

    expiry = _timestamp(message["expiresat"])

    def reject_if_expired(now: datetime) -> bool:
        _sql_timestamp(now)
        if expiry > now:
            return False
        writer.append(
            cursor,
            AuditRecord(
                chain_id="unit:exchange-relay",
                event_type="exchange.expired",
                zone="cloud",
                correlation_id=message["correlationid"],
                actor={"type": "workload", "ref": "exchange-relay"},
                versions={},
                evidence=(),
                outcome="expired",
                message_id=entry.message_id,
            ),
        )
        inbox.complete(cursor, entry, status="rejected", now=now)
        return True

    if reject_if_expired(clock.now()):
        return "rejected"

    inserted = False
    if entry.message_type == PARTNER_REQUEST_TYPE:
        existing = cursor.execute(
            "SELECT request_ref FROM xs.partner_request WITH (UPDLOCK, HOLDLOCK) "
            "WHERE request_ref = ?",
            data["requestRef"],
        ).fetchone()
        key = message.get("idempotencykey")
        existing_key = None
        if isinstance(key, str) and key:
            existing_key = cursor.execute(
                "SELECT request_ref FROM xs.partner_request WITH (UPDLOCK, HOLDLOCK) "
                "WHERE idempotency_key = ?",
                key,
            ).fetchone()
        now = clock.now()
        if reject_if_expired(now):
            return "rejected"
        if existing is None and existing_key is None:
            if not isinstance(key, str) or not key:
                raise ContentFreeError("refused:schema")
            timestamp = _sql_timestamp(now)
            cursor.execute("SAVE TRANSACTION relay_request_insert")
            cursor.execute(
                "INSERT INTO xs.partner_request "
                "(request_ref, partner, idempotency_key, code, value, due_date, expires_at, "
                "state, last_sequence, correlation_id, message_id, received_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, N'Requested', 0, ?, ?, ?, ?)",
                data["requestRef"],
                data["partner"],
                key,
                data["code"],
                data["value"],
                date.fromisoformat(data["dueDate"]),
                _sql_timestamp(expiry),
                message["correlationid"],
                entry.message_id,
                timestamp,
                timestamp,
            )
            inserted = True
    else:
        now = clock.now()
        if reject_if_expired(now):
            return "rejected"
        timestamp = _sql_timestamp(now)
        cursor.execute("SAVE TRANSACTION relay_request_insert")
        cursor.execute(
            "INSERT INTO xs.notification_request "
            "(message_id, recipient, decision_id, deadline, expires_at, status, attempts, "
            "next_attempt_at, received_at) "
            "VALUES (?, ?, ?, ?, ?, N'pending', 0, ?, ?)",
            entry.message_id,
            data["recipient"],
            data["decisionId"],
            _sql_timestamp(_timestamp(data["deadline"])),
            _sql_timestamp(expiry),
            timestamp,
            timestamp,
        )
        inserted = True
    now = clock.now()
    if expiry <= now and inserted:
        cursor.execute("ROLLBACK TRANSACTION relay_request_insert")
    if reject_if_expired(now):
        return "rejected"
    inbox.complete(cursor, entry, status="applied", now=now)
    return "applied"


def apply_next_entry(
    *,
    connection_factory: Callable[[], _OwnedConnection],
    writer: AuditWriter,
    catalogue: MessageCatalogue,
    clock: Clock,
    holder: str,
    source: str | None = None,
    max_attempts: int = 5,
) -> str | None:
    """Apply one cloud inbox request or retry it under sections 7.6 and 7.10."""
    if type(max_attempts) is not int or max_attempts < 1:
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    try:
        entry = inbox.claim(
            connection,
            holder=holder,
            source=source,
            now=clock.now(),
            message_types=[PARTNER_REQUEST_TYPE, NOTIFICATION_REQUEST_TYPE],
        )
        if entry is None:
            return None
        try:
            status = _apply(connection.cursor(), writer, catalogue, entry, clock=clock)
            connection.commit()
        except Exception:
            connection.rollback()
            return inbox.fail(
                connection,
                entry,
                writer=writer,
                unit="exchange-relay",
                zone="cloud",
                now=clock.now(),
                max_attempts=max_attempts,
            )
        return status
    finally:
        connection.close()
