"""Bind the reusable action-adapter qualification tests to the sample adapter."""

import importlib.util
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from action_executor.sample_adapter import ActionResponseLostError, SqlSampleActionAdapter
from critical_path.connectors import ActionParameters, ActionState
from critical_path.core.clock import ManualClock

pytestmark = pytest.mark.integration
path = Path(__file__).resolve().parents[2] / "templates/action-adapter/test_action_adapter.py"
spec = importlib.util.spec_from_file_location("action_adapter_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)


@pytest.fixture
def adapter(
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
) -> SqlSampleActionAdapter:
    """Provide the sample adapter with independent SQL connections."""
    return SqlSampleActionAdapter(action_executor_sql_connections)


@pytest.fixture
def key() -> str:
    """Provide an isolated adapter idempotency key."""
    return str(uuid4())


@pytest.fixture
def parameters() -> ActionParameters:
    """Provide structured sample parameters."""
    return ActionParameters(values={"quantity": 1})


def _set_switch(connection_factory: Callable[[], mssql_python.Connection], name: str) -> None:
    statements = {
        "lose_next_request": "UPDATE sample_action.test_switch "
        "SET lose_next_request = 1 WHERE switch_id = 1",
        "drop_next_request_response": "UPDATE sample_action.test_switch "
        "SET drop_next_request_response = 1 WHERE switch_id = 1",
        "drop_next_cancellation_response": "UPDATE sample_action.test_switch "
        "SET drop_next_cancellation_response = 1 WHERE switch_id = 1",
    }
    statement = statements.get(name)
    if statement is None:
        raise ValueError("Invalid sample switch")
    connection = connection_factory()
    try:
        connection.cursor().execute(statement)
        connection.commit()
    finally:
        connection.close()


class TestSampleActionAdapterContract(template.TestActionAdapterContract):  # type: ignore[misc, valid-type]
    """Run the reusable qualification suite against sample_action."""


def test_dropped_request_response_recovers_by_status(
    adapter: SqlSampleActionAdapter,
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """A committed request with a lost response is found by its fixed key."""
    key = str(uuid4())
    _set_switch(action_executor_sql_connections, "drop_next_request_response")
    with pytest.raises(ActionResponseLostError):
        adapter.request(
            key,
            ActionParameters(values={"quantity": 1}),
            datetime.now(UTC) + timedelta(minutes=1),
        )
    assert adapter.status(key).state is ActionState.ACCEPTED
    assert adapter.action_count(key) == 1


def test_lost_request_is_resubmitted_once_with_same_key(
    adapter: SqlSampleActionAdapter,
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """A request lost before its effect can be safely resent under the same key."""
    key = str(uuid4())
    expiry = datetime.now(UTC) + timedelta(minutes=1)
    _set_switch(action_executor_sql_connections, "lose_next_request")
    with pytest.raises(ActionResponseLostError):
        adapter.request(key, ActionParameters(values={"quantity": 1}), expiry)
    assert adapter.status(key).state is ActionState.NOT_FOUND
    assert adapter.request(key, ActionParameters(values={"quantity": 1}), expiry).state is (
        ActionState.ACCEPTED
    )
    assert adapter.action_count(key) == 1


def test_lost_cancellation_response_recovers_by_status(
    adapter: SqlSampleActionAdapter,
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """A committed cancellation with no response resolves as cancelled."""
    key = str(uuid4())
    adapter.request(
        key,
        ActionParameters(values={"quantity": 1}),
        datetime.now(UTC) + timedelta(minutes=1),
    )
    _set_switch(action_executor_sql_connections, "drop_next_cancellation_response")
    with pytest.raises(ActionResponseLostError):
        adapter.cancel(key)
    assert adapter.status(key).state is ActionState.CANCELLED


def test_manual_clock_controls_expiry(
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """A manual clock makes the sample expiry deterministic for executor tests."""
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    adapter = SqlSampleActionAdapter(action_executor_sql_connections, clock)
    key = str(uuid4())
    expiry = clock.now() + timedelta(seconds=1)
    assert adapter.request(key, ActionParameters(values={"quantity": 1}), expiry).state is (
        ActionState.ACCEPTED
    )
    clock.advance(timedelta(seconds=2))
    assert adapter.status(key).state is ActionState.EXPIRED
