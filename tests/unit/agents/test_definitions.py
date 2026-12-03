from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.agents.definitions import (
    active,
    load_workflow_definitions,
    reference,
)
from critical_path.agents.specifications import (
    AgentSpecification,
    load_agent_specifications,
    load_tool_manifests,
)

DEFINITION = {
    "workflow": "hello-request",
    "version": 1,
    "appliesTo": "new-proposals",
    "decisionType": "hello-decision",
    "trigger": "org.example.exchange.candidate-event.v1",
    "validation": "get_reference_record",
    "contextTools": ["get_reference_record"],
    "candidateProvider": "list_hello_options",
    "ruleSets": ["hello-limits"],
    "rankingObjective": ["no_unacknowledged_warning", "lowest:effortHours", "option_id"],
}
DECISION_CONFIGURATION = {
    "maximumDecisionRight": "R3",
    "r3": {
        "allowed": True,
        "limitsRuleSet": "hello-limits@1.2.0",
        "limits": [{"kind": "duration", "maximum": 3600}],
    },
}
DECISION_TYPES = {("hello-decision", 1): DECISION_CONFIGURATION}
RULE_SETS = {("hello-limits", "1.2.0"): {}}
TOOLS = {"get_reference_record", "list_hello_options", "search_guidance", "estimate_effort"}
ROOT = Path(__file__).resolve().parents[3]


def _write_definition(directory: Path, data: dict[str, Any]) -> Path:
    path = directory / f"{data['workflow']}-{data['version']}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _load(directory: Path, **kwargs: Any):
    return load_workflow_definitions(
        directory,
        decision_types=kwargs.get("decision_types", DECISION_TYPES),
        rule_sets=kwargs.get("rule_sets", RULE_SETS),
        tools=kwargs.get("tools", TOOLS),
        agents=kwargs.get("agents"),
    )


def _repository_agents() -> dict[tuple[str, int], AgentSpecification]:
    manifests = load_tool_manifests(ROOT / "config" / "tools" / "manifests.yaml")
    return load_agent_specifications(
        ROOT / "config" / "agents",
        contracts_directory=ROOT / "contracts" / "agents",
        manifests=manifests,
    )


def test_load_active_workflow_and_version_reference(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)

    definitions = _load(tmp_path)
    definition = active(definitions, DEFINITION["trigger"])

    assert definition is not None
    assert definition.workflow == "hello-request"
    assert definition.version == 1
    assert definition.action is None
    assert reference(definition) == "hello-request@1"


@pytest.mark.parametrize(
    "parameters",
    [{"effortHours": "effortHours"}, {f"parameter{i}": "value" for i in range(10)}],
)
def test_optional_action_is_loaded(tmp_path: Path, parameters: dict[str, str]) -> None:
    data = deepcopy(DEFINITION)
    data["action"] = {
        "actionType": "sample-hold",
        "parameters": parameters,
        "validitySeconds": 1800,
    }
    _write_definition(tmp_path, data)

    action = _load(tmp_path)[("hello-request", 1)].action

    assert action is not None
    assert action.action_type == "sample-hold"
    assert action.parameters == parameters
    assert action.validity_seconds == 1800
    assert action.limits_rule_set == "hello-limits@1.2.0"
    with pytest.raises(TypeError):
        action.parameters["injected"] = "value"  # type: ignore[index]


@pytest.mark.parametrize(
    "action",
    [
        None,
        [],
        {},
        {"actionType": "hold", "parameters": {"name": "value"}},
        {
            "actionType": "hold",
            "parameters": {"name": "value"},
            "validitySeconds": 1,
            "extra": True,
        },
        {"actionType": "", "parameters": {"name": "value"}, "validitySeconds": 1},
        {"actionType": " ", "parameters": {"name": "value"}, "validitySeconds": 1},
        {"actionType": 1, "parameters": {"name": "value"}, "validitySeconds": 1},
        {"actionType": "hold", "parameters": [], "validitySeconds": 1},
        {"actionType": "hold", "parameters": {}, "validitySeconds": 1},
        {
            "actionType": "hold",
            "parameters": {f"parameter{i}": "value" for i in range(11)},
            "validitySeconds": 1,
        },
        {"actionType": "hold", "parameters": {"": "value"}, "validitySeconds": 1},
        {"actionType": "hold", "parameters": {"name": " "}, "validitySeconds": 1},
        {"actionType": "hold", "parameters": {"name": 1}, "validitySeconds": 1},
        {"actionType": "hold", "parameters": {1: "value"}, "validitySeconds": 1},
        {"actionType": "hold", "parameters": {"name": "value"}, "validitySeconds": 0},
        {"actionType": "hold", "parameters": {"name": "value"}, "validitySeconds": -1},
        {"actionType": "hold", "parameters": {"name": "value"}, "validitySeconds": True},
        {"actionType": "hold", "parameters": {"name": "value"}, "validitySeconds": 1.5},
    ],
)
def test_invalid_action_is_refused(tmp_path: Path, action: Any) -> None:
    data = deepcopy(DEFINITION)
    data["action"] = action
    _write_definition(tmp_path, data)

    with pytest.raises(ValueError, match="^Invalid or duplicate workflow definition$"):
        _load(tmp_path)


