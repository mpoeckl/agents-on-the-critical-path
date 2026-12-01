from pathlib import Path

import pytest
import yaml
from critical_path.decisions.config import load_decision_types

CONFIG = Path("config/decision-types")
CONTRACTS = Path("contracts")


def test_load_hello_and_retention() -> None:
    config = load_decision_types(CONFIG, CONTRACTS)[("hello-decision", 1)]
    assert config["deadlineSeconds"] == 86400
    assert config["readBack"]["deadlineSeconds"] == 7200
    assert config["retention"] == {"rule": "hello-records", "days": 365}


@pytest.mark.parametrize("kind", ["invalid", "duplicate", "deadline", "retention", "duplicate-key"])
def test_invalid_or_duplicate_configuration_is_refused(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_glob = Path.glob
    original_read = Path.read_text
    original = yaml.safe_load(original_read(CONFIG / "hello-decision.yaml"))
    if kind == "invalid":
        del original["approverMapping"]
    elif kind == "deadline":
        original["readBack"]["deadlineSeconds"] = original["handoffValiditySeconds"]
    elif kind == "retention":
        original["retention"]["kinds"] = {"unknown-kind": 10}
    changed = yaml.safe_dump(original)
    if kind == "duplicate-key":
        changed += "version: 2\n"
    paths = [CONFIG / "hello-decision.yaml"]
    if kind == "duplicate":
        paths.append(CONFIG / "another.yaml")

    def glob(self: Path, pattern: str):  # type: ignore[no-untyped-def]
        return iter(paths) if self == CONFIG else original_glob(self, pattern)

    def read(self: Path, *args: object, **kwargs: object) -> str:
        if self in paths:
            return changed
        return original_read(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "glob", glob)
    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(ValueError, match="Invalid or duplicate"):
        load_decision_types(CONFIG, CONTRACTS)


def test_multiple_released_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    original = (CONFIG / "hello-decision.yaml").read_text()
    paths = [CONFIG / "hello-decision.yaml", CONFIG / "v2.yaml"]
    original_read = Path.read_text
    monkeypatch.setattr(Path, "glob", lambda self, pattern: iter(paths))

    def read(self: Path, *args: object, **kwargs: object) -> str:
        if self == paths[1]:
            return original.replace("version: 1", "version: 2", 1)
        return original_read(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read)
    assert set(load_decision_types(CONFIG, CONTRACTS)) == {
        ("hello-decision", 1),
        ("hello-decision", 2),
    }


def test_evidence_retention_override_resolves_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    original_read = Path.read_text
    path = CONFIG / "hello-decision.yaml"
    text = original_read(path) + "  kinds:\n    tool-result: 30\n"

    def read(self: Path, *args: object, **kwargs: object) -> str:
        if self == path:
            return text
        return original_read(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", read)
    loaded = load_decision_types(CONFIG, CONTRACTS)
    assert loaded[("hello-decision", 1)]["retention"]["kinds"] == {"tool-result": 30}
