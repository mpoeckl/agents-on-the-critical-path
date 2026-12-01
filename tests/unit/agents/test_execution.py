from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from critical_path.agents import execution
from critical_path.agents.definitions import WorkflowActionDefinition, WorkflowDefinition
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
            self.row = ("unit-7", "correlation-1")
        elif "SELECT state FROM ops.[case]" in query:
            self.row = ("Open",)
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


@pytest.mark.parametrize(
    ("allowed", "switch_on", "right", "expected"),
    [
        (True, True, "R3", "requested"),
        (True, False, "R3", "r3-off"),
        (False, True, "R3", "r3-off"),
        (True, True, "R2", "r3-off"),
    ],
)
def test_action_port_binds_request_and_checks_r3(
    monkeypatch, allowed: bool, switch_on: bool, right: str, expected: str
) -> None:
    definition = replace(
        _definition(),
        action=WorkflowActionDefinition(
            action_type="sample-hold",
            parameters={"effort": "effortHours"},
            validity_seconds=1800,
            limits_rule_set="hello-limits@1.2.0",
        ),
    )
    decision_types = _decision_types()
    decision_types[("hello-decision", 1)]["maximumDecisionRight"] = right
    decision_types[("hello-decision", 1)]["r3"] = {
        "allowed": allowed,
        "limitsRuleSet": "hello-limits@1.2.0",
        "limits": [{"kind": "duration", "maximum": 1800}],
    }
    clock = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
    calls: list[dict[str, Any]] = []
    lock_checks: list[bool] = []
    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        execution.switches,
        "get",
        lambda cursor, configuration, *, lock: (
            (
                cursor.query == "SELECT state FROM ops.[case] WITH (HOLDLOCK) WHERE case_id = ?"
                and cursor.parameters == ("case-1",)
                or pytest.fail("case must be locked before switches")
            )
            and (lock_checks.append(lock) or SimpleNamespace(r3=switch_on))
        ),
    )
    monkeypatch.setattr(
        execution,
        "request_action",
        lambda cursor, writer, **kwargs: (
            calls.append(kwargs) or SimpleNamespace(action_id="action-1")
        ),
    )

    async def run(definition, run_input, ports, *, checkpoint_storage=None):
        assert definition.action.limits_rule_set == "hello-limits@1.2.0"
        assert ports.actions is not None
        response = ports.actions.request("option-1", {"effort": 3}, 1800)
        assert response == (
            {"outcome": "requested", "actionId": "action-1"}
            if expected == "requested"
            else {"outcome": "r3-off"}
        )
        return RunResult("proposal", None, None, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    execution.execute_run(
        unit="workflow-host",
        connection_factory=_Connection,
        registration=_Registration(),
        gateway=_Gateway(),
        definition=definition,
        decision_types=decision_types,
        case_id="case-1",
        subjects=[],
        clock=clock,
    )
    assert lock_checks == [True]
    if expected == "requested":
        assert len(calls) == 1
        assert calls[0]["run_id"] == "run-1"
        assert calls[0]["option_id"] == "option-1"
        assert calls[0]["action_type"] == "sample-hold"
        assert calls[0]["parameters"] == {"effort": 3}
        assert calls[0]["expires_at"] == clock.now() + timedelta(seconds=1800)
        assert calls[0]["correlation_id"] == "correlation-1"
    else:
        assert calls == []


def test_action_request_failure_rolls_back_its_transaction(monkeypatch) -> None:
    definition = replace(
        _definition(),
        action=WorkflowActionDefinition(
            action_type="sample-hold",
            parameters={"effort": "effortHours"},
            validity_seconds=1800,
            limits_rule_set="hello-limits@1.2.0",
        ),
    )
    decision_types = _decision_types()
    decision_types[("hello-decision", 1)].update(
        maximumDecisionRight="R3",
        r3={
            "allowed": True,
            "limitsRuleSet": "hello-limits@1.2.0",
            "limits": [{"kind": "duration", "maximum": 1800}],
        },
    )
    connections: list[Any] = []

    class Connection(_Connection):
        def __init__(self) -> None:
            super().__init__()
            self.rolled_back = False
            connections.append(self)

        def rollback(self) -> None:
            self.rolled_back = True

    monkeypatch.setattr(execution.switches, "get", lambda *args, **kwargs: SimpleNamespace(r3=True))

    def fail_request(*args, **kwargs):
        raise RuntimeError("request failure")

    monkeypatch.setattr(execution, "request_action", fail_request)

    async def run(definition, run_input, ports, *, checkpoint_storage=None):
        ports.actions.request("option-1", {"effort": 3}, 1800)

    monkeypatch.setattr(execution.runtime, "run", run)
    with pytest.raises(RuntimeError, match="request failure"):
        execution.execute_run(
            unit="workflow-host",
            connection_factory=Connection,
            registration=_Registration(),
            gateway=_Gateway(),
            definition=definition,
            decision_types=decision_types,
            case_id="case-1",
            subjects=[],
            clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
        )
    assert sum(connection.rolled_back for connection in connections) == 1
    assert all(connection.closed for connection in connections)


@pytest.mark.parametrize(("state", "outcome"), [("Closed", "state-conflict"), (None, "not-found")])
def test_action_request_refuses_closed_or_missing_case_before_switches(
    monkeypatch, state: str | None, outcome: str
) -> None:
    definition = replace(
        _definition(),
        action=WorkflowActionDefinition(
            action_type="sample-hold",
            parameters={"effort": "effortHours"},
            validity_seconds=1800,
            limits_rule_set="hello-limits@1.2.0",
        ),
    )
    connections: list[Any] = []

    class Cursor(_Cursor):
        def execute(self, query: str, *parameters: object) -> "Cursor":
            super().execute(query, *parameters)
            if "SELECT state FROM ops.[case]" in query:
                self.row = (state,) if state is not None else None
            return self

    class Connection(_Connection):
        def __init__(self) -> None:
            super().__init__()
            self.cursor_value = Cursor()
            self.rolled_back = False
            self.committed = False
            connections.append(self)

        def rollback(self) -> None:
            self.rolled_back = True

        def commit(self) -> None:
            self.committed = True

    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        execution.switches, "get", lambda *args, **kwargs: pytest.fail("switch read after refusal")
    )
    monkeypatch.setattr(
        execution, "request_action", lambda *args, **kwargs: pytest.fail("action after refusal")
    )

    async def run(definition, run_input, ports, *, checkpoint_storage=None):
        assert ports.actions is not None
        ports.actions.request("option-1", {}, 1800)

    monkeypatch.setattr(execution.runtime, "run", run)
    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=Connection,
        registration=_Registration(),
        gateway=_Gateway(),
        definition=definition,
        decision_types=_decision_types(),
        case_id="case-1",
        subjects=[],
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    assert result.outcome == outcome
    rolled_back = [connection for connection in connections if connection.rolled_back]
    assert len(rolled_back) == 1
    assert not rolled_back[0].committed
    assert all(connection.closed for connection in connections)