def test_duplicate_nested_action_keys_are_refused(tmp_path: Path) -> None:
    path = _write_definition(tmp_path, DEFINITION)
    with path.open("a", encoding="utf-8") as file:
        file.write(
            "action:\n  actionType: hold\n  actionType: other\n"
            "  parameters: {}\n  validitySeconds: 1\n"
        )

    with pytest.raises(ValueError, match="^Invalid or duplicate workflow definition$"):
        _load(tmp_path)


@pytest.mark.parametrize(
    "decision_types,rule_sets",
    [
        ({("hello-decision", 1): {}}, RULE_SETS),
        (
            {("hello-decision", 1): {**DECISION_CONFIGURATION, "maximumDecisionRight": "R2"}},
            RULE_SETS,
        ),
        (
            {
                ("hello-decision", 1): {
                    **DECISION_CONFIGURATION,
                    "r3": {**DECISION_CONFIGURATION["r3"], "allowed": False},
                }
            },
            RULE_SETS,
        ),
        (
            {
                ("hello-decision", 1): {
                    **DECISION_CONFIGURATION,
                    "r3": {**DECISION_CONFIGURATION["r3"], "limits": []},
                }
            },
            RULE_SETS,
        ),
        (
            {
                ("hello-decision", 1): {
                    **DECISION_CONFIGURATION,
                    "r3": {
                        **DECISION_CONFIGURATION["r3"],
                        "limits": [{"kind": "duration", "maximum": 0.5}],
                    },
                }
            },
            RULE_SETS,
        ),
        (
            {
                ("hello-decision", 1): {
                    **DECISION_CONFIGURATION,
                    "r3": {**DECISION_CONFIGURATION["r3"], "limitsRuleSet": "other@1.0.0"},
                }
            },
            RULE_SETS,
        ),
        (
            {
                ("hello-decision", 1): {
                    **DECISION_CONFIGURATION,
                    "r3": {**DECISION_CONFIGURATION["r3"], "limitsRuleSet": "hello-limits@2.0.0"},
                }
            },
            RULE_SETS,
        ),
        (DECISION_TYPES, {**RULE_SETS, ("hello-limits", "1.10.0"): {}}),
        (
            {
                ("hello-decision", 1): DECISION_CONFIGURATION,
                ("hello-decision", 2): {"r3": {"limitsRuleSet": "other@1.0.0"}},
            },
            RULE_SETS,
        ),
    ],
)
def test_action_requires_released_limits_in_workflow(
    tmp_path: Path, decision_types: dict, rule_sets: dict
) -> None:
    data = deepcopy(DEFINITION)
    data["action"] = {
        "actionType": "hold",
        "parameters": {"quantity": "effortHours"},
        "validitySeconds": 1,
    }
    _write_definition(tmp_path, data)

    with pytest.raises(ValueError, match="^Invalid or duplicate workflow definition$"):
        _load(tmp_path, decision_types=decision_types, rule_sets=rule_sets)


@pytest.mark.parametrize("duration_maximum", [3600, 10**400])
def test_action_allows_duration_boundary_and_latest_semantic_release(
    tmp_path: Path, duration_maximum: int
) -> None:
    data = deepcopy(DEFINITION)
    data["action"] = {
        "actionType": "hold",
        "parameters": {"quantity": "effortHours"},
        "validitySeconds": 3600,
    }
    _write_definition(tmp_path, data)
    decision_types = deepcopy(DECISION_TYPES)
    decision_types[("hello-decision", 1)]["r3"]["limitsRuleSet"] = "hello-limits@1.10.0"
    decision_types[("hello-decision", 1)]["r3"]["limits"][0]["maximum"] = duration_maximum
    rule_sets = {
        ("hello-limits", "1.9.0"): {},
        ("hello-limits", "1.10.0-rc.1"): {},
        ("hello-limits", "1.10.0"): {},
    }

    action = _load(tmp_path, decision_types=decision_types, rule_sets=rule_sets)[
        ("hello-request", 1)
    ].action
    assert action is not None
    assert action.limits_rule_set == "hello-limits@1.10.0"


def test_repository_workflow_loads_with_released_decision_and_rules() -> None:
    from critical_path.decisions.config import load_decision_types
    from critical_path.rules.releases import load_rule_sets

    decision_types = load_decision_types(ROOT / "config" / "decision-types", ROOT / "contracts")
    rule_sets = load_rule_sets(ROOT / "config" / "rule-sets")
    definitions = load_workflow_definitions(
        ROOT / "config" / "workflows",
        decision_types=decision_types,
        rule_sets=rule_sets,
        tools=TOOLS,
        agents=_repository_agents(),
    )

    assert definitions[("hello-request", 1)].agent is None
    assert definitions[("hello-request", 2)].agent == "hello-explorer@1"
    assert definitions[("hello-request", 3)].agent == "hello-explorer@2"
    assert definitions[("hello-request", 4)].agent == "hello-explorer@3"
    assert definitions[("hello-request", 5)].agent == "hello-explorer@4"
    assert definitions[("hello-request", 6)].agent == "hello-explorer@5"
    definition = active(definitions, DEFINITION["trigger"])
    assert definition is not None and reference(definition) == "hello-request@6"


