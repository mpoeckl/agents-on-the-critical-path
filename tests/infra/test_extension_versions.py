"""Tests for the extension version command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "scripts/azure-ops.sh"
INDEX = {
    "k8s-configuration": [
        {"metadata": {"version": "2.2.0"}, "sha256Digest": "a" * 64},
        {"metadata": {"version": "2.10.1"}, "sha256Digest": "b" * 64},
        {"metadata": {"version": "1.7.0"}, "sha256Digest": "c" * 64},
    ],
    "containerapp": [
        {"metadata": {"version": version}, "sha256Digest": f"{number:064x}"}
        for number, version in enumerate(
            (
                "1.3.0b4",
                "1.2.0",
                "1.3.0",
                "1.10.0",
                "1.3.0b5",
                "1.3.0b3",
                "1.3.0b6",
                "1.3.0b2",
                "1.3.0b1",
            )
        )
    ],
}


def _environment(tmp_path: Path) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
printf '%s\\n' "$AZ_INDEX"
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_INDEX": json.dumps(INDEX),
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DISPATCHER), command],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_lists_newest_versions_with_digests(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("/azure extension-versions k8s-configuration unknown-extension", env)
    assert result.returncode == 0, result.stdout
    newest = f"| k8s-configuration | 2.10.1 | sha256:{'b' * 64} |"
    older = f"| k8s-configuration | 2.2.0 | sha256:{'a' * 64} |"
    assert newest in result.stdout
    assert older in result.stdout
    assert result.stdout.index(newest) < result.stdout.index(older)
    assert "| unknown-extension | not found | none |" in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8").splitlines()
    assert arguments == ["extension list-available --show-details -o json --only-show-errors"]


def test_sorts_prereleases_by_numeric_suffix_before_final_release(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("/azure extension-versions containerapp", env)
    assert result.returncode == 0, result.stdout
    expected_order = ("1.10.0", "1.3.0", "1.3.0b6", "1.3.0b5", "1.3.0b4")
    positions = [result.stdout.index(f"| containerapp | {version} |") for version in expected_order]
    assert positions == sorted(positions)
    assert "1.3.0b3" not in result.stdout
    assert "1.2.0" not in result.stdout


@pytest.mark.parametrize("name", ["Bad_Name", "$(id)", "-x"])
def test_refuses_invalid_names(tmp_path: Path, name: str) -> None:
    env = _environment(tmp_path)
    result = _run(f"/azure extension-versions {name}", env)
    assert result.returncode != 0
    assert not Path(env["AZ_LOG"]).exists()


CLUSTER_TYPES = ["connectedCluster", "managedCluster"]
TYPES = {
    "value": [
        {"properties": {"version": "1.26.6", "supportedClusterTypes": CLUSTER_TYPES}},
        {"properties": {"version": "1.9.10", "supportedClusterTypes": ["connectedCluster"]}},
        {"properties": {"version": "1.26.12", "supportedClusterTypes": ["connectedCluster"]}},
        {"properties": {}},
    ]
}


def _type_environment(tmp_path: Path, location: str | None = "swedencentral") -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
case "$1" in
  rest)
    case "$*" in
      *extensionTypes/microsoft.flux/versions*) printf '%s\\n' "$AZ_TYPES" ;;
      *) echo "ERROR: (ResourceNotFound) not found" >&2; exit 1 ;;
    esac
    ;;
  *) printf '%s\\n' "$AZ_INDEX" ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = {
        **os.environ,
        "AZ_INDEX": json.dumps(INDEX),
        "AZ_TYPES": json.dumps(TYPES),
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    env.pop("AZURE_LOCATION", None)
    if location is not None:
        env["AZURE_LOCATION"] = location
    return env


def test_lists_cluster_extension_type_versions_in_the_region(tmp_path: Path) -> None:
    env = _type_environment(tmp_path)
    command = "/azure extension-versions microsoft.flux microsoft.unknown k8s-configuration"
    result = _run(command, env)
    assert result.returncode == 0, result.stdout
    assert f"| k8s-configuration | 2.10.1 | sha256:{'b' * 64} |" in result.stdout
    header = "| Cluster extension type | Version on the stable train | Cluster types |"
    assert header in result.stdout
    expected = (
        "| microsoft.flux | 1.26.12 | connectedCluster |",
        "| microsoft.flux | 1.26.6 | connectedCluster, managedCluster |",
        "| microsoft.flux | 1.9.10 | connectedCluster |",
    )
    positions = [result.stdout.index(row) for row in expected]
    assert positions == sorted(positions)
    assert "| microsoft.unknown | not found | none |" in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    url = (
        "/locations/swedencentral/extensionTypes/microsoft.flux/versions"
        "?api-version=2024-11-01-preview&releaseTrain=stable"
    )
    assert url in arguments
    provider = "/subscriptions/{subscriptionId}/providers/Microsoft.KubernetesConfiguration/"
    assert provider in arguments


def test_cluster_extension_types_need_the_region(tmp_path: Path) -> None:
    env = _type_environment(tmp_path, location=None)
    result = _run("/azure extension-versions microsoft.flux", env)
    assert result.returncode != 0
    assert "AZURE_LOCATION" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()
