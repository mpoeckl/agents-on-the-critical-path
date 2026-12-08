"""Store run-scoped checkpoints as JSON only, never pickle, under sections 4.15 and 5.7."""

import json
import math
import re
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import fields
from typing import Any, Protocol

from agent_framework import WorkflowCheckpoint, WorkflowCheckpointException, WorkflowMessage

from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Cursor


class _Connection(Protocol):
    autocommit: bool

    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


def _validate_json(value: Any) -> None:
    if value is None or type(value) in (str, bool, int):
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _validate_json(item)
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or key in {"__type__", "__pickled__"}:
                raise ValueError
            _validate_json(item)
        return
    raise ValueError


def _message_dict(message: WorkflowMessage) -> dict[str, Any]:
    if not isinstance(message, WorkflowMessage) or message.original_request_info_event is not None:
        raise ValueError
    data = message.to_dict()
    _validate_message(data)
    return data


def _validate_checkpoint(data: Any) -> None:
    if (
        type(data) is not dict
        or set(data) != {field.name for field in fields(WorkflowCheckpoint)}
        or any(
            type(data[field]) is not str
            for field in (
                "workflow_name",
                "graph_signature_hash",
                "checkpoint_id",
                "timestamp",
                "version",
            )
        )
        or (
            data["previous_checkpoint_id"] is not None
            and type(data["previous_checkpoint_id"]) is not str
        )
        or type(data["iteration_count"]) is not int
        or data["iteration_count"] < 0
        or type(data["state"]) is not dict
        or type(data["metadata"]) is not dict
        or type(data["messages"]) is not dict
        or data["pending_request_info_events"] != {}
    ):
        raise ValueError


def _validate_message(data: Any) -> None:
    if (
        type(data) is not dict
        or set(data)
        != {
            "data",
            "source_id",
            "target_id",
            "type",
            "trace_contexts",
            "source_span_ids",
            "original_request_info_event",
        }
        or not isinstance(data["source_id"], str)
        or (data["target_id"] is not None and not isinstance(data["target_id"], str))
        or data["original_request_info_event"] is not None
        or not isinstance(data["type"], str)
        or (
            data["trace_contexts"] is not None
            and (
                type(data["trace_contexts"]) is not list
                or any(
                    type(context) is not dict
                    or any(type(k) is not str or type(v) is not str for k, v in context.items())
                    for context in data["trace_contexts"]
                )
            )
        )
        or (
            data["source_span_ids"] is not None
            and (
                type(data["source_span_ids"]) is not list
                or any(type(item) is not str for item in data["source_span_ids"])
            )
        )
    ):
        raise ValueError
    _validate_json(data)


def _encode(checkpoint: WorkflowCheckpoint) -> str:
    try:
        data = checkpoint.to_dict()
        if type(data["messages"]) is not dict or data["pending_request_info_events"] != {}:
            raise ValueError
        data["messages"] = {
            key: [_message_dict(message) for message in messages]
            for key, messages in data["messages"].items()
            if type(messages) is list
        }
        if len(data["messages"]) != len(checkpoint.messages):
            raise ValueError
        _validate_checkpoint(data)
        _validate_json(data)
        return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (AttributeError, TypeError, ValueError, RecursionError):
        raise ContentFreeError("refused:checkpoint-not-json") from None


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _decode(content: str, checkpoint_id: str, workflow: str) -> WorkflowCheckpoint:
    try:
        data = json.loads(content, object_pairs_hook=_object_without_duplicates)
        _validate_json(data)
        _validate_checkpoint(data)
        if data.get("checkpoint_id") != checkpoint_id or data.get("workflow_name") != workflow:
            raise ValueError
        for key, messages in data["messages"].items():
            if type(messages) is not list:
                raise ValueError
            for message in messages:
                _validate_message(message)
            data["messages"][key] = [WorkflowMessage.from_dict(message) for message in messages]
        return WorkflowCheckpoint.from_dict(data)
    except (KeyError, TypeError, ValueError, RecursionError, WorkflowCheckpointException):
        raise ContentFreeError("refused:checkpoint-not-json") from None


