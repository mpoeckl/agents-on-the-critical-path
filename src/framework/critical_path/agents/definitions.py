"""Load released workflow definitions under sections 11.2 and 13.4."""

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from types import MappingProxyType

from critical_path.core.configuration import load_yaml
from critical_path.core.errors import ContentFreeError
from critical_path.rules.ranking import Objective, parse_objective
from critical_path.rules.releases import _semantic_version_key

_FIELDS = {
    "workflow",
    "version",
    "appliesTo",
    "decisionType",
    "trigger",
    "validation",
    "contextTools",
    "candidateProvider",
    "ruleSets",
    "rankingObjective",
}
_APPLIES_TO = {"new-proposals", "open-decisions"}
_DECISION_RIGHTS = ("R0", "R1", "R2", "R3")


@dataclass(frozen=True)
class WorkflowActionDefinition:
    """The optional non-binding action binding under section 11.2."""

    action_type: str
    parameters: Mapping[str, str]
    validity_seconds: int
    limits_rule_set: str


@dataclass(frozen=True)
class WorkflowDefinition:
    """A released standard workflow binding under section 11.2."""

    workflow: str
    version: int
    applies_to: str
    decision_type: str
    trigger: str
    validation: str
    context_tools: tuple[str, ...]
    candidate_provider: str
    rule_sets: tuple[str, ...]
    ranking_objective: Objective
    action: WorkflowActionDefinition | None = None
    agent: str | None = None


def _nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _string_list(value: object, *, nonempty: bool) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or (nonempty and not value)
        or any(not _nonempty_string(item) for item in value)
        or len(set(value)) != len(value)
    ):
        raise ValueError
    return tuple(value)


def _has_release(release_keys: Iterable[object], identifier: str) -> bool:
    return any(
        isinstance(key, tuple) and len(key) == 2 and key[0] == identifier for key in release_keys
    )


def _action_definition(
    value: object,
    decision_type: str,
    decision_types: Mapping[tuple[str, int], object],
    rule_sets: Mapping[tuple[str, str], object],
    workflow_rule_sets: tuple[str, ...],
) -> WorkflowActionDefinition:
    if not isinstance(value, dict) or set(value) != {
        "actionType",
        "parameters",
        "validitySeconds",
    }:
        raise ValueError
    action_type = value["actionType"]
    parameters = value["parameters"]
    validity = value["validitySeconds"]
    if (
        not _nonempty_string(action_type)
        or not isinstance(parameters, dict)
        or not 1 <= len(parameters) <= 10
        or any(
            not _nonempty_string(name) or not _nonempty_string(option_value)
            for name, option_value in parameters.items()
        )
        or not isinstance(validity, int)
        or isinstance(validity, bool)
        or validity < 1
    ):
        raise ValueError
    releases = [
        (version, configuration)
        for (identifier, version), configuration in decision_types.items()
        if identifier == decision_type
    ]
    if not releases:
        raise ValueError
    configuration = max(releases, key=lambda release: release[0])[1]
    if not isinstance(configuration, Mapping) or not isinstance(configuration.get("r3"), Mapping):
        raise ValueError
    r3 = configuration["r3"]
    if configuration.get("maximumDecisionRight") != "R3" or r3.get("allowed") is not True:
        raise ValueError
    configured_limits = r3.get("limits")
    if not isinstance(configured_limits, list):
        raise ValueError
    duration_limits = [
        limit.get("maximum")
        for limit in configured_limits
        if isinstance(limit, Mapping) and limit.get("kind") == "duration"
    ]
    if not duration_limits or any(
        isinstance(maximum, bool)
        or not isinstance(maximum, (int, float))
        or isinstance(maximum, float)
        and not isfinite(maximum)
        or validity > maximum
        for maximum in duration_limits
    ):
        raise ValueError
    limits = r3.get("limitsRuleSet")
    if not isinstance(limits, str) or limits.count("@") != 1:
        raise ValueError
    identifier, version = limits.split("@")
    versions = [item_version for name, item_version in rule_sets if name == identifier]
    if (
        identifier not in workflow_rule_sets
        or not versions
        or (identifier, version) not in rule_sets
        or version != max(versions, key=_semantic_version_key)
    ):
        raise ValueError
    return WorkflowActionDefinition(
        action_type=action_type,
        parameters=MappingProxyType(parameters.copy()),
        validity_seconds=validity,
        limits_rule_set=limits,
    )


