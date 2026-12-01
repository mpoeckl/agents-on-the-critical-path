"""Decision expiry transactions under section 5.2."""

from datetime import datetime

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.transitions import DecisionState, LockedDecision, transition_command


class _ManualClock:
    def __init__(self, value: datetime) -> None:
        self._value = value

    def now(self) -> datetime:
        return self._value


def _due(cursor: Cursor, decision_id: str, now: datetime) -> bool:
    row = cursor.execute(
        "SELECT case_id, state, state_sequence, current_version, deadline "
        "FROM ops.decision WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
        decision_id,
    ).fetchone()
    if row is None:
        return False
    case_id, state, sequence, version, raw_deadline = row
    deadline = raw_deadline if isinstance(raw_deadline, datetime) else None
    if deadline is None:
        raise ContentFreeError("refused:database-error")
    if deadline.tzinfo is None:
        raise ContentFreeError("refused:database-error")
    if state in {"Proposed", "AwaitingDecision"}:
        return now >= deadline
    if state != "Approved" or not isinstance(version, int) or not isinstance(sequence, int):
        return False
    from critical_path.decisions.approvals import _requirements_met

    return _requirements_met(cursor, str(decision_id), version, now) is None


def expire_due(
    connection: Connection,
    writer: AuditWriter,
    now: datetime,
    cancellations: ActionCancellations,
    *,
    limit: int = 100,
) -> int:
    """Expire due decisions in one transaction per decision under section 5.2."""
    if (
        not isinstance(now, datetime)
        or now.tzinfo is None
        or now.utcoffset() is None
        or type(limit) is not int
        or limit < 1
    ):
        raise ContentFreeError("refused:invalid-arguments")
    timestamp = utc_timestamp(now)
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT TOP (?) decision_id FROM ops.decision WHERE "
                "(state IN ('Proposed', 'AwaitingDecision') AND deadline <= ?) "
                "OR (state = 'Approved' AND EXISTS (SELECT 1 FROM ops.approval AS a "
                "WHERE a.decision_id = ops.decision.decision_id AND a.replaced_at IS NULL "
                "AND a.valid_until <= ?)) ORDER BY deadline, decision_id",
                limit,
                timestamp,
                timestamp,
            )
            .fetchall()
        )
        decision_ids = [str(row[0]) for row in rows]
        connection.rollback()
    except Exception:
        connection.rollback()
        raise
    expired_count = 0
    clock: Clock = _ManualClock(now)
    for decision_id in decision_ids:
        cursor = connection.cursor()
        try:
            identity = cursor.execute(
                "SELECT case_id FROM ops.decision WHERE decision_id = ?", decision_id
            ).fetchone()
            if identity is None:
                connection.rollback()
                continue
            case_id = str(identity[0])
            case = cursor.execute(
                "SELECT correlation_id, state FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) "
                "WHERE case_id = ?",
                case_id,
            ).fetchone()
            row = cursor.execute(
                "SELECT state, state_sequence, current_version FROM ops.decision "
                "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
                decision_id,
                case_id,
            ).fetchone()
            if case is None or row is None:
                connection.rollback()
                continue
            state, sequence, version = row
            if (
                not isinstance(state, str)
                or not isinstance(sequence, int)
                or not isinstance(version, int)
            ):
                raise ContentFreeError("refused:database-error")
            if not _due(cursor, decision_id, now):
                connection.rollback()
                continue

            def guard(
                locked_cursor: Cursor,
                _locked: LockedDecision,
                current_decision_id: str = decision_id,
            ) -> None:
                if not _due(locked_cursor, current_decision_id, now):
                    raise ContentFreeError("state-conflict")

            actor = {"type": "system", "ref": "decision-service"}
            transition_command(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                target=DecisionState.EXPIRED,
                event_type="decision.expired",
                outcome="expired",
                guard=guard,
                actor=actor,
                expected_sequence=sequence,
                expected_version=version,
            )
            cases.settle(cursor, writer, clock, case_id, "Expired", "expired", actor)
            connection.commit()
            expired_count += 1
        except ContentFreeError as error:
            connection.rollback()
            if error.code == "state-conflict":
                continue
            raise
        except Exception:
            connection.rollback()
            raise
    return expired_count
