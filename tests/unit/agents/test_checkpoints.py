"""Focused tests for durable, run-scoped JSON checkpoints, sections 4.15 and 5.7."""

import asyncio
import json
from copy import deepcopy
from typing import Any

import pytest
from agent_framework import WorkflowCheckpoint, WorkflowCheckpointException, WorkflowMessage
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.runtime import run
from critical_path.core.errors import ContentFreeError

from tests.unit.agents.test_workflow import setup as workflow_setup  # noqa: F401


class Database:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str, int, str]] = []
        self.commits = 0
        self.rollbacks = 0
        self.fail_insert = False
        self.completed: set[str] = set()
        self.calls: list[str] = []
        self.cursor_closes = 0

    def connect(self) -> "Connection":
        return Connection(self)


class Connection:
    autocommit = False

    def __init__(self, database: Database) -> None:
        self.database = database
        self.pending = list(database.rows)

    def cursor(self) -> "Cursor":
        return Cursor(self)

    def commit(self) -> None:
        self.database.rows = self.pending
        self.database.commits += 1

    def rollback(self) -> None:
        self.database.rollbacks += 1

    def close(self) -> None:
        pass


class Cursor:
    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.result: list[tuple[Any, ...]] = []

    def execute(self, sql: str, *args: Any) -> "Cursor":
        self.connection.database.calls.append(sql)
        rows = self.connection.pending
        if sql.startswith("EXEC ops.lock_active_checkpoint_run"):
            if args[0] in self.connection.database.completed:
                raise RuntimeError("51016")
        elif sql.startswith("SELECT COALESCE"):
            self.result = [(max((row[3] for row in rows if row[1] == args[0]), default=0),)]
            assert "UPDLOCK, HOLDLOCK" in sql
        elif sql.startswith("INSERT"):
            if self.connection.database.fail_insert:
                raise RuntimeError("insert failed")
            rows.append(args)
        elif sql.startswith("SELECT checkpoint_id, workflow, content"):
            selected = [row for row in rows if row[1] == args[0]]
            if "AND workflow = ?" in sql:
                selected = [row for row in selected if row[2] == args[1]]
            if "AND checkpoint_id = ?" in sql:
                selected = [row for row in selected if row[0] == args[1]]
            self.result = [(r[0], r[2], r[4]) for r in sorted(selected, key=lambda r: r[3])]
        elif sql.startswith("SELECT checkpoint_id"):
            self.result = [(r[0],) for r in rows if r[1] == args[0] and r[0] == args[1]]
        elif sql.startswith("DELETE"):
            self.connection.pending = [r for r in rows if not (r[1] == args[0] and r[0] == args[1])]
        else:
            raise AssertionError(sql)
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.result[0] if self.result else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return self.result

    def close(self) -> None:
        self.connection.database.cursor_closes += 1


def checkpoint(id: str, workflow: str = "workflow@1") -> WorkflowCheckpoint:
    return WorkflowCheckpoint(
        workflow_name=workflow,
        graph_signature_hash="graph",
        checkpoint_id=id,
        messages={"step": [WorkflowMessage(data={"nested": [1, True]}, source_id="start")]},
        state={"value": 2},
    )


def test_protocol_run_scope_order_and_independent_version_lookup() -> None:
    async def execute() -> None:
        database = Database()
        first = SqlCheckpointStorage(database.connect, run_id="run-a", workflow="workflow@1")
        newer = SqlCheckpointStorage(database.connect, run_id="run-a", workflow="workflow@2")
        other = SqlCheckpointStorage(database.connect, run_id="run-b", workflow="workflow@1")
        saved = checkpoint("one")
        assert await first.save(saved) == "one"
        saved.state["value"] = 99
        await other.save(checkpoint("other"))
        await newer.save(checkpoint("two", "workflow@2"))
        assert (await first.load("one")).state == {"value": 2}
        assert isinstance((await first.load("one")).messages["step"][0], WorkflowMessage)
        assert await first.list_checkpoint_ids(workflow_name="workflow@1") == ["one"]
        assert (await first.get_latest(workflow_name="workflow@1")).checkpoint_id == "one"
        latest = await first.latest_for_run()
        assert latest is not None and (latest[0].checkpoint_id, latest[1]) == ("two", "workflow@2")
        assert [row[3] for row in database.rows] == [1, 1, 2]
        with pytest.raises(WorkflowCheckpointException, match="not found"):
            await first.load("other")
        assert not await first.delete("other")
        assert await first.delete("one")
        assert await first.latest_for_run() is not None
        assert (await other.latest_for_run())[0].checkpoint_id == "other"

    asyncio.run(execute())


