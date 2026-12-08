"""Content-free evidence for SQL operation failures under section 12.4."""

import hashlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.integration.sql_diagnostics import assert_connection_idle, describe_connection


@pytest.mark.parametrize("busy", [False, True])
def test_snapshot_identifies_phase_and_active_statement_without_content(busy: bool) -> None:
    statement = "SELECT private_value FROM private_table WHERE private_value = ?"
    cursor = SimpleNamespace(
        closed=False,
        last_executed_stmt=statement,
        _executing=False,
        _query_slot=SimpleNamespace(active=SimpleNamespace()),
    )
    connection = SimpleNamespace(
        _query_state=SimpleNamespace(busy=busy),
        _cursors=[cursor],
        cursor=Mock(),
        commit=Mock(),
        rollback=Mock(),
    )

    snapshot = describe_connection(connection, "recheck")

    assert "private_value" not in snapshot
    assert "private_table" not in snapshot
    assert json.loads(snapshot) == {
        "phase": "recheck",
        "busy": busy,
        "cursors": [
            {
                "closed": False,
                "executing": False,
                "active_operation": "SimpleNamespace",
                "statement_sha256": hashlib.sha256(statement.encode()).hexdigest(),
            }
        ],
        "driver_frames": [],
    }
    connection.cursor.assert_not_called()
    connection.commit.assert_not_called()
    connection.rollback.assert_not_called()


def test_idle_checkpoint_refuses_a_retained_operation() -> None:
    connection = SimpleNamespace(_query_state=SimpleNamespace(busy=True), _cursors=[])

    with pytest.raises(AssertionError, match='"phase": "approval"'):
        assert_connection_idle(connection, "approval")

    connection._query_state.busy = False
    assert_connection_idle(connection, "approval")


def test_idle_checkpoint_refuses_an_active_cursor_when_busy_is_false() -> None:
    cursor = SimpleNamespace(
        closed=False,
        _executing=False,
        last_executed_stmt="",
        _query_slot=SimpleNamespace(active=object()),
    )
    connection = SimpleNamespace(_query_state=SimpleNamespace(busy=False), _cursors=[cursor])

    with pytest.raises(AssertionError, match='"phase": "recheck"'):
        assert_connection_idle(connection, "recheck")


def test_idle_checkpoint_refuses_an_open_idle_cursor() -> None:
    cursor = SimpleNamespace(
        closed=False,
        _executing=False,
        last_executed_stmt="",
        _query_slot=SimpleNamespace(active=None),
    )
    connection = SimpleNamespace(_query_state=SimpleNamespace(busy=False), _cursors=[cursor])

    with pytest.raises(AssertionError, match='"phase": "readback"'):
        assert_connection_idle(connection, "readback")
    cursor.closed = True
    assert_connection_idle(connection, "readback")


def test_snapshot_tolerates_unavailable_driver_details() -> None:
    assert json.loads(describe_connection(object(), "readback")) == {
        "phase": "readback",
        "diagnostic_error": "AttributeError",
    }


@pytest.mark.parametrize(
    "connection",
    [
        object(),
        SimpleNamespace(_query_state=SimpleNamespace(), _cursors=[]),
        SimpleNamespace(_query_state=SimpleNamespace(busy=None), _cursors=[]),
        SimpleNamespace(_query_state=SimpleNamespace(busy=False), _cursors=[object()]),
        SimpleNamespace(
            _query_state=SimpleNamespace(busy=False),
            _cursors=[
                SimpleNamespace(
                    closed=False, _executing=False, last_executed_stmt="", _query_slot=object()
                )
            ],
        ),
    ],
)
def test_idle_checkpoint_rejects_missing_driver_state(connection: object) -> None:
    with pytest.raises(AssertionError, match="Driver state unavailable at approval"):
        assert_connection_idle(connection, "approval")


def test_snapshot_identifies_a_driver_frame_on_the_same_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = SimpleNamespace(_query_state=SimpleNamespace(busy=False), _cursors=[])

    def capture(self: object) -> str:
        return describe_connection(self, "recheck")

    monkeypatch.setitem(globals(), "__name__", "mssql_python.diagnostic_test")

    frames = json.loads(capture(connection))["driver_frames"]

    assert len(frames) == 1
    assert frames[0]["thread"] == threading.get_ident()
    assert frames[0]["function"] == "capture"
    assert frames[0]["line"] > 0


def test_snapshot_failure_does_not_replace_the_original_failure() -> None:
    class UnavailableConnection:
        @property
        def _cursors(self) -> None:
            raise RuntimeError("private diagnostic detail")

    snapshot = describe_connection(UnavailableConnection(), "recheck")

    assert json.loads(snapshot) == {"phase": "recheck", "diagnostic_error": "RuntimeError"}
    assert "private diagnostic detail" not in snapshot
