"""Transactional action dispatch and recovery from sections 5.5 and 5.7."""

import json
import logging
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol, cast

from critical_path.actions import FINAL_STATES, State, transition_allowed
from critical_path.actions.retry import retry_delay_seconds
from critical_path.connectors import ActionAdapter, ActionOutcome, ActionParameters, ActionState
from critical_path.core.clock import Clock, SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events, switches

_LOGGER = logging.getLogger("action_executor")
_MAX_ATTEMPTS = 8
_STATUS_QUERY_SECONDS = 30
_EVENTS = {
    State.REQUESTED: "action.requested",
    State.ACCEPTED: "action.accepted",
    State.REFUSED: "action.refused",
    State.OUTCOME_UNKNOWN: "action.unknown",
    State.CANCELLATION_PENDING: "action.cancel-requested",
    State.CANCELLED: "action.cancelled",
    State.EXPIRED: "action.expired",
    State.CONVERTED: "action.converted",
}


class Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> Any: ...

    def fetchone(self) -> tuple[object, ...] | None: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def close(self) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class _WorkItem:
    action_id: str
    run_id: str
    case_id: str
    decision_type: str
    action_type: str
    option_id: str
    key: str
    expires_at: datetime
    requested_at: datetime
    parameters: ActionParameters
    state: State
    operation: str
    attempts: int


def _aware(value: object) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ContentFreeError("refused:database-error")
    return value


def _action_parameters(value: object) -> ActionParameters:
    try:
        pairs = json.loads(str(value))
        if not isinstance(pairs, list):
            raise ValueError
        values = {
            pair["name"]: pair["value"]
            for pair in pairs
            if isinstance(pair, dict) and set(pair) == {"name", "value"}
        }
        if len(values) != len(pairs):
            raise ValueError
        return ActionParameters(values=values)
    except (ValueError, TypeError, KeyError):
        raise ContentFreeError("refused:database-error") from None


def _current_decision_type(
    decision_types: dict[tuple[str, int], dict[str, Any]], identifier: str
) -> dict[str, Any] | None:
    candidates = [
        (version, configuration)
        for (decision_type, version), configuration in decision_types.items()
        if decision_type == identifier
    ]
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