def test_save_transaction_rolls_back() -> None:
    async def execute() -> None:
        database = Database()
        database.fail_insert = True
        storage = SqlCheckpointStorage(database.connect, run_id="run", workflow="workflow@1")
        with pytest.raises(RuntimeError):
            await storage.save(checkpoint("one"))
        assert database.rows == []
        assert database.commits == 0
        assert database.rollbacks == 1

    asyncio.run(execute())


def test_save_locks_run_before_sequence_and_refuses_completed_run() -> None:
    async def execute() -> None:
        database = Database()
        storage = SqlCheckpointStorage(database.connect, run_id="run", workflow="workflow@1")
        await storage.save(checkpoint("one"))
        assert database.calls[0].startswith("EXEC ops.lock_active_checkpoint_run")
        assert database.calls[1].startswith("SELECT COALESCE")
        assert database.calls[2].startswith("INSERT")
        database.completed.add("run")
        database.calls.clear()
        with pytest.raises(ContentFreeError, match="state-conflict"):
            await storage.save(checkpoint("two"))
        assert len(database.calls) == 1
        assert len(database.rows) == 1
        assert database.rollbacks == 1
        assert database.commits == 1

    asyncio.run(execute())


@pytest.mark.parametrize(
    "bad",
    [object(), {"__pickled__": "abc"}, {"nested": [{"__type__": "anything"}]}, float("nan")],
)
def test_save_rejects_non_json_and_reserved_markers(bad: Any) -> None:
    async def execute() -> None:
        database = Database()
        storage = SqlCheckpointStorage(database.connect, run_id="run", workflow="workflow@1")
        item = checkpoint("one")
        item.messages["step"][0].data = bad
        with pytest.raises(ContentFreeError, match="refused:checkpoint-not-json"):
            await storage.save(item)
        assert database.rows == []

    asyncio.run(execute())


@pytest.mark.parametrize("bad", [{"__pickled__": "abc"}, {"x": {"__type__": "a"}}, float("inf")])
def test_read_rejects_untrusted_markers_and_non_json_numbers(bad: Any) -> None:
    async def execute() -> None:
        database = Database()
        storage = SqlCheckpointStorage(database.connect, run_id="run", workflow="workflow@1")
        await storage.save(checkpoint("one"))
        row = database.rows[0]
        content = json.loads(row[4])
        content["state"] = bad
        database.rows[0] = (*row[:4], json.dumps(content))
        with pytest.raises(ContentFreeError, match="refused:checkpoint-not-json"):
            await storage.load("one")

    asyncio.run(execute())


@pytest.mark.parametrize("corruption", ["event", "message_event", "duplicate", "workflow"])
def test_read_rejects_invalid_envelopes(corruption: str) -> None:
    async def execute() -> None:
        database = Database()
        storage = SqlCheckpointStorage(database.connect, run_id="run", workflow="workflow@1")
        await storage.save(checkpoint("one"))
        row = database.rows[0]
        content = json.loads(row[4])
        if corruption == "event":
            content["pending_request_info_events"] = {"x": {}}
        elif corruption == "message_event":
            content["messages"]["step"][0]["original_request_info_event"] = {}
        elif corruption == "workflow":
            content["workflow_name"] = "workflow@2"
        encoded = json.dumps(content)
        if corruption == "duplicate":
            encoded = encoded[:-1] + ', "state": {}}'
        database.rows[0] = (*row[:4], encoded)
        with pytest.raises(ContentFreeError, match="refused:checkpoint-not-json"):
            await storage.latest_for_run()

    asyncio.run(execute())


def test_rejects_pending_events_and_request_events() -> None:
    async def execute() -> None:
        storage = SqlCheckpointStorage(Database().connect, run_id="run", workflow="workflow@1")
        item = checkpoint("one")
        item.pending_request_info_events = {"event": object()}
        with pytest.raises(ContentFreeError, match="refused:checkpoint-not-json"):
            await storage.save(item)
        item.pending_request_info_events = {}
        item.messages["step"][0].original_request_info_event = object()
        with pytest.raises(ContentFreeError, match="refused:checkpoint-not-json"):
            await storage.save(item)

    asyncio.run(execute())


def test_real_workflow_checkpoints_are_json_and_resumable(workflow_setup: Any) -> None:  # noqa: F811
    async def execute() -> None:
        run_input, _, _, _, _, ports = workflow_setup
        database = Database()
        storage = SqlCheckpointStorage(
            database.connect, run_id=run_input.run_id, workflow="hello-request@1"
        )
        result = await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        assert result.outcome == "proposal"
        checkpoints = await storage.list_checkpoints(workflow_name="hello-request@1")
        assert len(checkpoints) >= 6
        assert database.commits >= 6
        assert any(c.messages for c in checkpoints)
        for item in checkpoints:
            assert (await storage.load(item.checkpoint_id)) == deepcopy(item)

    asyncio.run(execute())
