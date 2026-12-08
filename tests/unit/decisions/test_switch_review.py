"""Switch audit and suspension rules under sections 13.4 and 15.7."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import proposals, switches

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
ACTOR = {"type": "workload", "ref": "decision-service"}
DEFAULTS = {"agentStep": True, "r3": True, "intake": True, "suspended": False}
CONFIG = {"id": "hello-decision", "version": 1, "switches": DEFAULTS}


class SwitchCursor:
    def __init__(self, row: tuple[int, ...] | None) -> None:
        self.row = row
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, *parameters: Any) -> "SwitchCursor":
        self.calls.append((sql, parameters))
        return self

    def fetchone(self) -> tuple[int, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return []


@pytest.mark.parametrize(
    ("index", "name"),
    [(0, "agent-step"), (1, "r3"), (2, "intake"), (3, "suspended")],
)
@pytest.mark.parametrize("new", [False, True])
def test_each_switch_audits_its_name_and_direction(
    index: int, name: str, new: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    old_values = [True, True, True, False]
    old_values[index] = not new
    new_values = old_values.copy()
    new_values[index] = new
    cursor = SwitchCursor(tuple(int(value) for value in old_values))
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    writer = AuditWriter(clock)
    record = Mock()
    cancellations = Mock()
    monkeypatch.setattr(switches.events, "record", record)

    result = switches.set(
        cursor,
        writer,
        clock,
        CONFIG,
        switches.Switches(*new_values),
        cancellations,
        ACTOR,
        "correlation",
    )

    assert result == switches.Switches(*new_values)
    assert "UPDATE ops.[switch]" in cursor.calls[1][0]
    record.assert_called_once()
    args = record.call_args.args
    assert args[:2] == (cursor, writer)
    assert args[2].event_type == "config.switched"
    assert args[2].outcome == f"switched:{name}-{'on' if new else 'off'}"
    assert args[2].versions == {"decisionType": "hello-decision@1"}
    assert args[2].actor == ACTOR
    if name == "r3" and not new:
        cancellations.cancel_decision_type.assert_called_once_with(
            cursor, "hello-decision", reason="r3-switched-off"
        )
    else:
        cancellations.cancel_decision_type.assert_not_called()


def test_multiple_switches_are_audited_on_the_same_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = SwitchCursor(None)
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    writer = AuditWriter(clock)
    record = Mock()
    cancellations = Mock()
    monkeypatch.setattr(switches.events, "record", record)
    switches.set(
        cursor,
        writer,
        clock,
        CONFIG,
        switches.Switches(False, False, False, True),
        cancellations,
        ACTOR,
        "correlation",
    )
    assert "INSERT INTO ops.[switch]" in cursor.calls[1][0]
    assert [call.args[2].outcome for call in record.call_args_list] == [
        "switched:agent-step-off",
        "switched:r3-off",
        "switched:intake-off",
        "switched:suspended-on",
    ]
    assert all(call.args[:2] == (cursor, writer) for call in record.call_args_list)
    cancellations.cancel_decision_type.assert_called_once_with(
        cursor, "hello-decision", reason="r3-switched-off"
    )


def test_unchanged_switches_do_not_write_or_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = SwitchCursor(None)
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    record = Mock()
    cancellations = Mock()
    monkeypatch.setattr(switches.events, "record", record)
    switches.set(
        cursor,
        AuditWriter(clock),
        clock,
        CONFIG,
        switches.Switches(True, True, True, False),
        cancellations,
        ACTOR,
        "correlation",
    )
    assert len(cursor.calls) == 1
    record.assert_not_called()
    cancellations.cancel_decision_type.assert_not_called()


def test_audit_failure_propagates_to_the_transaction_caller(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = SwitchCursor(None)
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    record = Mock(side_effect=[None, RuntimeError("audit failure")])
    monkeypatch.setattr(switches.events, "record", record)
    with pytest.raises(RuntimeError, match="audit failure"):
        switches.set(
            cursor,
            AuditWriter(clock),
            clock,
            CONFIG,
            switches.Switches(False, False, True, False),
            Mock(),
            ACTOR,
            "correlation",
        )
    assert record.call_count == 2
    assert all(call.args[0] is cursor for call in record.call_args_list)


@pytest.mark.parametrize("retry", [False, True])
def test_suspended_submission_is_refused_and_rolled_back(retry: bool) -> None:
    submission = json.loads(
        (CONTRACTS / "decision/examples/proposal-version.json").read_text(encoding="utf-8")
    )
    body = {
        key: value
        for key, value in submission.items()
        if key
        not in {
            "decisionId",
            "runId",
            "version",
            "label",
            "contentHash",
            "status",
            "handoff",
            "reconciliations",
        }
    }

    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []
            self.closed = False

        def execute(self, operation: str, *parameters: object) -> "Cursor":
            self.statements.append(operation)
            return self

        def fetchone(self) -> tuple[Any, ...] | None:
            sql = self.statements[-1]
            if "FROM ops.run" in sql:
                return ("case-id", "hello-decision@1", None, "hello-request@1", "hello-explorer@1")
            if "FROM ops.[case]" in sql:
                return ("hello-decision@1", "unit", "cor-id", "Open")
            if "FROM ops.proposal_version" in sql:
                return ("decision-id", "hash", content_hash(body)) if retry else None
            if "FROM ops.decision" in sql:
                return ("AwaitingDecision", 1, 1, None, "run-id")
            if "FROM ops.[switch]" in sql:
                return None
            raise AssertionError("Unexpected query")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

        def close(self) -> None:
            self.closed = True

    cursor = Cursor()
    connection = Mock()
    connection.cursor.return_value = cursor
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    current = {**CONFIG, "version": 2, "switches": {**DEFAULTS, "suspended": True}}
    with pytest.raises(ContentFreeError) as error:
        proposals.submit(
            connection,
            run_id="run-id",
            submission=submission,
            decision_types={("hello-decision", 1): CONFIG, ("hello-decision", 2): current},
            contracts_dir=CONTRACTS,
            writer=AuditWriter(clock),
            clock=clock,
            cancellations=Mock(),
        )
    assert error.value.code == "refused:suspended"
    assert any("ops.[switch] WITH (HOLDLOCK)" in sql for sql in cursor.statements)
    assert not any(sql.startswith(("INSERT", "UPDATE", "DELETE")) for sql in cursor.statements)
    connection.rollback.assert_called_once_with()
    connection.commit.assert_not_called()
    assert cursor.closed
