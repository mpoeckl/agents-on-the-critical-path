"""Tests for the read-only site diagnostics command of the Azure operations dispatcher."""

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
import shlex
import sys
from pathlib import Path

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
    if os.environ["AZ_CLUSTER"] == "missing":
        raise SystemExit(3)
    if args[args.index("--query") + 1] == "id" and os.environ.get("AZ_CLUSTER_ID"):
        print(os.environ["AZ_CLUSTER_ID"])
    else:
        print(os.environ["AZ_CLUSTER"])
elif args[:3] == ["rest", "--method", "get"]:
    url = args[args.index("--url") + 1]
    if "/extensions/azuremonitor-containers?" in url:
        print(os.environ.get("AZ_MONITOR_EXTENSION", "{}"))
    elif "/dataCollectionRuleAssociations?" in url:
        print(os.environ.get("AZ_ASSOCIATIONS", "{}"))
    else:
        print("{}")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(os.environ["AZ_CONFIGURATIONS"])
elif args[:3] == ["vm", "boot-diagnostics", "get-boot-log"]:
    print("first-boot: joined")
elif args[:2] == ["vm", "list"]:
    print(os.environ.get("AZ_VMS", "[]"))
elif args[:2] == ["resource", "list"]:
    print("[]")
elif args[:3] == ["vm", "run-command", "show"]:
    state_path = Path(os.environ["AZ_RUN_COMMAND_STATE"])
    if not state_path.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    command = json.loads(state_path.read_text())
    print(json.dumps({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": "Succeeded", "exitCode": 0,
            "output": command["output"], "error": "",
        }},
    }))
elif args[:3] == ["vm", "run-command", "create"]:
    Path(os.environ["AZ_RUN_COMMAND_STATE"]).write_text(json.dumps({
        "hash": args[args.index("--tags") + 1].split("=", 1)[1],
        "output": "boot\\tregistry-https\\ttimeout\\n",
    }))
elif args[:3] == ["vm", "run-command", "delete"]:
    Path(os.environ["AZ_RUN_COMMAND_STATE"]).unlink(missing_ok=True)
else:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "AZ_RUN_COMMAND_STATE": str(tmp_path / "run-command.json"),
        "AZ_STACK": stack,
        "AZ_CLUSTER": cluster,
        "AZ_CONFIGURATIONS": json.dumps(CONFIGURATIONS),
        "AZURE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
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
        timeout=60,
    )


def test_reports_flux_compliance_without_messages(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh site-diagnostics r0b1a2e", env)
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


def test_reports_the_monitoring_extension_without_values_or_messages(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["AZ_CLUSTER_ID"] = (
        "/subscriptions/sub/resourceGroups/rg/providers/"
        "Microsoft.Kubernetes/connectedClusters/arc-cp-r0b1a2e"
    )
    env["AZ_MONITOR_EXTENSION"] = json.dumps(
        {
            "properties": {
                "provisioningState": "Succeeded",
                "currentVersion": "3.9.1",
                "configurationSettings": {
                    "amalogs.useAADAuth": "true",
                    "logAnalyticsWorkspaceResourceID": "/subscriptions/value-canary",
                },
                "statuses": [
                    {"code": "InstallationFailed", "level": "Error", "message": "secret-canary"}
                ],
            }
        }
    )
    env["AZ_ASSOCIATIONS"] = json.dumps(
        {
            "value": [
                {
                    "name": "ContainerInsightsExtension",
                    "properties": {
                        "dataCollectionRuleId": (
                            "/subscriptions/sub/resourceGroups/rg/providers/"
                            "Microsoft.Insights/dataCollectionRules/"
                            "container-insights-arc-cp-r0b1a2e"
                        )
                    },
                }
            ]
        }
    )
    result = _run("./deploy.sh site-diagnostics r0b1a2e", env)
    output = result.stdout
    assert "| extension | azuremonitor-containers | Succeeded, 3.9.1 |" in output, output
    keys = "amalogs.useAADAuth logAnalyticsWorkspaceResourceID"
    assert f"| extension settings | keys | {keys} |" in output
    assert "| extension status | InstallationFailed | Error |" in output
    assert (
        "| association | ContainerInsightsExtension | container-insights-arc-cp-r0b1a2e |" in output
    )
    assert "secret-canary" not in output
    assert "value-canary" not in output
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8").splitlines()
    requests = [line for line in arguments if line.startswith("rest ")]
    assert len(requests) == 2
    assert all(line.startswith("rest --method get ") for line in requests)


def test_reports_unavailable_monitoring_state_without_a_cluster_id(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh site-diagnostics r0b1a2e", env)
    assert "Monitoring state: unavailable" in result.stdout
    arguments = Path(env["AZ_LOG"]).read_text(encoding="utf-8")
    assert "rest --method" not in arguments


@pytest.mark.parametrize("cluster_id", ["", "not-an-id", "/subscriptions/sub/cluster?query"])
def test_monitoring_state_rejects_invalid_cluster_id_before_azure(
    tmp_path: Path, cluster_id: str
) -> None:
    env = _environment(tmp_path)
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; cp_monitoring_state "$2"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            cluster_id,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == ""
    assert not Path(env["AZ_LOG"]).exists()


def test_refuses_a_missing_site(tmp_path: Path) -> None:
    result = _run("./deploy.sh site-diagnostics r0b1a2e", _environment(tmp_path, stack="missing"))
    assert result.returncode != 0
    assert "The site run does not exist." in result.stdout


@pytest.mark.parametrize("cluster", ["Offline", "missing"])
def test_disconnected_diagnostics_runs_only_the_read_only_boot_report(
    tmp_path: Path, cluster: str
) -> None:
    env = _environment(tmp_path, cluster=cluster)
    env["AZ_VMS"] = json.dumps(
        [{"name": "vm-cp-site-r0b1a2e-0", "tags": {"run": "r0b1a2e", "layer": "site"}}]
    )
    result = _run("./deploy.sh site-diagnostics r0b1a2e", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| 1 | registry-https | timeout |" in result.stdout
    calls = Path(env["AZ_LOG"]).read_text(encoding="utf-8").splitlines()
    probes = [line for line in calls if line.startswith("vm run-command")]
    assert [line.split()[2] for line in probes] == ["show", "create", "show"]
    assert all("--run-command-name cp-site-node-boot" in line for line in probes)
    assert "--async-execution true" in probes[1]
    assert "--script " in probes[1]
    assert not any(line.startswith(("stack group create", "stack group delete")) for line in calls)


@pytest.mark.parametrize("command", ["", " R0B1A2E", " r0b1a2e extra"])
def test_refuses_wrong_arguments_before_azure(tmp_path: Path, command: str) -> None:
    env = _environment(tmp_path)
    result = _run(f"./deploy.sh site-diagnostics{command}", env)
    assert result.returncode != 0
    assert not Path(env["AZ_LOG"]).exists()
