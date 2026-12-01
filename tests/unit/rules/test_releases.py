from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import yaml
from critical_path.rules.releases import latest, load_rule_sets

RELEASE = {
    "id": "hello-limits",
    "version": "1.2.0",
    "appliesTo": "new-proposals",
    "owner": "HelloOwner",
    "safetyRelevant": False,
    "contract": {
        "inputs": [{"name": "effortHours", "acceptedSources": ["sample-record"], "required": True}],
        "method": "Compare effort with the configured limit.",
        "owner": "HelloOwner",
        "output": "Feasibility",
        "unit": "h",
        "whenMissing": "not-assessed",
        "whenStale": "not-assessed",
        "whenContradictory": "not-assessed",
        "goldenTests": "hello-limits-cases",
    },
    "rules": [{"id": "within-limit", "mandatory": True}],
    "parameters": {"maxAgeSeconds": {"sample-record": 2592000}},
}
ROOT = Path(__file__).resolve().parents[3]


def _write_release(directory: Path, data: dict[str, Any]) -> Path:
    path = directory / f"{data['id']}-{data['version']}.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_load_rule_set_and_select_highest_semver(tmp_path: Path) -> None:
    _write_release(tmp_path, RELEASE)
    newer = deepcopy(RELEASE)
    newer["version"] = "1.10.0"
    _write_release(tmp_path, newer)

    releases = load_rule_sets(tmp_path)

    assert releases[("hello-limits", "1.2.0")].contract.inputs[0].accepted_sources == (
        "sample-record",
    )
    assert latest(releases, "hello-limits").version == "1.10.0"


def test_repository_rule_set_loads_with_released_decision_type() -> None:
    from critical_path.decisions.config import load_decision_types

    decision_types = load_decision_types(ROOT / "config" / "decision-types", ROOT / "contracts")
    releases = load_rule_sets(ROOT / "config" / "rule-sets")

    assert ("hello-decision", 1) in decision_types
    assert latest(releases, "hello-limits").version == "1.2.0"


@pytest.mark.parametrize(
    "mutation",
    [
        lambda value: value.update(unexpected=True),
        lambda value: value.update(appliesTo="all-decisions"),
        lambda value: value.update(version="1.02.0"),
        lambda value: value["contract"].update(unexpected=True),
        lambda value: value["contract"]["inputs"][0].update(acceptedSources=[]),
        lambda value: value["contract"]["inputs"][0].update(required="yes"),
        lambda value: value["rules"][0].update(extra=True),
        lambda value: value.update(parameters=[]),
    ],
)
def test_invalid_rule_set_releases_are_refused(tmp_path: Path, mutation: Any) -> None:
    invalid = deepcopy(RELEASE)
    mutation(invalid)
    _write_release(tmp_path, invalid)

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        load_rule_sets(tmp_path)


def test_duplicate_yaml_keys_are_refused(tmp_path: Path) -> None:
    (tmp_path / "hello-limits-1.2.0.yaml").write_text(
        yaml.safe_dump(RELEASE) + "version: 1.3.0\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        load_rule_sets(tmp_path)


def test_duplicate_releases_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release_path = _write_release(tmp_path, RELEASE)
    duplicate_path = tmp_path / "unused.yaml"
    original_read = Path.read_text
    monkeypatch.setattr(
        Path,
        "glob",
        lambda self, pattern: iter([release_path, release_path]) if self == tmp_path else [],
    )
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda self, *args, **kwargs: (
            original_read(release_path, *args, **kwargs)
            if self in {release_path, duplicate_path}
            else original_read(self, *args, **kwargs)
        ),
    )

    with pytest.raises(ValueError, match="Invalid or duplicate"):
        load_rule_sets(tmp_path)


def test_latest_requires_a_released_identifier() -> None:
    with pytest.raises(ValueError, match="not found"):
        latest({}, "hello-limits")
