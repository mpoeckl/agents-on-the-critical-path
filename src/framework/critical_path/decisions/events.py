"""Transactional client events and position sequencing for sections 10.5 and 15.4."""

import re
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime

from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from .transitions import DecisionState

EVENT_TYPES = frozenset(
    {
        "case.opened",
        "case.updated",
        "case.escalated",
        "case.closed",
        "proposal.versioned",
        "proposal.superseded",
        "decision.queued",
        "decision.approved",
        "decision.consented",
        "decision.rejected",
        "decision.rechecked",
        "decision.expired",
        "decision.escalated",
        "decision.closed",
        "handoff.issued",
        "handoff.invalidated",
        "readback.observed",
        "reconciliation.recorded",
        "reconciliation.reason-recorded",
        "reconciliation.confirmed",
        "deviation.disposed",
        "action.requested",
        "action.accepted",
        "action.refused",
        "action.unknown",
        "action.status-queried",
        "action.cancel-requested",
        "action.cancelled",
        "action.expired",
        "action.converted",
    }
)
_UNIT = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
_STATES = {state.value for state in DecisionState} | {
    "Open",
    "Requested",
    "Accepted",
    "Refused",
    "CancellationPending",
    "Cancelled",
    "Converted",
}


@dataclass(frozen=True, slots=True)
class StreamEvent:
    """A positioned CloudEvent with an SSE position under section 10.5."""

    position: int
    event: dict[str, object]


