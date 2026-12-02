import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from shutil import copyfile
from typing import Any

import pytest
from agent_framework import InMemoryCheckpointStorage
from critical_path.agents.definitions import WorkflowActionDefinition, load_workflow_definitions
from critical_path.agents.runtime import resume, run
from critical_path.agents.workflow import (
    Ports,
    RunInput,
    RunResult,
    candidates,
    context,
    execute_step,
    explain,
    initial_state,
    rank,
    result_from_state,
    run_steps,
    validate,
)
from critical_path.core.errors import ContentFreeError
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[3]
HASH = "sha256:" + "1" * 64
SNAPSHOT = "sha256:" + "2" * 64


def _record(source_id: str, version: str, fields: dict[str, Any], **label: Any) -> dict[str, Any]:
    return {
        "source": "sample-record",
        "sourceId": source_id,
        "sourceVersion": version,
        "retrievedAt": "2026-01-01T00:00:00Z",
        "dataClass": label.get("dataClass", "DC2"),
        "restrictions": label.get("restrictions", []),
        "fields": fields,
    }


class Tools:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.error: str | None = None
        self.records = [
            _record("sample-record:R-17", "7", {"asOf": "2026-01-01"}, restrictions=["unit-a"]),
            _record("other", "2", {}, dataClass="DC3", restrictions=["restricted"]),
        ]
        self.candidates = [
            _record(
                f"candidate:{number}", str(number), {"optionId": f"OPT-{number}", "effortHours": n}
            )
            for number, n in enumerate((6, 9, 11), start=1)
        ]

    def invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((tool, deepcopy(arguments)))
        if self.error == tool:
            raise ContentFreeError("source-unavailable")
        records = self.records if tool == "get_reference_record" else self.candidates
        return {"tool": tool, "records": deepcopy(records), "resultHash": HASH}


class Rules:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []
        self.options: list[dict[str, Any]] = []
        self.calls = 0
        self.no_feasible = False
        self.invalid_value = False
        self.error = False

    def rank(self, options: list[dict[str, Any]], records: list[dict[str, Any]]) -> dict[str, Any]:
        self.calls += 1
        if self.error:
            raise ContentFreeError("source-refused")
        self.records = deepcopy(records)
        self.options = deepcopy(options)
        if self.invalid_value:
            options[0]["values"][0]["value"] = 100
        evaluations = []
        ranking = []
        for index, option in enumerate(options):
            feasible = index < 2 and not self.no_feasible
            result = "pass" if index == 0 else "warning" if index == 1 else "fail"
            reason = None if index == 0 else "near-limit" if index == 1 else "over-limit"
            if self.no_feasible:
                result, reason = "fail", "over-limit"
            rule: dict[str, Any] = {
                "ruleSet": "hello-limits@1.2.0",
                "rule": "within-limit",
                "result": result,
            }
            if reason:
                rule["reason"] = reason
            evaluations.append(
                {
                    "optionId": option["optionId"],
                    "feasible": feasible,
                    "ruleResults": [
                        rule,
                        {"ruleSet": "hello-limits@1.2.0", "rule": "input-fresh", "result": "pass"},
                    ],
                    "acknowledgementsRequired": ["near-limit"] if result == "warning" else [],
                }
            )
            position: dict[str, Any] = {
                "optionId": option["optionId"],
                "rank": index + 1 if feasible else None,
            }
            if not feasible:
                position["reason"] = "over-limit"
            ranking.append(position)
        return {
            "evaluations": evaluations,
            "ranking": ranking,
            "rankingObjective": "no_unacknowledged_warning,lowest:effortHours,option_id",
            "ruleSets": ["hello-limits@1.2.0"],
        }


class Snapshots:
    def __init__(self) -> None:
        self.content: dict[str, Any] | None = None
        self.label: dict[str, Any] | None = None
        self.error = False

    def store(self, content: dict[str, Any], label: dict[str, Any]) -> str:
        if self.error:
            raise ContentFreeError("source-unavailable")
        self.content, self.label = deepcopy(content), deepcopy(label)
        return SNAPSHOT