@pytest.mark.parametrize("kind", ["request", "resume"])
@pytest.mark.parametrize("exists", [True, False])
def test_noninitial_action_only_replays_an_existing_request(monkeypatch, kind, exists) -> None:
    definition = replace(
        _definition(),
        action=WorkflowActionDefinition(
            action_type="sample-hold",
            parameters={"effort": "effortHours"},
            validity_seconds=1800,
            limits_rule_set="hello-limits@1.2.0",
        ),
    )
    decision_types = _decision_types()
    decision_types[("hello-decision", 1)].update(
        maximumDecisionRight="R3",
        r3={"allowed": True},
    )
    queries: list[tuple[str, tuple[object, ...]]] = []
    calls: list[dict[str, Any]] = []

    class Cursor(_Cursor):
        def execute(self, query: str, *parameters: object) -> "Cursor":
            super().execute(query, *parameters)
            if "SELECT action_id FROM ops.action_request" in query:
                queries.append((query, parameters))
                self.row = ("action-1",) if exists else None
            return self

    class Connection(_Connection):
        def __init__(self) -> None:
            super().__init__()
            self.cursor_value = Cursor()

    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)
    monkeypatch.setattr(execution.switches, "get", lambda *args, **kwargs: SimpleNamespace(r3=True))
    monkeypatch.setattr(
        execution,
        "request_action",
        lambda cursor, writer, **kwargs: (
            calls.append(kwargs) or SimpleNamespace(action_id="action-1")
        ),
    )

    async def run(definition, run_input, ports, **kwargs):
        assert ports.actions is not None
        response = ports.actions.request("option-1", {"effort": 3}, 1800)
        assert response == {"outcome": "requested", "actionId": "action-1"}
        return RunResult("proposal", None, None, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    monkeypatch.setattr(execution.runtime, "resume", run)
    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=Connection,
        registration=_Registration(),
        gateway=_Gateway(),
        definition=definition,
        decision_types=decision_types,
        case_id="case-1",
        subjects=[],
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
        request_id="request-1" if kind == "request" else None,
        checkpoint_storage_factory=(lambda *_: object()) if kind == "resume" else None,
        _resume_run_id="run-1" if kind == "resume" else None,
        _resume_token="token" if kind == "resume" else None,
    )
    assert result.outcome == ("proposal" if exists else "state-conflict")
    assert len(queries) == 1
    assert queries[0][1] == ("run-1", "option-1", "sample-hold")
    assert len(calls) == int(exists)


def test_run_requests_pass_continues_after_a_case_error(caplog):
    class PassCursor:
        def __init__(self) -> None:
            self.rows: list[tuple[str, str, str]] = []
            self.row: tuple[str, ...] | None = None

        def execute(self, query: str, *parameters: object) -> "PassCursor":
            if "FROM ops.workflow_case AS wc" in query:
                self.rows = [
                    ("case-1", "hello-request", '["object-1"]'),
                    ("case-2", "hello-request", '["object-2"]'),
                ]
            elif "SELECT TOP (1) run_id FROM ops.run" in query:
                self.row = ("existing-run",)
            elif "UPDATE ops.workflow_case" in query:
                updated_cases.append(str(parameters[-1]))
            return self

        def fetchall(self) -> list[tuple[str, str, str]]:
            return self.rows

        def fetchone(self) -> tuple[str, ...] | None:
            return self.row

    class PassConnection:
        def cursor(self) -> PassCursor:
            return PassCursor()

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    class PassRegistration:
        def __init__(self) -> None:
            self.requested_cases: list[str] = []

        def open_requests(self, case_id: str) -> list[dict[str, Any]]:
            self.requested_cases.append(case_id)
            if case_id == "case-1":
                raise ContentFreeError("registration-unavailable")
            return []

    updated_cases: list[str] = []
    registration = PassRegistration()

    executed = execution.process_run_requests(
        connection_factory=PassConnection,
        registration=registration,
        gateway=_Gateway(),
        definitions={("hello-request", 1): _definition()},
        decision_types=_decision_types(),
        clock=ManualClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )

    assert executed == 0
    assert registration.requested_cases == ["case-1", "case-2"]
    assert updated_cases == ["case-1", "case-2"]
    assert [record.getMessage() for record in caplog.records] == [
        "Run requests case failed: registration-unavailable"
    ]
