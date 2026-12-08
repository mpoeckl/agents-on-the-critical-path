"""Table-backed non-binding action adapter from sections 5.5 and 15.5."""

from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from typing import Any, Protocol

from critical_path.connectors import ActionAdapter, ActionOutcome, ActionParameters, ActionState
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, SystemClock


class Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> Any: ...

    def fetchone(self) -> tuple[object, ...] | None: ...

    def close(self) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


class ActionResponseLostError(Exception):
    """Represent a committed sample effect whose response was lost."""


class SqlSampleActionAdapter(ActionAdapter):
    """Keep sample adapter effects separate from executor state transactions."""

    def __init__(
        self, connection_factory: Callable[[], Connection], clock: Clock | None = None
    ) -> None:
        """Bind the adapter to its separately opened sample-action connection."""
        self._connection_factory = connection_factory
        self._clock = clock or SystemClock()

    @staticmethod
    def _time(value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Action expiry must be timezone aware")
        return value.astimezone(UTC)

    @staticmethod
    def _outcome(value: object) -> ActionOutcome:
        try:
            return ActionOutcome(state=ActionState(str(value)))
        except ValueError:
            return ActionOutcome(state=ActionState.REFUSED)

    def _switch(self, cursor: Cursor, column: str) -> bool:
        statements = {
            "lose_next_request": (
                "SELECT lose_next_request FROM sample_action.test_switch "
                "WITH (UPDLOCK, HOLDLOCK) WHERE switch_id = 1",
                "UPDATE sample_action.test_switch SET lose_next_request = 0 WHERE switch_id = 1",
            ),
            "drop_next_request_response": (
                "SELECT drop_next_request_response FROM sample_action.test_switch "
                "WITH (UPDLOCK, HOLDLOCK) WHERE switch_id = 1",
                "UPDATE sample_action.test_switch SET drop_next_request_response = 0 "
                "WHERE switch_id = 1",
            ),
            "drop_next_cancellation_response": (
                "SELECT drop_next_cancellation_response FROM sample_action.test_switch "
                "WITH (UPDLOCK, HOLDLOCK) WHERE switch_id = 1",
                "UPDATE sample_action.test_switch SET drop_next_cancellation_response = 0 "
                "WHERE switch_id = 1",
            ),
        }
        statements_for_switch = statements.get(column)
        if statements_for_switch is None:
            raise ValueError("Invalid sample switch")
        row = cursor.execute(statements_for_switch[0]).fetchone()
        if row is None:
            return False
        enabled = bool(row[0])
        if enabled:
            cursor.execute(statements_for_switch[1])
        return enabled

    def request(
        self, key: str, parameters: ActionParameters, expires_at: datetime
    ) -> ActionOutcome:
        """Deduplicate by key, enforce fixed expiry and consume response switches."""
        expiry = self._time(expires_at)
        encoded = canonical_json(parameters.values).decode("utf-8")
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        lost = False
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            cursor.execute("SET XACT_ABORT ON")
            if self._switch(cursor, "lose_next_request"):
                lost = True
            else:
                row = cursor.execute(
                    "SELECT parameters, state, expires_at FROM sample_action.action "
                    "WITH (UPDLOCK, HOLDLOCK) WHERE idempotency_key = ?",
                    key,
                ).fetchone()
                if row is not None:
                    if str(row[0]) != encoded:
                        connection.commit()
                        return ActionOutcome(state=ActionState.REFUSED)
                    state = str(row[1])
                    now = self._time(self._clock.now())
                    if state == ActionState.ACCEPTED.value and self._time(row[2]) <= now:
                        state = ActionState.EXPIRED.value
                        cursor.execute(
                            "UPDATE sample_action.action SET state = ?, updated_at = ? "
                            "WHERE idempotency_key = ?",
                            state,
                            now,
                            key,
                        )
                    result = self._outcome(state)
                    connection.commit()
                    return result
                now = self._time(self._clock.now())
                if expiry <= now:
                    connection.commit()
                    return ActionOutcome(state=ActionState.REFUSED)
                cursor.execute(
                    """INSERT INTO sample_action.action
                       (idempotency_key, parameters, expires_at, state, created_at, updated_at)
                       VALUES (?, ?, ?, N'Accepted', ?, ?)""",
                    key,
                    encoded,
                    expiry,
                    now,
                    now,
                )
                lost = self._switch(cursor, "drop_next_request_response")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()
        if lost:
            raise ActionResponseLostError
        return ActionOutcome(state=ActionState.ACCEPTED)

    def cancel(self, key: str) -> ActionOutcome:
        """Cancel an existing action by key and optionally lose the committed response."""
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        lost = False
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            row = cursor.execute(
                "SELECT state, expires_at FROM sample_action.action "
                "WITH (UPDLOCK, HOLDLOCK) WHERE idempotency_key = ?",
                key,
            ).fetchone()
            if row is None:
                connection.commit()
                return ActionOutcome(state=ActionState.NOT_FOUND)
            if str(row[0]) == ActionState.ACCEPTED.value:
                now = self._time(self._clock.now())
                target = (
                    ActionState.EXPIRED.value
                    if self._time(row[1]) <= now
                    else ActionState.CANCELLED.value
                )
                cursor.execute(
                    "UPDATE sample_action.action SET state = ?, updated_at = ? "
                    "WHERE idempotency_key = ?",
                    target,
                    now,
                    key,
                )
            else:
                target = str(row[0])
            lost = self._switch(cursor, "drop_next_cancellation_response")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()
        if lost:
            raise ActionResponseLostError
        return self._outcome(target)

    def status(self, key: str) -> ActionOutcome:
        """Return the sample counterparty's current state by the same key."""
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            row = cursor.execute(
                "SELECT state, expires_at FROM sample_action.action "
                "WITH (UPDLOCK, HOLDLOCK) WHERE idempotency_key = ?",
                key,
            ).fetchone()
            if row is None:
                connection.commit()
                return ActionOutcome(state=ActionState.NOT_FOUND)
            state = str(row[0])
            now = self._time(self._clock.now())
            if state == ActionState.ACCEPTED.value and self._time(row[1]) <= now:
                state = ActionState.EXPIRED.value
                cursor.execute(
                    "UPDATE sample_action.action SET state = ?, updated_at = ? "
                    "WHERE idempotency_key = ?",
                    state,
                    now,
                    key,
                )
            connection.commit()
            return self._outcome(state)
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def convert(self, key: str) -> bool:
        """Record a person's binding commit in the sample counterparty."""
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            now = self._time(self._clock.now())
            result = cursor.execute(
                "UPDATE sample_action.action SET state = N'Converted', updated_at = ? "
                "WHERE idempotency_key = ? AND state = N'Accepted' AND expires_at > ?",
                now,
                key,
                now,
            )
            connection.commit()
            return getattr(result, "rowcount", 0) == 1
        except Exception:
            connection.rollback()
            raise
        finally:
            cursor_stack.close()
            connection.close()

    def action_count(self, key: str) -> int:
        """Return a sample-only count used by the adapter contract tests."""
        connection = self._connection_factory()
        cursor_stack = ExitStack()
        try:
            row = (
                cursor_stack.enter_context(closing(connection.cursor()))
                .execute(
                    "SELECT COUNT_BIG(*) FROM sample_action.action WHERE idempotency_key = ?",
                    key,
                )
                .fetchone()
            )
            return int(row[0]) if row is not None else 0
        finally:
            cursor_stack.close()
            connection.close()
