"""Outbox dispatch and leader leasing under sections 7.5, 7.9 and 7.10."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from critical_path.actions.retry import retry_delay_seconds
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import envelope
from critical_path.exchange.catalogue import MessageCatalogue, MessageType
from critical_path.exchange.outbox import SqlReferenceLookup
from critical_path.exchange.release import ReleaseContract, ReleaseRefused, check_release
from critical_path.exchange.servicebus import ServiceBusTransport

_UNIT_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_MAX_TEXT_LENGTH = 255


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """Summarise one outbox dispatch pass under section 7.5."""

    sent: int
    expired: int
    refused: int
    failed: int
    oldest_pending_seconds: float | None


@dataclass(frozen=True, slots=True)
class _OutboxEntry:
    message_id: str
    source: str
    message_type: str
    recipient: str
    session_id: str | None
    envelope: dict[str, Any]
    expires_at: datetime | None
    attempts: int
    created_at: datetime

    @property
    def session_key(self) -> str:
        return self.session_id if self.session_id is not None else self.message_id


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


class _Transport(Protocol):
    def send(
        self,
        queue: str,
        *,
        message_id: str,
        body: bytes,
        session_id: str | None = None,
        time_to_live: timedelta | None = None,
        correlation_id: str | None = None,
    ) -> None: ...


def _arguments(
    *,
    zone: object,
    unit: object,
    holder: object,
    source: object,
    limit: object,
    lease_seconds: object,
    now: object,
) -> None:
    if (
        not isinstance(zone, str)
        or zone not in {"local", "cloud"}
        or not isinstance(unit, str)
        or _UNIT_PATTERN.fullmatch(unit) is None
        or not isinstance(holder, str)
        or not holder
        or len(holder) > _MAX_TEXT_LENGTH
        or (
            source is not None
            and (not isinstance(source, str) or not source or len(source) > _MAX_TEXT_LENGTH)
        )
        or type(limit) is not int
        or limit < 1
        or type(lease_seconds) is not int
        or lease_seconds < 1
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
    ):
        raise ContentFreeError("refused:invalid-arguments")


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _take_lease(
    connection_factory: Callable[[], _OwnedConnection],
    *,
    holder: str,
    now: datetime,
    lease_seconds: int,
) -> bool:
    connection = connection_factory()
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        row = cursor.execute(
            "SELECT holder, expires_at FROM ops.outbox_lease WITH (UPDLOCK, HOLDLOCK) "
            "WHERE lease_name = N'dispatcher'"
        ).fetchone()
        if row is None:
            cursor.execute(
                "INSERT INTO ops.outbox_lease (lease_name, holder, expires_at) "
                "VALUES (N'dispatcher', ?, ?)",
                holder,
                _timestamp(now + timedelta(seconds=lease_seconds)),
            )
        else:
            lease_holder, expires_at = row
            if (
                not isinstance(lease_holder, str)
                or not isinstance(expires_at, datetime)
                or expires_at.tzinfo is None
                or expires_at.utcoffset() is None
            ):
                raise ContentFreeError("refused:database-error")
            if lease_holder != holder and expires_at > now:
                connection.commit()
                return False
            cursor.execute(
                "UPDATE ops.outbox_lease SET holder = ?, expires_at = ? "
                "WHERE lease_name = N'dispatcher'",
                holder,
                _timestamp(now + timedelta(seconds=lease_seconds)),
            )
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _renew_lease(
    connection_factory: Callable[[], _OwnedConnection],
    *,
    holder: str,
    now: datetime,
    lease_seconds: int,
) -> bool:
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        result = cursor_stack.enter_context(closing(connection.cursor())).execute(
            "UPDATE ops.outbox_lease SET expires_at = ? "
            "WHERE lease_name = N'dispatcher' AND holder = ?",
            _timestamp(now + timedelta(seconds=lease_seconds)),
            holder,
        )
        renewed = getattr(result, "rowcount", 0) == 1
        connection.commit()
        return renewed
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _entry(row: tuple[object, ...]) -> _OutboxEntry:
    (
        message_id,
        source,
        message_type,
        recipient,
        session_id,
        envelope,
        expires_at,
        attempts,
        created_at,
    ) = row
    try:
        decoded = json.loads(str(envelope))
    except (TypeError, ValueError):
        raise ContentFreeError("refused:database-error") from None
    if (
        not isinstance(message_id, str)
        or not isinstance(source, str)
        or not isinstance(message_type, str)
        or not isinstance(recipient, str)
        or (session_id is not None and not isinstance(session_id, str))
        or not isinstance(decoded, dict)
        or (expires_at is not None and not isinstance(expires_at, datetime))
        or type(attempts) is not int
        or not isinstance(created_at, datetime)
    ):
        raise ContentFreeError("refused:database-error")
    return _OutboxEntry(
        message_id,
        source,
        message_type,
        recipient,
        session_id,
        decoded,
        expires_at,
        attempts,
        created_at,
    )


def _select_entry(
    connection_factory: Callable[[], _OwnedConnection],
    *,
    now: datetime,
    source: str | None,
) -> _OutboxEntry | None:
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        row = (
            cursor_stack.enter_context(closing(connection.cursor()))
            .execute(
                "SELECT TOP (1) entry.message_id, entry.source, entry.message_type, "
                "entry.recipient, entry.session_id, entry.envelope, entry.expires_at, "
                "entry.attempts, entry.created_at FROM ops.outbox_entry AS entry "
                "WHERE entry.status = N'pending' AND entry.next_attempt_at <= ? "
                "AND (? IS NULL OR entry.source = ?) "
                "AND NOT EXISTS (SELECT 1 FROM ops.outbox_entry AS earlier "
                "WHERE earlier.status IN (N'pending', N'refused') "
                "AND ((entry.session_id IS NOT NULL AND earlier.session_id = entry.session_id) "
                "OR (entry.session_id IS NULL AND earlier.session_id IS NULL "
                "AND earlier.message_id = entry.message_id)) "
                "AND (earlier.created_at < entry.created_at OR "
                "(earlier.created_at = entry.created_at AND "
                "earlier.message_id < entry.message_id))) "
                "ORDER BY entry.created_at, entry.message_id",
                utc_timestamp(now),
                source,
                source,
            )
            .fetchone()
        )
        connection.commit()
        return _entry(row) if row is not None else None
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _record_status(
    connection_factory: Callable[[], _OwnedConnection],
    entry: _OutboxEntry,
    *,
    writer: AuditWriter,
    zone: str,
    unit: str,
    status: str,
    now: datetime,
) -> bool:
    connection = connection_factory()
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        result = cursor.execute(
            "UPDATE ops.outbox_entry SET status = ?, outcome = ?, "
            "sent_at = CASE WHEN ? = N'sent' THEN ? ELSE sent_at END, updated_at = ? "
            "WHERE message_id = ? AND status = N'pending'",
            status,
            status,
            status,
            _timestamp(now),
            _timestamp(now),
            entry.message_id,
        )
        if getattr(result, "rowcount", 0) != 1:
            connection.commit()
            return False
        writer.append(
            cursor,
            AuditRecord(
                chain_id=f"unit:{unit}",
                event_type=f"exchange.{status}",
                zone=zone,
                correlation_id=entry.envelope["correlationid"],
                actor={"type": "workload", "ref": unit},
                versions={},
                evidence=(),
                outcome=status,
                message_id=entry.message_id,
            ),
        )
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _record_refusal(
    connection_factory: Callable[[], _OwnedConnection],
    entry: _OutboxEntry,
    *,
    writer: AuditWriter,
    unit: str,
    code: str,
    release_refusal: bool,
    now: datetime,
) -> bool:
    connection = connection_factory()
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        result = cursor.execute(
            "UPDATE ops.outbox_entry SET status = N'refused', outcome = ?, updated_at = ? "
            "WHERE message_id = ? AND status = N'pending'",
            code,
            _timestamp(now),
            entry.message_id,
        )
        if getattr(result, "rowcount", 0) != 1:
            connection.commit()
            return False
        common = {
            "chain_id": f"unit:{unit}",
            "zone": "local",
            "correlation_id": entry.envelope["correlationid"],
            "actor": {"type": "workload", "ref": unit},
            "versions": {},
            "evidence": (),
            "outcome": code,
            "message_id": entry.message_id,
        }
        writer.append(cursor, AuditRecord(event_type="exchange.refused", **common))
        if release_refusal:
            writer.append(cursor, AuditRecord(event_type="release.refused", **common))
        connection.commit()
        return True
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _check_boundary(
    connection_factory: Callable[[], _OwnedConnection],
    entry: _OutboxEntry,
    *,
    item: MessageType,
    catalogue: MessageCatalogue,
    contracts: Mapping[str, ReleaseContract],
    now: datetime,
) -> None:
    checked = envelope.check(
        envelope.encode(entry.envelope),
        queue=catalogue.queue(entry.message_type),
        catalogue=catalogue,
        now=now,
    )
    release_contract = item.release_contract
    if release_contract is None or release_contract not in contracts:
        raise ReleaseRefused("refused:release-contract")

    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        row = cursor.execute(
            "SELECT COUNT_BIG(*) FROM ops.outbox_entry "
            "WHERE message_type = ? AND recipient = ? AND sent_at >= ? AND sent_at <= ?",
            entry.message_type,
            entry.recipient,
            _timestamp(day),
            _timestamp(now),
        ).fetchone()
        if row is None or type(row[0]) is not int:
            raise ContentFreeError("refused:database-error")
        check_release(
            contracts[release_contract],
            checked.envelope["data"],
            recipient=entry.recipient,
            data_class=checked.envelope["dataclass"],
            references=SqlReferenceLookup(cursor),
            now=now,
            sent_today=row[0],
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _record_failure(
    connection_factory: Callable[[], _OwnedConnection],
    entry: _OutboxEntry,
    *,
    now: datetime,
) -> None:
    attempts = entry.attempts + 1
    next_attempt = now + timedelta(seconds=retry_delay_seconds(attempts))
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        result = cursor_stack.enter_context(closing(connection.cursor())).execute(
            "UPDATE ops.outbox_entry SET attempts = attempts + 1, next_attempt_at = ?, "
            "outcome = N'exchange-unavailable', updated_at = ? "
            "WHERE message_id = ? AND status = N'pending'",
            _timestamp(next_attempt),
            _timestamp(now),
            entry.message_id,
        )
        if getattr(result, "rowcount", 0) != 1:
            raise ContentFreeError("state-conflict")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _oldest_pending_seconds(
    connection_factory: Callable[[], _OwnedConnection],
    *,
    source: str | None,
    now: datetime,
) -> float | None:
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        row = (
            cursor_stack.enter_context(closing(connection.cursor()))
            .execute(
                "SELECT MIN(created_at) FROM ops.outbox_entry "
                "WHERE status = N'pending' AND (? IS NULL OR source = ?)",
                source,
                source,
            )
            .fetchone()
        )
        connection.commit()
        if row is None or row[0] is None:
            return None
        created_at = row[0]
        if not isinstance(created_at, datetime) or created_at.tzinfo is None:
            raise ContentFreeError("refused:database-error")
        return max(0.0, (now - created_at).total_seconds())
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def release_lease(
    connection_factory: Callable[[], _OwnedConnection],
    holder: str,
) -> None:
    """Delete the dispatcher lease only when held by this instance, section 7.5."""
    if not isinstance(holder, str) or not holder or len(holder) > _MAX_TEXT_LENGTH:
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        cursor_stack.enter_context(closing(connection.cursor())).execute(
            "DELETE FROM ops.outbox_lease WHERE lease_name = N'dispatcher' AND holder = ?",
            holder,
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def dispatch_pass(
    connection_factory: Callable[[], _OwnedConnection],
    transport: ServiceBusTransport | _Transport,
    catalogue: MessageCatalogue,
    *,
    zone: str,
    unit: str,
    holder: str,
    writer: AuditWriter,
    clock: Clock,
    contracts: Mapping[str, ReleaseContract] | None = None,
    on_security_event: Callable[[str, str], None] | None = None,
    source: str | None = None,
    limit: int = 50,
    lease_seconds: int = 30,
) -> DispatchResult:
    """Dispatch ordered outbox entries under a database lease, sections 7.5, 7.9 and 7.10."""
    now = clock.now()
    _arguments(
        zone=zone,
        unit=unit,
        holder=holder,
        source=source,
        limit=limit,
        lease_seconds=lease_seconds,
        now=now,
    )
    if not isinstance(catalogue, MessageCatalogue):
        raise ContentFreeError("refused:invalid-arguments")
    if not _take_lease(
        connection_factory,
        holder=holder,
        now=now,
        lease_seconds=lease_seconds,
    ):
        return DispatchResult(0, 0, 0, 0, None)

    sent = expired = refused = failed = 0
    for _ in range(limit):
        now = clock.now()
        entry = _select_entry(
            connection_factory,
            now=now,
            source=source,
        )
        if entry is None:
            break
        if not _renew_lease(
            connection_factory,
            holder=holder,
            now=now,
            lease_seconds=lease_seconds,
        ):
            break
        try:
            item = catalogue.type(entry.message_type)
        except KeyError:
            raise ContentFreeError("refused:database-error") from None
        expiry = entry.expires_at
        if item.request and (
            not isinstance(expiry, datetime) or expiry.tzinfo is None or expiry.utcoffset() is None
        ):
            raise ContentFreeError("refused:database-error")
        if expiry is not None and expiry.astimezone(UTC) <= now.astimezone(UTC):
            if _record_status(
                connection_factory,
                entry,
                writer=writer,
                zone=zone,
                unit=unit,
                status="expired",
                now=now,
            ):
                expired += 1
            continue

        if contracts is not None:
            try:
                _check_boundary(
                    connection_factory,
                    entry,
                    item=item,
                    catalogue=catalogue,
                    contracts=contracts,
                    now=now,
                )
            except (envelope.EnvelopeRefused, ReleaseRefused) as error:
                release_refusal = isinstance(error, ReleaseRefused)
                event_type = "release.refused" if release_refusal else "exchange.refused"
                if _record_refusal(
                    connection_factory,
                    entry,
                    writer=writer,
                    unit=unit,
                    code=error.code,
                    release_refusal=release_refusal,
                    now=now,
                ):
                    if on_security_event is not None:
                        on_security_event(event_type, error.code)
                    refused += 1
                continue

        if item.request:
            if expiry is None:
                raise ContentFreeError("refused:database-error")
            time_to_live = expiry.astimezone(UTC) - now.astimezone(UTC)
        else:
            if item.time_to_live_seconds is None:
                raise ContentFreeError("refused:database-error")
            time_to_live = timedelta(seconds=item.time_to_live_seconds)
        try:
            transport.send(
                catalogue.queue(entry.message_type),
                message_id=entry.message_id,
                body=envelope.encode(entry.envelope),
                session_id=entry.session_id,
                time_to_live=time_to_live,
                correlation_id=entry.envelope["correlationid"],
            )
        except ContentFreeError as error:
            if error.code != "exchange-unavailable":
                raise
            _record_failure(connection_factory, entry, now=now)
            failed += 1
            break
        if _record_status(
            connection_factory,
            entry,
            writer=writer,
            zone=zone,
            unit=unit,
            status="sent",
            now=clock.now(),
        ):
            sent += 1

    oldest = _oldest_pending_seconds(connection_factory, source=source, now=clock.now())
    return DispatchResult(sent, expired, refused, failed, oldest)


def replay(
    connection_factory: Callable[[], _OwnedConnection],
    *,
    message_ids: Iterable[str],
    now: datetime,
    replay_window_days: int = 7,
) -> int:
    """Return sent entries to pending within the replay window under section 7.5."""
    if (
        isinstance(message_ids, str)
        or not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(replay_window_days) is not int
        or replay_window_days < 0
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        ids = tuple(dict.fromkeys(message_ids))
        cutoff = now.astimezone(UTC) - timedelta(days=replay_window_days)
    except (OverflowError, TypeError):
        raise ContentFreeError("refused:invalid-arguments") from None
    if any(not isinstance(message_id, str) or not message_id for message_id in ids):
        raise ContentFreeError("refused:invalid-arguments")
    if not ids:
        return 0
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        result = cursor_stack.enter_context(closing(connection.cursor())).execute(
            "UPDATE ops.outbox_entry SET status = N'pending', next_attempt_at = ?, "
            "outcome = N'replayed', updated_at = ? "
            "WHERE status = N'sent' AND sent_at >= ? AND sent_at <= ? "
            "AND message_id IN (SELECT value FROM OPENJSON(?))",
            _timestamp(now),
            _timestamp(now),
            _timestamp(cutoff),
            _timestamp(now),
            json.dumps(ids),
        )
        count = getattr(result, "rowcount", 0)
        if type(count) is not int or count < 0:
            raise ContentFreeError("refused:database-error")
        connection.commit()
        return count
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()