class Submitter:
    def __init__(self) -> None:
        self.proposals: list[dict[str, Any]] = []
        self.error = False

    def submit(self, proposal: dict[str, Any]) -> dict[str, Any]:
        if self.error:
            raise ContentFreeError("source-refused")
        self.proposals.append(deepcopy(proposal))
        return {**deepcopy(proposal), "version": 1}


class Actions:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], int]] = []
        self.error = False
        self.response = {"outcome": "requested", "actionId": "act-1"}

    def request(
        self, option_id: str, parameters: dict[str, Any], validity_seconds: int
    ) -> dict[str, Any]:
        if self.error:
            raise ContentFreeError("source-unavailable")
        self.calls.append((option_id, deepcopy(parameters), validity_seconds))
        return self.response


def _with_action(run_input: RunInput, ports: Ports) -> tuple[RunInput, Actions, Ports]:
    action = WorkflowActionDefinition(
        action_type="sample-hold",
        parameters={"quantity": "effortHours"},
        validity_seconds=1800,
        limits_rule_set="hello-limits@1.2.0",
    )
    run_input = replace(run_input, workflow=replace(run_input.workflow, action=action))
    actions = Actions()
    return run_input, actions, replace(ports, actions=actions)


@pytest.fixture
def setup(tmp_path: Path) -> tuple[RunInput, Tools, Rules, Snapshots, Submitter, Ports]:
    workflow_directory = tmp_path / "workflows"
    workflow_directory.mkdir()
    copyfile(
        ROOT / "config" / "workflows" / "hello-request-1.yaml",
        workflow_directory / "hello-request-1.yaml",
    )
    definition = load_workflow_definitions(
        workflow_directory,
        decision_types={("hello-decision", 1): {}},
        rule_sets={("hello-limits", "1.2.0"): {}},
    )[("hello-request", 1)]
    run_input = RunInput(
        "run-00000000000000000000000001",
        "case-00000000000000000000000001",
        ["sample-record:R-17"],
        definition,
        "hello-decision@1",
    )
    tools, rules, snapshots, submitter = Tools(), Rules(), Snapshots(), Submitter()
    return run_input, tools, rules, snapshots, submitter, Ports(tools, rules, snapshots, submitter)


def test_ranking_again_sends_only_candidate_values_and_replaces_results(setup: Any) -> None:
    run_input, _, rules, _, _, ports = setup
    state = initial_state(run_input)
    context(state, run_input.workflow, ports)
    candidates(state, run_input.workflow, ports)
    rules.no_feasible = True
    rank(state, run_input.workflow, ports)
    assert all(option["reason"] == "over-limit" for option in state["options"])

    rules.no_feasible = False
    rank(state, run_input.workflow, ports)

    assert all(set(option) == {"optionId", "values"} for option in rules.options)
    assert all(
        option["values"][0]["retrievedAt"] == record["retrievedAt"]
        for option, record in zip(rules.options, state["candidateRecords"], strict=True)
    )
    assert [
        (option["feasible"], option["rank"], option.get("reason")) for option in state["options"]
    ] == [
        (True, 1, None),
        (True, 2, None),
        (False, None, "over-limit"),
    ]
    assert state["options"][0]["ruleResults"][0]["result"] == "pass"


