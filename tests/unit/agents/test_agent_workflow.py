"""Agent workflow integration and failure policy tests under sections 4.4 and 4.12."""

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from critical_path.agents import agent_step, explanation
from critical_path.agents.agent_step import AgentStepFailed
from critical_path.agents.runtime import resume, run
from critical_path.agents.specifications import Budgets
from critical_path.agents.workflow import initial_state, result_from_state, run_steps
from critical_path.core.errors import ContentFreeError

from tests.model_double import Content, Refusal, ScriptedModel, ToolCalls
from tests.unit.agents.test_agent_step import SPECIFICATION, _nomination, _ports
from tests.unit.agents.test_explanation import Excerpts, _answer
from tests.unit.agents.test_workflow import RunScopedStorage

pytest_plugins = ["tests.unit.agents.test_workflow"]


def _configured(setup: Any, model: ScriptedModel, policy: str = "fallback") -> tuple[Any, Any]:
    run_input, tools, _, _, _, ports = setup
    run_input = replace(
        run_input,
        workflow=replace(run_input.workflow, agent="hello-explorer@1"),
        trigger={"kind": "test"},
    )
    agent = replace(_ports(model), tools=tools)
    return run_input, replace(
        ports,
        agent=agent,
        excerpts=Excerpts(),
        specification=SPECIFICATION,
        on_agent_failure=policy,
    )


def test_agent_workflow_citations_and_runtime(setup: Any) -> None:
    model = ScriptedModel()
    model.queue(
        Content("exploration complete"),
        Content(_nomination("OPT-1")),
        Content(_answer(("OPT-1", "See source.", ["sample-record:R-17"]))),
    )
    run_input, ports = _configured(setup, model)
    state = initial_state(run_input)
    assert state["trigger"] == {"kind": "test"}
    assert state["budgetUse"] == {"rounds": 0, "tokens": 0, "modelCalls": 0}
    result = asyncio.run(run(run_input.workflow, run_input, ports))
    assert result.outcome == "proposal"
    assert [step.name for step in result.trace] == [
        "context",
        "explore",
        "rank",
        "second_round",
        "explain",
        "validate",
        "submit",
    ]
    assert result.proposal["options"][0]["rationale"]["origin"] == "ai"
    assert result.proposal["versions"]["prompt"] == SPECIFICATION.prompt
    assert result.retrieved[0] == {"source": "sample-record:R-17", "version": "7"}
    citation = result.proposal["citations"][0]
    assert result.excerpts == [{"source": citation["source"], "hash": citation["hash"]}]