def test_repository_workflow_version_one_remains_rules_only_without_agents(
    tmp_path: Path,
) -> None:
    _write_definition(tmp_path, DEFINITION)
    definitions = _load(tmp_path, agents=None)

    assert definitions[("hello-request", 1)].agent is None


def test_workflow_can_resolve_released_agent(tmp_path: Path) -> None:
    data = deepcopy(DEFINITION)
    data["version"] = 2
    data["agent"] = "hello-explorer@1"
    _write_definition(tmp_path, data)

    definition = _load(tmp_path, agents=_repository_agents())[("hello-request", 2)]

    assert definition.agent == "hello-explorer@1"


@pytest.mark.parametrize(
    "agent_reference",
    ["hello-explorer@6", "missing-agent@1", "hello-explorer"],
)
def test_workflow_refuses_unreleased_agent(tmp_path: Path, agent_reference: str) -> None:
    data = deepcopy(DEFINITION)
    data["agent"] = agent_reference
    _write_definition(tmp_path, data)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path, agents=_repository_agents())


def test_workflow_refuses_agent_without_registry(tmp_path: Path) -> None:
    data = deepcopy(DEFINITION)
    data["agent"] = "hello-explorer@1"
    _write_definition(tmp_path, data)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path)


def test_workflow_refuses_agent_above_latest_decision_right(tmp_path: Path) -> None:
    data = deepcopy(DEFINITION)
    data["agent"] = "hello-explorer@1"
    _write_definition(tmp_path, data)
    decision_types = {
        ("hello-decision", 1): {**DECISION_CONFIGURATION, "maximumDecisionRight": "R3"},
        ("hello-decision", 2): {**DECISION_CONFIGURATION, "maximumDecisionRight": "R1"},
    }
    agents = _repository_agents()
    agents[("hello-explorer", 1)] = replace(agents[("hello-explorer", 1)], decision_right="R2")

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path, decision_types=decision_types, agents=agents)


def test_workflow_refuses_agent_outside_local_zone(tmp_path: Path) -> None:
    data = deepcopy(DEFINITION)
    data["agent"] = "hello-explorer@1"
    _write_definition(tmp_path, data)
    agents = _repository_agents()
    agents[("hello-explorer", 1)] = replace(agents[("hello-explorer", 1)], zone="cloud")

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path, agents=agents)


def test_workflow_refuses_agent_tools_outside_workflow_tools(tmp_path: Path) -> None:
    data = deepcopy(DEFINITION)
    data["agent"] = "hello-explorer@1"
    _write_definition(tmp_path, data)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(
            tmp_path,
            agents=_repository_agents(),
            tools={"get_reference_record", "list_hello_options", "search_guidance"},
        )


@pytest.mark.parametrize(
    "mutation,kwargs",
    [
        (lambda value: value.update(unexpected=True), {}),
        (lambda value: value.update(version=True), {}),
        (lambda value: value.update(rankingObjective=["lowest:value"]), {}),
        (lambda value: value.update(agent="hello-explorer@1"), {}),
        (lambda value: value.update(decisionType="missing"), {}),
        (lambda value: value.update(ruleSets=["missing"]), {}),
        (lambda value: value.update(candidateProvider="missing"), {}),
        (lambda value: value.update(appliesTo="all-decisions"), {}),
    ],
)
def test_invalid_workflow_definitions_are_refused(
    tmp_path: Path, mutation: Any, kwargs: dict[str, Any]
) -> None:
    invalid = deepcopy(DEFINITION)
    mutation(invalid)
    _write_definition(tmp_path, invalid)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path, **kwargs)


def test_tools_check_can_be_omitted(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)

    assert len(_load(tmp_path, tools=None)) == 1


def test_duplicate_yaml_keys_are_refused(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)
    path = tmp_path / "hello-request-1.yaml"
    path.write_text(path.read_text() + "version: 2\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path)


def test_duplicate_releases_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    definition_path = _write_definition(tmp_path, DEFINITION)
    original_read = Path.read_text
    monkeypatch.setattr(
        Path,
        "glob",
        lambda self, pattern: iter([definition_path, definition_path]) if self == tmp_path else [],
    )
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda self, *args, **kwargs: (
            original_read(definition_path, *args, **kwargs)
            if self == definition_path
            else original_read(self, *args, **kwargs)
        ),
    )

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path)


def test_duplicate_active_trigger_and_decision_type_are_refused(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)
    another = deepcopy(DEFINITION)
    another["workflow"] = "another-workflow"
    _write_definition(tmp_path, another)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        _load(tmp_path)


def test_active_returns_latest_version_or_none(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)
    newer = deepcopy(DEFINITION)
    newer["version"] = 2
    _write_definition(tmp_path, newer)

    definitions = _load(tmp_path)

    assert active(definitions, DEFINITION["trigger"]).version == 2  # type: ignore[union-attr]
    assert active(definitions, "another-trigger") is None