def test_rules_only_proposal_and_snapshot(setup: Any) -> None:
    run_input, tools, rules, snapshots, submitter, ports = setup
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert result.input_snapshot_hash == SNAPSHOT
    assert [step.name for step in result.trace] == [
        "context",
        "candidates",
        "rank",
        "explain",
        "validate",
        "submit",
    ]
    assert result.trace[0].evidence_hashes == [HASH, SNAPSHOT]
    assert tools.calls == [
        ("get_reference_record", {"objectIds": ["sample-record:R-17"]}),
        ("list_hello_options", {"objectIds": ["sample-record:R-17"]}),
    ]
    assert snapshots.content == {"records": tools.records}
    assert snapshots.label == {"dataClass": "DC3", "restrictions": ["restricted", "unit-a"]}
    assert rules.records == tools.records
    assert all(
        option["values"][0]["retrievedAt"] == "2026-01-01T00:00:00Z" for option in rules.options
    )
    proposal = submitter.proposals[0]
    assert proposal["inputSnapshot"] == {
        "hash": SNAPSHOT,
        "baseVersions": [{"object": "sample-record:R-17", "version": "7"}],
    }
    assert proposal["versions"] == {
        "workflow": "hello-request@1",
        "decisionType": "hello-decision@1",
        "ruleSets": ["hello-limits@1.2.0"],
    }
    assert proposal["citations"] == [] and proposal["searchComplete"] is True
    options = proposal["options"]
    assert [(o["optionId"], o["rank"], o["feasible"]) for o in options] == [
        ("OPT-1", 1, True),
        ("OPT-2", 2, True),
        ("OPT-3", None, False),
    ]
    assert options[2]["reason"] == "over-limit"
    assert options[1]["rationale"] == {
        "text": "within-limit: warning (near-limit); input-fresh: pass",
        "origin": "calculated",
        "citations": [],
    }
    for index, option in enumerate(options, start=1):
        assert option["values"] == [
            {
                "name": "effortHours",
                "value": (6, 9, 11)[index - 1],
                "origin": "calculated",
                "source": "list_hello_options",
                "sourceVersion": str(index),
            }
        ]

    resources = []
    for path in (ROOT / "contracts").rglob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    schema = json.loads((ROOT / "contracts/decision/proposal-version.schema.json").read_text())
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    validator.validate(
        {
            **proposal,
            "decisionId": "dec-00000000000000000000000001",
            "runId": run_input.run_id,
            "version": 1,
            "label": snapshots.label,
            "contentHash": HASH,
        }
    )


@pytest.mark.parametrize("framework", [False, True])
def test_action_requests_first_ranked_option(setup: Any, framework: bool) -> None:
    run_input, _, _, _, _, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)
    result = (
        asyncio.run(run(run_input.workflow, run_input, ports))
        if framework
        else run_steps(run_input, ports)
    )
    assert result.outcome == "proposal"
    assert actions.calls == [("OPT-1", {"quantity": 6}, 1800)]
    assert [step.name for step in result.trace][3:5] == ["act", "explain"]
    assert result.trace[3].outcome == "requested"


def test_action_port_switch_off_is_traced(setup: Any) -> None:
    run_input, _, _, _, _, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)
    actions.response = {"outcome": "r3-off"}
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert result.trace[3].outcome == "r3-off"


def test_action_uses_rank_not_candidate_order(setup: Any) -> None:
    run_input, _, rules, _, _, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)
    original_rank = rules.rank

    def swapped_rank(
        options: list[dict[str, Any]], records: list[dict[str, Any]]
    ) -> dict[str, Any]:
        answer = original_rank(options, records)
        answer["ranking"][0]["rank"] = 2
        answer["ranking"][1]["rank"] = 1
        answer["evaluations"][1]["ruleResults"][0] = {
            "ruleSet": "hello-limits@1.2.0",
            "rule": "within-limit",
            "result": "pass",
        }
        return answer

    rules.rank = swapped_rank
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert actions.calls == [("OPT-2", {"quantity": 9}, 1800)]


