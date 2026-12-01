from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.agents.definitions import (
    active,
    load_workflow_definitions,
    reference,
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
DECISION_TYPES = {("hello-decision", 1): {}}
RULE_SETS = {("hello-limits", "1.2.0"): {}}
TOOLS = {"get_reference_record", "list_hello_options"}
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
    )


def test_load_active_workflow_and_version_reference(tmp_path: Path) -> None:
    _write_definition(tmp_path, DEFINITION)

    definitions = _load(tmp_path)
    definition = active(definitions, DEFINITION["trigger"])

    assert definition is not None
    assert definition.workflow == "hello-request"
    assert definition.version == 1
    assert reference(definition) == "hello-request@1"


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
    )

    definition = active(definitions, DEFINITION["trigger"])
    assert definition is not None
    assert reference(definition) == "hello-request@1"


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
