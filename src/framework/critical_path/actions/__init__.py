"""Non-binding action protocol from sections 5.5 and 15.4."""

import json
from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.idempotency import new_idempotency_key
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events
from critical_path.decisions.interfaces import ActionCancellations


class State(StrEnum):
    """Persisted action states from section 5.5."""

    REQUESTED = "Requested"
    ACCEPTED = "Accepted"
    REFUSED = "Refused"
    OUTCOME_UNKNOWN = "OutcomeUnknown"
    CANCELLATION_PENDING = "CancellationPending"
    CANCELLED = "Cancelled"
    EXPIRED = "Expired"
    CONVERTED = "Converted"


FINAL_STATES = frozenset({State.REFUSED, State.CANCELLED, State.EXPIRED, State.CONVERTED})
TRANSITIONS: dict[State | None, frozenset[State]] = {
    None: frozenset({State.REQUESTED}),
    State.REQUESTED: frozenset(
        {
            State.ACCEPTED,
            State.REFUSED,
            State.OUTCOME_UNKNOWN,
            State.CANCELLATION_PENDING,
            State.CANCELLED,
        }
    ),
    State.OUTCOME_UNKNOWN: frozenset(
        {
            State.REQUESTED,
            State.ACCEPTED,
            State.REFUSED,
            State.CANCELLATION_PENDING,
            State.CANCELLED,
            State.EXPIRED,
            State.CONVERTED,
        }
    ),
    State.ACCEPTED: frozenset(
        {
            State.CANCELLATION_PENDING,
            State.EXPIRED,
            State.CONVERTED,
        }
    ),
    State.CANCELLATION_PENDING: frozenset(
        {
            State.ACCEPTED,
            State.REFUSED,
            State.CANCELLED,
            State.EXPIRED,
            State.CONVERTED,
        }
    ),
    State.REFUSED: frozenset(),
    State.CANCELLED: frozenset(),
    State.EXPIRED: frozenset(),
    State.CONVERTED: frozenset(),
}


class ActionTransition(BaseModel):
    """One action-state transition from section 5.5."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: State
    time: AwareDatetime
    outcome: str = Field(min_length=1)


class ActionRecord(BaseModel):
    """Contract-shaped action record from section 5.5 and action.schema.json."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    action_id: str = Field(alias="actionId")
    case_id: str = Field(alias="caseId")
    run_id: str = Field(alias="runId")
    option_id: str = Field(alias="optionId")
    action_type: str = Field(alias="actionType")
    idempotency_key: str = Field(alias="idempotencyKey")
    expires_at: AwareDatetime = Field(alias="expiresAt")
    state: State
    transitions: tuple[ActionTransition, ...]
    decision_id: str | None = Field(default=None, alias="decisionId")
    version: int | None = None
    parameters: tuple[dict[str, JsonValue], ...] | None = None


def transition_allowed(previous: State | None, following: State) -> bool:
    """Check a transition against the state diagram in section 5.5."""
    return following in TRANSITIONS[previous]


def _parameters(parameters: Mapping[str, JsonValue]) -> tuple[dict[str, JsonValue], ...]:
    if not parameters or any(not isinstance(name, str) or not name for name in parameters):
        raise ContentFreeError("refused:invalid-arguments")
    return tuple({"name": name, "value": value} for name, value in sorted(parameters.items()))


def _action_event(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    action_id: str,
    run_id: str,
    case_id: str,
    event_type: str,
    state: State,
    outcome: str,
    unit: str,
    correlation_id: str = "cor-action",
) -> None:
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=action_id,
            event_type=event_type,
            zone="local",
            correlation_id=correlation_id,
            actor={"type": "system", "ref": unit},
            versions={},
            evidence=(),
            outcome=outcome,
            case_id=case_id,
            run_id=run_id,
            action_id=action_id,
            to_state=state.value,
        ),
        unit=unit,
    )


