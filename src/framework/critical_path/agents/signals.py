"""Receive connector changes into the inbox under sections 5.7 and 7.6."""

from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from typing import Protocol

from critical_path.connectors import ChangeBatch, FeedPosition
from critical_path.core.canonical import content_hash
from critical_path.core.clock import utc_timestamp
from critical_path.decision_log._database import Cursor
from critical_path.exchange import inbox


class _ChangeFeed(Protocol):
    def changes(self, since: FeedPosition) -> ChangeBatch: ...


class _Connection(Protocol):
    autocommit: bool

    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


def poll_change_feed(
    *,
    connection_factory: Callable[[], _Connection],
    connector: _ChangeFeed,
    feed: str,
    now: datetime,
) -> int:
    """Receive one whole batch and its position atomically, sections 5.7 and 11.6.

    The connector controls the batch size: its opaque position identifies only the
    end of the batch, so the consumer must receive the entire batch before advancing.
    """
    if not feed or len(f"urn:connector-host:{feed}") > 255:
        raise ValueError("Invalid feed")
    timestamp = utc_timestamp(now)
    connection = connection_factory()
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
        row = cursor.execute(
            "SELECT position FROM ops.feed_position WITH (UPDLOCK, HOLDLOCK) WHERE feed = ?",
            feed,
        ).fetchone()
        batch = connector.changes(FeedPosition(value=str(row[0]) if row is not None else "0"))
        source = f"urn:connector-host:{feed}"
        received = 0
        for index, change in enumerate(batch.changes):
            message = {
                "objectId": change.object_id,
                "versionBefore": change.version_before,
                "versionAfter": change.version_after,
                "committedAt": change.committed_at.isoformat().replace("+00:00", "Z"),
            }
            if change.reference_field is not None:
                message["referenceField"] = change.reference_field
            previous = cursor.execute(
                "SELECT MAX(received_at) FROM ops.inbox_entry WHERE session_id = ?",
                change.object_id,
            ).fetchone()
            receipt_time = now - timedelta(milliseconds=len(batch.changes) - index)
            if previous is not None and isinstance(previous[0], datetime):
                receipt_time = max(receipt_time, previous[0] + timedelta(milliseconds=1))
            message_id = f"{change.object_id}@{change.version_after}"
            result = inbox.receive(
                cursor,
                source=source,
                message_id=message_id,
                message_hash=content_hash(message),
                message_type="connector-change",
                data_class=change.label.data_class.name,
                restrictions=sorted(change.label.restrictions),
                session_id=change.object_id,
                message=message,
                now=receipt_time,
            )
            if result == "received":
                received += 1
                cursor.execute(
                    "UPDATE ops.inbox_entry SET next_attempt_at = ? "
                    "WHERE source = ? AND message_id = ?",
                    timestamp,
                    source,
                    message_id,
                )
        if row is None:
            cursor.execute(
                "INSERT INTO ops.feed_position (feed, position, updated_at) VALUES (?, ?, ?)",
                feed,
                batch.position.value,
                timestamp,
            )
        else:
            cursor.execute(
                "UPDATE ops.feed_position SET position = ?, updated_at = ? WHERE feed = ?",
                batch.position.value,
                timestamp,
                feed,
            )
        connection.commit()
        return received
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()