def _load_definition(
    data: object,
    filename: str,
    decision_types: Mapping[tuple[str, int], object],
    released_rule_sets: Mapping[tuple[str, str], object],
) -> WorkflowDefinition:
    if (
        not isinstance(data, dict)
        or set(data) - (_FIELDS | {"agent", "action"})
        or not set(data) >= _FIELDS
    ):
        raise ValueError
    workflow = data["workflow"]
    version = data["version"]
    applies_to = data["appliesTo"]
    decision_type = data["decisionType"]
    trigger = data["trigger"]
    validation = data["validation"]
    context_tools = _string_list(data["contextTools"], nonempty=False)
    candidate_provider = data["candidateProvider"]
    rule_sets = _string_list(data["ruleSets"], nonempty=True)
    ranking_criteria = data["rankingObjective"]
    if (
        not _nonempty_string(workflow)
        or not isinstance(version, int)
        or isinstance(version, bool)
        or version < 1
        or applies_to not in _APPLIES_TO
        or not _nonempty_string(decision_type)
        or not _nonempty_string(trigger)
        or not _nonempty_string(validation)
        or not _nonempty_string(candidate_provider)
        or ("agent" in data and not _nonempty_string(data["agent"]))
        or filename != f"{workflow}-{version}.yaml"
    ):
        raise ValueError
    try:
        ranking_objective = parse_objective(ranking_criteria)
    except ContentFreeError:
        raise ValueError from None
    return WorkflowDefinition(
        workflow=workflow,
        version=version,
        applies_to=applies_to,
        decision_type=decision_type,
        trigger=trigger,
        validation=validation,
        context_tools=context_tools,
        candidate_provider=candidate_provider,
        rule_sets=rule_sets,
        ranking_objective=ranking_objective,
        agent=data.get("agent"),
        action=(
            _action_definition(
                data["action"], decision_type, decision_types, released_rule_sets, rule_sets
            )
            if "action" in data
            else None
        ),
    )


def load_workflow_definitions(
    directory: str | Path,
    *,
    decision_types: Mapping[tuple[str, int], object],
    rule_sets: Mapping[tuple[str, str], object],
    tools: Collection[str] | Mapping[str, object] | None = None,
    agents: Mapping[tuple[str, int], object] | None = None,
) -> dict[tuple[str, int], WorkflowDefinition]:
    """Load valid workflow releases and refuse unresolved references under section 11.2."""
    definitions: dict[tuple[str, int], WorkflowDefinition] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        try:
            data = load_yaml(path)
            definition = _load_definition(data, path.name, decision_types, rule_sets)
            key = (definition.workflow, definition.version)
            if definition.agent is not None:
                if agents is None or definition.agent.count("@") != 1:
                    raise ValueError
                agent_name, raw_agent_version = definition.agent.split("@")
                if not raw_agent_version.isdecimal():
                    raise ValueError
                agent_key = (agent_name, int(raw_agent_version))
                if definition.agent != f"{agent_key[0]}@{agent_key[1]}":
                    raise ValueError
                agent = agents.get(agent_key)
                latest_decision_types = [
                    (release, configuration)
                    for (identifier, release), configuration in decision_types.items()
                    if identifier == definition.decision_type
                ]
                if agent is None or not latest_decision_types:
                    raise ValueError
                latest_configuration = max(latest_decision_types, key=lambda item: item[0])[1]
                maximum_right = (
                    latest_configuration.get("maximumDecisionRight")
                    if isinstance(latest_configuration, Mapping)
                    else None
                )
                agent_right = getattr(agent, "decision_right", None)
                agent_zone = getattr(agent, "zone", None)
                agent_tools = getattr(agent, "tools", None)
                invalid_agent = (
                    maximum_right not in _DECISION_RIGHTS
                    or agent_right not in _DECISION_RIGHTS
                    or _DECISION_RIGHTS.index(agent_right) > _DECISION_RIGHTS.index(maximum_right)
                    or agent_zone != "local"
                    or not isinstance(agent_tools, tuple)
                )
                if tools is not None and isinstance(agent_tools, tuple):
                    invalid_agent = invalid_agent or any(tool not in tools for tool in agent_tools)
                if invalid_agent:
                    raise ValueError
            if (
                key in definitions
                or not _has_release(decision_types.keys(), definition.decision_type)
                or any(
                    not _has_release(rule_sets.keys(), identifier)
                    for identifier in definition.rule_sets
                )
                or (
                    tools is not None
                    and any(
                        tool not in tools
                        for tool in (
                            definition.validation,
                            *definition.context_tools,
                            definition.candidate_provider,
                        )
                    )
                )
            ):
                raise ValueError
            definitions[key] = definition
        except (ValueError, TypeError, KeyError):
            raise ValueError("Invalid or duplicate workflow definition") from None

    active_by_workflow: dict[str, WorkflowDefinition] = {}
    for definition in definitions.values():
        current = active_by_workflow.get(definition.workflow)
        if current is None or definition.version > current.version:
            active_by_workflow[definition.workflow] = definition
    active_pairs: set[tuple[str, str]] = set()
    for definition in active_by_workflow.values():
        pair = (definition.trigger, definition.decision_type)
        if pair in active_pairs:
            raise ValueError("Invalid or duplicate workflow definition")
        active_pairs.add(pair)
    return definitions


def active(
    definitions: Mapping[tuple[str, int], WorkflowDefinition], trigger: str
) -> WorkflowDefinition | None:
    """Find the highest-version workflow for a trigger under section 11.2."""
    active_by_workflow: dict[str, WorkflowDefinition] = {}
    for definition in definitions.values():
        current = active_by_workflow.get(definition.workflow)
        if current is None or definition.version > current.version:
            active_by_workflow[definition.workflow] = definition
    matches = [
        definition for definition in active_by_workflow.values() if definition.trigger == trigger
    ]
    if len(matches) > 1:
        raise ValueError("More than one active workflow matches the trigger")
    return matches[0] if matches else None


def reference(definition: WorkflowDefinition) -> str:
    """Return the version reference recorded for a workflow run under section 11.2."""
    return f"{definition.workflow}@{definition.version}"