def request_action(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    run_id: str,
    option_id: str,
    action_type: str,
    parameters: Mapping[str, JsonValue],
    expires_at: datetime,
    clock: Clock,
    correlation_id: str,
) -> ActionRecord:
    """Create or find the run-option action in the caller's transaction, section 5.5."""
    if (
        not run_id
        or not option_id
        or not action_type
        or expires_at.tzinfo is None
        or expires_at.utcoffset() is None
        or expires_at <= clock.now()
        or not correlation_id
    ):
        raise ContentFreeError("refused:invalid-arguments")
    normalized = _parameters(parameters)
    encoded = canonical_json(normalized).decode("utf-8")
    existing = cursor.execute(
        """SELECT q.action_id, q.idempotency_key, q.expires_at, q.parameters,
                  r.case_id, r.decision_type, p.decision_id, p.version
           FROM ops.action_request AS q
           INNER JOIN ops.run AS r ON r.run_id = q.run_id
           LEFT JOIN ops.proposal_version AS p ON p.run_id = r.run_id
           WHERE q.run_id = ? AND q.option_id = ? AND q.action_type = ?""",
        run_id,
        option_id,
        action_type,
    ).fetchone()
    if existing is not None:
        if str(existing[3]) != encoded:
            raise ContentFreeError("refused:action-request-conflict")
        action_id, key, expiry, params, case_id, _, decision_id, version = existing
        if not isinstance(expiry, datetime) or (version is not None and type(version) is not int):
            raise ContentFreeError("refused:database-error")
        return ActionRecord(
            actionId=str(action_id),
            caseId=str(case_id),
            runId=run_id,
            optionId=option_id,
            actionType=action_type,
            idempotencyKey=str(key),
            expiresAt=expiry,
            state=State.REQUESTED,
            transitions=(
                ActionTransition(
                    state=State.REQUESTED,
                    time=clock.now(),
                    outcome="requested",
                ),
            ),
            decisionId=str(decision_id) if decision_id is not None else None,
            version=version,
            parameters=tuple(json.loads(str(params))),
        )
    run = cursor.execute(
        "SELECT case_id, decision_type FROM ops.run WHERE run_id = ?",
        run_id,
    ).fetchone()
    if run is None:
        raise ContentFreeError("not-found")
    case_id, _ = run
    action_id, key = new_id(IdPrefix.ACTION), new_idempotency_key()
    expiry = utc_timestamp(expires_at)
    cursor.execute(
        """INSERT INTO ops.action_request
           (action_id, run_id, option_id, action_type, idempotency_key, expires_at,
            parameters, requested_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        action_id,
        run_id,
        option_id,
        action_type,
        key,
        expiry,
        encoded,
        utc_timestamp(clock.now()),
    )
    _action_event(
        cursor,
        writer,
        action_id=action_id,
        run_id=run_id,
        case_id=str(case_id),
        event_type="action.requested",
        state=State.REQUESTED,
        outcome="requested",
        unit="workflow-host",
        correlation_id=correlation_id,
    )
    return ActionRecord(
        actionId=action_id,
        caseId=str(case_id),
        runId=run_id,
        optionId=option_id,
        actionType=action_type,
        idempotencyKey=key,
        expiresAt=expires_at,
        state=State.REQUESTED,
        transitions=(
            ActionTransition(state=State.REQUESTED, time=clock.now(), outcome="requested"),
        ),
    )


def cancel_for_run(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    run_id: str,
    reason: str,
) -> int:
    """Request final cancellation for a run that ended without acceptance, section 5.5."""
    return _cancel(
        cursor,
        writer,
        run_id=run_id,
        reason=reason,
        unit="workflow-host",
    )


def _cancel(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    decision_id: str | None = None,
    decision_type_id: str | None = None,
    version: int | None = None,
    except_option: str | None = None,
    reason: str,
    unit: str,
) -> int:
    if not reason:
        raise ContentFreeError("refused:invalid-arguments")
    rows = cursor.execute(
        """SELECT q.action_id, q.run_id, r.case_id
            FROM ops.action_request AS q
            INNER JOIN ops.run AS r ON r.run_id = q.run_id
            LEFT JOIN ops.proposal_version AS p ON p.run_id = r.run_id
            LEFT JOIN ops.action AS a ON a.action_id = q.action_id
            WHERE (? IS NULL OR q.run_id = ?)
              AND (? IS NULL OR r.case_id = ?)
              AND (? IS NULL OR r.decision_id = ?)
              AND (? IS NULL OR r.decision_type = ?)
              AND (? IS NULL OR p.version = ?)
              AND (? IS NULL OR q.option_id <> ?)
              AND NOT EXISTS (
                  SELECT 1 FROM ops.action_cancellation AS c
                  WHERE c.action_id = q.action_id
              )
              AND (a.state IS NULL OR a.state NOT IN
                   (N'Refused', N'Cancelled', N'Expired', N'Converted'))""",
        run_id,
        run_id,
        case_id,
        case_id,
        decision_id,
        decision_id,
        decision_type_id,
        decision_type_id,
        version,
        version,
        except_option,
        except_option,
    ).fetchall()
    for action_id_value, run_id_value, case_id_value in rows:
        cursor.execute(
            "INSERT INTO ops.action_cancellation (action_id, reason, requested_at) "
            "VALUES (?, ?, SYSUTCDATETIME())",
            action_id_value,
            reason,
        )
        _action_event(
            cursor,
            writer,
            action_id=str(action_id_value),
            run_id=str(run_id_value),
            case_id=str(case_id_value),
            event_type="action.cancel-requested",
            state=State.CANCELLATION_PENDING,
            outcome=reason,
            unit=unit,
        )
    return len(rows)


class DecisionActionCancellations(ActionCancellations):
    """Decision-service cancellation writer for sections 5.5 and 15.4."""

    def __init__(self, writer: AuditWriter) -> None:
        """Bind decision cancellation events to the caller's audit writer."""
        self._writer = writer

    def cancel_decision(
        self, cursor: Cursor, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        """Cancel open decision actions except a retained option under section 5.5."""
        _cancel(
            cursor,
            self._writer,
            decision_id=decision_id,
            except_option=except_option,
            reason=reason,
            unit="decision-service",
        )

    def cancel_version(
        self, cursor: Cursor, decision_id: str, version: int, *, reason: str
    ) -> None:
        """Cancel open actions for a superseded proposal version under section 5.5."""
        _cancel(
            cursor,
            self._writer,
            decision_id=decision_id,
            version=version,
            reason=reason,
            unit="decision-service",
        )

    def cancel_case(self, cursor: Cursor, case_id: str, *, reason: str) -> None:
        """Cancel all open actions of a case under section 5.5."""
        _cancel(
            cursor,
            self._writer,
            case_id=case_id,
            reason=reason,
            unit="decision-service",
        )

    def cancel_decision_type(self, cursor: Cursor, decision_type_id: str, *, reason: str) -> None:
        """Cancel open actions for a decision type under section 5.5."""
        _cancel(
            cursor,
            self._writer,
            decision_type_id=decision_type_id,
            reason=reason,
            unit="decision-service",
        )