def record(
    cursor: Cursor,
    writer: AuditWriter,
    draft: AuditRecord,
    *,
    unit: str,
    state_sequence: int | None = None,
    handoff_id: str | None = None,
) -> AuditRecord:
    """Append audit and eligible stream event in the caller's transaction, section 5.2."""
    if not isinstance(unit, str) or _UNIT.fullmatch(unit) is None:
        raise ContentFreeError("refused:invalid-arguments")
    if draft.event_type in EVENT_TYPES:
        ids = (
            (draft.case_id, IdPrefix.CASE),
            (draft.decision_id, IdPrefix.DECISION),
            (handoff_id, IdPrefix.HANDOFF),
            (draft.action_id, IdPrefix.ACTION),
            (draft.run_id, IdPrefix.RUN),
        )
        if (
            any(value is not None and not is_generated_id(value, prefix) for value, prefix in ids)
            or (draft.to_state is not None and draft.to_state not in _STATES)
            or (draft.version is not None and (type(draft.version) is not int or draft.version < 1))
            or (
                state_sequence is not None
                and (type(state_sequence) is not int or state_sequence < 1)
            )
            or (draft.decision_id is not None and state_sequence is None)
            or (draft.event_type.startswith("case.") and draft.case_id is None)
            or (draft.event_type.startswith("action.") and draft.action_id is None)
            or (
                draft.event_type.startswith(("decision.", "proposal."))
                and draft.decision_id is None
            )
            or (
                draft.event_type.startswith(
                    ("handoff.", "readback.", "reconciliation.", "deviation.")
                )
                and handoff_id is None
            )
        ):
            raise ContentFreeError("refused:invalid-arguments")
    appended = writer.append(cursor, draft)
    if draft.event_type in EVENT_TYPES:
        cursor.execute(
            """INSERT INTO ops.decision_event
               (event_id, event_type, source, occurred_at, case_id, decision_id, handoff_id,
                action_id, run_id, version, state, state_sequence)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            appended.record_id,
            appended.event_type,
            f"urn:{unit}",
            appended.recorded_at,
            appended.case_id,
            appended.decision_id,
            handoff_id,
            appended.action_id,
            appended.run_id,
            appended.version,
            appended.to_state,
            state_sequence,
        )
    return appended


def _integer(value: object) -> int:
    if not isinstance(value, int):
        raise ContentFreeError("refused:database-error")
    return value


def _lock_sequencer(cursor: Cursor) -> None:
    row = cursor.execute(
        """DECLARE @result int;
           EXEC @result = sys.sp_getapplock @Resource = 'ops.event_stream',
                @LockMode = 'Exclusive', @LockOwner = 'Transaction', @LockTimeout = 10000;
           SELECT @result"""
    ).fetchone()
    if row is None or _integer(row[0]) < 0:
        raise ContentFreeError("refused:database-error")


def assign_positions(connection: Connection) -> int:
    """Sequence committed unpositioned events without waiting for open rows, section 15.4."""
    cursors = ExitStack()
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
        _lock_sequencer(cursor)
        head_row = cursor.execute(
            "SELECT last_position FROM ops.stream_state WITH (UPDLOCK, HOLDLOCK) "
            "WHERE stream_id = 1"
        ).fetchone()
        if head_row is None:
            raise ContentFreeError("refused:database-error")
        position = _integer(head_row[0])
        rows = cursor.execute(
            """SELECT event_sequence FROM ops.decision_event WITH (UPDLOCK, READPAST, ROWLOCK)
               WHERE position IS NULL ORDER BY event_sequence"""
        ).fetchall()
        for row in rows:
            position += 1
            cursor.execute(
                "UPDATE ops.decision_event SET position = ? WHERE event_sequence = ?",
                position,
                row[0],
            )
        cursor.execute(
            "UPDATE ops.stream_state SET last_position = ? WHERE stream_id = 1", position
        )
        connection.commit()
        return len(rows)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def head(cursor: Cursor) -> int:
    """Return the last assigned position, including purged positions, under section 10.5."""
    row = cursor.execute(
        "SELECT last_position FROM ops.stream_state WHERE stream_id = 1"
    ).fetchone()
    if row is None:
        raise ContentFreeError("refused:database-error")
    return _integer(row[0])


def read_after(cursor: Cursor, position: int, limit: int) -> list[StreamEvent]:
    """Read positioned events after a retained cursor under section 10.5."""
    if type(position) is not int or position < 0 or type(limit) is not int or limit <= 0:
        raise ContentFreeError("refused:invalid-arguments")
    row = cursor.execute(
        "SELECT purge_watermark FROM ops.stream_state WITH (HOLDLOCK) WHERE stream_id = 1"
    ).fetchone()
    if row is None:
        raise ContentFreeError("refused:database-error")
    if position < _integer(row[0]):
        raise ContentFreeError("cursor-expired")
    # Avoid scanning unpositioned, uncommitted events while retaining ordered reads.
    rows = cursor.execute(
        """SELECT TOP (?) position, event_id, event_type, source, occurred_at, case_id,
                  decision_id, handoff_id, action_id, run_id, version, state, state_sequence
           FROM ops.decision_event WITH (INDEX(UX_ops_decision_event_position))
           WHERE position > ? ORDER BY position""",
        limit,
        position,
    ).fetchall()
    result = []
    for row in rows:
        pos, event_id, event_type, source, occurred, *values = row
        data = {
            key: value
            for key, value in zip(
                (
                    "caseId",
                    "decisionId",
                    "handoffId",
                    "actionId",
                    "runId",
                    "version",
                    "state",
                    "stateSequence",
                ),
                values,
                strict=True,
            )
            if value is not None
        }
        time = utc_timestamp(occurred) if isinstance(occurred, datetime) else str(occurred)
        result.append(
            StreamEvent(
                _integer(pos),
                {
                    "specversion": "1.0",
                    "id": str(event_id),
                    "type": str(event_type),
                    "source": str(source),
                    "time": time,
                    "datacontenttype": "application/json",
                    "data": data,
                },
            )
        )
    return result


def purge(connection: Connection, older_than: datetime) -> int:
    """Delete old positioned events and advance the watermark under section 10.5."""
    try:
        timestamp = utc_timestamp(older_than)
    except (TypeError, ValueError, AttributeError):
        raise ContentFreeError("refused:invalid-arguments") from None
    cursors = ExitStack()
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
        _lock_sequencer(cursor)
        state = cursor.execute(
            """SELECT last_position, purge_watermark FROM ops.stream_state
               WITH (UPDLOCK, HOLDLOCK) WHERE stream_id = 1"""
        ).fetchone()
        if state is None:
            raise ContentFreeError("refused:database-error")
        deleted = cursor.execute(
            """DELETE FROM ops.decision_event OUTPUT DELETED.position
               WHERE position IS NOT NULL AND occurred_at < ?""",
            timestamp,
        ).fetchall()
        end = max((_integer(row[0]) for row in deleted), default=_integer(state[1]))
        end = max(end, _integer(state[1]))
        cursor.execute("UPDATE ops.stream_state SET purge_watermark = ? WHERE stream_id = 1", end)
        connection.commit()
        return len(deleted)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()
