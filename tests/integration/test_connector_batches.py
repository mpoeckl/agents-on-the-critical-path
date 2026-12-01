"""Verify bounded sample connector change feeds under section 11.6."""

from collections.abc import Callable
from typing import Any

import mssql_python
import pytest
from connector_host.sample import SqlReadConnector
from critical_path.connectors import FeedPosition


class EmptyConnection:
    """Capture a feed query without opening a database connection."""

    def __init__(self) -> None:
        self.sql = ""
        self.parameters: tuple[object, ...] = ()

    def cursor(self) -> "EmptyConnection":
        return self

    def execute(self, operation: str, *parameters: object) -> None:
        self.sql = operation
        self.parameters = parameters

    def fetchall(self) -> list[Any]:
        return []

    def close(self) -> None:
        pass


@pytest.mark.parametrize("limit", [0, -1, 2147483648, True, 1.5, "1"])
def test_invalid_batch_limit(limit: Any) -> None:
    """Reject limits that are not positive SQL integers (section 11.6)."""
    with pytest.raises(ValueError):
        SqlReadConnector(EmptyConnection, batch_limit=limit)


@pytest.mark.parametrize("limit", [None, 1, 2147483647])
def test_batch_limit_in_query(limit: int | None) -> None:
    """Bound the query itself and retain a parameterised position (section 11.6)."""
    connection = EmptyConnection()
    connector = (
        SqlReadConnector(lambda: connection)
        if limit is None
        else SqlReadConnector(lambda: connection, batch_limit=limit)
    )
    batch = connector.changes(FeedPosition(value="42"))
    assert f"TOP ({500 if limit is None else limit})" in connection.sql
    assert "WHERE position > ? ORDER BY position" in connection.sql
    assert connection.parameters == (42,)
    assert batch.changes == ()
    assert batch.position.value == "42"


@pytest.mark.integration
def test_feed_traverses_bounded_batches(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_connector_scenario: dict[str, Any],
) -> None:
    """Resume one change at a time through the terminal empty batch (section 11.6)."""
    case = sample_connector_scenario
    connection = sql_connections()
    rows = (
        connection.cursor()
        .execute(
            "SELECT position FROM sample.change WHERE position > ? ORDER BY position",
            int(case["since"]),
        )
        .fetchall()
    )
    assert len(rows) == 3
    connector = SqlReadConnector(connector_host_sql_connections, batch_limit=1)
    position = FeedPosition(value=case["since"])
    expected = [
        (case["visible"], "1", "2"),
        (case["other"], "1", "2"),
        (case["visible"], "2", "3"),
    ]
    for row, expected_change in zip(rows, expected, strict=True):
        batch = connector.changes(position)
        assert len(batch.changes) == 1
        change = batch.changes[0]
        assert (change.object_id, change.version_before, change.version_after) == expected_change
        assert batch.position.value == str(row[0])
        position = batch.position
    terminal = connector.changes(position)
    assert terminal.changes == ()
    assert terminal.position == position
