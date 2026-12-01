from datetime import UTC, datetime
from typing import Any

import pytest
from critical_path.agents import execution
from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.workflow import RunResult
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.rules.ranking import parse_objective

_EXPIRED_TOKEN = "expired-token"  # noqa: S105


class _Cursor:
    def __init__(self, *, completed_outcome: str | None = None) -> None:
        self.row: tuple[object, ...] | None = None
        self.query = ""
        self.parameters: tuple[object, ...] = ()
        self.completed_outcome = completed_outcome

    def execute(self, query: str, *parameters: object) -> "_Cursor":
        self.query = query
        self.parameters = parameters
        if "sp_getapplock" in query:
            self.row = (0,)
        elif "SELECT outcome FROM ops.run_outcome" in query:
            self.row = (self.completed_outcome,) if self.completed_outcome else None
        elif "SELECT organisational_unit" in query:
            self.row = ("unit-7",)
        else:
            self.row = None
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


class _Connection:
    def __init__(self, *, completed_outcome: str | None = None) -> None:
        self.closed = False
        self.cursor_value = _Cursor(completed_outcome=completed_outcome)

    def cursor(self) -> _Cursor:
        return self.cursor_value

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True


def test_register_case_initially_defers_the_pass_for_thirty_seconds():
    cursor = _Cursor()
    now = datetime(2026, 1, 1, tzinfo=UTC)

    execution.register_case(
        cursor,
        case_id="case-1",
        workflow="hello-request",
        subjects=["object-1"],
        now=now,
    )

    assert "INSERT INTO ops.workflow_case" in cursor.query
    assert cursor.parameters == (
        "case-1",
        "hello-request",
        canonical_json(["object-1"]).decode(),
        "2026-01-01T00:00:30.000Z",
        "2026-01-01T00:00:00.000Z",
        "2026-01-01T00:00:00.000Z",
    )


class _Registration:
    def __init__(self, *, refuse: str | None = None) -> None:
        self.opens: list[dict[str, Any]] = []
        self.renewals: list[str] = []
        self.refuse = refuse

    def open_run(self, **arguments: Any) -> tuple[str, str]:
        self.opens.append(arguments)
        if self.refuse:
            raise ContentFreeError(self.refuse)
        return f"run-{len(self.opens)}", _EXPIRED_TOKEN

    def renew_token(self, run_id: str) -> str:
        self.renewals.append(run_id)
        return "renewed-token"

    def submit(self, run_id: str, proposal: dict[str, Any]) -> dict[str, Any]:
        return {"decisionId": "decision-1"}


class _Gateway:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    def invoke(self, tool: str, arguments: dict[str, Any], *, run_token: str) -> dict[str, Any]:
        self.tokens.append(run_token)
        if run_token == _EXPIRED_TOKEN:
            raise ContentFreeError("authentication-failed")
        return {"tool": tool, "records": [], "resultHash": "sha256:" + "a" * 64}

    def rank(
        self,
        options: list[dict[str, Any]],
        records: list[dict[str, Any]],
        *,
        run_token: str,
    ) -> dict[str, Any]:
        self.tokens.append(run_token)
        return {}


def _definition() -> WorkflowDefinition:
    return WorkflowDefinition(
        workflow="hello-request",
        version=1,
        applies_to="new-proposals",
        decision_type="hello-decision",
        trigger="example.trigger",
        validation="read",
        context_tools=("read",),
        candidate_provider="read",
        rule_sets=("hello-limits",),
        ranking_objective=parse_objective(["option_id"]),
    )


def _decision_types() -> dict[tuple[str, int], dict[str, Any]]:
    return {
        ("hello-decision", 1): {
            "id": "hello-decision",
            "version": 1,
            "retention": {"rule": "hello-records", "days": 365},
        }
    }


def _execute(
    registration: _Registration,
    gateway: _Gateway,
    monkeypatch,
    *,
    request_id: str | None = None,
) -> RunResult:
    outcome_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        execution,
        "record_outcome",
        lambda *args, **kwargs: outcome_calls.append(kwargs),
    )
    monkeypatch.setattr(
        execution.evidence,
        "put",
        lambda cursor, **kwargs: "sha256:" + "b" * 64,
    )

    async def run(definition, run_input, ports, *, checkpoint_storage=None):
        ports.tools.invoke("read", {})
        snapshot_hash = ports.snapshots.store(
            {"records": []}, {"dataClass": "DC2", "restrictions": []}
        )
        proposal = ports.submitter.submit({})
        return RunResult("proposal", proposal, snapshot_hash, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=_Connection,
        registration=registration,
        gateway=gateway,
        definition=_definition(),
        decision_types=_decision_types(),
        case_id="case-1",
        subjects=["object-1"],
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
        request_id=request_id,
    )
    assert len(outcome_calls) == 1
    assert outcome_calls[0]["decision_id"] == "decision-1"
    return result


def test_execution_renews_expired_run_token_and_repeats_tool_call(monkeypatch):
    registration = _Registration()
    gateway = _Gateway()

    result = _execute(registration, gateway, monkeypatch)

    assert result.outcome == "proposal"
    assert gateway.tokens == [_EXPIRED_TOKEN, "renewed-token"]
    assert registration.renewals == ["run-1"]


@pytest.mark.parametrize("refusal", ["refused:suspended", "request-in-progress"])
def test_opening_refusal_records_no_outcome(monkeypatch, refusal):
    registration = _Registration(refuse=refusal)
    connections: list[_Connection] = []

    def connection_factory() -> _Connection:
        connection = _Connection()
        connections.append(connection)
        return connection

    monkeypatch.setattr(
        execution,
        "record_outcome",
        lambda *args, **kwargs: pytest.fail("opening refusal must not record an outcome"),
    )

    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=connection_factory,
        registration=registration,
        gateway=_Gateway(),
        definition=_definition(),
        decision_types=_decision_types(),
        case_id="case-1",
        subjects=[],
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )

    assert result.outcome == refusal
    assert connections == []


def test_completed_run_returns_recorded_outcome_without_running(monkeypatch):
    registration = _Registration()
    gateway = _Gateway()

    def connection_factory() -> _Connection:
        return _Connection(completed_outcome="proposal")

    monkeypatch.setattr(
        execution,
        "record_outcome",
        lambda *args, **kwargs: pytest.fail("completed run must not record another outcome"),
    )
    monkeypatch.setattr(
        execution.runtime,
        "run",
        lambda *args, **kwargs: pytest.fail("completed run must not execute again"),
    )

    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=connection_factory,
        registration=registration,
        gateway=gateway,
        definition=_definition(),
        decision_types=_decision_types(),
        case_id="case-1",
        subjects=["object-1"],
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
        request_id="request-1",
    )

    assert result.outcome == "proposal"
    assert gateway.tokens == []


def test_first_run_and_request_use_distinct_stable_idempotency_keys(monkeypatch):
    registration = _Registration()
    gateway = _Gateway()

    _execute(registration, gateway, monkeypatch)
    _execute(registration, gateway, monkeypatch, request_id="request-1")
    _execute(registration, gateway, monkeypatch, request_id="request-1")

    first, request, retry = registration.opens
    assert first["request_id"] is None
    assert request["request_id"] == retry["request_id"] == "request-1"
    assert first["idempotency_key"] != request["idempotency_key"]
    assert request["idempotency_key"] == retry["idempotency_key"]
