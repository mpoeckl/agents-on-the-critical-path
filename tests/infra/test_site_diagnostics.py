"""Tests for the read-only site diagnostics command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "scripts/azure-ops.sh"

READY_FAILURE = {"type": "Ready", "reason": "VerificationError", "message": "secret-canary"}
CONFIGURATIONS = [
    {
        "name": "platform",
        "complianceState": "Compliant",
        "statuses": [{"complianceState": "Compliant"}, {"complianceState": "Compliant"}],
    },
    {
        "name": "release-release-check",
        "complianceState": "Non-Compliant",
        "statuses": [
            {
                "kind": "OCIRepository",
                "complianceState": "Non-Compliant",
                "statusConditions": [READY_FAILURE],
            },
        ],
    },
]


def _environment(
    tmp_path: Path,
    *,
    stack: str = "Succeeded",
    cluster: str = "Offline",
) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    query = args[args.index("--query") + 1]
    if os.environ["AZ_STACK"] == "missing":
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
    if query == "provisioningState":
        print(os.environ["AZ_STACK"])
    elif query == "tags.createdAt":
        print("2026-12-05T00:00:00Z")
    elif query.startswith("outputs."):
        key = query.removeprefix("outputs.").removesuffix(".value")
        values = {
            "identityMode": "workload-identity",
            "oidcIssuerUrl": "https://issuer.example",
            "clusterName": "arc-cp-r0b1a2e",
            "nodeName": "vm-cp-site-r0b1a2e-0",
        }
        print(json.dumps(values[key]))
elif args[:2] == ["extension", "add"] or args[:2] == ["extension", "show"]:
    print("{}")
elif args[:2] == ["connectedk8s", "show"]:
    print(os.environ["AZ_CLUSTER"])
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(os.environ["AZ_CONFIGURATIONS"])
elif args[:3] == ["vm", "boot-diagnostics", "get-boot-log"]:
    print("first-boot: joined")
else:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "AZ_STACK": stack,
        "AZ_CLUSTER": cluster,
        "AZ_CONFIGURATIONS": json.dumps(CONFIGURATIONS),
        "AZURE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DISPATCHER), command],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )


def test_reports_flux_compliance_without_messages(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("/azure site-diagnostics r0b1a2e", env)
    assert "Flux platform: Compliant (2 objects)" in result.stdout, result.stdout
    expected = (
        "Flux release-release-check: Non-Compliant (1 objects; not compliant: "
        "OCIRepository VerificationError)"
    )
    assert expected in result.stdout
    assert "Connected cluster state: Offline" in result.stdout
    assert "Failed phase" not in result.stdout
    assert "secret-canary" not in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    assert not any(
        line.startswith(("stack group create", "stack group delete", "vm run-command"))
        for line in arguments.splitlines()
    )


def test_refuses_a_missing_site(tmp_path: Path) -> None:
    result = _run("/azure site-diagnostics r0b1a2e", _environment(tmp_path, stack="missing"))
    assert result.returncode != 0
    assert "The site run does not exist." in result.stdout


@pytest.mark.parametrize("command", ["", " R0B1A2E", " r0b1a2e extra"])
def test_refuses_wrong_arguments_before_azure(tmp_path: Path, command: str) -> None:
    env = _environment(tmp_path)
    result = _run(f"/azure site-diagnostics{command}", env)
    assert result.returncode != 0
    assert not Path(env["AZ_LOG"]).exists()
