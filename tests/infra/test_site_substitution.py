"""Site values keep their types after Flux post-build substitution."""

from __future__ import annotations

import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
SOURCES = sorted(
    {
        *(
            path.parent.relative_to(ROOT).as_posix()
            for path in (ROOT / "deploy/overlays").glob("*/*/kustomization.yaml")
        ),
        *(
            f"deploy/platform/sites/{site}/{part}"
            for site in ("cloud", "azure-local")
            for part in ("infrastructure", "policies", "egress/proxy")
        ),
    }
)
VARIABLE = re.compile(r"\$\{(SITE_[A-Z0-9_]+)\}")
# Fields that must become numbers after substitution; every other field that holds a site
# value must stay a string, whatever the value.
NUMERIC = {"${SITE_EGRESS_PROXY_PORT}"}
DISABLED = "kustomize.toolkit.fluxcd.io/substitute"


def _value(name: str) -> str:
    """Return a value that YAML would read as a boolean or a number unless it is quoted."""
    if name.endswith("_KEY"):
        return "critical-path/" + name.lower().replace("_", "-")
    if name == "SITE_EGRESS_PROXY_PORT":
        return "3128"
    return "true"


def _documents(kustomize: str, source: str) -> list[str]:
    output = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(ROOT / source)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [part for part in re.split(r"^---\s*$", output, flags=re.MULTILINE) if part.strip()]


def _substitution_disabled(document: dict[str, Any]) -> bool:
    metadata = document.get("metadata") or {}
    return any(
        (metadata.get(field) or {}).get(DISABLED) == "disabled"
        for field in ("labels", "annotations")
    )


def _compare(original: Any, substituted: Any, path: str, problems: list[str]) -> None:
    if isinstance(original, dict):
        assert isinstance(substituted, dict), path
        pairs = zip(original.items(), substituted.items(), strict=True)
        for (key, value), (new_key, new_value) in pairs:
            if isinstance(key, str) and VARIABLE.search(key) and not isinstance(new_key, str):
                problems.append(f"{path}: key {key}")
            _compare(value, new_value, f"{path}.{key}", problems)
    elif isinstance(original, list):
        assert isinstance(substituted, list), path
        for index, (value, new_value) in enumerate(zip(original, substituted, strict=True)):
            _compare(value, new_value, f"{path}[{index}]", problems)
    elif isinstance(original, str) and VARIABLE.search(original):
        expected = int if original in NUMERIC else str
        if not isinstance(substituted, expected):
            problems.append(f"{path}: {original} became {type(substituted).__name__}")


@pytest.fixture(scope="module")
def kustomize() -> str:
    return require_tool("kustomize")


@pytest.mark.parametrize("source", SOURCES)
def test_site_values_keep_their_types_after_substitution(kustomize: str, source: str) -> None:
    """Flux substitutes the rendered YAML text, so a site value must sit in a quoted string."""
    problems: list[str] = []
    for text in _documents(kustomize, source):
        original = yaml.safe_load(text)
        if not isinstance(original, dict) or _substitution_disabled(original):
            continue
        substituted = yaml.safe_load(VARIABLE.sub(lambda match: _value(match[1]), text))
        name = f"{original.get('kind')}/{(original.get('metadata') or {}).get('name')}"
        _compare(original, substituted, name, problems)
    assert problems == []


def test_every_site_source_is_checked() -> None:
    assert "deploy/overlays/cloud/boundary-gateway" in SOURCES
    assert "deploy/overlays/production/decision-service" in SOURCES
    assert "deploy/platform/sites/cloud/egress/proxy" in SOURCES
