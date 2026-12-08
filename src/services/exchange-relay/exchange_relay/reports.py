"""Partner request expiry and reconciliation reports under sections 5.7 and 7.9."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import UTC, datetime, timedelta
from typing import Protocol

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import outbox
from critical_path.exchange.catalogue import MessageCatalogue

_PARTNER_REPORT_TYPE = "org.example.exchange.partner-report.v1"
_CLOUD_SOURCE = "urn:zone:cloud:exchange-relay"


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


def _arguments(now: datetime, partner: str | None) -> str:
    if (
        now.tzinfo is None
        or now.utcoffset() is None
        or (partner is not None and (not isinstance(partner, str) or not partner))
    ):
        raise ContentFreeError("refused:invalid-arguments")
    return now.astimezone(UTC).isoformat(timespec="microseconds")


def _report(
    cursor: Cursor,
    *,
    catalogue: MessageCatalogue,
    request_ref: str,
    partner: str,
    idempotency_key: str,
    correlation_id: str,
    state: str,
    sequence: int,
    transitions: list[dict[str, object]],
    now: datetime,
    kind: str,
    source: str,
) -> None:
    outbox.enqueue(
        cursor,
        catalogue=catalogue,
        message_type=_PARTNER_REPORT_TYPE,
        data={
            "requestRef": request_ref,
            "partner": partner,
            "kind": kind,
            "state": state,
            "transitions": transitions,
        },
        source=source,
        correlation_id=correlation_id,
        now=now,
        session_id=partner,
        idempotency_key=idempotency_key,
        sequence=sequence,
    )


def expire_requests(
    *,
    connection_factory: Callable[[], _OwnedConnection],
    writer: AuditWriter,
    catalogue: MessageCatalogue,
    clock: Clock,
    partner: str | None = None,
    source: str = _CLOUD_SOURCE,
) -> int:
    """Expire due partner requests with their cloud record and report in one transaction."""
    now = clock.now()
    timestamp = _arguments(now, partner)
    count = 0
    while True:
        connection = connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            query = (
                "SELECT TOP (1) request_ref, partner, idempotency_key, correlation_id, "
                "last_sequence FROM xs.partner_request WITH (UPDLOCK, READPAST, ROWLOCK) "
                "WHERE state = N'Requested' AND expires_at <= ?"
            )
            parameters: tuple[object, ...] = (timestamp,)
            if partner is not None:
                query += " AND partner = ?"
                parameters += (partner,)
            row = cursor.execute(
                query + " ORDER BY expires_at, request_ref", *parameters
            ).fetchone()
            if row is None:
                connection.commit()
                return count

            request_ref, request_partner, key, correlation_id, last_sequence = row
            if not isinstance(last_sequence, int):
                raise ContentFreeError("refused:database-error")
            sequence = int(last_sequence) + 1
            occurred_at = utc_timestamp(now)
            cursor.execute(
                "INSERT INTO xs.partner_request_transition "
                "(request_ref, report_sequence, to_state, occurred_at, actor, partner) "
                "VALUES (?, ?, N'Expired', ?, N'exchange-relay', ?)",
                request_ref,
                sequence,
                occurred_at,
                request_partner,
            )
            cursor.execute(
                "UPDATE xs.partner_request SET state = N'Expired', last_sequence = ?, "
                "updated_at = ? WHERE request_ref = ? AND state = N'Requested'",
                sequence,
                timestamp,
                request_ref,
            )
            report = outbox.enqueue(
                cursor,
                catalogue=catalogue,
                message_type=_PARTNER_REPORT_TYPE,
                data={
                    "requestRef": str(request_ref),
                    "partner": str(request_partner),
                    "kind": "transition",
                    "state": "Expired",
                    "transitions": [
                        {
                            "reportSequence": sequence,
                            "toState": "Expired",
                            "occurredAt": occurred_at,
                            "actor": "exchange-relay",
                        }
                    ],
                },
                source=source,
                correlation_id=str(correlation_id),
                now=now,
                session_id=str(request_partner),
                idempotency_key=str(key),
                sequence=sequence,
            )
            writer.append(
                cursor,
                AuditRecord(
                    chain_id="unit:exchange-relay",
                    event_type="action.expired",
                    zone="cloud",
                    correlation_id=str(correlation_id),
                    actor={"type": "workload", "ref": "exchange-relay"},
                    versions={},
                    evidence=(),
                    outcome="expired",
                    occurred_at=occurred_at,
                    message_id=report.message_id,
                    to_state="Expired",
                    report_sequence=sequence,
                ),
            )
            connection.commit()
            count += 1
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()


def periodic_report(
    *,
    connection_factory: Callable[[], _OwnedConnection],
    catalogue: MessageCatalogue,
    clock: Clock,
    horizon_days: int = 14,
    partner: str | None = None,
    source: str = _CLOUD_SOURCE,
) -> int:
    """Report open and recently closed requests with all transitions under section 7.9."""
    now = clock.now()
    _arguments(now, partner)
    if type(horizon_days) is not int or horizon_days < 0:
        raise ContentFreeError("refused:invalid-arguments")
    cutoff_datetime = now.astimezone(UTC) - timedelta(days=horizon_days)
    cutoff = cutoff_datetime.isoformat(timespec="microseconds")
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        query = (
            "SELECT request_ref FROM xs.partner_request "
            "WHERE state = N'Requested' OR updated_at >= ?"
        )
        parameters: tuple[object, ...] = (cutoff,)
        if partner is not None:
            query = (
                "SELECT request_ref FROM xs.partner_request "
                "WHERE (state = N'Requested' OR updated_at >= ?) AND partner = ?"
            )
            parameters += (partner,)
        request_refs = [
            str(row[0])
            for row in cursor_stack.enter_context(closing(connection.cursor()))
            .execute(query, *parameters)
            .fetchall()
        ]
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()

    count = 0
    for request_ref in request_refs:
        connection = connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = cursor.execute(
                "SELECT partner, idempotency_key, correlation_id, state, last_sequence, updated_at "
                "FROM xs.partner_request WITH (UPDLOCK, HOLDLOCK) WHERE request_ref = ?",
                request_ref,
            ).fetchone()
            if row is None:
                connection.commit()
                continue
            if not isinstance(row[5], datetime):
                raise ContentFreeError("refused:database-error")
            if (row[3] != "Requested" and row[5] < cutoff_datetime) or (
                partner is not None and row[0] != partner
            ):
                connection.commit()
                continue
            request_partner, key, correlation_id, state, last_sequence, _updated_at = row
            if not isinstance(last_sequence, int):
                raise ContentFreeError("refused:database-error")
            transition_rows = cursor.execute(
                "SELECT report_sequence, to_state, occurred_at, actor "
                "FROM xs.partner_request_transition WITH (HOLDLOCK) "
                "WHERE request_ref = ? ORDER BY report_sequence",
                request_ref,
            ).fetchall()
            transitions: list[dict[str, object]] = []
            for item in transition_rows:
                if (
                    not isinstance(item[0], int)
                    or not isinstance(item[1], str)
                    or not isinstance(item[2], datetime)
                    or not isinstance(item[3], str)
                ):
                    raise ContentFreeError("refused:database-error")
                transitions.append(
                    {
                        "reportSequence": item[0],
                        "toState": item[1],
                        "occurredAt": utc_timestamp(item[2]),
                        "actor": item[3],
                    }
                )
            _report(
                cursor,
                catalogue=catalogue,
                request_ref=str(request_ref),
                partner=str(request_partner),
                idempotency_key=str(key),
                correlation_id=str(correlation_id),
                state=str(state),
                sequence=last_sequence,
                transitions=transitions,
                now=now,
                kind="periodic",
                source=source,
            )
            connection.commit()
            count += 1
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()
    return count
