"""Inbox receipt and processing rules from sections 5.7, 6.4 and 7.6.

The operational store keeps validated messages, their labels and processing state in
``ops.inbox_entry``; ``ops.inbox_lease`` serialises work by session. ``boundary-gateway`` records
receipts and sets each immutable label, while ``workflow-host`` processes entries. Receipt is
idempotent by source and message ID, completion fences the effect transaction on ``received``,
and retries end in an audited dead letter after the configured attempt limit.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Sequence, Set
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from critical_path.actions.retry import retry_delay_seconds
from critical_path.core.canonical import canonical_json, is_digest
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter


@dataclass(frozen=True, slots=True)
class InboxEntry:
    """An immutable inbox row with its JSON message decoded under section 7.6."""

    source: str
    message_id: str
    message_hash: str
    message_type: str
    data_class: str
    restrictions: tuple[str, ...]
    session_id: str | None
    message: dict[str, Any]
    status: str
    attempts: int
    next_attempt_at: datetime
    received_at: datetime
    updated_at: datetime

    @property
    def session_key(self) -> str:
        """Return the processing lease key for the entry under section 7.6."""
        if self.session_id is not None:
            return self.session_id
        return f"{self.source} {self.message_id}"


_UNIQUE_ERROR = re.compile(r"\b(?:2601|2627)\b")
_MAX_TEXT_LENGTH = 255


def _arguments(
    *,
    source: object,
    message_id: object,
    message_hash: object,
    message_type: object,
    data_class: object,
    restrictions: object,
    session_id: object,
    message: object,
    now: object,
) -> tuple[tuple[str, ...], str]:
    if (
        not isinstance(source, str)
        or not source
        or len(source) > _MAX_TEXT_LENGTH
        or not isinstance(message_id, str)
        or not message_id
        or len(message_id) > _MAX_TEXT_LENGTH
        or not is_digest(message_hash)
        or not isinstance(message_type, str)
        or not message_type
        or len(message_type) > _MAX_TEXT_LENGTH
        or not isinstance(data_class, str)
        or data_class not in {"DC1", "DC2", "DC3", "DC4"}
        or (
            session_id is not None
            and (
                not isinstance(session_id, str)
                or not session_id
                or len(session_id) > _MAX_TEXT_LENGTH
            )
        )
        or not isinstance(message, dict)
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or not isinstance(restrictions, (list, tuple, set, frozenset))
        or any(not isinstance(item, str) or not item for item in restrictions)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        encoded = canonical_json(message).decode("utf-8")
        copied_message = json.loads(encoded)
    except (ContentFreeError, ValueError, TypeError):
        raise ContentFreeError("refused:invalid-arguments") from None
    if not isinstance(copied_message, dict):
        raise ContentFreeError("refused:invalid-arguments")
    return tuple(sorted(set(restrictions))), encoded


def _entry(row: Sequence[object]) -> InboxEntry:
    (
        source,
        message_id,
        message_hash,
        message_type,
        data_class,
        restrictions,
        session_id,
        message,
        status,
        attempts,
        next_attempt_at,
        received_at,
        updated_at,
    ) = row
    try:
        decoded_restrictions = json.loads(str(restrictions))
        decoded_message = json.loads(str(message))
    except (TypeError, ValueError):
        raise ContentFreeError("refused:database-error") from None
    if (
        not isinstance(decoded_restrictions, list)
        or any(not isinstance(item, str) or not item for item in decoded_restrictions)
        or not isinstance(decoded_message, dict)
        or not isinstance(attempts, int)
        or not all(
            isinstance(value, datetime) for value in (next_attempt_at, received_at, updated_at)
        )
    ):
        raise ContentFreeError("refused:database-error")
    return InboxEntry(
        str(source),
        str(message_id),
        str(message_hash),
        str(message_type),
        str(data_class),
        tuple(sorted(set(decoded_restrictions))),
        str(session_id) if session_id is not None else None,
        decoded_message,
        str(status),
        attempts,
        next_attempt_at,  # type: ignore[arg-type]
        received_at,  # type: ignore[arg-type]
        updated_at,  # type: ignore[arg-type]
    )


def receive(
    cursor: Cursor,
    *,
    source: str,
    message_id: str,
    message_hash: str,
    message_type: str,
    data_class: str,
    restrictions: Sequence[str],
    session_id: str | None,
    message: dict[str, Any],
    now: datetime,
) -> str:
    """Record an idempotent receipt and preserve its label under section 7.6, step 3."""
    sorted_restrictions, encoded_message = _arguments(
        source=source,
        message_id=message_id,
        message_hash=message_hash,
        message_type=message_type,
        data_class=data_class,
        restrictions=restrictions,
        session_id=session_id,
        message=message,
        now=now,
    )
    timestamp = utc_timestamp(now)
    try:
        cursor.execute(
            "INSERT INTO ops.inbox_entry "
            "(source, message_id, message_hash, message_type, data_class, restrictions, "
            "session_id, message, status, attempts, next_attempt_at, received_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, N'received', 0, ?, ?, ?)",
            source,
            message_id,
            message_hash,
            message_type,
            data_class,
            canonical_json(sorted_restrictions).decode("utf-8"),
            session_id,
            encoded_message,
            timestamp,
            timestamp,
            timestamp,
        )
        return "received"
    except Exception as error:
        native_error = getattr(error, "native_error", None)
        if _UNIQUE_ERROR.search(str(error)) is None and native_error not in (2601, 2627):
            raise
    existing = cursor.execute(
        "SELECT message_hash FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        source,
        message_id,
    ).fetchone()
    if existing is None:
        raise ContentFreeError("refused:database-error")
    if str(existing[0]) != message_hash:
        raise ContentFreeError("refused:message-conflict")
    return "duplicate"


def claim(
    connection: Connection,
    *,
    holder: str,
    now: datetime,
    lease_seconds: int = 60,
    source: str | None = None,
    message_types: Collection[str] | None = None,
) -> InboxEntry | None:
    """Claim the oldest due session entry under a renewable lease, section 7.6."""
    if (
        not isinstance(holder, str)
        or not holder
        or len(holder) > _MAX_TEXT_LENGTH
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(lease_seconds) is not int
        or lease_seconds <= 0
        or (
            source is not None
            and (not isinstance(source, str) or not source or len(source) > _MAX_TEXT_LENGTH)
        )
        or (
            message_types is not None
            and (
                not isinstance(message_types, (Sequence, Set))
                or isinstance(message_types, (str, bytes))
                or any(
                    not isinstance(item, str) or not item or len(item) > _MAX_TEXT_LENGTH
                    for item in message_types
                )
            )
        )
    ):
        raise ContentFreeError("refused:invalid-arguments")
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    timestamp = utc_timestamp(now)
    try:
        row = cursor.execute(
            "SELECT TOP (1) "
            "source, message_id, message_hash, message_type, data_class, restrictions, "
            "session_id, message, status, attempts, next_attempt_at, received_at, updated_at "
            "FROM ops.inbox_entry AS entry WITH (UPDLOCK, READPAST, ROWLOCK) "
            "WHERE entry.status = N'received' AND entry.next_attempt_at <= ? "
            "AND (? IS NULL OR entry.source = ?) "
            "AND (? IS NULL OR EXISTS (SELECT 1 FROM OPENJSON(?) AS accepted "
            "WHERE entry.message_type COLLATE Latin1_General_100_BIN2 "
            "= accepted.value COLLATE Latin1_General_100_BIN2 "
            "AND DATALENGTH(entry.message_type) = DATALENGTH(accepted.value))) "
            "AND NOT EXISTS ("
            "SELECT 1 FROM ops.inbox_entry AS earlier "
            "WHERE earlier.status = N'received' "
            "AND ((entry.session_id IS NOT NULL AND earlier.session_id = entry.session_id) "
            "OR (entry.session_id IS NULL AND earlier.session_id IS NULL "
            "AND earlier.source = entry.source AND earlier.message_id = entry.message_id)) "
            "AND (earlier.received_at < entry.received_at OR "
            "(earlier.received_at = entry.received_at AND "
            "(earlier.source < entry.source OR "
            "(earlier.source = entry.source AND earlier.message_id < entry.message_id))))) "
            "AND NOT EXISTS ("
            "SELECT 1 FROM ops.inbox_lease AS lease "
            "WHERE lease.session_key = CASE WHEN entry.session_id IS NULL "
            "THEN entry.source + N' ' + entry.message_id ELSE entry.session_id END "
            "AND lease.expires_at > ? AND lease.holder <> ?) "
            "ORDER BY entry.received_at, entry.source, entry.message_id",
            timestamp,
            source,
            source,
            None if message_types is None else json.dumps(sorted(message_types)),
            None if message_types is None else json.dumps(sorted(message_types)),
            timestamp,
            holder,
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        entry = _entry(row)
        lease_expires = utc_timestamp(now + timedelta(seconds=lease_seconds))
        lease = cursor.execute(
            "SELECT holder FROM ops.inbox_lease WITH (UPDLOCK, HOLDLOCK) WHERE session_key = ?",
            entry.session_key,
        ).fetchone()
        if lease is None:
            cursor.execute(
                "INSERT INTO ops.inbox_lease (session_key, holder, expires_at) VALUES (?, ?, ?)",
                entry.session_key,
                holder,
                lease_expires,
            )
        else:
            cursor.execute(
                "UPDATE ops.inbox_lease SET holder = ?, expires_at = ? WHERE session_key = ?",
                holder,
                lease_expires,
                entry.session_key,
            )
        connection.commit()
        return entry
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()


def complete(cursor: Cursor, entry: InboxEntry, *, status: str, now: datetime) -> None:
    """Fence an entry effect and delete its lease in the caller transaction, section 7.6."""
    if (
        not isinstance(status, str)
        or status not in {"applied", "rejected"}
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        raise ContentFreeError("refused:invalid-arguments")
    result = cursor.execute(
        "UPDATE ops.inbox_entry SET status = ?, updated_at = ? "
        "WHERE source = ? AND message_id = ? AND status = N'received'",
        status,
        utc_timestamp(now),
        entry.source,
        entry.message_id,
    )
    if getattr(result, "rowcount", 0) != 1:
        raise ContentFreeError("state-conflict")
    cursor.execute(
        "DELETE FROM ops.inbox_lease WHERE session_key = ?",
        entry.session_key,
    )


def fail(
    connection: Connection,
    entry: InboxEntry,
    *,
    writer: AuditWriter,
    unit: str,
    now: datetime,
    max_attempts: int = 5,
    zone: str = "local",
) -> str:
    """Back off a failed entry or dead-letter and audit it at the attempt limit, section 7.6."""
    if (
        not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(max_attempts) is not int
        or max_attempts < 1
        or not isinstance(unit, str)
        or re.fullmatch(r"[a-z][a-z0-9-]{0,62}", unit) is None
        or zone not in ("local", "cloud")
    ):
        raise ContentFreeError("refused:invalid-arguments")
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        row = cursor.execute(
            "SELECT attempts, status FROM ops.inbox_entry WITH (UPDLOCK, HOLDLOCK) "
            "WHERE source = ? AND message_id = ?",
            entry.source,
            entry.message_id,
        ).fetchone()
        if row is None or row[1] != "received" or not isinstance(row[0], int):
            raise ContentFreeError("state-conflict")
        attempts = row[0] + 1
        timestamp = utc_timestamp(now)
        dead_letter = attempts >= max_attempts
        next_attempt = timestamp
        if not dead_letter:
            next_attempt = utc_timestamp(now + timedelta(seconds=retry_delay_seconds(attempts)))
        result = cursor.execute(
            "UPDATE ops.inbox_entry SET status = ?, attempts = ?, next_attempt_at = ?, "
            "updated_at = ? WHERE source = ? AND message_id = ? AND status = N'received'",
            "dead-lettered" if dead_letter else "received",
            attempts,
            next_attempt,
            timestamp,
            entry.source,
            entry.message_id,
        )
        if getattr(result, "rowcount", 0) != 1:
            raise ContentFreeError("state-conflict")
        cursor.execute(
            "DELETE FROM ops.inbox_lease WHERE session_key = ?",
            entry.session_key,
        )
        if dead_letter:
            correlation_id = entry.message.get("correlationid")
            if not isinstance(correlation_id, str) or not is_generated_id(
                correlation_id, IdPrefix.CORRELATION
            ):
                correlation_id = new_id(IdPrefix.CORRELATION)
            writer.append(
                cursor,
                AuditRecord(
                    chain_id=f"unit:{unit}",
                    event_type="exchange.dead-lettered",
                    zone=zone,
                    correlation_id=correlation_id,
                    actor={"type": "workload", "ref": unit},
                    versions={},
                    evidence=(),
                    outcome="dead-lettered",
                    message_id=(
                        entry.message_id
                        if is_generated_id(entry.message_id, IdPrefix.MESSAGE)
                        else None
                    ),
                ),
            )
        connection.commit()
        return "dead-lettered" if dead_letter else "received"
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()


def release(connection: Connection, entry: InboxEntry, *, holder: str) -> None:
    """Release a held session key without changing the inbox entry, section 7.6."""
    if not isinstance(holder, str) or not holder or len(holder) > _MAX_TEXT_LENGTH:
        raise ContentFreeError("refused:invalid-arguments")
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        cursor.execute(
            "DELETE FROM ops.inbox_lease WHERE session_key = ? AND holder = ?",
            entry.session_key,
            holder,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