class SqlCheckpointStorage:
    """Persist JSON checkpoints independently for one run under sections 4.15 and 5.7."""

    def __init__(
        self, connection_factory: Callable[[], _Connection], *, run_id: str, workflow: str
    ) -> None:
        """Bind the store to one run and its workflow version under section 11.2."""
        self._connection_factory = connection_factory
        self.run_id = run_id
        self.workflow = workflow

    async def save(self, checkpoint: WorkflowCheckpoint) -> str:
        """Commit a checkpoint with a serial run sequence under section 4.15."""
        if checkpoint.workflow_name != self.workflow:
            raise WorkflowCheckpointException("Checkpoint workflow mismatch")
        content = _encode(checkpoint)
        connection = self._connection_factory()
        cursors = ExitStack()
        cursors.callback(connection.close)
        try:
            if connection.autocommit:
                raise WorkflowCheckpointException("Checkpoint transaction required")
            cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
            try:
                cursor.execute("EXEC ops.lock_active_checkpoint_run ?", self.run_id)
            except Exception as error:
                if getattr(error, "native_error", None) == 51016 or re.search(
                    r"\b51016\b", str(error)
                ):
                    raise ContentFreeError("state-conflict") from None
                raise
            row = cursor.execute(
                "SELECT COALESCE(MAX(sequence), 0) FROM ops.workflow_checkpoint "
                "WITH (UPDLOCK, HOLDLOCK) WHERE run_id = ?",
                self.run_id,
            ).fetchone()
            if row is None or not isinstance(row[0], int):
                raise WorkflowCheckpointException("Checkpoint sequence unavailable")
            cursor.execute(
                "INSERT INTO ops.workflow_checkpoint "
                "(checkpoint_id, run_id, workflow, sequence, content, created_at) "
                "VALUES (?, ?, ?, ?, ?, SYSDATETIMEOFFSET())",
                checkpoint.checkpoint_id,
                self.run_id,
                checkpoint.workflow_name,
                row[0] + 1,
                content,
            )
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            cursors.close()
        return checkpoint.checkpoint_id

    def _rows(
        self, *, checkpoint_id: str | None = None, workflow_name: str | None = None
    ) -> list[tuple[object, ...]]:
        connection = self._connection_factory()
        try:
            parameters: tuple[str, ...]
            if checkpoint_id is not None:
                sql = (
                    "SELECT checkpoint_id, workflow, content FROM ops.workflow_checkpoint "
                    "WHERE run_id = ? AND checkpoint_id = ? ORDER BY sequence"
                )
                parameters = (self.run_id, checkpoint_id)
            elif workflow_name is not None:
                sql = (
                    "SELECT checkpoint_id, workflow, content FROM ops.workflow_checkpoint "
                    "WHERE run_id = ? AND workflow = ? ORDER BY sequence"
                )
                parameters = (self.run_id, workflow_name)
            else:
                sql = (
                    "SELECT checkpoint_id, workflow, content FROM ops.workflow_checkpoint "
                    "WHERE run_id = ? ORDER BY sequence"
                )
                parameters = (self.run_id,)
            with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
                return cursor.execute(
                    sql,
                    *parameters,
                ).fetchall()
        finally:
            connection.close()

    @staticmethod
    def _checkpoint(row: tuple[object, ...]) -> WorkflowCheckpoint:
        return _decode(str(row[2]), str(row[0]), str(row[1]))

    async def load(self, checkpoint_id: str) -> WorkflowCheckpoint:
        """Load a checkpoint only from this run under section 4.15."""
        rows = self._rows(checkpoint_id=checkpoint_id)
        if not rows:
            raise WorkflowCheckpointException("Checkpoint not found")
        return self._checkpoint(rows[0])

    async def list_checkpoints(self, *, workflow_name: str) -> list[WorkflowCheckpoint]:
        """List this run's checkpoints for a workflow under section 4.15."""
        return [self._checkpoint(row) for row in self._rows(workflow_name=workflow_name)]

    async def list_checkpoint_ids(self, *, workflow_name: str) -> list[str]:
        """List validated checkpoint IDs for a workflow under section 4.15."""
        checkpoints = await self.list_checkpoints(workflow_name=workflow_name)
        return [item.checkpoint_id for item in checkpoints]

    async def get_latest(self, *, workflow_name: str) -> WorkflowCheckpoint | None:
        """Return the most recently saved checkpoint of a workflow under section 4.15."""
        rows = self._rows(workflow_name=workflow_name)
        return self._checkpoint(rows[-1]) if rows else None

    async def latest_for_run(self) -> tuple[WorkflowCheckpoint, str] | None:
        """Return the latest checkpoint and stored workflow regardless of version, section 5.7."""
        rows = self._rows()
        return (self._checkpoint(rows[-1]), str(rows[-1][1])) if rows else None

    async def delete(self, checkpoint_id: str) -> bool:
        """Delete a checkpoint only from this run under section 4.15."""
        connection = self._connection_factory()
        cursors = ExitStack()
        cursors.callback(connection.close)
        try:
            if connection.autocommit:
                raise WorkflowCheckpointException("Checkpoint transaction required")
            cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
            exists = cursor.execute(
                "SELECT checkpoint_id FROM ops.workflow_checkpoint WITH (UPDLOCK, HOLDLOCK) "
                "WHERE run_id = ? AND checkpoint_id = ?",
                self.run_id,
                checkpoint_id,
            ).fetchone()
            if exists is not None:
                cursor.execute(
                    "DELETE FROM ops.workflow_checkpoint WHERE run_id = ? AND checkpoint_id = ?",
                    self.run_id,
                    checkpoint_id,
                )
            connection.commit()
            return exists is not None
        except BaseException:
            connection.rollback()
            raise
        finally:
            cursors.close()
