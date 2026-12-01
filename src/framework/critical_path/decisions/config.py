"""Load released decision types against local contracts under sections 5.2, 5.4 and 5.8."""

import json
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import ValidationError  # type: ignore[import-untyped]
from referencing import Registry, Resource

from critical_path.core.configuration import load_yaml


def load_decision_types(
    config_dir: str | Path, contracts_dir: str | Path
) -> dict[tuple[str, int], dict[str, Any]]:
    """Load every released version and reject invalid or duplicate releases under section 5.8."""
    contracts = Path(contracts_dir)
    schema = json.loads(
        (contracts / "decision" / "decision-type.schema.json").read_text(encoding="utf-8")
    )
    common = json.loads((contracts / "common.schema.json").read_text(encoding="utf-8"))
    evidence = json.loads(
        (contracts / "decision-log" / "evidence-reference.schema.json").read_text(encoding="utf-8")
    )
    registry = Registry().with_resources(
        (document["$id"], Resource.from_contents(document)) for document in (common, evidence)
    )
    validator = Draft202012Validator(schema, registry=registry)
    releases: dict[tuple[str, int], dict[str, Any]] = {}
    for path in sorted(Path(config_dir).glob("*.yaml")):
        try:
            data = load_yaml(path)
            validator.validate(data)
            if data["readBack"]["deadlineSeconds"] <= data["handoffValiditySeconds"]:
                raise ValueError
            key = (data["id"], data["version"])
            if key in releases:
                raise ValueError
            releases[key] = data
        except (ValidationError, ValueError, TypeError, KeyError):
            raise ValueError("Invalid or duplicate decision type configuration") from None
    return releases
