"""Tests for the Tier B Kubernetes upgrade command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/tier-b-k8s-upgrade.sh"
CANARY = "private-error-message-canary"


def _environment(
    tmp_path: Path, *, mode: str = "success", offered: str = "1.34.2"
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
def opt(name):
    return args[args.index(name) + 1]
def emit(value):
    print(json.dumps(value))
started = Path(os.environ["STARTED"])
mode = os.environ["MODE"]
target = started.read_text() if started.exists() else None
if args[:2] == ["extension", "show"]:
    print({"aksarc": "1.5.117", "connectedk8s": "1.11.6",
           "k8s-configuration": "2.3.0", "k8s-extension": "1.9.5",
           "connectedmachine": "3.1.0"}[opt("--name")])
elif args[:3] == ["stack", "group", "show"]:
    print("Failed" if mode == "stack-failed" else "Succeeded")
elif args[:2] == ["connectedk8s", "show"]:
    if mode == "missing":
        print(os.environ["CANARY"], file=sys.stderr)
        sys.exit(1)
    if "--query" in args:
        print("Disconnected" if mode == "disconnected" else "Connected")
    else:
        emit({"connectivityStatus": "Connected"})
elif args[:2] == ["aksarc", "show"]:
    if mode == "cluster-read-failed":
        print("ERROR: (ClusterUnavailable) " + os.environ["CANARY"], file=sys.stderr)
        sys.exit(1)
    if mode == "cluster-malformed":
        print(os.environ["CANARY"])
        sys.exit(0)
    poll = Path(os.environ["STARTED"] + ".poll")
    if target and mode == "poll" and not poll.exists():
        state = "Upgrading"
        poll.touch()
    else:
        state = "Failed" if target and mode == "failed" else "Succeeded"
    version = target if target and mode not in ("failed", "control-mismatch") else "1.33.5"
    if mode == "invalid-current":
        version = "1.33.5 bad"
    cluster = {"kubernetesVersion": version, "provisioningState": state,
        "error": {"code": "UpgradeFailed", "message": os.environ["CANARY"]}}
    emit({"properties": cluster} if mode == "nested" else cluster)
elif args[:3] == ["aksarc", "nodepool", "list"]:
    if mode == "pool-read-failed":
        print("ERROR: (PoolUnavailable) " + os.environ["CANARY"], file=sys.stderr)
        sys.exit(1)
    if mode == "pool-malformed":
        print(os.environ["CANARY"])
        sys.exit(0)
    version = target if target and mode not in ("failed", "pool-mismatch") else "1.33.5"
    if mode == "invalid-pool":
        version = "1.33.5 bad"
    if mode == "invalid-pool-boolean":
        version = False
    pools = [{"name": "system", "kubernetesVersion": version,
        "provisioningState": "Failed" if target and mode in ("failed", "pool-failed")
            else "Succeeded",
        "error": {"code": "PoolFailed", "message": os.environ["CANARY"]}},
        {"name": "user", "provisioningState": "Succeeded"}]
    if mode == "nested":
        pools = [{"name": pool["name"],
                  "properties": {k: v for k, v in pool.items() if k != "name"}}
                 for pool in pools]
    emit({"value": pools} if mode == "pool-wrapper" else pools)
elif args[:2] == ["aksarc", "get-upgrades"]:
    emit({"controlPlaneProfile": {"upgrades": [
        {"kubernetesVersion": value} for value in os.environ["OFFERED"].split(",") if value]}})
elif args[:2] == ["aksarc", "upgrade"]:
    if mode == "start-failed":
        print(os.environ["CANARY"], file=sys.stderr)
        sys.exit(1)
    started.write_text(opt("--kubernetes-version"))
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    emit([{"name": "platform", "complianceState": "NonCompliant",
        "errorMessage": os.environ["CANARY"], "statuses": [{
            "kind": "Kustomization", "namespace": "flux-system", "name": "platform",
            "complianceState": "NonCompliant", "statusConditions": [{
                "type": "Ready", "status": "False", "reason": "Failed",
                "message": os.environ["CANARY"]}]}]}])
else:
    print(os.environ["CANARY"], file=sys.stderr)
    sys.exit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "STARTED": str(tmp_path / "started"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "PLATFORM_RESOURCE_GROUP": "rg-test",
        "SITE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "MODE": mode,
        "OFFERED": offered,
        "CANARY": CANARY,
    }


def _run(env: dict[str, str], arguments: str = "r1a2b3c") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(COMMAND), *arguments.split()],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _calls(env: dict[str, str]) -> list[list[str]]:
    path = Path(env["AZ_LOG"])
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


@pytest.mark.parametrize(
    ("offered", "override", "target"),
    [
        ("1.34.10,1.33.12,1.34.2,1.35.1", "", "1.34.2"),
        ("1.33.7,1.33.12,1.33.9", "", "1.33.12"),
        ("", "", ""),
        ("1.33.4,1.35.1", "", ""),
        ("1.34.2,1.34.9", "1.34.9", "1.34.9"),
    ],
)
def test_target_selection(tmp_path: Path, offered: str, override: str, target: str) -> None:
    env = _environment(tmp_path, offered=offered)
    result = _run(env, f"r1a2b3c {override}")
    assert result.returncode == 0, result.stdout + result.stderr
    upgrades = [call for call in _calls(env) if call[:2] == ["aksarc", "upgrade"]]
    if target:
        assert len(upgrades) == 1
        assert upgrades[0][upgrades[0].index("--kubernetes-version") + 1] == target
        assert "--no-wait" in upgrades[0] and "--yes" in upgrades[0]
        assert f"Upgrade target: {target}" in result.stdout
        assert "Arc connection: Connected" in result.stdout
        assert "| Node pool system |" in result.stdout
        assert "| Node pool user |" in result.stdout
        assert f"| Node pool user | {target} (inherited) | Succeeded |" in result.stdout
        assert "| platform | NonCompliant |" in result.stdout
    else:
        assert not upgrades
        assert "No upgrade is offered for the cluster." in result.stdout


@pytest.mark.parametrize(
    ("mode", "offered", "arguments"),
    [
        ("success", "1.34.2", "r1a2b3c 1.34.3"),
        ("success", "1.34.2", "r1a2b3c bad"),
        ("success", "1.34.2,malformed", "r1a2b3c"),
        ("invalid-current", "1.34.2", "r1a2b3c"),
        ("stack-failed", "1.34.2", "r1a2b3c"),
        ("missing", "1.34.2", "r1a2b3c"),
    ],
)
def test_preconditions_stop_before_upgrade(
    tmp_path: Path, mode: str, offered: str, arguments: str
) -> None:
    env = _environment(tmp_path, mode=mode, offered=offered)
    result = _run(env, arguments)
    assert result.returncode != 0
    assert not any(call[:2] == ["aksarc", "upgrade"] for call in _calls(env))
    assert CANARY not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("mode", "message", "code"),
    [
        ("cluster-read-failed", "cluster read failed", "ClusterUnavailable"),
        ("cluster-malformed", "cluster read failed", ""),
        ("invalid-current", "control plane version invalid", ""),
        ("pool-read-failed", "node pool read failed", "PoolUnavailable"),
        ("pool-malformed", "node pool read failed", ""),
        ("invalid-pool", "node pool version invalid", ""),
        ("invalid-pool-boolean", "node pool version invalid", ""),
    ],
)
def test_read_failures_are_content_free(tmp_path: Path, mode: str, message: str, code: str) -> None:
    env = _environment(tmp_path, mode=mode)
    result = _run(env)
    assert result.returncode != 0
    assert message in result.stdout
    if code:
        assert f"{message}: {code}" in result.stdout
    assert CANARY not in result.stdout + result.stderr
    assert not any(call[:2] == ["aksarc", "upgrade"] for call in _calls(env))


@pytest.mark.parametrize("mode", ["pool-wrapper", "nested"])
def test_alternate_response_shapes(tmp_path: Path, mode: str) -> None:
    result = _run(_environment(tmp_path, mode=mode))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Node pool user | 1.34.2 (inherited) | Succeeded |" in result.stdout


@pytest.mark.parametrize(
    "mode",
    ["failed", "pool-failed", "control-mismatch", "pool-mismatch", "disconnected", "start-failed"],
)
def test_failure_is_safe(tmp_path: Path, mode: str) -> None:
    env = _environment(tmp_path, mode=mode)
    result = _run(env)
    assert result.returncode != 0
    assert CANARY not in result.stdout + result.stderr
    assert "Arc connection:" in result.stdout
    if mode == "failed":
        assert "UpgradeFailed" in result.stdout
        assert "PoolFailed" in result.stdout


def test_azure_calls_stay_in_site_resource_group(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    for call in calls:
        if call[:2] == ["extension", "show"]:
            continue
        assert "--resource-group" in call
        assert call[call.index("--resource-group") + 1] == "rg-test"
        assert call[:2] in (
            ["stack", "group"],
            ["connectedk8s", "show"],
            ["connectedk8s", "proxy"],
            ["aksarc", "show"],
            ["aksarc", "nodepool"],
            ["aksarc", "get-upgrades"],
            ["aksarc", "upgrade"],
            ["k8s-configuration", "flux"],
        )
        if call[:2] == ["stack", "group"]:
            assert call[2] == "show"
        if call[:2] == ["aksarc", "nodepool"]:
            assert call[2] == "list"
        if call[:2] == ["k8s-configuration", "flux"]:
            assert call[2] == "list"
    assert sum(call[:2] == ["aksarc", "upgrade"] for call in calls) == 1


def test_upgrade_accepts_separate_site_resource_group(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env.update(SITE_RESOURCE_GROUP="site-rg", PLATFORM_RESOURCE_GROUP="platform-rg")
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    for call in _calls(env):
        if "--resource-group" in call:
            assert call[call.index("--resource-group") + 1] == "site-rg"


def test_waits_until_provisioning_finishes(tmp_path: Path) -> None:
    env = _environment(tmp_path, mode="poll")
    env["CP_WAIT_INTERVAL"] = "1"
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(env["STARTED"] + ".poll").exists()
