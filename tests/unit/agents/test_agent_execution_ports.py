"""Execution ports preserve agent evidence and outcomes under sections 4.4 and 6.5."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from critical_path.agents import agent_step, execution
from critical_path.agents.workflow import RunResult
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.models import ModelCallError, ModelResponse

from tests.unit.agents.test_agent_step import ROLES, SPECIFICATION
from tests.unit.agents.test_execution import (
    _Connection,
    _Cursor,
    _decision_types,
    _definition,
)

NOW = datetime(2026, 1, 2, tzinfo=UTC)
HASH = "sha256:" + "a" * 64


class Cursor(_Cursor):
    def execute(self, query: str, *parameters: object) -> "Cursor":
        super().execute(query, *parameters)
        if "SELECT started_at FROM ops.run" in query:
            self.row = (NOW,)
        elif "FROM ops.case_trigger" in query:
            self.row = (
                json.dumps({"data": {"sender": "partner", "note": "untrusted"}}),
                "DC2",
                '["trigger"]',
            )
        return self


class Connection(_Connection):
    def __init__(self) -> None:
        super().__init__()
        self.cursor_value = Cursor()


class Registration:
    def open_run(self, **kwargs: Any) -> tuple[str, str]:
        return "run-1", "token-1"

    def renew_token(self, run_id: str) -> str:
        return "token-2"


class Gateway:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []

    def invoke(
        self, tool: str, arguments: dict[str, Any], *, run_token: str, origin: str | None = None
    ) -> dict[str, Any]:
        self.calls.append((run_token, origin))
        if run_token == "token-1":  # noqa: S105
            raise execution.ContentFreeError("authentication-failed")
        return {}


class Model:
    def __init__(self, fail: bool, model_name: str = "changed-model") -> None:
        self.fail = fail
        self.model_name = model_name

    def complete(self, *args: Any, **kwargs: Any) -> ModelResponse:
        if self.fail:
            raise ModelCallError("model-timeout", 23)
        return ModelResponse("result", (), "stop", self.model_name, 3, 5)


@pytest.mark.parametrize("missing", ["runtime", "specification", "model"])
def test_missing_agent_configuration_refuses_before_opening_run(missing: str) -> None:
    from tests.unit.agents.test_execution import _Gateway, _Registration

    registration = _Registration()
    agent_runtime = execution.AgentRuntimeConfiguration(
        agents={} if missing == "specification" else {("hello-explorer", 1): SPECIFICATION},
        model_clients=(
            {} if missing == "model" else {"reasoning": (Model(False), ROLES["reasoning"])}
        ),
        tool_declarations={},
    )
    with pytest.raises(ContentFreeError) as error:
        execution.execute_run(
            unit="workflow-host",
            connection_factory=Connection,
            registration=registration,
            gateway=_Gateway(),
            definition=replace(_definition(), agent="hello-explorer@1"),
            decision_types=_decision_types(),
            case_id="case-1",
            subjects=[],
            clock=ManualClock(NOW),
            agent_runtime=None if missing == "runtime" else agent_runtime,
        )
    assert error.value.code == "refused:configuration"
    assert registration.opens == []


def test_model_rejects_forbidden_data_class_without_call_or_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[Any] = []
    items: list[Any] = []
    calls: list[Any] = []
    model = Model(False)
    monkeypatch.setattr(model, "complete", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(execution.evidence, "put", lambda *args, **kwargs: items.append(kwargs))
    monkeypatch.setattr(
        execution.AuditWriter, "append", lambda self, cursor, draft: events.append(draft)
    )
    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)
    monkeypatch.setattr(execution.switches, "get", lambda *args: SimpleNamespace(agent_step=True))

    async def run(definition: Any, run_input: Any, ports: Any, **kwargs: Any) -> RunResult:
        state = {"runStartedAt": utc_timestamp(datetime.now(UTC)), "retrieved": []}
        ports.agent.model.bind_state(state)
        with pytest.raises(agent_step.AgentStepFailed) as error:
            agent_step._call_model(state, definition, SPECIFICATION, ports.agent, [], tools=None)
        assert error.value.code == "refused:data-class"
        return RunResult("refused:data-class", None, None, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    role = replace(ROLES["reasoning"], data_classes=frozenset({"DC1"}))
    result = execution.execute_run(
        unit="workflow-host",
        connection_factory=Connection,
        registration=Registration(),
        gateway=Gateway(),
        definition=replace(_definition(), agent="hello-explorer@1"),
        decision_types=_decision_types(),
        case_id="case-1",
        subjects=[],
        clock=ManualClock(NOW),
        agent_runtime=execution.AgentRuntimeConfiguration(
            agents={("hello-explorer", 1): SPECIFICATION},
            model_clients={"reasoning": (model, role)},
            tool_declarations={},
        ),
    )
    assert result.outcome == "refused:data-class"
    assert calls == []
    assert items == []
    assert events == []


@pytest.mark.parametrize(
    ("fail", "model_name", "reported_model", "expected_error", "model_changed"),
    [
        (False, "changed-model", "expected-model", None, True),
        (False, "expected-model", "expected-model", None, False),
        (True, "changed-model", "expected-model", "model-timeout", False),
        (False, "untrusted model\nprivate", "expected-model", "model-unavailable", False),
        (False, "x" * 129, "expected-model", "model-unavailable", False),
    ],
)
def test_model_evidence_and_events_use_resumed_labels(
    monkeypatch: pytest.MonkeyPatch,
    fail: bool,
    model_name: str,
    reported_model: str,
    expected_error: str | None,
    model_changed: bool,
) -> None:
    items: list[dict[str, Any]] = []
    events: list[Any] = []
    gateway = Gateway()
    monkeypatch.setattr(execution.evidence, "put", lambda cursor, **kw: items.append(kw) or HASH)
    monkeypatch.setattr(
        execution.AuditWriter, "append", lambda self, cursor, draft: events.append(draft)
    )
    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)

    async def run(definition: Any, run_input: Any, ports: Any, **kwargs: Any) -> RunResult:
        assert run_input.trigger == {"sender": "partner", "note": "untrusted"}
        assert run_input.run_started_at == "2026-01-02T00:00:00.000Z"
        assert ports.on_agent_failure == "fallback"
        ports.agent.model.bind_state(
            {"retrieved": [{"dataClass": "DC3", "restrictions": ["retrieved"]}]}
        )
        ports.agent.tools.invoke_proposed("read", {})
        try:
            response = ports.agent.model.complete(
                [{"role": "user", "content": "private"}],
                tools=None,
                response_schema=None,
                schema_name="nomination",
                timeout_seconds=5,
                max_output_tokens=10,
            )
            assert response["interactionHash"] == HASH
            assert ports.agent.model.model_for(HASH) == f"reasoning:{model_name}"
        except ModelCallError as error:
            assert error.code == expected_error
            assert error.charged_tokens == (23 if fail else 8)
            assert ports.agent.model.model_for(HASH) is None
        ports.excerpts.store(
            {"excerpt": "sensitive"}, {"dataClass": "DC2", "restrictions": ["source"]}
        )
        return RunResult("proposal", None, None, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    decision_types = _decision_types()
    decision_types[("hello-decision", 1)]["rulesOnlyFallback"] = True
    role = replace(
        ROLES["reasoning"],
        data_classes=frozenset({"DC2", "DC3"}),
        reported_model=reported_model,
    )
    execution.execute_run(
        unit="workflow-host",
        connection_factory=Connection,
        registration=Registration(),
        gateway=gateway,
        definition=replace(_definition(), agent="hello-explorer@1"),
        decision_types=decision_types,
        case_id="case-1",
        subjects=[],
        clock=ManualClock(NOW),
        agent_runtime=execution.AgentRuntimeConfiguration(
            agents={("hello-explorer", 1): SPECIFICATION},
            model_clients={"reasoning": (Model(fail, model_name), role)},
            tool_declarations={},
        ),
    )
    assert gateway.calls == [("token-1", "agent"), ("token-2", "agent")]
    assert items[0]["kind"] == "model-interaction"
    assert items[0]["data_class"] == "DC3"
    assert items[0]["access_attributes"] == {
        "unit": "unit-7",
        "restrictions": ["retrieved", "trigger"],
    }
    assert events[0].event_type == "model.called"
    assert events[0].outcome == (expected_error or "called")
    assert events[0].evidence == (HASH,)
    assert [event.event_type for event in events] == (
        ["model.called", "model.changed"] if model_changed else ["model.called"]
    )
    assert items[1]["kind"] == "cited-excerpt"
    assert items[1]["access_attributes"] == {"unit": "unit-7", "restrictions": ["source"]}


def test_fallback_event_precedes_completed_event() -> None:
    from tests.unit.agents.test_outcomes import Cursor as OutcomeCursor
    from tests.unit.agents.test_outcomes import Writer

    writer = Writer()
    execution.record_outcome(
        OutcomeCursor(),
        writer,
        ManualClock(NOW),
        run_id="run-1",
        case_id="case-1",
        decision_id=None,
        decision_type="hello@1",
        workflow="workflow@1",
        outcome="proposal",
        input_snapshot_hash=None,
        trace=[],
        fallback_cause="model-refused",
    )
    assert [(record.event_type, record.outcome) for record in writer.records] == [
        ("run.fallback", "model-refused"),
        ("run.completed", "proposal"),
    ]