def test_resume_after_checkpointed_repeat_does_not_repeat_exploration(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel()
    call = ToolCalls([("search_guidance", {"text": "guidance", "limit": 1})])
    model.queue(
        call,
        call,
        Content(_nomination("OPT-1")),
        Content(_answer(("OPT-1", "See source.", ["sample-record:R-17"]))),
    )
    run_input, ports = _configured(setup, model)
    tools = setup[1]
    monkeypatch.setattr(tools, "invoke_proposed", tools.invoke, raising=False)

    async def execute() -> Any:
        storage = RunScopedStorage(run_input.run_id, "hello-request@1")
        storage.interrupt_at = 2
        with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
            await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        assert len(model.requests) == 3
        return await resume(run_input.workflow, run_input, ports, checkpoint_storage=storage)

    result = asyncio.run(execute())
    assert result.outcome == "proposal"
    assert [name for name, _ in tools.calls].count("search_guidance") == 1
    assert len(model.requests) == 4
    assert len(next(step for step in result.trace if step.name == "explore").evidence_hashes) == 3


@pytest.mark.parametrize("policy", ["fallback", "escalate", "stop"])
def test_exploration_failure_policy(setup: Any, policy: str) -> None:
    model = ScriptedModel()
    model.queue(Refusal())
    run_input, ports = _configured(setup, model, policy)
    result = run_steps(run_input, ports)
    assert result.trace[1].outcome == "model-refused"
    if policy == "stop":
        assert result.outcome == "model-refused"
        assert result.proposal is None
    else:
        assert result.proposal["versions"]["prompt"] == SPECIFICATION.prompt
        assert "model" not in result.proposal["versions"]
        if policy == "fallback":
            assert result.outcome == "proposal"
            assert result.fallback_cause == "model-refused"
            assert len(result.proposal["options"]) == 3
        else:
            assert result.outcome == "no-supported-option"
            assert result.proposal["options"] == []
            assert result.proposal["searchComplete"] is False


def test_explanation_failure_keeps_ranked_options(setup: Any) -> None:
    model = ScriptedModel()
    model.queue(Content("done"), Content(_nomination("OPT-1")), Refusal())
    run_input, ports = _configured(setup, model)
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert result.fallback_cause == "model-refused"
    assert [option["optionId"] for option in result.proposal["options"]] == ["OPT-1"]
    assert result.proposal["options"][0]["rationale"]["origin"] == "calculated"
    assert next(item for item in result.trace if item.name == "explain").outcome == "model-refused"


def test_fallback_provider_budget_preserves_failure_cause(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel()
    model.queue(Refusal())
    run_input, ports = _configured(setup, model)
    original_invoke = setup[1].invoke

    def invoke(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool == run_input.workflow.candidate_provider:
            raise ContentFreeError("budget-exhausted")
        return original_invoke(tool, arguments)

    monkeypatch.setattr(setup[1], "invoke", invoke)
    result = run_steps(run_input, ports)
    assert result.outcome == "no-supported-option"
    assert result.proposal["options"] == []
    assert result.proposal["searchComplete"] is False
    assert result.fallback_cause == "model-refused"
    assert result.trace[1].outcome == "model-refused"


def test_budget_during_exploration_never_uses_unvalidated_pool(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def exhausted(state: dict[str, Any], *args: Any, **kwargs: Any) -> list[str]:
        state["options"] = [{"optionId": "unvalidated"}]
        state["candidateRecords"] = [{}]
        state["budgetStop"] = "budget-exhausted"
        raise AgentStepFailed("budget-exhausted")

    monkeypatch.setattr(agent_step, "explore", exhausted)
    run_input, ports = _configured(setup, ScriptedModel())
    result = run_steps(run_input, ports)
    assert result.outcome == "no-supported-option"
    assert result.proposal["options"] == []
    assert result.proposal["searchComplete"] is False
    assert result.fallback_cause is None
    assert result.trace[1].outcome == "budget-exhausted"


@pytest.mark.parametrize("successful_reads", [0, 1])
def test_context_budget_submits_partial_snapshot(
    setup: Any, monkeypatch: pytest.MonkeyPatch, successful_reads: int
) -> None:
    model = ScriptedModel()
    run_input, ports = _configured(setup, model)
    run_input = replace(
        run_input, workflow=replace(run_input.workflow, context_tools=("get_reference_record",) * 2)
    )
    tools, snapshots = setup[1], setup[3]
    original_invoke = tools.invoke
    reads = 0

    def invoke(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        nonlocal reads
        if reads >= successful_reads:
            raise ContentFreeError("budget-exhausted")
        reads += 1
        return original_invoke(tool, arguments)

    monkeypatch.setattr(tools, "invoke", invoke)
    result = run_steps(run_input, ports)
    assert result.outcome == "no-supported-option"
    assert result.proposal["options"] == []
    assert result.proposal["searchComplete"] is False
    assert snapshots.content == {"records": tools.records if successful_reads else []}
    assert result.trace[0].outcome == "budget-exhausted"
    assert result.trace[0].evidence_hashes[-1] == result.input_snapshot_hash
    assert len(tools.calls) == successful_reads
    assert model.requests == []


def test_context_budget_respects_unlabelled_submission_refusal(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_input, ports = _configured(setup, ScriptedModel())

    def exhausted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ContentFreeError("budget-exhausted")

    def unlabelled(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise ContentFreeError("refused:unlabelled-run")

    monkeypatch.setattr(setup[1], "invoke", exhausted)
    monkeypatch.setattr(setup[4], "submit", unlabelled)
    result = run_steps(run_input, ports)
    assert result.outcome == "refused:unlabelled-run"
    assert result.proposal is None
    assert result.input_snapshot_hash is not None
    assert result.trace[0].outcome == "budget-exhausted"


def test_second_round_budget_preserves_first_round(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel()
    model.queue(Content("done"), Content(_nomination("OPT-1")))
    run_input, ports = _configured(setup, model)

    def exhausted(state: dict[str, Any], *args: Any) -> list[str]:
        state["options"].append({"optionId": "unvalidated"})
        state["budgetStop"] = "budget-exhausted"
        raise AgentStepFailed("budget-exhausted")

    monkeypatch.setattr(agent_step, "second_round", exhausted)
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal-incomplete"
    assert [option["optionId"] for option in result.proposal["options"]] == ["OPT-1"]
    assert result.proposal["options"][0]["rationale"]["origin"] == "calculated"
    assert next(item for item in result.trace if item.name == "second_round").outcome == (
        "budget-exhausted"
    )


def test_required_second_round_without_budget_keeps_infeasible_options(setup: Any) -> None:
    model = ScriptedModel()
    model.queue(Content("done"), Content(_nomination("OPT-1")))
    run_input, ports = _configured(setup, model)
    setup[2].no_feasible = True
    ports = replace(
        ports,
        specification=replace(
            SPECIFICATION,
            budgets=Budgets(8, 1, 240, 30000),
            second_round_triggers=("no_feasible_option",),
        ),
    )

    result = run_steps(run_input, ports)

    assert result.outcome == "no-supported-option"
    assert result.proposal["searchComplete"] is False
    assert [option["optionId"] for option in result.proposal["options"]] == ["OPT-1"]
    assert result.proposal["options"][0]["feasible"] is False
    assert result.proposal["options"][0]["rationale"]["origin"] == "calculated"
    assert next(item for item in result.trace if item.name == "second_round").outcome == (
        "budget-exhausted"
    )
    assert ports.agent.records.events == [("budget.exhausted", "budget-exhausted")]
    assert len(model.requests) == 2


def test_exhausted_pool_finishes_with_no_supported_option(setup: Any) -> None:
    model = ScriptedModel()
    model.queue(
        Content("done"),
        Content(
            '{"kind":"nomination","candidates":['
            '{"optionId":"OPT-1","sources":[]},'
            '{"optionId":"OPT-2","sources":[]},'
            '{"optionId":"OPT-3","sources":[]}]}'
        ),
        Content(
            _answer(
                ("OPT-1", "Not supported.", []),
                ("OPT-2", "Not supported.", []),
                ("OPT-3", "Not supported.", []),
            )
        ),
    )
    run_input, ports = _configured(setup, model, "stop")
    setup[2].no_feasible = True

    result = run_steps(run_input, ports)

    assert result.outcome == "no-supported-option"
    assert len(result.proposal["options"]) == 3
    assert ports.agent.records.events == []
    assert len(model.requests) == 3


def test_explanation_budget_trace(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    model = ScriptedModel()
    model.queue(Content("done"), Content(_nomination("OPT-1")))
    run_input, ports = _configured(setup, model)

    def exhausted(
        state: dict[str, Any], definition: Any, specification: Any, agent: Any, **kw: Any
    ) -> list[str]:
        from critical_path.agents.workflow import explain

        explain(state, definition, ports)
        state["budgetStop"] = "budget-exhausted"
        state["searchComplete"] = False
        return []

    monkeypatch.setattr(explanation, "explain_with_agent", exhausted)
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal-incomplete"
    assert next(item for item in result.trace if item.name == "explain").outcome == (
        "budget-exhausted"
    )


def test_second_round_failure_fallback_reuses_pool(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = ScriptedModel()
    model.queue(Content("done"), Content(_nomination("OPT-1")))
    run_input, ports = _configured(setup, model)

    def failed(state: dict[str, Any], *args: Any) -> list[str]:
        state["options"] = []
        raise AgentStepFailed("output-invalid")

    monkeypatch.setattr(agent_step, "second_round", failed)
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert len(result.proposal["options"]) == 3
    assert result.fallback_cause == "output-invalid"
    assert setup[2].calls == 2
    assert len(setup[1].calls) == 2
    assert "model" not in result.proposal["versions"]


def test_model_binding_receives_live_state(setup: Any) -> None:
    model = ScriptedModel()
    model.queue(
        Content("done"),
        Content(_nomination("OPT-1")),
        Content(_answer(("OPT-1", "See source.", ["sample-record:R-17"]))),
    )
    run_input, ports = _configured(setup, model)
    bindings: list[dict[str, Any]] = []
    ports.agent.model.bind_state = bindings.append
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert len(bindings) == 3
    assert all(binding["retrieved"] for binding in bindings)


def test_result_preserves_every_retrieved_record(setup: Any) -> None:
    run_input, _ = _configured(setup, ScriptedModel())
    state = initial_state(run_input)
    state["retrieved"] = [
        {"sourceId": "source-a", "sourceVersion": "1", "fields": {"value": 1}},
        {"sourceId": "source-a", "sourceVersion": "1", "fields": {"value": 2}},
    ]
    state["outcome"] = "output-invalid"
    result = result_from_state(state)
    assert result.retrieved == [
        {"source": "source-a", "version": "1"},
        {"source": "source-a", "version": "1"},
    ]


@pytest.mark.parametrize("explanation_fails", [False, True])
def test_model_version_uses_last_accepted_output(setup: Any, explanation_fails: bool) -> None:
    model = ScriptedModel()
    answer = (
        Refusal()
        if explanation_fails
        else Content(_answer(("OPT-1", "See source.", ["sample-record:R-17"])))
    )
    model.queue(Content("done"), Content(_nomination("OPT-1")), answer)
    run_input, ports = _configured(setup, model)
    original_complete = ports.agent.model.complete
    names: dict[str, str] = {}

    def complete(*args: Any, **kwargs: Any) -> dict[str, Any]:
        response = original_complete(*args, **kwargs)
        names[response["interactionHash"]] = f"reasoning:model-{len(names) + 1}"
        return response

    ports.agent.model.complete = complete
    ports.agent.model.model_for = names.get
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    expected = "reasoning:model-2" if explanation_fails else "reasoning:model-3"
    assert result.proposal["versions"]["model"] == expected
