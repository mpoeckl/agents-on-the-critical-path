"""Content-free SQL operation evidence for Tier 0 failures under section 12.4."""

import hashlib
import json
import sys
from typing import Any


def describe_connection(connection: Any, phase: str) -> str:
    """Describe driver admission and cursor state without SQL content, section 12.4."""
    try:
        return _describe_connection(connection, phase)
    except Exception as error:
        return json.dumps({"phase": phase, "diagnostic_error": type(error).__name__})


def _describe_connection(connection: Any, phase: str) -> str:
    cursors = []
    for cursor in list(connection._cursors):
        statement = cursor.last_executed_stmt
        active = cursor._query_slot.active
        cursors.append(
            {
                "closed": cursor.closed,
                "executing": cursor._executing,
                "active_operation": type(active).__name__ if active is not None else None,
                "statement_sha256": hashlib.sha256(statement.encode()).hexdigest(),
            }
        )
    driver_frames = []
    for thread_id, frame in sys._current_frames().items():
        while frame is not None:
            if frame.f_globals.get("__name__", "").startswith("mssql_python"):
                owner = frame.f_locals.get("self")
                if owner is connection or getattr(owner, "_connection", None) is connection:
                    driver_frames.append(
                        {
                            "thread": thread_id,
                            "function": frame.f_code.co_name,
                            "operation": getattr(frame.f_locals.get("method"), "__name__", None),
                            "line": frame.f_lineno,
                        }
                    )
            frame = frame.f_back
    return json.dumps(
        {
            "phase": phase,
            "busy": connection._query_state.busy,
            "cursors": cursors,
            "driver_frames": driver_frames,
        },
        sort_keys=True,
    )


def assert_connection_idle(connection: Any, phase: str) -> None:
    """Locate a retained driver operation at a service-call boundary, section 12.4."""
    try:
        busy = connection._query_state.busy
        cursors = list(connection._cursors)
        if not isinstance(busy, bool):
            raise TypeError("Invalid driver busy state")
        active = False
        for cursor in cursors:
            if (
                not isinstance(cursor._executing, bool)
                or not isinstance(cursor.last_executed_stmt, str)
                or not isinstance(cursor.closed, bool)
            ):
                raise TypeError("Invalid driver cursor state")
            active = (cursor._query_slot.active is not None or cursor._executing) or active
    except (AttributeError, TypeError) as error:
        raise AssertionError(f"Driver state unavailable at {phase}") from error
    if busy or active or any(not cursor.closed for cursor in cursors):
        raise AssertionError(describe_connection(connection, phase))
