"""Proposal label, validation and routing rules from sections 4.13, 5.2 and 5.8."""

import copy
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import proposals
from critical_path.decisions.proposals import _label, _submit, _validate, requirements
from critical_path.decisions.switches import Switches

ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"


def example() -> dict[str, Any]:
    return json.loads(
        (CONTRACTS / "decision/examples/proposal-version.json").read_text(encoding="utf-8")
    )


def test_requirements_are_per_feasible_option_and_distinct_consent_role() -> None:
    proposal = example()
    proposal["options"][0]["ruleResults"] += [
        {"ruleSet": "hello@1", "rule": "one", "result": "warning", "reason": "review"},
        {"ruleSet": "hello@1", "rule": "two", "result": "warning", "reason": "other"},
    ]
    config = {
        "approverMapping": {
            "role": "Approver",
            "consents": [
                {"ruleReason": "review", "role": "Reviewer"},
                {"ruleReason": "other", "role": "Reviewer"},
                {"ruleReason": "over-limit", "role": "Excluded"},
            ],
        }
    }
    approvals, consents = requirements(proposal, config, "unit-a")
    assert approvals == [{"optionId": "OPT-1", "role": "Approver", "scope": "unit-a"}]
    assert consents == [{"optionId": "OPT-1", "role": "Reviewer", "scope": "unit-a"}]


class LabelsCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows

    def execute(self, operation: str, *parameters: object) -> "LabelsCursor":
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return None


def test_label_combines_all_inputs_and_refuses_to_invent_a_default() -> None:
    assert _label(LabelsCursor([]), "run-id") is None
    rows = [("DC2", '["a"]'), ("DC3", '["b", "a"]')]
    assert _label(LabelsCursor(rows), "run-id") == {
        "dataClass": "DC3",
        "restrictions": ["a", "b"],
    }
    with pytest.raises(ContentFreeError, match="refused:database-error"):
        _label(LabelsCursor([("DC2", '"a"')]), "run-id")


def test_unlabelled_submission_is_refused_before_any_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, operation: str, *parameters: object) -> "Cursor":
            self.statements.append(operation)
            return self

        def fetchone(self) -> tuple[Any, ...] | None:
            sql = self.statements[-1]
            if "FROM ops.run WITH (READCOMMITTED)" in sql:
                return ("case-id", "hello-decision@1", None, "hello-request@1", "hello-explorer@1")
            if "FROM ops.[case]" in sql:
                return ("hello-decision@1", "unit", "cor-id", "Open")
            if "FROM ops.proposal_version" in sql:
                return None
            if "FROM ops.run WITH (UPDLOCK, HOLDLOCK)" in sql:
                return ("run-id",)
            raise AssertionError("Unexpected query")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    cursor = Cursor()
    monkeypatch.setattr(
        proposals.switches, "get", lambda *args, **kwargs: Switches(True, True, True, False)
    )
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    with pytest.raises(ContentFreeError, match="refused:unlabelled-run"):
        _submit(
            cursor,
            "run-id",
            example(),
            {("hello-decision", 1): {"id": "hello-decision", "version": 1, "deadlineSeconds": 60}},
            CONTRACTS,
            AuditWriter(clock),
            clock,
            None,  # type: ignore[arg-type]
        )
    assert any("ops.run_input_label" in sql for sql in cursor.statements)
    assert not any(
        sql.lstrip().startswith(("INSERT", "UPDATE", "DELETE")) for sql in cursor.statements
    )


@pytest.mark.parametrize("field", ["option", "citation", "value", "rationale"])
def test_withheld_api_representations_cannot_be_submitted(field: str) -> None:
    proposal = copy.deepcopy(example())
    if field == "option":
        proposal["options"][0] = {"optionId": "OPT-1", "withheld": True}
    elif field == "citation":
        proposal["citations"][0] = {"withheld": True}
    elif field == "value":
        proposal["options"][0]["values"][0] = {"withheld": True}
    else:
        proposal["options"][0]["rationale"] = {"withheld": True}
    with pytest.raises(ContentFreeError, match="validation"):
        _validate(proposal, CONTRACTS)


def test_complete_version_validates_and_invalid_version_is_content_free() -> None:
    proposal = example()
    _validate(proposal, CONTRACTS)
    proposal["options"][0]["feasible"] = "private content"
    with pytest.raises(ContentFreeError, match="validation") as error:
        _validate(proposal, CONTRACTS)
    assert "private content" not in str(error.value)


