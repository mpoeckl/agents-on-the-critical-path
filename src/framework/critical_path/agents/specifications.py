"""Released agent specifications and tool manifests under sections 4.5, 4.6 and 11.3."""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]

from critical_path.core.configuration import load_yaml
from critical_path.models import ClientProfile, ModelRole, check_schema

_RIGHTS = ("R0", "R1", "R2", "R3")
_CATEGORIES = {"read", "retrieval", "calculation", "rule pre-check", "drafting"}
_SPECIFICATION_FIELDS = {
    "agent",
    "version",
    "purpose",
    "decisionRight",
    "zone",
    "modelRole",
    "prompt",
    "outputSchema",
    "tools",
    "budgets",
    "secondRoundTriggers",
    "accessScope",
    "evaluationSet",
}
_OPTIONAL_SPECIFICATION_FIELDS = {"nominationCoverage"}
_NOMINATION_COVERAGES = {"selective", "complete"}
_BUDGET_FIELDS = {"toolCalls", "rounds", "wallClockSeconds", "tokens"}
_IDENTIFIER = re.compile(r"[a-z][a-z0-9-]*\Z")
_TOOL_NAME = re.compile(r"[a-z][a-z0-9_-]*\Z")


@dataclass(frozen=True)
class ToolManifests:
    """Tool categories and permitted categories by decision right under section 4.6."""

    decision_rights: Mapping[str, tuple[str, ...]]
    tools: Mapping[str, str]


@dataclass(frozen=True)
class Budgets:
    """Positive per-run agent budgets under sections 4.5 and 4.12."""

    tool_calls: int
    rounds: int
    wall_clock_seconds: int
    tokens: int


@dataclass(frozen=True)
class AgentSpecification:
    """A released, bounded agent specification under sections 4.5 and 11.3."""

    agent: str
    version: int
    purpose: str
    decision_right: str
    zone: str
    model_role: str
    prompt: str
    output_schema: str
    nomination_coverage: str
    tools: tuple[str, ...]
    budgets: Budgets
    second_round_triggers: tuple[str, ...]
    access_scope: str
    evaluation_set: str
    prompt_text: str
    schema: dict[str, Any]
    output_schemas: Mapping[str, dict[str, Any]]


def load_tool_manifests(path: str | Path) -> ToolManifests:
    """Load closed tool categories and decision-right permissions under sections 4.6 and 11.3."""
    try:
        raw = load_yaml(path)
        if not isinstance(raw, dict) or set(raw) != {"decisionRights", "tools"}:
            raise ValueError
        raw_rights = raw["decisionRights"]
        raw_tools = raw["tools"]
        if (
            not isinstance(raw_rights, dict)
            or set(raw_rights) != set(_RIGHTS)
            or not isinstance(raw_tools, dict)
            or not raw_tools
        ):
            raise ValueError
        decision_rights: dict[str, tuple[str, ...]] = {}
        for right, categories in raw_rights.items():
            if (
                right not in _RIGHTS
                or not isinstance(categories, list)
                or any(
                    not isinstance(category, str) or category not in _CATEGORIES
                    for category in categories
                )
                or len(categories) != len(set(categories))
            ):
                raise ValueError
            decision_rights[right] = tuple(categories)
        tools: dict[str, str] = {}
        for name, category in raw_tools.items():
            if (
                not isinstance(name, str)
                or not _TOOL_NAME.fullmatch(name)
                or not isinstance(category, str)
                or category not in _CATEGORIES
            ):
                raise ValueError
            tools[name] = category
        return ToolManifests(
            decision_rights=MappingProxyType(decision_rights),
            tools=MappingProxyType(tools),
        )
    except (OSError, TypeError, KeyError, ValueError):
        raise ValueError("Invalid tool manifest") from None


def _positive_integer(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _string_list(value: object, *, nonempty: bool) -> tuple[str, ...]:
    if (
        not isinstance(value, list)
        or (nonempty and not value)
        or any(not isinstance(item, str) or not item for item in value)
        or len(value) != len(set(value))
    ):
        raise ValueError
    return tuple(value)


def _read_schema(path: Path, *, zone: str) -> dict[str, Any]:
    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(schema, dict)
            or schema.get("$schema") != "https://json-schema.org/draft/2020-12/schema"
        ):
            raise ValueError
        Draft202012Validator.check_schema(schema)
        definitions = schema.get("$defs")
        if not isinstance(definitions, dict):
            raise ValueError
        output_schemas: dict[str, dict[str, Any]] = {}
        names = ("extraction",) if zone == "cloud" else ("nomination", "explanation")
        if zone == "cloud" and set(definitions) != {"extraction"}:
            raise ValueError
        for name in names:
            member = definitions.get(name)
            if (
                not isinstance(member, dict)
                or member.get("type") != "object"
                or _contains_reference(member)
            ):
                raise ValueError
            output_schemas[name] = member
        return schema
    except (
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        SchemaError,
        TypeError,
        ValueError,
    ):
        raise ValueError("Invalid agent output schema") from None


def _contains_reference(schema: object) -> bool:
    if isinstance(schema, dict):
        return "$ref" in schema or any(_contains_reference(value) for value in schema.values())
    if isinstance(schema, list):
        return any(_contains_reference(value) for value in schema)
    return False


