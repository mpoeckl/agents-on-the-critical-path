"""Deliver notification requests without decision content under sections 7.8 and 15.5."""

from collections.abc import Callable, Sequence
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from typing import Protocol, cast
from urllib.parse import quote

from critical_path.core.clock import Clock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection

from notification_service.channels import Notification, NotificationChannel


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


def _time(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return datetime.fromisoformat(str(value)).astimezone(UTC)


def deliver_next(
    *,
    connection_factory: Callable[[], _OwnedConnection],
    channel: NotificationChannel,
    clock: Clock,
    link_base: str,
    message_ids: Sequence[str] | None = None,
    max_attempts: int = 5,
    retry_delay_seconds: int = 60,
) -> str | None:
    """Deliver the oldest due request, or expire/retry it, under sections 7.4 and 7.8."""
    if (
        type(max_attempts) is not int
        or max_attempts < 1
        or type(retry_delay_seconds) is not int
        or retry_delay_seconds < 1
    ):
        raise ContentFreeError("refused:invalid-arguments")
    if message_ids is not None and not message_ids:
        return None
    connection = connection_factory()
    cursor_stack = ExitStack()
    locked = False
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        # A session lock spans the send, but no database transaction does.
        cursor.execute(
            "DECLARE @result int; EXEC @result = sys.sp_getapplock "
            "@Resource = N'notification-service.delivery', @LockMode = 'Exclusive', "
            "@LockOwner = 'Session', @LockTimeout = 0; SELECT @result"
        )
        result = cursor.fetchone()
        if result is None or int(cast(int, result[0])) < 0:
            connection.rollback()
            return None
        locked = True
        now = clock.now()
        parameters: list[object] = [now.isoformat()]
        selection = ""
        if message_ids is not None:
            selection = " AND message_id IN (" + ",".join("?" for _ in message_ids) + ")"
            parameters.extend(message_ids)
        cursor.execute(
            "SELECT TOP (1) message_id, recipient, decision_id, deadline, expires_at, attempts "
            "FROM xs.notification_request WITH (UPDLOCK, READPAST) "
            "WHERE status = N'pending' AND next_attempt_at <= CAST(? AS datetimeoffset)"
            + selection
            + " ORDER BY received_at, message_id",
            *parameters,
        )
        row = cursor.fetchone()
        if row is None:
            connection.commit()
            return None
        message_id, recipient, decision_id, deadline, expires_at, attempts = row
        if _time(expires_at) <= now:
            cursor.execute(
                "UPDATE xs.notification_request SET status = N'expired' WHERE message_id = ?",
                message_id,
            )
            connection.commit()
            return "expired"
        connection.commit()
        notification = Notification(
            str(message_id),
            str(recipient),
            str(decision_id),
            _time(deadline),
            f"{link_base.rstrip('/')}/decisions/{quote(str(decision_id), safe='')}",
        )
        # Recheck validity after committing the claim, immediately before sending.
        if _time(expires_at) <= clock.now():
            status = "expired"
        else:
            try:
                channel.send(notification)
            except Exception:
                attempt = int(cast(int, attempts)) + 1
                status = "failed" if attempt >= max_attempts else "pending"
                cursor.execute(
                    "UPDATE xs.notification_request SET status = ?, attempts = ?, "
                    "next_attempt_at = CAST(? AS datetimeoffset) WHERE message_id = ?",
                    status,
                    attempt,
                    (clock.now() + timedelta(seconds=retry_delay_seconds)).isoformat(),
                    message_id,
                )
                connection.commit()
                return "failed" if status == "failed" else "waiting"
            status = "delivered"
        cursor.execute(
            "UPDATE xs.notification_request SET status = ?, "
            "delivered_at = CAST(? AS datetimeoffset) WHERE message_id = ?",
            status,
            clock.now().isoformat() if status == "delivered" else None,
            message_id,
        )
        connection.commit()
        return status
    except Exception:
        connection.rollback()
        raise
    finally:
        try:
            if locked:
                connection.rollback()
                cursor_stack.enter_context(closing(connection.cursor())).execute(
                    "EXEC sys.sp_releaseapplock @Resource = N'notification-service.delivery', "
                    "@LockOwner = 'Session'"
                )
                connection.commit()
        finally:
            cursor_stack.close()
            connection.close()
