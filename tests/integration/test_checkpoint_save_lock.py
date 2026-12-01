"""Verify checkpoint saves respect terminal run transactions under sections 4.15 and 5.7."""

import asyncio
from collections.abc import Callable
from types import SimpleNamespace

import mssql_python
import pytest
from agent_framework import WorkflowCheckpoint
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.workflow import RunInput
from critical_path.core.errors import ContentFreeError

from tests.integration.test_workflow_checkpoints import Connections, _record_result

pytest_plugins = ("tests.integration.test_workflow_checkpoints",)
pytestmark = pytest.mark.integration


def _checkpoint() -> WorkflowCheckpoint:
    return WorkflowCheckpoint(workflow_name="hello-request@1", graph_signature_hash="graph")


def _result() -> SimpleNamespace:
    return SimpleNamespace(outcome="source-unavailable", input_snapshot_hash=None, trace=[])


def test_save_run_lock_precedes_and_blocks_outcome(
    make_run: Callable[[], RunInput], workflow_host_sql_connections: Connections
) -> None:
    item = make_run()
    holder = workflow_host_sql_connections()
    outcome = workflow_host_sql_connections()
    try:
        holder.cursor().execute("EXEC ops.lock_active_checkpoint_run ?", item.run_id)
        outcome.cursor().execute("SET LOCK_TIMEOUT 500")
        with pytest.raises(mssql_python.Error, match="1222|Lock request time out"):
            _record_result(outcome, item, _result())
        outcome.rollback()
        holder.commit()
        _record_result(outcome, item, _result())
        outcome.commit()
    finally:
        holder.close()
        outcome.close()
    storage = SqlCheckpointStorage(
        workflow_host_sql_connections, run_id=item.run_id, workflow="hello-request@1"
    )
    with pytest.raises(ContentFreeError, match="state-conflict"):
        asyncio.run(storage.save(_checkpoint()))
    assert asyncio.run(storage.latest_for_run()) is None


def test_uncommitted_outcome_blocks_save_lock_then_refuses_save(
    make_run: Callable[[], RunInput], workflow_host_sql_connections: Connections
) -> None:
    item = make_run()
    outcome = workflow_host_sql_connections()
    saver = workflow_host_sql_connections()
    try:
        _record_result(outcome, item, _result())
        saver.cursor().execute("SET LOCK_TIMEOUT 500")
        with pytest.raises(mssql_python.Error, match="1222|Lock request time out"):
            saver.cursor().execute("EXEC ops.lock_active_checkpoint_run ?", item.run_id)
        saver.rollback()
        outcome.commit()
    finally:
        outcome.close()
        saver.close()
    storage = SqlCheckpointStorage(
        workflow_host_sql_connections, run_id=item.run_id, workflow="hello-request@1"
    )
    with pytest.raises(ContentFreeError, match="state-conflict"):
        asyncio.run(storage.save(_checkpoint()))
    assert asyncio.run(storage.latest_for_run()) is None


def test_only_workflow_host_can_execute_save_lock(
    make_run: Callable[[], RunInput], unit_sql_connections: dict[str, Connections]
) -> None:
    item = make_run()
    for unit in ("tool-gateway", "decision-service", "action-executor", "boundary-gateway"):
        connection = unit_sql_connections[unit]()
        try:
            with pytest.raises(mssql_python.Error):
                connection.cursor().execute("EXEC ops.lock_active_checkpoint_run ?", item.run_id)
            connection.rollback()
        finally:
            connection.close()
