"""Load released rule sets under sections 4.7 and 13.4."""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from critical_path.rules.model import CapabilityContract, CapabilityInput, JSONValue

_IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_RELEASE_FIELDS = {
    "id",
    "version",
    "appliesTo",
    "owner",
    "safetyRelevant",
    "contract",
    "rules",
    "parameters",
}
_CONTRACT_FIELDS = {
    "inputs",
    "method",
    "owner",
    "output",
    "unit",
    "whenMissing",
    "whenStale",
    "whenContradictory",
    "goldenTests",
}


class _UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        """Reject ambiguous YAML mappings under section 13.4."""
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in mapping:
                raise ValueError
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


@dataclass(frozen=True)
class RuleDefinition:
    """A rule's released identifier and mandatory status under section 4.7."""

    identifier: str
    mandatory: bool


@dataclass(frozen=True)
class RuleSetRelease:
    """A rule-set release and its configuration under sections 4.7 and 13.4."""

    identifier: str
    version: str
    applies_to: str
    owner: str
    safety_relevant: bool
    contract: CapabilityContract
    rules: tuple[RuleDefinition, ...]
    parameters: Mapping[str, JSONValue]


def _is_json_value(value: object) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _is_json_value(item) for key, item in value.items())
    return False


def _semantic_version_key(version: str) -> tuple[object, ...]:
    match = _SEMVER.fullmatch(version)
    if match is None:
        raise ValueError("Invalid semantic version")
    major, minor, patch, prerelease, _build = match.groups()
    identifiers = prerelease.split(".") if prerelease else []
    if any(
        identifier.isdigit() and len(identifier) > 1 and identifier.startswith("0")
        for identifier in identifiers
    ):
        raise ValueError("Invalid semantic version")
    prerelease_key = tuple(
        (0, int(identifier)) if identifier.isdigit() else (1, identifier)
        for identifier in identifiers
    )
    return int(major), int(minor), int(patch), int(prerelease is None), prerelease_key


def _nonempty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _load_release(data: object, filename: str) -> RuleSetRelease:
    if not isinstance(data, dict) or set(data) != _RELEASE_FIELDS:
        raise ValueError
    identifier = data["id"]
    version = data["version"]
    applies_to = data["appliesTo"]
    owner = data["owner"]
    safety_relevant = data["safetyRelevant"]
    contract_data = data["contract"]
    rules_data = data["rules"]
    parameters = data["parameters"]
    if isinstance(version, str):
        _semantic_version_key(version)
    if (
        not isinstance(identifier, str)
        or _IDENTIFIER.fullmatch(identifier) is None
        or not isinstance(version, str)
        or applies_to not in {"new-proposals", "open-decisions"}
        or not _nonempty_string(owner)
        or not isinstance(safety_relevant, bool)
        or not isinstance(contract_data, dict)
        or set(contract_data) != _CONTRACT_FIELDS
        or not isinstance(rules_data, list)
        or not rules_data
        or not isinstance(parameters, dict)
        or not all(isinstance(key, str) for key in parameters)
        or not _is_json_value(parameters)
        or filename != f"{identifier}-{version}.yaml"
    ):
        raise ValueError

    inputs_data = contract_data["inputs"]
    if not isinstance(inputs_data, list):
        raise ValueError
    inputs: list[CapabilityInput] = []
    input_names: set[str] = set()
    for item in inputs_data:
        if (
            not isinstance(item, dict)
            or set(item) != {"name", "acceptedSources", "required"}
            or not _nonempty_string(item["name"])
            or item["name"] in input_names
            or not isinstance(item["acceptedSources"], list)
            or not item["acceptedSources"]
            or any(not _nonempty_string(source) for source in item["acceptedSources"])
            or len(set(item["acceptedSources"])) != len(item["acceptedSources"])
            or not isinstance(item["required"], bool)
        ):
            raise ValueError
        input_names.add(item["name"])
        inputs.append(
            CapabilityInput(
                item["name"],
                tuple(item["acceptedSources"]),
                item["required"],
            )
        )

    contract_strings = (
        "method",
        "owner",
        "output",
        "unit",
        "whenMissing",
        "whenStale",
        "whenContradictory",
        "goldenTests",
    )
    if any(not _nonempty_string(contract_data[field]) for field in contract_strings):
        raise ValueError
    contract = CapabilityContract(
        inputs=tuple(inputs),
        method=contract_data["method"],
        owner=contract_data["owner"],
        output=contract_data["output"],
        unit=contract_data["unit"],
        when_missing=contract_data["whenMissing"],
        when_stale=contract_data["whenStale"],
        when_contradictory=contract_data["whenContradictory"],
        golden_tests=contract_data["goldenTests"],
    )

    rules: list[RuleDefinition] = []
    rule_ids: set[str] = set()
    for item in rules_data:
        if (
            not isinstance(item, dict)
            or set(item) != {"id", "mandatory"}
            or not isinstance(item["id"], str)
            or _IDENTIFIER.fullmatch(item["id"]) is None
            or item["id"] in rule_ids
            or not isinstance(item["mandatory"], bool)
        ):
            raise ValueError
        rule_ids.add(item["id"])
        rules.append(RuleDefinition(item["id"], item["mandatory"]))

    return RuleSetRelease(
        identifier,
        version,
        applies_to,
        owner,
        safety_relevant,
        contract,
        tuple(rules),
        parameters,
    )


def load_rule_sets(directory: str | Path) -> dict[tuple[str, str], RuleSetRelease]:
    """Load unique, validated rule-set releases from configuration under section 4.7."""
    releases: dict[tuple[str, str], RuleSetRelease] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        try:
            data = yaml.load(path.read_text(), Loader=_UniqueKeyLoader)  # noqa: S506
            release = _load_release(data, path.name)
            key = (release.identifier, release.version)
            if key in releases:
                raise ValueError
            releases[key] = release
        except (yaml.YAMLError, ValueError, TypeError, KeyError):
            raise ValueError("Invalid or duplicate rule-set configuration") from None
    return releases


def latest(rule_sets: Mapping[tuple[str, str], RuleSetRelease], identifier: str) -> RuleSetRelease:
    """Return the highest semantic release of a rule set under section 4.7."""
    releases = [release for (name, _version), release in rule_sets.items() if name == identifier]
    if not releases:
        raise ValueError("Rule set release not found")
    return max(releases, key=lambda release: _semantic_version_key(release.version))
