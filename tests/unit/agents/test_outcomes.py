"""Run outcome persistence tests under sections 4.4 and 6.6."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from critical_path.agents import outcomes
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.workflow import TraceStep
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.records import AuditRecord

_HASH = "sha256:" + "a" * 64
_START = "2026-01-02T03:04:05.123Z"


class Cursor:
    def __init__(self, *, has_outcome: bool = False) -> None:
        self.has_outcome = has_outcome
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> Cursor:
        self.operation = operation
        self.calls.append((operation, parameters))
        if self.has_outcome and "INSERT INTO ops.run_outcome" in operation:
            raise DuplicateKeyError
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if "FROM ops.[case]" in self.operation:
            return ("correlation-id",)
        return None


class DuplicateKeyError(Exception):
    native_error = 2627


class Writer:
    def __init__(self) -> None:
        self.records: list[AuditRecord] = []

    def append(self, cursor: Cursor, draft: AuditRecord) -> AuditRecord:
        self.records.append(draft)
        return draft


def _arguments() -> dict[str, object]:
    return {
        "run_id": "run-id",
        "case_id": "case-id",
        "decision_id": "decision-id",
        "decision_type": "hello@1",
        "workflow": "hello@2",
        "outcome": "proposal",
        "input_snapshot_hash": _HASH,
        "trace": [
            TraceStep("context", _START, 1.6, "ok", [_HASH]),
            TraceStep("rank", _START, 1.4, "ok", []),
            TraceStep("submit", _START, 2.5, "ok", [_HASH]),
        ],
    }


def test_record_outcome_refuses_unapproved_writer() -> None:
    cursor = Cursor()

    with pytest.raises(ContentFreeError) as raised:
        record_outcome(
            cursor,
            Writer(),
            ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
            unit="other-unit",
            **_arguments(),
        )

    assert raised.value.code == "refused:invalid-arguments"
    assert cursor.calls == []


@pytest.mark.parametrize(
    ("outcome", "event_type"),
    [
        ("proposal", "run.completed"),
        ("proposal-incomplete", "run.completed"),
        ("no-supported-option", "run.completed"),
        ("output-invalid", "run.stopped"),
    ],
)
def test_record_outcome_writes_rows_and_content_free_audit(
    outcome: str, event_type: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cursor = Cursor()
    writer = Writer()
    cancellations: list[tuple[object, object, str, str]] = []
    monkeypatch.setattr(
        outcomes,
        "cancel_for_run",
        lambda cursor, writer, *, run_id, reason: cancellations.append(
            (cursor, writer, run_id, reason)
        ),
    )
    arguments = _arguments()
    arguments["outcome"] = outcome
    record_outcome(
        cursor,
        writer,
        ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
        **arguments,
    )

    outcome_call = next(call for call in cursor.calls if "INSERT INTO ops.run_outcome" in call[0])
    trace_calls = [call for call in cursor.calls if "INSERT INTO ops.run_trace_step" in call[0]]
    assert outcome_call[1] == ("run-id", outcome, "2026-01-02T00:00:00.000Z", _HASH)
    assert [call[1][1] for call in trace_calls] == [1, 2, 3]
    assert [call[1][4] for call in trace_calls] == [2, 1, 2]
    assert trace_calls[0][1][3] == _START
    assert trace_calls[0][1][6] == f'["{_HASH}"]'
    assert len(writer.records) == 1
    audit = writer.records[0]
    assert audit.event_type == event_type
    assert audit.chain_id == "decision-id"
    assert audit.correlation_id == "correlation-id"
    assert audit.actor == {"type": "workload", "ref": "workflow-host"}
    assert audit.versions == {"decisionType": "hello@1", "workflow": "hello@2"}
    assert audit.evidence == (_HASH,)
    assert audit.outcome == outcome
    expected = (
        []
        if outcome in {"proposal", "proposal-incomplete", "no-supported-option"}
        else [(cursor, writer, "run-id", outcome)]
    )
    assert cancellations == expected


def test_evaluation_runner_never_cancels_actions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        outcomes, "cancel_for_run", lambda *args, **kwargs: pytest.fail("unexpected cancellation")
    )
    arguments = _arguments()
    arguments["outcome"] = "output-invalid"
    record_outcome(
        Cursor(),
        Writer(),
        ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
        unit="evaluation-runner",
        **arguments,
    )


def test_second_outcome_is_refused() -> None:
    cursor = Cursor(has_outcome=True)
    writer = Writer()

    with pytest.raises(ContentFreeError) as raised:
        record_outcome(
            cursor,
            writer,
            ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
            **_arguments(),
        )

    assert raised.value.code == "state-conflict"
    assert writer.records == []
    assert not any("DELETE FROM ops.workflow_checkpoint" in call[0] for call in cursor.calls)


class SqliteCursor:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.cursor = connection.cursor()

    def execute(self, operation: str, *parameters: object) -> SqliteCursor:
        self.cursor.execute(operation, parameters)
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.cursor.fetchone()


class TransactionalWriter:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    def append(self, cursor: SqliteCursor, draft: AuditRecord) -> AuditRecord:
        cursor.execute("INSERT INTO ops.audit (event_type) VALUES (?)", draft.event_type)
        if self.fail:
            raise RuntimeError("audit failure")
        return draft


@pytest.fixture
def outcome_database() -> Iterator[sqlite3.Connection]:
    connection = sqlite3.connect(":memory:")
    connection.execute("ATTACH DATABASE ':memory:' AS ops")
    connection.executescript(
        """
        CREATE TABLE ops.[case] (case_id TEXT PRIMARY KEY, correlation_id TEXT);
        CREATE TABLE ops.run_outcome
            (run_id TEXT PRIMARY KEY, outcome TEXT, ended_at TEXT, input_snapshot_hash TEXT);
        CREATE TABLE ops.run_trace_step
            (run_id TEXT, step INTEGER, name TEXT, started_at TEXT, duration_ms INTEGER,
             outcome TEXT, evidence_hashes TEXT);
        CREATE TABLE ops.workflow_checkpoint (run_id TEXT, checkpoint_id TEXT);
        CREATE TABLE ops.audit (event_type TEXT);
        INSERT INTO ops.[case] VALUES ('case-id', 'correlation-id');
        INSERT INTO ops.workflow_checkpoint VALUES ('run-id', 'first'), ('run-id', 'second'),
                                                   ('other-run', 'other');
        """
    )
    yield connection
    connection.close()


@pytest.mark.parametrize(
    ("unit", "remaining"),
    [
        ("workflow-host", [("other-run", "other")]),
        ("evaluation-runner", [("other-run", "other"), ("run-id", "first"), ("run-id", "second")]),
    ],
)
def test_checkpoint_cleanup_is_scoped_to_workflow_host_and_run(
    outcome_database: sqlite3.Connection, unit: str, remaining: list[tuple[str, str]]
) -> None:
    record_outcome(
        SqliteCursor(outcome_database),
        TransactionalWriter(),
        ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
        unit=unit,
        **_arguments(),
    )

    assert outcome_database.in_transaction
    assert (
        outcome_database.execute(
            "SELECT run_id, checkpoint_id FROM ops.workflow_checkpoint "
            "ORDER BY run_id, checkpoint_id"
        ).fetchall()
        == remaining
    )
    assert outcome_database.execute("SELECT event_type FROM ops.audit").fetchall() == [
        ("run.completed",)
    ]


@pytest.mark.parametrize("failure", ["delete", "audit"])
def test_checkpoint_cleanup_and_outcome_roll_back_together(
    outcome_database: sqlite3.Connection, failure: str
) -> None:
    if failure == "delete":
        outcome_database.execute(
            "CREATE TRIGGER ops.reject_checkpoint_delete BEFORE DELETE ON workflow_checkpoint "
            "BEGIN SELECT RAISE(FAIL, 'delete failure'); END"
        )
    with pytest.raises((sqlite3.IntegrityError, RuntimeError)):
        record_outcome(
            SqliteCursor(outcome_database),
            TransactionalWriter(fail=failure == "audit"),
            ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
            **_arguments(),
        )
    outcome_database.rollback()

    assert outcome_database.execute("SELECT COUNT(*) FROM ops.run_outcome").fetchone() == (0,)
    assert outcome_database.execute("SELECT COUNT(*) FROM ops.run_trace_step").fetchone() == (0,)
    assert outcome_database.execute("SELECT COUNT(*) FROM ops.audit").fetchone() == (0,)
    assert outcome_database.execute("SELECT COUNT(*) FROM ops.workflow_checkpoint").fetchone() == (
        3,
    )


def test_cancellation_failure_rolls_back_outcome_and_checkpoint(
    outcome_database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_cancellation(*args: object, **kwargs: object) -> None:
        raise RuntimeError("cancellation failure")

    monkeypatch.setattr(outcomes, "cancel_for_run", fail_cancellation)
    arguments = _arguments()
    arguments["outcome"] = "output-invalid"
    with pytest.raises(RuntimeError, match="cancellation failure"):
        record_outcome(
            SqliteCursor(outcome_database),
            TransactionalWriter(),
            ManualClock(datetime(2026, 1, 2, tzinfo=UTC)),
            **arguments,
        )
    outcome_database.rollback()

    assert outcome_database.execute("SELECT COUNT(*) FROM ops.run_outcome").fetchone() == (0,)
    assert outcome_database.execute("SELECT COUNT(*) FROM ops.run_trace_step").fetchone() == (0,)
    assert outcome_database.execute("SELECT COUNT(*) FROM ops.workflow_checkpoint").fetchone() == (
        3,
    )
