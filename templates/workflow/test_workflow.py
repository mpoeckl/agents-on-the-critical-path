"""Reusable workflow checks under sections 4.9 and 11.2."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.agents.definitions import WorkflowDefinition, load_workflow_definitions
from critical_path.agents.workflow import RunResult

Candidate = Mapping[str, Any]
AgentStepOffResult = tuple[
    RunResult,
    Sequence[Mapping[str, Any]],
    Sequence[tuple[str, str]],
    Sequence[str],
]


@pytest.fixture
def definition() -> WorkflowDefinition:
    """Supply the adopter's released definition under section 11.2."""
    raise NotImplementedError("Bind this fixture to the adopter's released workflow.")


@pytest.fixture
def run_case() -> Callable[[], tuple[RunResult, int]]:
    """Seed and execute one rules-only case and return its proposal version."""
    raise NotImplementedError("Bind this fixture to one end-to-end rules-only case.")


@pytest.fixture
def list_candidates() -> Callable[[], tuple[Sequence[Candidate], Sequence[Candidate]]]:
    """Call the definition's candidate provider twice with identical inputs."""
    raise NotImplementedError("Bind this fixture to the candidate provider.")


@pytest.fixture
def resume_with() -> Callable[[WorkflowDefinition], RunResult]:
    """Resume checkpoints written by the fixture's original workflow version."""
    raise NotImplementedError("Bind this fixture to versioned checkpoint storage.")


@pytest.fixture
def run_agent_step_off() -> Callable[[], AgentStepOffResult]:
    """Run an agent definition with the agent switch off under section 4.9."""
    raise NotImplementedError("Bind this fixture to an isolated switched-off agent run.")


def _identity(candidate: Candidate) -> tuple[object, ...]:
    return (
        candidate.get("source"),
        candidate.get("sourceId"),
        candidate.get("sourceVersion"),
        candidate.get("fields"),
    )


def _expected_order(
    definition: WorkflowDefinition,
    candidates: Sequence[Candidate],
    options: Sequence[Mapping[str, Any]],
) -> list[str]:
    by_id = {candidate["fields"]["optionId"]: candidate["fields"] for candidate in candidates}

    def key(option: Mapping[str, Any]) -> tuple[object, ...]:
        fields = by_id[option["optionId"]]
        result: list[object] = []
        for criterion in definition.ranking_objective:
            if criterion == "option_id":
                result.append(option["optionId"])
            elif criterion == "no_unacknowledged_warning":
                result.append(
                    int(any(item["result"] == "warning" for item in option["ruleResults"]))
                )
            else:
                direction, name = criterion.split(":", maxsplit=1)
                value = fields.get(name)
                result.append(-value if direction == "highest" else value)
        return tuple(result)

    feasible = [option for option in options if option["feasible"]]
    return [option["optionId"] for option in sorted(feasible, key=key)]


class TestWorkflowContract:
    """Exercise deterministic candidates, rules-only ranking and workflow releases."""

    def test_rules_only_submits_every_candidate_and_ranks_by_objective(
        self,
        definition: WorkflowDefinition,
        run_case: Callable[[], tuple[RunResult, int]],
        list_candidates: Callable[[], tuple[Sequence[Candidate], Sequence[Candidate]]],
    ) -> None:
        result, submitted_version = run_case()
        assert result.outcome == "proposal"
        assert result.proposal is not None
        assert result.proposal["version"] == submitted_version
        first, _ = list_candidates()
        options = result.proposal["options"]
        assert {option["optionId"] for option in options} == {
            candidate["fields"]["optionId"] for candidate in first
        }
        assert all(option["ruleResults"] for option in options)
        ranked = [
            option["optionId"]
            for option in sorted(
                (item for item in options if item["feasible"]), key=lambda item: item["rank"]
            )
        ]
        assert ranked == _expected_order(definition, first, options)

    def test_candidate_provider_is_repeatable_and_stably_ordered(
        self,
        list_candidates: Callable[[], tuple[Sequence[Candidate], Sequence[Candidate]]],
    ) -> None:
        first, second = list_candidates()
        assert [_identity(item) for item in first] == [_identity(item) for item in second]

    def test_checkpoint_from_another_workflow_version_is_not_resumed(
        self,
        definition: WorkflowDefinition,
        resume_with: Callable[[WorkflowDefinition], RunResult],
    ) -> None:
        changed = replace(definition, version=definition.version + 1)
        result = resume_with(changed)
        assert result.outcome == "workflow-version-changed"
        assert result.proposal is None

    def test_agent_step_off_uses_provider_candidates_without_a_model_call(
        self, run_agent_step_off: Callable[[], AgentStepOffResult]
    ) -> None:
        result, model_requests, events, provider_candidate_ids = run_agent_step_off()
        assert result.outcome == "proposal"
        assert result.proposal is not None
        assert model_requests == []
        assert ("run.fallback", "agent-step-off") in events, (
            result.fallback_cause,
            [(step.name, step.outcome) for step in result.trace],
            events,
        )
        assert {option["optionId"] for option in result.proposal["options"]} == set(
            provider_candidate_ids
        )

    @pytest.mark.parametrize("missing", ["rule-set", "tool"])
    def test_unreleased_rule_set_or_tool_is_refused(
        self,
        definition: WorkflowDefinition,
        tmp_path: Path,
        missing: str,
    ) -> None:
        data = {
            "workflow": definition.workflow,
            "version": definition.version,
            "appliesTo": definition.applies_to,
            "decisionType": definition.decision_type,
            "trigger": definition.trigger,
            "validation": definition.validation,
            "contextTools": list(definition.context_tools),
            "candidateProvider": definition.candidate_provider,
            "ruleSets": list(definition.rule_sets),
            "rankingObjective": list(definition.ranking_objective),
        }
        path = tmp_path / f"{definition.workflow}-{definition.version}.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        tools = {
            definition.validation,
            *definition.context_tools,
            definition.candidate_provider,
        }
        rules = {(identifier, "1"): object() for identifier in definition.rule_sets}
        if missing == "rule-set":
            rules = {}
        else:
            tools.remove(definition.candidate_provider)
        with pytest.raises(ValueError, match="Invalid or duplicate"):
            load_workflow_definitions(
                tmp_path,
                decision_types={(definition.decision_type, 1): object()},
                rule_sets=rules,
                tools=tools,
            )
