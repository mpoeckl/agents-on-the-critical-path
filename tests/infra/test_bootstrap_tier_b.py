"""Tests of the one-time setup of the Tier B prerequisites."""

# ruff: noqa: S603, S607

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/bootstrap-tier-b.sh"
AZURE_LOCAL_OBJECT_ID = "11111111-2222-4333-8444-555555555555"
RUNTIME_OBJECT_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"
PROVIDERS = (
    "Microsoft.HybridCompute",
    "Microsoft.GuestConfiguration",
    "Microsoft.HybridConnectivity",
    "Microsoft.AzureStackHCI",
    "Microsoft.Kubernetes",
    "Microsoft.KubernetesConfiguration",
    "Microsoft.ExtendedLocation",
    "Microsoft.ResourceConnector",
    "Microsoft.HybridContainerService",
    "Microsoft.Attestation",
    "Microsoft.Storage",
    "Microsoft.Insights",
    "Microsoft.EdgeMarketplace",
    "Microsoft.KubernetesRuntime",
)


def _environment(tmp_path: Path, *, runtime_missing: bool = False) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
case "$1 $2" in
  "ad sp")
    case "$*" in
      *1412d89f-b8a8-4111-b4fd-e82905cbd85d*) printf '%s\\n' "$AZ_LOCAL_ID" ;;
      *087fca6e-4606-4d41-b3f6-5ebdf75b8b4c*) printf '%s\\n' "$AZ_RUNTIME_ID" ;;
    esac
    ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_LOCAL_ID": AZURE_LOCAL_OBJECT_ID,
        "AZ_RUNTIME_ID": "" if runtime_missing else RUNTIME_OBJECT_ID,
        "BOOTSTRAP_RETRY_SECONDS": "0",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_registers_the_provider_and_stores_both_object_ids(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run(env, "--subscription", "sub", "--resource-group", "rg-test")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = (tmp_path / "az.log").read_text(encoding="utf-8").splitlines()
    assert "account set --subscription sub" in calls
    for namespace in PROVIDERS:
        assert f"provider register --namespace {namespace} --wait --output none" in calls
    update = next(call for call in calls if call.startswith("group update"))
    assert "--name rg-test" in update
    assert f"tags.cpAzureLocalProviderObjectId={AZURE_LOCAL_OBJECT_ID}" in update
    assert f"tags.cpKubernetesRuntimeObjectId={RUNTIME_OBJECT_ID}" in update


def test_stops_without_tags_when_a_service_principal_is_missing(tmp_path: Path) -> None:
    env = _environment(tmp_path, runtime_missing=True)
    result = _run(env, "--subscription", "sub")
    assert result.returncode != 0
    assert "087fca6e-4606-4d41-b3f6-5ebdf75b8b4c was not found" in result.stderr
    calls = (tmp_path / "az.log").read_text(encoding="utf-8")
    assert "group update" not in calls


def test_requires_the_subscription_before_any_azure_call(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run(env)
    assert result.returncode == 1
    assert "--subscription is required" in result.stdout
    assert not (tmp_path / "az.log").exists()