def test_repeat_from_older_run_is_refused_after_case_then_decision_lock() -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, operation: str, *parameters: object) -> "Cursor":
            self.statements.append(operation)
            return self

        def fetchone(self) -> tuple[Any, ...]:
            if len(self.statements) == 1:
                return ("case-id", "hello-decision@1", "decision-id", "wf@1", None)
            if len(self.statements) == 2:
                return ("hello-decision@1", "unit", "cor-id", "Open")
            if len(self.statements) == 3:
                return ("decision-id", "evidence-hash", "submission-hash")
            return ("Proposed", 1, 1, datetime(2026, 12, 1, tzinfo=UTC), "newer-run")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    cursor = Cursor()
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    with pytest.raises(ContentFreeError, match="state-conflict"):
        _submit(cursor, "old-run", {}, {}, CONTRACTS, AuditWriter(clock), clock, None)  # type: ignore[arg-type]
    assert "ops.[case] WITH (UPDLOCK, HOLDLOCK)" in cursor.statements[1]
    assert "ops.decision WITH (UPDLOCK, HOLDLOCK)" in cursor.statements[3]


def test_submit_locks_run_before_reading_input_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, operation: str, *parameters: object) -> "Cursor":
            self.statements.append(operation)
            return self

        def fetchone(self) -> tuple[Any, ...] | None:
            sql = self.statements[-1]
            if "FROM ops.run WITH (READCOMMITTED)" in sql:
                return ("case-id", "hello-decision@1", None, "hello-request@1", "hello-explorer@1")
            if "FROM ops.[case]" in sql:
                return ("hello-decision@1", "unit", "cor-id", "Open")
            if "FROM ops.proposal_version" in sql:
                return None
            if "FROM ops.run WITH (UPDLOCK, HOLDLOCK)" in sql:
                return ("run-id",)
            raise AssertionError("Unexpected query")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    class ReachedLabelError(Exception):
        pass

    cursor = Cursor()
    monkeypatch.setattr(
        proposals.switches, "get", lambda *args, **kwargs: Switches(True, True, True, False)
    )

    def check_label_lock(cursor_arg: Cursor, run_id: str) -> dict[str, Any]:
        assert cursor_arg is cursor
        assert "ops.run WITH (UPDLOCK, HOLDLOCK)" in cursor.statements[-1]
        assert any("ops.[case] WITH (UPDLOCK, HOLDLOCK)" in sql for sql in cursor.statements)
        raise ReachedLabelError

    monkeypatch.setattr(proposals, "_label", check_label_lock)
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    config = {"id": "hello-decision", "version": 1, "deadlineSeconds": 60}
    with pytest.raises(ReachedLabelError):
        _submit(
            cursor,
            "run-id",
            example(),
            {("hello-decision", 1): config},
            CONTRACTS,
            AuditWriter(clock),
            clock,
            None,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("submitted_version", [1, 3])
def test_submission_cannot_change_trusted_run_decision_type_version(
    submitted_version: int,
) -> None:
    class Cursor:
        def __init__(self) -> None:
            self.statements: list[str] = []

        def execute(self, operation: str, *parameters: object) -> "Cursor":
            self.statements.append(operation)
            return self

        def fetchone(self) -> tuple[Any, ...] | None:
            sql = self.statements[-1]
            if "FROM ops.run" in sql:
                return ("case-id", "hello-decision@2", None, "hello-request@1", "hello-explorer@1")
            if "FROM ops.[case]" in sql:
                return ("hello-decision@1", "unit", "cor-id", "Open")
            if "FROM ops.proposal_version" in sql:
                return None
            raise AssertionError("Unexpected query")

        def fetchall(self) -> list[tuple[object, ...]]:
            return []

    cursor = Cursor()
    proposal = example()
    proposal["versions"]["decisionType"] = f"hello-decision@{submitted_version}"
    configs = {
        ("hello-decision", version): {"id": "hello-decision", "version": version}
        for version in (1, 2, 3)
    }
    clock = ManualClock(datetime(2026, 11, 30, tzinfo=UTC))
    with pytest.raises(ContentFreeError, match="validation"):
        _submit(
            cursor,
            "run-id",
            proposal,
            configs,
            CONTRACTS,
            AuditWriter(clock),
            clock,
            None,  # type: ignore[arg-type]
        )
    assert not any(sql.startswith("INSERT") for sql in cursor.statements)
