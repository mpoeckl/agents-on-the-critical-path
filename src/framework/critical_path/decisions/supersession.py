"""Core proposal supersession under section 5.2."""

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import runs
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.transitions import DecisionState, LockedDecision, transition_command


def supersede(
    connection: Connection,
    *,
    decision_id: str,
    reason: str,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
) -> str:
    """Supersede an awaiting or approved version and request recalculation under section 5.2."""
    if reason not in {"supersession", "correction"}:
        raise ContentFreeError("refused:invalid-arguments")
    cursor = connection.cursor()
    try:
        decision = cursor.execute(
            "SELECT case_id FROM ops.decision WHERE decision_id = ?", decision_id
        ).fetchone()
        if decision is None:
            raise ContentFreeError("not-found")
        case_id = str(decision[0])
        case = cursor.execute(
            "SELECT correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        row = cursor.execute(
            "SELECT state, state_sequence, current_version FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
            decision_id,
            case_id,
        ).fetchone()
        if case is None or row is None:
            raise ContentFreeError("not-found")
        state, sequence, version = row
        if (
            state not in {"AwaitingDecision", "Approved"}
            or not isinstance(sequence, int)
            or not isinstance(version, int)
        ):
            raise ContentFreeError("state-conflict")
        actor = {"type": "system", "ref": "decision-service"}

        def guard(_cursor: Cursor, locked: LockedDecision) -> None:
            if locked.state not in {DecisionState.AWAITING_DECISION, DecisionState.APPROVED}:
                raise ContentFreeError("state-conflict")

        transition_command(
            cursor,
            writer,
            clock,
            cancellations,
            case_id=case_id,
            decision_id=decision_id,
            target=DecisionState.PROPOSED,
            event_type="proposal.superseded",
            outcome=reason,
            guard=guard,
            actor=actor,
            expected_sequence=sequence,
            expected_version=version,
        )
        cursor.execute(
            "UPDATE ops.proposal_version SET status = 'superseded', superseded_at = ? "
            "WHERE decision_id = ? AND version = ? AND status = 'current'",
            utc_timestamp(clock.now()),
            decision_id,
            version,
        )
        request_id = runs.request_run(cursor, clock, case_id, reason, decision_id=decision_id)
        connection.commit()
        return request_id
    except Exception:
        connection.rollback()
        raise