def load_agent_specifications(
    directory: str | Path,
    *,
    contracts_directory: str | Path,
    manifests: ToolManifests,
    profiles: Mapping[str, ClientProfile] | None = None,
    roles: Mapping[str, ModelRole] | None = None,
    zone: str = "local",
) -> dict[tuple[str, int], AgentSpecification]:
    """Load zone-specific released agents under sections 4.5, 4.6 and 4.16."""
    if not isinstance(zone, str) or zone not in {"local", "cloud"}:
        raise ValueError("Invalid agent specification zone")
    specifications: dict[tuple[str, int], AgentSpecification] = {}
    root = Path(directory)
    for path in sorted(root.glob("*.yaml")):
        try:
            raw = load_yaml(path)
            if not isinstance(raw, dict):
                raise ValueError
            if raw.get("zone") in {"local", "cloud"} and raw["zone"] != zone:
                continue
            if set(raw) not in {
                frozenset(_SPECIFICATION_FIELDS),
                frozenset(_SPECIFICATION_FIELDS | _OPTIONAL_SPECIFICATION_FIELDS),
            }:
                raise ValueError
            agent = raw["agent"]
            version = raw["version"]
            decision_right = raw["decisionRight"]
            specification_zone = raw["zone"]
            model_role = raw["modelRole"]
            prompt = raw["prompt"]
            output_schema = raw["outputSchema"]
            nomination_coverage = raw.get("nominationCoverage", "selective")
            if (
                not isinstance(agent, str)
                or not _IDENTIFIER.fullmatch(agent)
                or not _positive_integer(version)
                or path.name != f"{agent}-{version}.yaml"
                or decision_right not in _RIGHTS
                or specification_zone != zone
                or not isinstance(model_role, str)
                or not _IDENTIFIER.fullmatch(model_role)
                or not isinstance(prompt, str)
                or not _IDENTIFIER.fullmatch(prompt)
                or not isinstance(output_schema, str)
                or not _IDENTIFIER.fullmatch(output_schema)
                or not isinstance(nomination_coverage, str)
                or nomination_coverage not in _NOMINATION_COVERAGES
                or not isinstance(raw["purpose"], str)
                or not raw["purpose"].strip()
                or not isinstance(raw["evaluationSet"], str)
                or not raw["evaluationSet"].strip()
                or raw["accessScope"] != ("message" if zone == "cloud" else "decision")
                or (zone == "cloud" and decision_right != "R0")
            ):
                raise ValueError
            budgets_raw = raw["budgets"]
            if (
                not isinstance(budgets_raw, dict)
                or set(budgets_raw) != _BUDGET_FIELDS
                or any(
                    not _positive_integer(value)
                    for name, value in budgets_raw.items()
                    if not (zone == "cloud" and name == "toolCalls")
                )
                or (
                    zone == "cloud"
                    and (
                        not isinstance(budgets_raw["toolCalls"], int)
                        or isinstance(budgets_raw["toolCalls"], bool)
                        or budgets_raw["toolCalls"] != 0
                        or budgets_raw["rounds"] not in {1, 2}
                    )
                )
            ):
                raise ValueError
            tools = _string_list(raw["tools"], nonempty=zone == "local")
            if zone == "cloud" and tools:
                raise ValueError
            if any(
                tool not in manifests.tools
                or manifests.tools[tool] not in manifests.decision_rights[decision_right]
                for tool in tools
            ):
                raise ValueError
            triggers = _string_list(raw["secondRoundTriggers"], nonempty=False)
            if any(trigger != "no_feasible_option" for trigger in triggers):
                raise ValueError
            if zone == "cloud" and triggers:
                raise ValueError

            prompt_path = root / "prompts" / f"{prompt}.txt"
            prompt_text = prompt_path.read_text(encoding="utf-8")
            if not prompt_text or not prompt_text.strip() or len(prompt_text) > 20000:
                raise ValueError
            schema = _read_schema(
                Path(contracts_directory) / f"{output_schema}.schema.json", zone=zone
            )
            member_names = ("extraction",) if zone == "cloud" else ("nomination", "explanation")
            member_schemas = {name: schema["$defs"][name] for name in member_names}
            if profiles is not None and roles is not None:
                role = roles.get(model_role)
                if role is None or role.zone != zone:
                    raise ValueError
                profile = profiles.get(role.profile)
                if profile is None:
                    raise ValueError
                for member in member_schemas.values():
                    check_schema(member, profile)

            key = (agent, version)
            if key in specifications:
                raise ValueError
            specifications[key] = AgentSpecification(
                agent=agent,
                version=version,
                purpose=raw["purpose"],
                decision_right=decision_right,
                zone=specification_zone,
                model_role=model_role,
                prompt=prompt,
                output_schema=output_schema,
                nomination_coverage=nomination_coverage,
                tools=tools,
                budgets=Budgets(
                    tool_calls=budgets_raw["toolCalls"],
                    rounds=budgets_raw["rounds"],
                    wall_clock_seconds=budgets_raw["wallClockSeconds"],
                    tokens=budgets_raw["tokens"],
                ),
                second_round_triggers=triggers,
                access_scope=raw["accessScope"],
                evaluation_set=raw["evaluationSet"],
                prompt_text=prompt_text,
                schema=schema,
                output_schemas=MappingProxyType(member_schemas),
            )
        except (OSError, UnicodeDecodeError, TypeError, KeyError, ValueError):
            raise ValueError("Invalid or duplicate agent specification") from None
    return specifications


def reference(specification: AgentSpecification) -> str:
    """Return the version reference recorded for an agent under section 4.5."""
    return f"{specification.agent}@{specification.version}"
