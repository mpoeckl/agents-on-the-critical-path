"""Partner actions and cloud reports under sections 5.5, 6.2 and 7.6."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox, outbox
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.release import ReleaseContract

PARTNER_REQUEST_TYPE = "org.example.exchange.partner-request.v1"
PARTNER_REPORT_TYPE = "org.example.exchange.partner-report.v1"
CLOUD_EVENT_TYPES = frozenset(
    {
        "action.accepted",
        "action.refused",
        "action.expired",
        "screening.completed",
        "candidate.created",
        "injection.detected",
    }
)
_TRANSITION_EVENTS = {
    "Accepted": "action.accepted",
    "Refused": "action.refused",
    "Expired": "action.expired",
}


@dataclass(frozen=True, slots=True)
class PartnerRequest:
    """Identifiers of a partner request created under section 5.5."""

    action_id: str
    request_ref: str
    idempotency_key: str
    message_id: str


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


def _aware(value: object) -> bool:
    if not isinstance(value, datetime) or value.tzinfo is None:
        return False
    return value.utcoffset() is not None


def _sql_timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _unknown_action(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    action_id: str,
    case_id: str,
    correlation_id: str,
    message_id: str | None,
    from_state: str,
) -> None:
    writer.append(
        cursor,
        AuditRecord(
            chain_id=action_id,
            event_type="action.unknown",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            action_id=action_id,
            message_id=message_id,
            actor={"type": "workload", "ref": "boundary-gateway"},
            versions={"releaseContract": "partner-request@1"},
            evidence=(),
            outcome="unmatched",
            from_state=from_state,
            to_state="OutcomeUnknown",
        ),
    )


def request_partner(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    unit: str,
    catalogue: MessageCatalogue,
    contracts: Mapping[str, ReleaseContract],
    case_id: str,
    correlation_id: str,
    partner: str,
    code: str,
    quantity: int,
    due_date: str,
    expires_at: datetime,
    source: str,
    clock: Clock,
) -> PartnerRequest:
    """Write the partner action, audit record and outbox entry atomically, section 5.5."""
    now = clock.now()
    if (
        unit != "workflow-host"
        or not is_generated_id(case_id, IdPrefix.CASE)
        or not is_generated_id(correlation_id, IdPrefix.CORRELATION)
        or not isinstance(partner, str)
        or not isinstance(code, str)
        or type(quantity) is not int
        or not isinstance(due_date, str)
        or not _aware(expires_at)
        or not _aware(now)
        or expires_at <= now
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        parsed_due_date = date.fromisoformat(due_date)
    except ValueError:
        raise ContentFreeError("refused:invalid-arguments") from None

    action_id = new_id(IdPrefix.ACTION)
    request_ref = new_id(IdPrefix.REFERENCE)
    idempotency_key = f"request:{action_id}"
    record = {
        "request": {
            "requestRef": request_ref,
            "partner": partner,
            "code": code,
            "quantity": quantity,
            "dueDate": due_date,
        }
    }
    outbox_entry = outbox.produce(
        cursor,
        catalogue=catalogue,
        contracts=contracts,
        message_type=PARTNER_REQUEST_TYPE,
        record=record,
        local_objects={request_ref: action_id},
        source=source,
        correlation_id=correlation_id,
        now=now,
        idempotency_key=idempotency_key,
        expires_at=expires_at,
    )
    timestamp = _sql_timestamp(now)
    cursor.execute(
        "INSERT INTO ops.partner_request "
        "(action_id, request_ref, idempotency_key, case_id, correlation_id, partner, code, "
        "quantity, due_date, expires_at, state, last_sequence, message_id, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, N'Requested', 0, ?, ?, ?)",
        action_id,
        request_ref,
        idempotency_key,
        case_id,
        correlation_id,
        partner,
        code,
        quantity,
        parsed_due_date,
        _sql_timestamp(expires_at),
        outbox_entry.message_id,
        timestamp,
        timestamp,
    )
    writer.append(
        cursor,
        AuditRecord(
            chain_id=action_id,
            event_type="action.requested",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            action_id=action_id,
            message_id=outbox_entry.message_id,
            actor={"type": "workload", "ref": unit},
            versions={"releaseContract": "partner-request@1"},
            evidence=(),
            outcome="requested",
            occurred_at=utc_timestamp(now),
        ),
    )
    return PartnerRequest(action_id, request_ref, idempotency_key, outbox_entry.message_id)


def _refuse_report(
    cursor: Cursor,
    writer: AuditWriter,
    entry: inbox.InboxEntry,
    *,
    correlation_id: str,
) -> None:
    writer.append(
        cursor,
        AuditRecord(
            chain_id="unit:boundary-gateway",
            event_type="exchange.refused",
            zone="local",
            correlation_id=correlation_id,
            actor={"type": "workload", "ref": "boundary-gateway"},
            versions={},
            evidence=(),
            outcome="refused:unknown-request",
            message_id=entry.message_id,
        ),
    )


def _process_report(
    cursor: Cursor,
    writer: AuditWriter,
    catalogue: MessageCatalogue,
    entry: inbox.InboxEntry,
    *,
    now: datetime,
) -> tuple[str, tuple[str, str] | None]:
    message = entry.message
    data = message.get("data")
    if (
        entry.message_type != PARTNER_REPORT_TYPE
        or message.get("type") != PARTNER_REPORT_TYPE
        or message.get("id") != entry.message_id
        or not isinstance(data, dict)
        or not catalogue.validator(PARTNER_REPORT_TYPE).is_valid(data)
    ):
        raise ContentFreeError("refused:schema")
    correlation_id = message.get("correlationid")
    request_ref = data.get("requestRef")
    idempotency_key = message.get("idempotencykey")
    if (
        not isinstance(correlation_id, str)
        or not is_generated_id(correlation_id, IdPrefix.CORRELATION)
        or not isinstance(request_ref, str)
        or not isinstance(idempotency_key, str)
    ):
        raise ContentFreeError("refused:schema")

    released = cursor.execute(
        "SELECT local_object, recipient FROM ops.released_reference WITH (READCOMMITTEDLOCK) "
        "WHERE reference = ? "
        "AND DATALENGTH(reference) = DATALENGTH(CONVERT(nvarchar(255), ?)) "
        "AND message_type COLLATE Latin1_General_100_BIN2 = ? "
        "AND DATALENGTH(message_type) = DATALENGTH(CONVERT(nvarchar(255), ?))",
        request_ref,
        request_ref,
        PARTNER_REQUEST_TYPE,
        PARTNER_REQUEST_TYPE,
    ).fetchone()
    request = None
    if released is not None:
        request = cursor.execute(
            "SELECT action_id, request_ref, idempotency_key, case_id, correlation_id, partner, "
            "state, last_sequence FROM ops.partner_request WITH (UPDLOCK, HOLDLOCK) "
            "WHERE action_id = ?",
            released[0],
        ).fetchone()
    if (
        released is None
        or request is None
        or request[1] != request_ref
        or request[2] != idempotency_key
        or request[5] != data["partner"]
        or request[5] != entry.session_id
        or released[1] != request[5]
    ):
        _refuse_report(cursor, writer, entry, correlation_id=correlation_id)
        inbox.complete(cursor, entry, status="rejected", now=now)
        return "rejected", ("exchange.refused", "refused:unknown-request")

    action_id = str(request[0])
    case_id = str(request[3])
    request_correlation = str(request[4])
    partner = str(request[5])
    current_state = str(request[6])
    if not isinstance(request[7], int):
        raise ContentFreeError("refused:database-error")
    last_sequence = request[7]
    periodic = data["kind"] == "periodic"
    timestamp = _sql_timestamp(now)

    transitions = sorted(data["transitions"], key=lambda item: item["reportSequence"])
    for transition in transitions:
        sequence = transition["reportSequence"]
        if cursor.execute(
            "SELECT 1 FROM ops.cloud_report WHERE idempotency_key = ? AND report_sequence = ?",
            idempotency_key,
            sequence,
        ).fetchone():
            continue
        to_state = transition["toState"]
        event_type = _TRANSITION_EVENTS[to_state]
        if to_state == "Expired":
            actor = {"type": "workload", "ref": "exchange-relay"}
        else:
            # Reported partner transitions retain their external-system actor.
            actor = {"type": "system", "ref": partner}
        audit = writer.append(
            cursor,
            AuditRecord(
                chain_id=action_id,
                event_type=event_type,
                zone="cloud",
                correlation_id=request_correlation,
                case_id=case_id,
                action_id=action_id,
                message_id=entry.message_id,
                actor=actor,
                versions={"releaseContract": "partner-request@1"},
                evidence=(),
                outcome=to_state.lower(),
                occurred_at=transition["occurredAt"],
                late_entry=periodic,
                from_state=current_state,
                to_state=to_state,
                report_sequence=sequence,
            ),
        )
        cursor.execute(
            "INSERT INTO ops.cloud_report "
            "(idempotency_key, report_sequence, record_id, applied_at) VALUES (?, ?, ?, ?)",
            idempotency_key,
            sequence,
            audit.record_id,
            timestamp,
        )
        if sequence > last_sequence:
            current_state = to_state
            last_sequence = sequence

    cursor.execute(
        "UPDATE ops.partner_request SET state = ?, last_sequence = ?, updated_at = ? "
        "WHERE action_id = ?",
        current_state,
        last_sequence,
        timestamp,
        action_id,
    )
    if periodic and current_state != data["state"] and current_state != "OutcomeUnknown":
        _unknown_action(
            cursor,
            writer,
            action_id=action_id,
            case_id=case_id,
            correlation_id=request_correlation,
            message_id=entry.message_id,
            from_state=current_state,
        )
        cursor.execute(
            "UPDATE ops.partner_request SET state = N'OutcomeUnknown', updated_at = ? "
            "WHERE action_id = ?",
            timestamp,
            action_id,
        )
    inbox.complete(cursor, entry, status="applied", now=now)
    return "applied", None


def process_next_report(
    *,
    connection_factory: Callable[[], _OwnedConnection],
    writer: AuditWriter,
    catalogue: MessageCatalogue,
    clock: Clock,
    holder: str,
    source: str | None = None,
    max_attempts: int = 5,
    on_security_event: Callable[[str, str], None] | None = None,
) -> str | None:
    """Apply one partner report or retry its inbox entry, sections 7.1 and 7.6."""
    if type(max_attempts) is not int or max_attempts < 1:
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    try:
        entry = inbox.claim(
            connection,
            holder=holder,
            now=clock.now(),
            source=source,
            message_types=[PARTNER_REPORT_TYPE],
        )
        if entry is None:
            return None
        try:
            with closing(connection.cursor()) as cursor:
                status, security_event = _process_report(
                    cursor,
                    writer,
                    catalogue,
                    entry,
                    now=clock.now(),
                )
                connection.commit()
        except Exception:
            connection.rollback()
            return inbox.fail(
                connection,
                entry,
                writer=writer,
                unit="boundary-gateway",
                now=clock.now(),
                max_attempts=max_attempts,
            )
        if security_event is not None and on_security_event is not None:
            on_security_event(*security_event)
        return status
    finally:
        connection.close()


def mark_unmatched(
    connection_factory: Callable[[], _OwnedConnection],
    writer: AuditWriter,
    *,
    now: datetime,
    horizon_days: int = 14,
) -> int:
    """Mark overdue unreconciled partner actions unknown under section 7.9."""
    if not _aware(now) or type(horizon_days) is not int or horizon_days < 0:
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        timestamp = _sql_timestamp(now)
        cutoff = _sql_timestamp(now - timedelta(days=horizon_days))
        rows = cursor.execute(
            "SELECT action_id, case_id, correlation_id FROM ops.partner_request "
            "WITH (UPDLOCK, READPAST, ROWLOCK) "
            "WHERE state = N'Requested' AND expires_at < ? ORDER BY action_id",
            cutoff,
        ).fetchall()
        for action_id, case_id, correlation_id in rows:
            _unknown_action(
                cursor,
                writer,
                action_id=str(action_id),
                case_id=str(case_id),
                correlation_id=str(correlation_id),
                message_id=None,
                from_state="Requested",
            )
            cursor.execute(
                "UPDATE ops.partner_request SET state = N'OutcomeUnknown', updated_at = ? "
                "WHERE action_id = ? AND state = N'Requested'",
                timestamp,
                action_id,
            )
        connection.commit()
        return len(rows)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()
