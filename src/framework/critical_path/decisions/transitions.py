"""Decision transition data and commands under sections 5.2 and 5.5."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import actors, evidence
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from .interfaces import ActionCancellations


class DecisionState(StrEnum):
    """Canonical decision states from section 5.2."""

    PROPOSED = "Proposed"
    AWAITING_DECISION = "AwaitingDecision"
    APPROVED = "Approved"
    HANDED_OFF = "HandedOff"
    COMMITTED_AS_APPROVED = "CommittedAsApproved"
    COMMITTED_WITH_DEVIATION = "CommittedWithDeviation"
    CONFLICT = "Conflict"
    OUTCOME_UNKNOWN = "OutcomeUnknown"
    CLOSED = "Closed"
    REJECTED = "Rejected"
    EXPIRED = "Expired"
    ESCALATED = "Escalated"


FINAL_STATES = frozenset(
    {DecisionState.CLOSED, DecisionState.REJECTED, DecisionState.EXPIRED, DecisionState.ESCALATED}
)

TRANSITIONS = MappingProxyType(
    {
        DecisionState.PROPOSED: frozenset(
            {
                DecisionState.AWAITING_DECISION,
                DecisionState.ESCALATED,
                DecisionState.EXPIRED,
                DecisionState.CLOSED,
            }
        ),
        DecisionState.AWAITING_DECISION: frozenset(
            {
                DecisionState.APPROVED,
                DecisionState.REJECTED,
                DecisionState.CLOSED,
                DecisionState.EXPIRED,
                DecisionState.PROPOSED,
            }
        ),
        DecisionState.APPROVED: frozenset(
            {
                DecisionState.HANDED_OFF,
                DecisionState.PROPOSED,
                DecisionState.EXPIRED,
                DecisionState.CLOSED,
            }
        ),
        DecisionState.HANDED_OFF: frozenset(
            {
                DecisionState.COMMITTED_AS_APPROVED,
                DecisionState.COMMITTED_WITH_DEVIATION,
                DecisionState.CONFLICT,
                DecisionState.OUTCOME_UNKNOWN,
                DecisionState.PROPOSED,
                DecisionState.CLOSED,
            }
        ),
        DecisionState.COMMITTED_AS_APPROVED: frozenset({DecisionState.CLOSED}),
        DecisionState.COMMITTED_WITH_DEVIATION: frozenset(
            {DecisionState.CLOSED, DecisionState.PROPOSED}
        ),
        DecisionState.CONFLICT: frozenset({DecisionState.CLOSED}),
        DecisionState.OUTCOME_UNKNOWN: frozenset(
            {DecisionState.HANDED_OFF, DecisionState.EXPIRED, DecisionState.CLOSED}
        ),
        **{state: frozenset() for state in FINAL_STATES},
    }
)

TRANSITION_OUTCOMES = MappingProxyType(
    {
        (DecisionState.PROPOSED, DecisionState.CLOSED): frozenset({"handled-outside"}),
        (DecisionState.APPROVED, DecisionState.CLOSED): frozenset({"handled-outside"}),
        (DecisionState.HANDED_OFF, DecisionState.CLOSED): frozenset({"handled-outside"}),
        (DecisionState.COMMITTED_AS_APPROVED, DecisionState.CLOSED): frozenset(
            {"reconciled", "handled-outside"}
        ),
        (DecisionState.COMMITTED_WITH_DEVIATION, DecisionState.CLOSED): frozenset(
            {"reconciled", "deviation", "handled-outside"}
        ),
        (DecisionState.CONFLICT, DecisionState.CLOSED): frozenset({"conflict", "handled-outside"}),
        (DecisionState.OUTCOME_UNKNOWN, DecisionState.CLOSED): frozenset(
            {"not-verified", "handled-outside"}
        ),
    }
)


def can_transition(source: DecisionState | str, target: DecisionState | str) -> bool:
    """Check a transition against the diagram and section 5.6."""
    try:
        return DecisionState(target) in TRANSITIONS[DecisionState(source)]
    except (ValueError, KeyError):
        return False


def require_transition(source: DecisionState | str, target: DecisionState | str) -> None:
    """Refuse transitions outside the diagram and section 5.6."""
    if not can_transition(source, target):
        raise ContentFreeError("state-conflict")


@dataclass(frozen=True, slots=True)
class LockedDecision:
    """The state checked by a command guard in the transaction, section 5.2."""

    case_id: str
    decision_id: str
    state: DecisionState
    sequence: int
    version: int | None
    deadline: datetime


def transition_command(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    *,
    case_id: str,
    decision_id: str,
    target: DecisionState,
    event_type: str,
    outcome: str,
    guard: Callable[[Cursor, LockedDecision], None],
    actor: dict[str, str],
    person_directory_id: str | None = None,
    expected_sequence: int | None = None,
    expected_version: int | None = None,
    selected_option: str | None = None,
    handoff_id: str | None = None,
    evidence_hashes: tuple[str, ...] = (),
) -> int:
    """Apply a guarded state change, audit and cancellations in one transaction, section 5.2.

    The caller owns commit and rollback. The guard enforces command-specific conditions under
    the locks, including approval quorum, supersession and case closure authority.
    """
    from . import events

    if not isinstance(target, DecisionState) or not callable(guard):
        raise ContentFreeError("refused:invalid-arguments")
    if expected_sequence is not None and (
        type(expected_sequence) is not int or expected_sequence < 1
    ):
        raise ContentFreeError("refused:invalid-arguments")
    if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
        raise ContentFreeError("refused:invalid-arguments")
    if target == DecisionState.APPROVED and not selected_option:
        raise ContentFreeError("refused:invalid-arguments")
    if person_directory_id is None and actor.get("type") == "person":
        raise ContentFreeError("refused:invalid-arguments")
    if person_directory_id is not None and (
        not person_directory_id or actor.get("type") != "person"
    ):
        raise ContentFreeError("refused:invalid-arguments")
    case = cursor.execute(
        "SELECT correlation_id, state FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    row = cursor.execute(
        "SELECT case_id, state, state_sequence, current_version, deadline "
        "FROM ops.decision WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
        decision_id,
    ).fetchone()
    if case is None or row is None or row[0] != case_id or not isinstance(case[0], str):
        raise ContentFreeError("not-found")
    if case[1] == "Closed":
        raise ContentFreeError("state-conflict")
    _, raw_state, sequence, version, deadline = row
    if (
        not isinstance(raw_state, str)
        or not isinstance(sequence, int)
        or (version is not None and not isinstance(version, int))
        or not isinstance(deadline, datetime)
        or deadline.tzinfo is None
    ):
        raise ContentFreeError("refused:database-error")
    try:
        state = DecisionState(raw_state)
    except ValueError:
        raise ContentFreeError("refused:database-error") from None
    require_transition(state, target)
    allowed_outcomes = TRANSITION_OUTCOMES.get((state, target))
    if allowed_outcomes is not None and outcome not in allowed_outcomes:
        raise ContentFreeError("state-conflict")
    if expected_sequence is not None and expected_sequence != sequence:
        raise ContentFreeError("state-conflict")
    if expected_version is not None and expected_version != version:
        raise ContentFreeError("state-conflict")
    now = clock.now()
    if (
        state in {DecisionState.PROPOSED, DecisionState.AWAITING_DECISION}
        and target != DecisionState.EXPIRED
        and not (target == DecisionState.CLOSED and outcome == "handled-outside")
        and now >= deadline
    ):
        raise ContentFreeError("expired")
    versions: dict[str, object] = {}
    if version is not None:
        proposal = cursor.execute(
            "SELECT evidence_hash, status FROM ops.proposal_version "
            "WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if (
            proposal is None
            or proposal[1] != "current"
            and not (
                proposal[1] == "superseded"
                and (
                    target == DecisionState.EXPIRED
                    or target == DecisionState.CLOSED
                    and outcome == "handled-outside"
                )
            )
            or not isinstance(proposal[0], str)
        ):
            raise ContentFreeError("state-conflict")
        item = evidence.get(cursor, proposal[0])
        if item is None or not isinstance(item.content, dict):
            raise ContentFreeError("refused:database-error")
        stored_versions = item.content.get("versions")
        if not isinstance(stored_versions, dict):
            raise ContentFreeError("refused:database-error")
        versions = stored_versions
    if state == DecisionState.APPROVED and target == DecisionState.HANDED_OFF:
        if not selected_option:
            raise ContentFreeError("refused:invalid-arguments")
        expired = cursor.execute(
            "SELECT TOP (1) approval_id FROM ops.approval WHERE decision_id = ? "
            "AND version = ? AND selected_option = ? AND replaced_at IS NULL AND valid_until <= ?",
            decision_id,
            version,
            selected_option,
            utc_timestamp(now),
        ).fetchone()
        if expired is not None:
            raise ContentFreeError("expired")
    locked = LockedDecision(case_id, decision_id, state, sequence, version, deadline)
    guard(cursor, locked)
    event_actor = (
        {"type": "person", "ref": actors.reference_for(cursor, person_directory_id)}
        if person_directory_id is not None
        else actor
    )
    next_sequence = sequence + 1
    cursor.execute(
        "UPDATE ops.decision SET state = ?, state_sequence = ?, updated_at = ? "
        "WHERE decision_id = ?",
        target.value,
        next_sequence,
        utc_timestamp(now),
        decision_id,
    )
    if target in FINAL_STATES:
        cancellations.cancel_decision(cursor, decision_id, reason=outcome)
    elif target == DecisionState.APPROVED:
        cancellations.cancel_decision(
            cursor, decision_id, reason=outcome, except_option=selected_option
        )
    elif target == DecisionState.PROPOSED and version is not None:
        cancellations.cancel_version(cursor, decision_id, version, reason=outcome)
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id,
            event_type=event_type,
            zone="local",
            correlation_id=case[0],
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor=event_actor,
            from_state=state.value,
            to_state=target.value,
            versions=versions,
            evidence=evidence_hashes,
            outcome=outcome,
        ),
        unit="decision-service",
        state_sequence=next_sequence,
        handoff_id=handoff_id,
    )
    return next_sequence