class ActionExecutor:
    """Claim, dispatch, reconcile and cancel actions with action-specific audit chains."""

    def __init__(
        self,
        connection_factory: Any,
        adapter: ActionAdapter,
        decision_types: dict[tuple[str, int], dict[str, Any]],
        *,
        clock: Clock | None = None,
    ) -> None:
        """Bind database work, the sample adapter and released decision types."""
        self._connection_factory = connection_factory
        self._adapter = adapter
        self._decision_types = decision_types
        self._clock = clock or SystemClock()
        self._writer = AuditWriter(self._clock)

    def process_pending(self, limit: int = 100) -> int:
        """Process due requests and open actions from the operational store."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid action batch size")
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            rows = (
                cursor_stack.enter_context(closing(connection.cursor()))
                .execute(
                    """SELECT TOP (?) q.action_id
                   FROM ops.action_request AS q
                   LEFT JOIN ops.action AS a ON a.action_id = q.action_id
                   WHERE a.action_id IS NULL
                      OR (a.dead_lettered = 0 AND a.state NOT IN
                          (N'Refused', N'Cancelled', N'Expired', N'Converted')
                          AND (
                              a.next_attempt_at IS NULL
                              OR a.next_attempt_at <= ?
                              OR EXISTS (
                                  SELECT 1 FROM ops.action_cancellation AS c
                                  WHERE c.action_id = q.action_id
                                    AND a.state IN
                                        (N'Requested', N'Accepted', N'OutcomeUnknown')
                              )
                          ))
                   ORDER BY q.requested_at, q.action_id""",
                    limit,
                    self._clock.now(),
                )
                .fetchall()
            )
            action_ids = [str(row[0]) for row in rows]
        finally:
            cursor_stack.close()
            connection.close()
        for action_id in action_ids:
            try:
                work = self._claim(action_id)
                if work is not None:
                    self._perform(work)
            except Exception as error:
                _LOGGER.error("Action processing failed: %s", type(error).__name__)
        return len(action_ids)

    def _claim(self, action_id: str) -> _WorkItem | None:
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = cursor.execute(
                """SELECT q.action_id, q.run_id, r.case_id, r.decision_type,
                          q.action_type, q.option_id, q.idempotency_key, q.expires_at,
                          q.requested_at, q.parameters, a.state, a.last_dispatch_at,
                          a.attempt_count, c.action_id, a.next_attempt_at
                   FROM ops.action_request AS q WITH (UPDLOCK, HOLDLOCK)
                   INNER JOIN ops.run AS r ON r.run_id = q.run_id
                   LEFT JOIN ops.action AS a WITH (UPDLOCK, HOLDLOCK)
                       ON a.action_id = q.action_id
                   LEFT JOIN ops.action_cancellation AS c WITH (UPDLOCK, HOLDLOCK)
                       ON c.action_id = q.action_id
                   WHERE q.action_id = ?""",
                action_id,
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            (
                action_id_value,
                run_id,
                case_id,
                decision_type_id,
                action_type,
                option_id,
                key,
                expires_at_value,
                requested_at_value,
                parameters_value,
                state_value,
                last_dispatch_at,
                attempts_value,
                cancellation,
                next_attempt_at,
            ) = row
            action_id_value = str(action_id_value)
            run_id, case_id = str(run_id), str(case_id)
            decision_type_id = str(decision_type_id).split("@", 1)[0]
            action_type = str(action_type)
            option_id, key = str(option_id), str(key)
            expires_at = _aware(expires_at_value)
            requested_at = _aware(requested_at_value)
            parameters = _action_parameters(parameters_value)
            now = self._clock.now()
            if state_value is None:
                cursor.execute(
                    """INSERT INTO ops.action
                       (action_id, case_id, run_id, decision_type, action_type, option_id,
                        idempotency_key, expires_at, state, requested_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, N'Requested', ?, ?)""",
                    action_id_value,
                    case_id,
                    run_id,
                    decision_type_id,
                    action_type,
                    option_id,
                    key,
                    expires_at,
                    requested_at,
                    now,
                )
                cursor.execute(
                    """INSERT INTO ops.action_transition
                       (action_id, transition_sequence, state, occurred_at, outcome)
                       VALUES (?, 1, N'Requested', ?, N'requested')""",
                    action_id_value,
                    now,
                )
                state = State.REQUESTED
                attempts = 0
            else:
                try:
                    state = State(str(state_value))
                except ValueError:
                    raise ContentFreeError("refused:database-error") from None
                attempts = int(attempts_value)
            if state in FINAL_STATES:
                connection.commit()
                return None
            configuration = _current_decision_type(self._decision_types, decision_type_id)
            switches_on = False
            if configuration is not None:
                switches_on = (
                    switches.get(cursor, configuration, lock=True).r3
                    and configuration["r3"]["allowed"]
                    and configuration["maximumDecisionRight"] == "R3"
                )
            cancelled = cancellation is not None or not switches_on or configuration is None
            if cancelled:
                reason = "cancelled" if cancellation is not None else "r3-disabled"
                if state is State.REQUESTED and last_dispatch_at is None:
                    self._transition(
                        cursor,
                        row,
                        state,
                        State.CANCELLATION_PENDING,
                        reason,
                        record_event=cancellation is None,
                    )
                    state = State.CANCELLATION_PENDING
                    self._transition(cursor, row, state, State.CANCELLED, reason)
                    self._release(cursor, action_id_value)
                    connection.commit()
                    return None
                operation = "cancel" if state is State.ACCEPTED else "status"
                if state is not State.CANCELLATION_PENDING:
                    self._transition(
                        cursor,
                        row,
                        state,
                        State.CANCELLATION_PENDING,
                        reason,
                        record_event=cancellation is None,
                    )
                    state = State.CANCELLATION_PENDING
            elif state is State.REQUESTED and expires_at <= now:
                self._transition(cursor, row, state, State.REFUSED, "expired")
                self._release(cursor, action_id_value)
                connection.commit()
                return None
            elif state is State.ACCEPTED:
                if expires_at <= now:
                    self._transition(cursor, row, state, State.EXPIRED, "expired")
                    self._release(cursor, action_id_value)
                    connection.commit()
                    return None
                if next_attempt_at is not None and _aware(next_attempt_at) > now:
                    connection.commit()
                    return None
                operation = "status"
            elif state in {State.OUTCOME_UNKNOWN, State.CANCELLATION_PENDING}:
                operation = "status"
            elif state is State.REQUESTED:
                if last_dispatch_at is not None:
                    operation = "status"
                else:
                    reserved = cursor.execute(
                        "SELECT TOP (1) 1 FROM ops.action_limit_reservation WHERE action_id = ?",
                        action_id_value,
                    ).fetchone()
                    allowed, reason = (
                        (True, "accepted")
                        if reserved is not None
                        else self._reserve_limits(
                            cursor,
                            action_id_value,
                            case_id,
                            decision_type_id,
                            action_type,
                            parameters,
                            requested_at,
                            expires_at,
                            configuration,
                        )
                    )
                    if not allowed:
                        self._transition(cursor, row, state, State.REFUSED, reason)
                        connection.commit()
                        return None
                    operation = "request"
                    cursor.execute(
                        """UPDATE ops.action SET last_dispatch_at = ?, attempt_count = ?,
                                  next_attempt_at = NULL WHERE action_id = ?""",
                        now,
                        attempts + 1,
                        action_id_value,
                    )
                    attempts += 1
            if operation != "request":
                attempts += 1
                cursor.execute(
                    "UPDATE ops.action SET attempt_count = ? WHERE action_id = ?",
                    attempts,
                    action_id_value,
                )
            connection.commit()
            return _WorkItem(
                action_id_value,
                run_id,
                case_id,
                decision_type_id,
                action_type,
                option_id,
                key,
                expires_at,
                requested_at,
                parameters,
                state,
                operation,
                attempts,
            )
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def _reserve_limits(
        self,
        cursor: Cursor,
        action_id: str,
        case_id: str,
        decision_type: str,
        action_type: str,
        parameters: ActionParameters,
        requested_at: datetime,
        expires_at: datetime,
        configuration: dict[str, Any] | None,
    ) -> tuple[bool, str]:
        if configuration is None:
            return False, "r3-disabled"
        r3 = configuration["r3"]
        if not r3["allowed"] or configuration["maximumDecisionRight"] != "R3":
            return False, "r3-disabled"
        quantity_value = parameters.values.get("quantity", 1)
        if (
            isinstance(quantity_value, bool)
            or not isinstance(quantity_value, (int, float))
            or quantity_value <= 0
        ):
            return False, "limit-exceeded"
        duration = (expires_at - requested_at).total_seconds()
        requirements: list[tuple[str, str, str, float, float]] = []
        for limit in r3["limits"]:
            scope = str(limit["scope"])
            scope_key = {
                "case": case_id,
                "decision-type": decision_type,
                "counterparty": action_type,
            }[scope]
            addition = {
                "number": 1.0,
                "quantity": float(quantity_value),
                "duration": duration,
            }[str(limit["kind"])]
            requirements.append(
                (str(limit["kind"]), scope, scope_key, float(limit["maximum"]), addition)
            )
        deduplicated: dict[tuple[str, str, str], tuple[float, float]] = {}
        for kind, scope, scope_key, maximum, addition in requirements:
            scope_tuple = (kind, scope, scope_key)
            existing = deduplicated.get(scope_tuple)
            deduplicated[scope_tuple] = (
                min(maximum, existing[0]) if existing else maximum,
                addition,
            )
        requirements = [
            (kind, scope, scope_key, maximum, addition)
            for (kind, scope, scope_key), (maximum, addition) in deduplicated.items()
        ]
        requirements.sort(key=lambda item: (item[1], item[2], item[0]))
        for kind, scope, scope_key, maximum, addition in requirements:
            counter = cursor.execute(
                """SELECT active_number, active_quantity, active_duration_seconds
                   FROM ops.action_limit_counter WITH (UPDLOCK, HOLDLOCK)
                   WHERE decision_type = ? AND limit_kind = ? AND limit_scope = ?
                     AND scope_key = ?""",
                decision_type,
                kind,
                scope,
                scope_key,
            ).fetchone()
            if counter is None:
                cursor.execute(
                    """INSERT INTO ops.action_limit_counter
                       (decision_type, limit_kind, limit_scope, scope_key,
                        active_number, active_quantity, active_duration_seconds)
                       VALUES (?, ?, ?, ?, 0, 0, 0)""",
                    decision_type,
                    kind,
                    scope,
                    scope_key,
                )
                current = 0.0
            else:
                current = float(
                    {
                        "number": counter[0],
                        "quantity": counter[1],
                        "duration": counter[2],
                    }[kind]
                )
            if current + addition > maximum:
                return False, "limit-exceeded"
        for kind, scope, scope_key, _, addition in requirements:
            update = {
                "number": """UPDATE ops.action_limit_counter
                             SET active_number = active_number + ?
                             WHERE decision_type = ? AND limit_kind = ?
                               AND limit_scope = ? AND scope_key = ?""",
                "quantity": """UPDATE ops.action_limit_counter
                               SET active_quantity = active_quantity + ?
                               WHERE decision_type = ? AND limit_kind = ?
                                 AND limit_scope = ? AND scope_key = ?""",
                "duration": """UPDATE ops.action_limit_counter
                               SET active_duration_seconds = active_duration_seconds + ?
                               WHERE decision_type = ? AND limit_kind = ?
                                 AND limit_scope = ? AND scope_key = ?""",
            }[kind]
            cursor.execute(update, addition, decision_type, kind, scope, scope_key)
            cursor.execute(
                """INSERT INTO ops.action_limit_reservation
                   (action_id, decision_type, limit_kind, limit_scope, scope_key, reserved_value)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                action_id,
                decision_type,
                kind,
                scope,
                scope_key,
                addition,
            )
        return True, "accepted"

    def _transition(
        self,
        cursor: Cursor,
        action_row: tuple[object, ...],
        previous: State,
        following: State,
        outcome: str,
        *,
        record_event: bool = True,
    ) -> None:
        action_id, run_id, case_id = str(action_row[0]), str(action_row[1]), str(action_row[2])
        if not transition_allowed(previous, following):
            raise ContentFreeError("refused:action-transition")
        current_time = self._clock.now()
        transition_row = cursor.execute(
            "SELECT COALESCE(MAX(transition_sequence), 0) FROM ops.action_transition "
            "WHERE action_id = ?",
            action_id,
        ).fetchone()
        sequence = int(transition_row[0]) + 1 if transition_row is not None else 1
        cursor.execute(
            """INSERT INTO ops.action_transition
               (action_id, transition_sequence, state, occurred_at, outcome)
               VALUES (?, ?, ?, ?, ?)""",
            action_id,
            sequence,
            following.value,
            current_time,
            outcome,
        )
        cursor.execute(
            "UPDATE ops.action SET state = ?, updated_at = ?, next_attempt_at = NULL "
            "WHERE action_id = ?",
            following.value,
            current_time,
            action_id,
        )
        event_type = _EVENTS.get(following)
        if event_type is None or not record_event:
            return
        self._write_event(
            cursor,
            action_id,
            run_id,
            case_id,
            event_type,
            outcome,
            previous,
            following,
        )

    def _write_event(
        self,
        cursor: Cursor,
        action_id: str,
        run_id: str,
        case_id: str,
        event_type: str,
        outcome: str,
        previous: State | None,
        current: State,
    ) -> None:
        events.record(
            cursor,
            self._writer,
            AuditRecord(
                chain_id=action_id,
                event_type=event_type,
                zone="local",
                correlation_id=new_id(IdPrefix.CORRELATION),
                actor={"type": "workload", "ref": "action-executor"},
                versions={},
                evidence=(),
                outcome=outcome,
                case_id=case_id,
                run_id=run_id,
                action_id=action_id,
                from_state=previous.value if previous is not None else None,
                to_state=current.value,
            ),
            unit="action-executor",
        )

    def _release(self, cursor: Cursor, action_id: str) -> None:
        rows = cursor.execute(
            """SELECT decision_type, limit_kind, limit_scope, scope_key, reserved_value
               FROM ops.action_limit_reservation WHERE action_id = ?""",
            action_id,
        ).fetchall()
        for decision_type, kind, scope, scope_key, value in rows:
            update = {
                "number": """UPDATE ops.action_limit_counter
                             SET active_number = active_number - ?
                             WHERE decision_type = ? AND limit_kind = ?
                               AND limit_scope = ? AND scope_key = ?""",
                "quantity": """UPDATE ops.action_limit_counter
                               SET active_quantity = active_quantity - ?
                               WHERE decision_type = ? AND limit_kind = ?
                                 AND limit_scope = ? AND scope_key = ?""",
                "duration": """UPDATE ops.action_limit_counter
                               SET active_duration_seconds = active_duration_seconds - ?
                               WHERE decision_type = ? AND limit_kind = ?
                                 AND limit_scope = ? AND scope_key = ?""",
            }[str(kind)]
            cursor.execute(update, value, decision_type, kind, scope, scope_key)
        cursor.execute("DELETE FROM ops.action_limit_reservation WHERE action_id = ?", action_id)

    def _perform(self, work: _WorkItem) -> None:
        if work.operation == "request":
            try:
                outcome = self._adapter.request(work.key, work.parameters, work.expires_at)
            except Exception:
                self._unknown(work, "request-no-response")
                return
            self._apply_outcome(work, outcome, status_query=False)
            return
        if work.operation == "cancel":
            try:
                outcome = self._adapter.cancel(work.key)
            except Exception:
                self._schedule(work, "cancellation-response-lost")
                return
            if outcome.state is ActionState.ACCEPTED:
                self._schedule(work, "cancellation-not-confirmed")
                return
            if outcome.state is ActionState.NOT_FOUND:
                self._schedule(work, "not-found")
                return
            self._apply_outcome(work, outcome, status_query=False)
            return
        try:
            outcome = self._adapter.status(work.key)
        except Exception:
            self._schedule(work, "status-unavailable", status_queried=True)
            return
        if outcome.state is ActionState.NOT_FOUND:
            self._not_found(work)
            return
        self._apply_outcome(work, outcome, status_query=True)

    def _apply_outcome(
        self, work: _WorkItem, outcome: ActionOutcome, *, status_query: bool
    ) -> None:
        mapping = {
            ActionState.ACCEPTED: State.ACCEPTED,
            ActionState.REFUSED: State.REFUSED,
            ActionState.CANCELLED: State.CANCELLED,
            ActionState.EXPIRED: State.EXPIRED,
            ActionState.CONVERTED: State.CONVERTED,
        }
        state = mapping.get(outcome.state)
        if state is None:
            self._unknown(work, "outcome-unknown")
            return
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = self._locked_action(cursor, work.action_id)
            if row is None:
                raise ContentFreeError("refused:database-error")
            current = State(str(row[0]))
            if status_query:
                self._status_queried(cursor, work, current, state.value.lower())
            if state != current:
                self._transition(
                    cursor,
                    self._event_context(work),
                    current,
                    state,
                    state.value.lower(),
                )
                if state in FINAL_STATES:
                    self._release(cursor, work.action_id)
                elif state is State.ACCEPTED:
                    cursor.execute(
                        "UPDATE ops.action SET next_attempt_at = ? WHERE action_id = ?",
                        min(
                            work.expires_at,
                            self._clock.now() + timedelta(seconds=_STATUS_QUERY_SECONDS),
                        ),
                        work.action_id,
                    )
            elif state is State.ACCEPTED:
                cursor.execute(
                    "UPDATE ops.action SET next_attempt_at = ? WHERE action_id = ?",
                    min(
                        work.expires_at,
                        self._clock.now() + timedelta(seconds=_STATUS_QUERY_SECONDS),
                    ),
                    work.action_id,
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def _not_found(self, work: _WorkItem) -> None:
        if work.state is State.CANCELLATION_PENDING:
            if self._clock.now() >= work.expires_at:
                self._apply_outcome(
                    work, ActionOutcome(state=ActionState.EXPIRED), status_query=True
                )
            else:
                self._schedule(work, "not-found", status_queried=True)
            return
        if self._clock.now() >= work.expires_at:
            self._apply_outcome(work, ActionOutcome(state=ActionState.EXPIRED), status_query=True)
            return
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = self._locked_action(cursor, work.action_id)
            if row is None:
                raise ContentFreeError("refused:database-error")
            current = State(str(row[0]))
            self._status_queried(cursor, work, current, "not-found")
            if current is State.OUTCOME_UNKNOWN:
                self._transition(
                    cursor, self._event_context(work), current, State.REQUESTED, "not-found"
                )
            cursor.execute(
                "UPDATE ops.action SET last_dispatch_at = NULL, next_attempt_at = ? "
                "WHERE action_id = ?",
                self._clock.now(),
                work.action_id,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def _unknown(self, work: _WorkItem, reason: str) -> None:
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = self._locked_action(cursor, work.action_id)
            if row is None:
                raise ContentFreeError("refused:database-error")
            current = State(str(row[0]))
            if current not in {State.OUTCOME_UNKNOWN, State.CANCELLATION_PENDING}:
                self._transition(
                    cursor, self._event_context(work), current, State.OUTCOME_UNKNOWN, reason
                )
            self._retry(cursor, work)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def _schedule(self, work: _WorkItem, reason: str, *, status_queried: bool = False) -> None:
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = self._locked_action(cursor, work.action_id)
            if row is None:
                raise ContentFreeError("refused:database-error")
            current = State(str(row[0]))
            if status_queried:
                self._status_queried(cursor, work, current, reason)
            self._retry(cursor, work)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def _retry(self, cursor: Cursor, work: _WorkItem) -> None:
        if work.attempts >= _MAX_ATTEMPTS:
            cursor.execute(
                "UPDATE ops.action SET next_attempt_at = NULL, dead_lettered = 1 "
                "WHERE action_id = ?",
                work.action_id,
            )
            return
        delay = retry_delay_seconds(work.attempts)
        next_attempt = self._clock.now() + timedelta(seconds=delay)
        cursor.execute(
            "UPDATE ops.action SET next_attempt_at = ? WHERE action_id = ?",
            next_attempt,
            work.action_id,
        )

    def _status_queried(
        self, cursor: Cursor, work: _WorkItem, current: State, outcome: str
    ) -> None:
        self._write_event(
            cursor,
            work.action_id,
            work.run_id,
            work.case_id,
            "action.status-queried",
            outcome,
            current,
            current,
        )

    @staticmethod
    def _event_context(work: _WorkItem) -> tuple[object, ...]:
        return (work.action_id, work.run_id, work.case_id)

    def _locked_action(self, cursor: Cursor, action_id: str) -> tuple[object, ...] | None:
        return cast(
            tuple[object, ...] | None,
            cursor.execute(
                "SELECT state FROM ops.action WITH (UPDLOCK, HOLDLOCK) WHERE action_id = ?",
                action_id,
            ).fetchone(),
        )
