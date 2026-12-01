"""Load released decision types against local contracts under sections 5.2, 5.4 and 5.8."""

import json
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import ValidationError  # type: ignore[import-untyped]
from referencing import Registry, Resource


class _UniqueKeyLoader(yaml.SafeLoader):  # type: ignore[misc]
    def construct_mapping(self, node: Any, deep: bool = False) -> dict[Any, Any]:
        """Reject ambiguous YAML mappings before validation under section 5.8."""
        self.flatten_mapping(node)
        mapping: dict[Any, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in mapping:
                raise ValueError
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_decision_types(
    config_dir: str | Path, contracts_dir: str | Path
) -> dict[tuple[str, int], dict[str, Any]]:
    """Load every released version and reject invalid or duplicate releases under section 5.8."""
    contracts = Path(contracts_dir)
    schema = json.loads((contracts / "decision" / "decision-type.schema.json").read_text())
    common = json.loads((contracts / "common.schema.json").read_text())
    evidence = json.loads(
        (contracts / "decision-log" / "evidence-reference.schema.json").read_text()
    )
    registry = Registry().with_resources(
        (document["$id"], Resource.from_contents(document)) for document in (common, evidence)
    )
    validator = Draft202012Validator(schema, registry=registry)
    releases: dict[tuple[str, int], dict[str, Any]] = {}
    for path in sorted(Path(config_dir).glob("*.yaml")):
        try:
            data = yaml.load(path.read_text(), Loader=_UniqueKeyLoader)  # noqa: S506
            validator.validate(data)
            if data["readBack"]["deadlineSeconds"] <= data["handoffValiditySeconds"]:
                raise ValueError
            key = (data["id"], data["version"])
            if key in releases:
                raise ValueError
            releases[key] = data
        except (yaml.YAMLError, ValidationError, ValueError, TypeError, KeyError):
            raise ValueError("Invalid or duplicate decision type configuration") from None
    return releases
