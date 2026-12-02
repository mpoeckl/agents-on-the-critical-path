"""Offline checks for the unit configuration under sections 13.2 and 13.4."""

import os
import subprocess  # noqa: S404
from pathlib import Path

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = {
    "agents": "agents",
    "agents-prompts": "agents/prompts",
    "decision-types": "decision-types",
    "exchange": "exchange",
    "models": "models",
    "models-profiles": "models/profiles",
    "release-contracts": "release-contracts",
    "rule-sets": "rule-sets",
    "tools": "tools",
    "workflows": "workflows",
}


@pytest.mark.parametrize(("name", "folder"), COMPONENTS.items())
def test_configuration_component(name: str, folder: str, tmp_path: Path) -> None:
    kustomize = require_tool("kustomize")
    component = ROOT / "deploy/base/config" / name
    (tmp_path / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "apiVersion": "kustomize.config.k8s.io/v1beta1",
                "kind": "Kustomization",
                "components": [os.path.relpath(component, tmp_path)],
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    config_map = yaml.safe_load(result.stdout)
    assert config_map["metadata"]["name"].startswith(f"config-{name}-")
    assert config_map["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == (
        "disabled"
    )
    files = (ROOT / "config" / folder).iterdir()
    assert config_map["data"] == {
        file.name: file.read_text(encoding="utf-8") for file in files if file.is_file()
    }
