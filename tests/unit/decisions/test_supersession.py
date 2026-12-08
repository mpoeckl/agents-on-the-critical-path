"""Tests for proposal supersession under section 5.2."""

from __future__ import annotations

from typing import Any

from critical_path.actions import DecisionActionCancellations
from critical_path.core.clock import SystemClock
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions.supersession import supersede_dependants


class _EmptyCursor:
    def __init__(self) -> None:
        self.parameter_counts: list[int] = []
        self.queries: list[str] = []
        self.closes = 0

    def execute(self, query: str, *parameters: Any) -> _EmptyCursor:
        self.queries.append(query)
        self.parameter_counts.append(len(parameters))
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return []

    def close(self) -> None:
        self.closes += 1


class _EmptyConnection:
    def __init__(self) -> None:
        self._cursor = _EmptyCursor()

    def cursor(self) -> _EmptyCursor:
        return self._cursor

    def rollback(self) -> None:
        return None


def test_supersede_dependants_batches_large_reports_to_sql_parameter_limit() -> None:
    connection = _EmptyConnection()
    changes = {f"object-{index}": str(index + 1) for index in range(701)}

    count = supersede_dependants(
        connection,
        AuditWriter(SystemClock()),
        objects=changes,
        clock=SystemClock(),
        cancellations=DecisionActionCancellations(AuditWriter(SystemClock())),
    )

    assert count == 0
    assert connection._cursor.parameter_counts == [1500, 603]
    assert connection._cursor.closes == 2
    assert all("dep.kind IN ('object', 'source')" in query for query in connection._cursor.queries)


def test_source_reports_and_combined_reports_respect_sql_parameter_limit() -> None:
    connection = _EmptyConnection()
    objects = {f"object-{index}": "2" for index in range(500)}
    sources = {f"source-{index}": "2" for index in range(500)}
    count = supersede_dependants(
        connection,
        AuditWriter(SystemClock()),
        objects=objects,
        sources=sources,
        clock=SystemClock(),
        cancellations=DecisionActionCancellations(AuditWriter(SystemClock())),
    )
    assert count == 0
    assert connection._cursor.parameter_counts == [1500, 1500]
    assert connection._cursor.closes == 2