@pytest.mark.parametrize(
    "change",
    [
        "no-action",
        "no-port",
        "no-feasible",
        "no-first-rank",
        "missing-limits",
        "no-limit-results",
        "warning",
        "fail",
        "not_assessed",
    ],
)
def test_action_is_skipped_when_not_permitted(setup: Any, change: str) -> None:
    run_input, _, rules, _, _, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)
    if change == "no-action":
        run_input = replace(run_input, workflow=replace(run_input.workflow, action=None))
    elif change == "no-port":
        ports = replace(ports, actions=None)
    elif change == "no-feasible":
        rules.no_feasible = True
    elif change == "missing-limits":
        action = replace(run_input.workflow.action, limits_rule_set="other@1")
        run_input = replace(run_input, workflow=replace(run_input.workflow, action=action))
    else:
        original_rank = rules.rank

        def rank_with_nonpassing_limit(
            options: list[dict[str, Any]], records: list[dict[str, Any]]
        ) -> dict[str, Any]:
            answer = original_rank(options, records)
            if change == "no-first-rank":
                answer["ranking"][0]["rank"] = 3
            elif change == "no-limit-results":
                answer["evaluations"][0]["ruleResults"] = []
            else:
                answer["evaluations"][0]["ruleResults"][0].update(
                    result=change, reason="over-limit"
                )
            return answer

        rules.rank = rank_with_nonpassing_limit
    result = run_steps(run_input, ports)
    assert result.outcome == ("no-supported-option" if change == "no-feasible" else "proposal")
    assert not actions.calls
    if change != "no-action":
        expected = (
            "actions-disabled"
            if change == "no-port"
            else "no-ranked-option"
            if change in {"no-feasible", "no-first-rank"}
            else "limits-not-passed"
        )
        assert result.trace[3].outcome == expected
    else:
        assert all(step.name != "act" for step in result.trace)


@pytest.mark.parametrize(
    "change", ["missing-value", "ambiguous-first", "invalid-value", "error", "invalid-response"]
)
def test_action_refuses_invalid_inputs_and_port_errors(setup: Any, change: str) -> None:
    run_input, _, rules, _, submitter, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)
    if change == "missing-value":
        action = replace(run_input.workflow.action, parameters={"quantity": "missing"})
        run_input = replace(run_input, workflow=replace(run_input.workflow, action=action))
    elif change == "error":
        actions.error = True
    elif change == "invalid-response":
        actions.response = {"outcome": "requested"}
    else:
        original_rank = rules.rank

        def rank_with_invalid_output(
            options: list[dict[str, Any]], records: list[dict[str, Any]]
        ) -> dict[str, Any]:
            answer = original_rank(options, records)
            if change == "ambiguous-first":
                answer["ranking"][1]["rank"] = 1
            else:
                answer["evaluations"][0]["ruleResults"][0]["result"] = "invalid"
            return answer

        rules.rank = rank_with_invalid_output
    result = run_steps(run_input, ports)
    assert result.outcome == ("source-unavailable" if change == "error" else "output-invalid")
    assert bool(actions.calls) == (change == "invalid-response")
    assert not submitter.proposals


def test_no_supported_option_is_submitted(setup: Any) -> None:
    run_input, _, rules, _, submitter, ports = setup
    rules.no_feasible = True
    result = run_steps(run_input, ports)
    assert result.outcome == "no-supported-option"
    assert result.proposal is not None
    assert len(submitter.proposals) == 1
    assert all(not option["feasible"] for option in result.proposal["options"])


@pytest.mark.parametrize("stage", ["context", "snapshot", "candidates", "rank", "submit"])
def test_port_errors_stop_before_submitting(setup: Any, stage: str) -> None:
    run_input, tools, rules, snapshots, submitter, ports = setup
    if stage in ("context", "candidates"):
        tools.error = "get_reference_record" if stage == "context" else "list_hello_options"
    elif stage == "snapshot":
        snapshots.error = True
    elif stage == "rank":
        rules.error = True
    else:
        submitter.error = True
    result = run_steps(run_input, ports)
    assert result.outcome == (
        "source-refused" if stage in ("rank", "submit") else "source-unavailable"
    )
    assert result.proposal is None
    assert result.trace[-1].outcome == result.outcome
    assert not submitter.proposals


def test_ungrounded_value_stops_run(setup: Any) -> None:
    run_input, _, _, _, submitter, ports = setup
    state = initial_state(run_input)
    for step in (context, candidates, rank, explain):
        execute_step(step, state, run_input.workflow, ports)
    state["options"][0]["values"][0]["value"] = 100
    execute_step(validate, state, run_input.workflow, ports)
    result = result_from_state(state)
    assert result.outcome == "output-invalid"
    assert result.trace[-1].name == "validate"
    assert not submitter.proposals


