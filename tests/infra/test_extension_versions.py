"""Tests for the extension version command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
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
        [
            "bash",
            str(COMMAND_DIRECTORY / f"{shlex.split(command)[1]}.sh"),
            *shlex.split(command)[2:],
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_lists_newest_versions_with_digests(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh extension-versions k8s-configuration unknown-extension", env)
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
    result = _run("./deploy.sh extension-versions containerapp", env)
    assert result.returncode == 0, result.stdout
    expected_order = ("1.10.0", "1.3.0", "1.3.0b6", "1.3.0b5", "1.3.0b4")
    positions = [result.stdout.index(f"| containerapp | {version} |") for version in expected_order]
    assert positions == sorted(positions)
    assert "1.3.0b3" not in result.stdout
    assert "1.2.0" not in result.stdout


@pytest.mark.parametrize("name", ["Bad_Name", "$(id)", "-x"])
def test_refuses_invalid_names(tmp_path: Path, name: str) -> None:
    env = _environment(tmp_path)
    result = _run(f"./deploy.sh extension-versions {name}", env)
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
LEGACY_TYPES = {
    "versions": [
        {"releaseTrain": "Stable", "versions": ["3.1.29", "3.1.30"]},
        {"releaseTrain": "Preview", "versions": ["3.1.40"]},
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
      *microsoft.flux/versions?api-version=2024-11-01-preview*) printf '%s\\n' "$AZ_TYPES" ;;
      *microsoft.legacy/versions?api-version=2022-01-15-preview*) printf '%s\\n' "$AZ_LEGACY" ;;
      *microsoft.empty/versions*) printf '{"value": []}\\n' ;;
      *) echo "ERROR: (InvalidResourceType) The resource type could not be found." >&2; exit 1 ;;
    esac
    ;;
  provider) printf 'locations/extensionTypes\\t2024-11-01-preview, 2023-05-01-preview\\n' ;;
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
        "AZ_LEGACY": json.dumps(LEGACY_TYPES),
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    env.pop("AZURE_LOCATION", None)
    if location is not None:
        env["AZURE_LOCATION"] = location
    return env


def test_lists_cluster_extension_type_versions_in_the_region(tmp_path: Path) -> None:
    env = _type_environment(tmp_path)
    command = "./deploy.sh extension-versions microsoft.flux microsoft.empty k8s-configuration"
    result = _run(command, env)
    assert result.returncode == 0, result.stdout
    assert f"| k8s-configuration | 2.10.1 | sha256:{'b' * 64} |" in result.stdout
    header = (
        "| Cluster extension type | Version on the stable train | Cluster types | API version |"
    )
    assert header in result.stdout
    api = "2024-11-01-preview"
    expected = (
        f"| microsoft.flux | 1.26.12 | connectedCluster | {api} |",
        f"| microsoft.flux | 1.26.6 | connectedCluster, managedCluster | {api} |",
        f"| microsoft.flux | 1.9.10 | connectedCluster | {api} |",
    )
    positions = [result.stdout.index(row) for row in expected]
    assert positions == sorted(positions)
    assert "| microsoft.empty | not found | none | none |" in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    url = (
        "/locations/swedencentral/extensionTypes/microsoft.flux/versions"
        "?api-version=2024-11-01-preview&releaseTrain=stable"
    )
    assert url in arguments
    provider = "/subscriptions/{subscriptionId}/providers/Microsoft.KubernetesConfiguration/"
    assert provider in arguments
    assert "microsoft.flux/versions?api-version=2023-05-01-preview" not in arguments
    provider_row = "| locations/extensionTypes | 2024-11-01-preview, 2023-05-01-preview |"
    assert provider_row in result.stdout
    assert "provider show --namespace Microsoft.KubernetesConfiguration" in arguments


def test_falls_back_to_older_answers_and_reports_errors(tmp_path: Path) -> None:
    env = _type_environment(tmp_path)
    result = _run("./deploy.sh extension-versions microsoft.legacy microsoft.unknown", env)
    assert result.returncode == 0, result.stdout
    newest = "| microsoft.legacy | 3.1.30 | unknown | 2022-01-15-preview |"
    older = "| microsoft.legacy | 3.1.29 | unknown | 2022-01-15-preview |"
    assert newest in result.stdout
    assert older in result.stdout
    assert result.stdout.index(newest) < result.stdout.index(older)
    assert "3.1.40" not in result.stdout
    error = "ERROR: (InvalidResourceType) The resource type could not be found."
    for api in ("2024-11-01-preview", "2023-05-01-preview", "2022-01-15-preview"):
        row = f"| microsoft.unknown | error | {error}  | {api} |"
        assert row in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    assert "microsoft.legacy/versions?api-version=2022-01-15-preview -o json" in arguments


def test_cluster_extension_types_need_the_region(tmp_path: Path) -> None:
    env = _type_environment(tmp_path, location=None)
    result = _run("./deploy.sh extension-versions microsoft.flux", env)
    assert result.returncode != 0
    assert "AZURE_LOCATION" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()


SITE_EXTENSIONS = {
    "value": [
        {
            "name": "flux",
            "properties": {
                "extensionType": "microsoft.flux",
                "version": "1.26.6",
                "currentVersion": "1.26.6",
                "autoUpgradeMinorVersion": False,
                "provisioningState": "Succeeded",
            },
        },
        {
            "name": "azuremonitor-containers",
            "properties": {
                "extensionType": "microsoft.azuremonitor.containers",
                "currentVersion": "3.2.1",
                "autoUpgradeMinorVersion": True,
                "provisioningState": "Succeeded",
            },
        },
    ]
}


def _site_environment(tmp_path: Path, cluster: str = "arc-cp-r0b1a2e") -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
case "$1 $2" in
  "resource list") printf '%s\\n' "$AZ_CLUSTER" ;;
  "rest --method") printf '%s\\n' "$AZ_EXTENSIONS" ;;
  *) echo "unexpected" >&2; exit 1 ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    cluster_id = ""
    if cluster:
        cluster_id = (
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg"
            f"/providers/Microsoft.Kubernetes/connectedClusters/{cluster}"
        )
    return {
        **os.environ,
        "AZ_CLUSTER": cluster_id,
        "AZ_EXTENSIONS": json.dumps(SITE_EXTENSIONS),
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "AZURE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def test_lists_the_extensions_installed_on_a_site(tmp_path: Path) -> None:
    env = _site_environment(tmp_path)
    result = _run("./deploy.sh extension-versions --site r0b1a2e", env)
    assert result.returncode == 0, result.stdout
    assert "| flux | microsoft.flux | 1.26.6 | 1.26.6 | false | Succeeded |" in result.stdout
    monitor = (
        "| azuremonitor-containers | microsoft.azuremonitor.containers | none | 3.2.1 | true |"
    )
    assert monitor in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    assert "--query [?tags.run=='r0b1a2e'].id | [0]" in arguments
    assert "--tag" not in arguments
    url = "connectedClusters/arc-cp-r0b1a2e/providers/Microsoft.KubernetesConfiguration/extensions"
    assert url in arguments
    assert "00000000-0000-0000-0000-000000000000" not in result.stdout


def test_site_listing_needs_an_existing_cluster(tmp_path: Path) -> None:
    env = _site_environment(tmp_path, cluster="")
    result = _run("./deploy.sh extension-versions --site r0b1a2e", env)
    assert result.returncode != 0
    assert "No connected cluster of run r0b1a2e." in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    assert not any(line.startswith("rest ") for line in arguments.splitlines())


@pytest.mark.parametrize("command", ["--site", "--site R0B1A2E", "--site r0b1a2e extra"])
def test_site_listing_refuses_wrong_arguments(tmp_path: Path, command: str) -> None:
    env = _site_environment(tmp_path)
    result = _run(f"./deploy.sh extension-versions {command}", env)
    assert result.returncode != 0
    assert "Usage: ./deploy.sh extension-versions --site <run>" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()