@pytest.mark.parametrize("change", ["origin", "source", "version", "rationale", "citations"])
def test_invalid_provenance_stops_run(setup: Any, change: str) -> None:
    run_input, _, _, _, submitter, ports = setup
    state = initial_state(run_input)
    for step in (context, candidates, rank, explain):
        execute_step(step, state, run_input.workflow, ports)
    option = state["options"][0]
    if change == "origin":
        option["values"][0]["origin"] = "ai"
    elif change == "source":
        option["values"][0]["source"] = "other"
    elif change == "version":
        option["values"][0]["sourceVersion"] = "other"
    elif change == "rationale":
        option["rationale"]["origin"] = "ai"
    else:
        option["rationale"]["citations"] = ["source"]
    execute_step(validate, state, run_input.workflow, ports)
    assert state["outcome"] == "output-invalid"
    assert not submitter.proposals


def test_rules_port_cannot_mutate_proposal_values(setup: Any) -> None:
    run_input, _, rules, _, _, ports = setup
    rules.invalid_value = True
    result = run_steps(run_input, ports)
    assert result.outcome == "proposal"
    assert result.proposal["options"][0]["values"][0]["value"] == 6


@pytest.mark.parametrize("invalid", [None, 42, ""])
def test_invalid_candidate_identifier_stops_run(setup: Any, invalid: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup
    if invalid is None:
        del tools.candidates[0]["fields"]["optionId"]
    else:
        tools.candidates[0]["fields"]["optionId"] = invalid
    result = run_steps(run_input, ports)
    assert result.outcome == "output-invalid"
    assert not submitter.proposals


@pytest.mark.parametrize("framework", [False, True])
def test_empty_catalogue_is_submitted_for_escalation(setup: Any, framework: bool) -> None:
    run_input, tools, rules, snapshots, submitter, ports = setup
    tools.candidates = []
    result = (
        asyncio.run(run(run_input.workflow, run_input, ports))
        if framework
        else run_steps(run_input, ports)
    )
    assert result.outcome == "no-supported-option"
    assert rules.calls == 1
    assert rules.options == []
    assert rules.records == tools.records
    assert len(submitter.proposals) == 1
    proposal = submitter.proposals[0]
    assert proposal["options"] == []
    assert proposal["rankingObjective"] == "no_unacknowledged_warning,lowest:effortHours,option_id"
    assert proposal["versions"]["ruleSets"] == ["hello-limits@1.2.0"]
    assert result.proposal == {**proposal, "version": 1}
    assert result.input_snapshot_hash == SNAPSHOT
    assert [step.name for step in result.trace] == [
        "context",
        "candidates",
        "rank",
        "explain",
        "validate",
        "submit",
    ]
    resources = []
    for path in (ROOT / "contracts").rglob("*.schema.json"):
        schema = json.loads(path.read_text())
        resources.append((schema["$id"], Resource.from_contents(schema)))
    schema = json.loads((ROOT / "contracts/decision/proposal-version.schema.json").read_text())
    validator = Draft202012Validator(schema, registry=Registry().with_resources(resources))
    validator.validate(
        {
            **proposal,
            "decisionId": "dec-00000000000000000000000001",
            "runId": run_input.run_id,
            "version": 1,
            "label": snapshots.label,
            "contentHash": HASH,
        }
    )


@pytest.mark.parametrize("version", ["7", "8"])
def test_repeated_subject_versions_are_consistent(setup: Any, version: str) -> None:
    run_input, tools, _, snapshots, submitter, ports = setup
    duplicate = deepcopy(tools.records[0])
    duplicate["sourceVersion"] = version
    tools.records.append(duplicate)
    result = run_steps(run_input, ports)
    if version == "7":
        assert result.outcome == "proposal"
        assert submitter.proposals[0]["inputSnapshot"]["baseVersions"] == [
            {"object": "sample-record:R-17", "version": "7"}
        ]
    else:
        assert result.outcome == "source-ambiguous"
        assert snapshots.content is None
        assert not submitter.proposals


def test_repeated_inputs_produce_same_proposal(setup: Any) -> None:
    run_input, _, _, _, submitter, ports = setup
    run_steps(run_input, ports)
    run_steps(run_input, ports)
    assert submitter.proposals[0] == submitter.proposals[1]


def test_framework_workflow_and_checkpoints(setup: Any) -> None:
    run_input, _, _, _, submitter, ports = setup
    expected = run_steps(run_input, ports)

    async def execute() -> tuple[Any, Any]:
        storage = InMemoryCheckpointStorage()
        result = await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        return result, await storage.list_checkpoints(workflow_name="hello-request@1")

    actual, checkpoints = asyncio.run(execute())
    assert actual.outcome == expected.outcome
    assert actual.proposal == expected.proposal
    assert actual.input_snapshot_hash == expected.input_snapshot_hash
    assert [(s.name, s.outcome, s.evidence_hashes) for s in actual.trace] == [
        (s.name, s.outcome, s.evidence_hashes) for s in expected.trace
    ]
    assert len(checkpoints) >= 6
    assert {checkpoint.iteration_count for checkpoint in checkpoints} >= set(range(1, 7))
    assert submitter.proposals[0] == submitter.proposals[1]
    for checkpoint in checkpoints:
        for messages in checkpoint.messages.values():
            for message in messages:
                json.dumps(message.data)
        json.dumps(checkpoint.state)


def test_framework_stops_on_port_error(setup: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup
    tools.error = "list_hello_options"
    result = asyncio.run(run(run_input.workflow, run_input, ports))
    assert result.outcome == "source-unavailable"
    assert [step.name for step in result.trace] == ["context", "candidates"]
    assert not submitter.proposals


class RunScopedStorage(InMemoryCheckpointStorage):
    def __init__(self, run_id: str, workflow: str) -> None:
        super().__init__()
        self.run_id = run_id
        self.workflow = workflow
        self.interrupt_at: int | None = None

    async def latest_for_run(self) -> Any:
        checkpoint = await self.get_latest(workflow_name=self.workflow)
        return (checkpoint, self.workflow) if checkpoint else None

    async def save(self, checkpoint: Any) -> str:
        checkpoint_id = await super().save(checkpoint)
        if checkpoint.iteration_count == self.interrupt_at:
            self.interrupt_at = None
            raise RuntimeError("interrupted")
        return checkpoint_id


def test_action_step_retries_after_checkpoint_failure(setup: Any) -> None:
    run_input, _, _, _, _, ports = setup
    run_input, actions, ports = _with_action(run_input, ports)

    class FailBeforeSavingAct(RunScopedStorage):
        async def save(self, checkpoint: Any) -> str:
            if checkpoint.iteration_count == 4 and self.interrupt_at is not None:
                self.interrupt_at = None
                raise RuntimeError("interrupted")
            return await super().save(checkpoint)

    async def execute() -> RunResult:
        storage = FailBeforeSavingAct(run_input.run_id, "hello-request@1")
        storage.interrupt_at = 4
        with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
            await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        assert actions.calls == [("OPT-1", {"quantity": 6}, 1800)]
        return await resume(run_input.workflow, run_input, ports, checkpoint_storage=storage)

    result = asyncio.run(execute())
    assert result.outcome == "proposal"
    assert actions.calls == [("OPT-1", {"quantity": 6}, 1800)] * 2
    assert result.trace[3].outcome == "requested"


@pytest.mark.parametrize("iteration", [1, 6])
def test_framework_resumes_without_repeating_checkpointed_steps(setup: Any, iteration: int) -> None:
    run_input, tools, _, snapshots, submitter, ports = setup

    async def execute() -> Any:
        storage = RunScopedStorage(run_input.run_id, "hello-request@1")
        storage.interrupt_at = iteration
        with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
            await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        calls = deepcopy(tools.calls)
        snapshot = snapshots.content
        submissions = len(submitter.proposals)
        result = await resume(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        return result, calls, snapshot, submissions

    result, calls, snapshot, submissions = asyncio.run(execute())
    assert result.outcome == "proposal"
    assert len(submitter.proposals) == 1
    assert tools.calls[: len(calls)] == calls
    assert [name for name, _ in tools.calls].count("get_reference_record") == 1
    assert snapshots.content == snapshot
    assert submissions == (1 if iteration == 6 else 0)
    assert [step.name for step in result.trace] == [
        "context",
        "candidates",
        "rank",
        "explain",
        "validate",
        "submit",
    ]


@pytest.mark.parametrize("terminal", [None, [], "invalid", 1])
def test_resume_rejects_non_object_terminal_checkpoint(setup: Any, terminal: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup

    async def execute() -> None:
        storage = RunScopedStorage(run_input.run_id, "hello-request@1")
        await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        checkpoint = await storage.get_latest(workflow_name=storage.workflow)
        assert checkpoint is not None
        checkpoint.state["critical_path_terminal_result"] = terminal
        await storage.save(checkpoint)
        calls = deepcopy(tools.calls)
        with pytest.raises(RuntimeError, match="Invalid terminal checkpoint"):
            await resume(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        assert tools.calls == calls

    asyncio.run(execute())
    assert len(submitter.proposals) == 1


def test_framework_refuses_checkpoint_of_another_version(setup: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup

    async def execute() -> Any:
        storage = RunScopedStorage(run_input.run_id, "hello-request@1")
        storage.interrupt_at = 1
        with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
            await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        calls = deepcopy(tools.calls)
        changed = replace(run_input.workflow, version=2)
        result = await resume(
            changed, replace(run_input, workflow=changed), ports, checkpoint_storage=storage
        )
        return result, calls

    result, calls = asyncio.run(execute())
    assert result.outcome == "workflow-version-changed"
    assert result.proposal is None
    assert result.trace == []
    assert tools.calls == calls
    assert not submitter.proposals


@pytest.mark.parametrize("iteration", [0, 1, 5])
def test_checkpoint_failure_stops_before_next_step(setup: Any, iteration: int, caplog: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup
    storage = RunScopedStorage(run_input.run_id, "hello-request@1")
    storage.interrupt_at = iteration
    with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
        asyncio.run(run(run_input.workflow, run_input, ports, checkpoint_storage=storage))
    assert len(tools.calls) == min(iteration, 2)
    assert not submitter.proposals
    assert "interrupted" not in caplog.text


def test_run_rejects_storage_for_another_run(setup: Any) -> None:
    run_input, tools, _, _, _, ports = setup
    storage = RunScopedStorage("another-run", "hello-request@1")
    with pytest.raises(ValueError, match="Checkpoint storage does not match run input"):
        asyncio.run(run(run_input.workflow, run_input, ports, checkpoint_storage=storage))
    assert not tools.calls


def test_run_remains_fresh_when_checkpoints_exist(setup: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup

    async def execute() -> None:
        storage = RunScopedStorage(run_input.run_id, "hello-request@1")
        await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)
        await run(run_input.workflow, run_input, ports, checkpoint_storage=storage)

    asyncio.run(execute())
    assert [name for name, _ in tools.calls].count("get_reference_record") == 2
    assert len(submitter.proposals) == 2


def test_resume_starts_when_there_is_no_checkpoint(setup: Any) -> None:
    run_input, tools, _, _, submitter, ports = setup
    storage = RunScopedStorage(run_input.run_id, "hello-request@1")
    result = asyncio.run(resume(run_input.workflow, run_input, ports, checkpoint_storage=storage))
    assert result.outcome == "proposal"
    assert tools.calls
    assert len(submitter.proposals) == 1


@pytest.mark.parametrize("operation", [run, resume])
def test_empty_storage_for_another_workflow_is_rejected(setup: Any, operation: Any) -> None:
    run_input, tools, _, _, _, ports = setup
    storage = RunScopedStorage(run_input.run_id, "hello-request@2")
    with pytest.raises(ValueError, match="Checkpoint storage does not match workflow definition"):
        asyncio.run(operation(run_input.workflow, run_input, ports, checkpoint_storage=storage))
    assert not tools.calls
