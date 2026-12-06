"""Precondition tests for the Tier B end-to-end command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/azure-ops.d/tier-b-e2e.sh"
RUN = "r1a2b3c"


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "timeout").write_text(
        """#!/usr/bin/env bash
if [[ "$*" == *"tier-b-status.sh"* ]]; then
  if [[ "${FAIL_PRECONDITION:-}" == host ]]; then echo deploying; else echo deployed; fi
  exit 0
fi
exec /usr/bin/timeout "$@"
""",
        encoding="utf-8",
    )
    (fakebin / "timeout").chmod(0o755)
    (fakebin / "az").write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
fail = os.environ.get("FAIL_PRECONDITION", "")
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default
def emit(value):
    print(value if isinstance(value, str) else json.dumps(value))

if args[:2] == ["account", "show"]:
    emit("subscription")
elif args[:3] == ["stack", "group", "show"]:
    name, query = option("--name"), option("--query")
    if query == "provisioningState":
        value = "Failed" if fail == name.removeprefix("cp-") else "Succeeded"
        if fail == "site" and name.startswith("cp-tierb-site-"): value = "Failed"
        if fail == "platform" and name == "cp-platform": value = "Failed"
        if fail == "cloud" and name == "cp-cloud": value = "Failed"
        emit(value)
    elif query == "parameters.configureCluster.value":
        emit("false" if fail == "unconfigured" else "true")
    elif query == "parameters.releasesSuspended.value":
        emit("true" if fail == "suspended" else "false")
    elif query == "tags.generation":
        emit("generation-1")
    elif query and query.startswith("outputs."):
        key = query.removeprefix("outputs.").removesuffix(".value")
        values = {
            "clusterConfigurationApplied": fail != "unconfigured",
            "platformVnetId": "/subscriptions/sub/resourceGroups/rg-test/vnet",
            "resolverInboundIp": "10.40.0.4",
            "keyVaultId": "/subscriptions/sub/resourceGroups/rg-test/vaults/test",
            "logAnalyticsWorkspaceId": "/subscriptions/sub/resourceGroups/rg-test/workspaces/logs",
            "keyVaultName": "test-vault",
            "privateEndpointPrefix": "10.40.0.0/24",
            "serviceBusHost": "bus.servicebus.windows.net",
            "queueIds": {"queue": "/subscriptions/sub/queues/test"},
            "registryLoginServer": "registry.azurecr.io",
            "registryDataHost": "registry.data.azurecr.io",
            "pullTokenName": "pull-token",
            "buildMachineName": "buildmachine",
            "buildIdentityPrincipalId": "11111111-2222-4333-8444-555555555555",
        }
        print(json.dumps(values[key]))
    else:
        emit({"tags": {"createdAt": "2026-12-01T00:00:00Z"}})
elif args[:3] == ["stack", "group", "list"]:
    emit([{"name": "cp-site-r0a0b0c"}] if fail == "other-site" else [])
elif args[:2] == ["group", "show"]:
    emit({"cpAzureLocalProviderObjectId": "11111111-2222-4333-8444-555555555555",
          "cpKubernetesRuntimeObjectId": "66666666-7777-4888-8999-aaaaaaaaaaaa"})
elif args[:2] == ["connectedk8s", "show"]:
    emit("Connected")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    compliance = "NonCompliant" if fail == "flux" else "Compliant"
    emit([{"name": "platform", "complianceState": compliance}])
else:
    emit({})
""",
        encoding="utf-8",
    )
    (fakebin / "az").chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
    }


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("host", "must report deployed"),
        ("site", "site stack must have succeeded"),
        ("unconfigured", "must have its release configuration"),
        ("suspended", "releases must be resumed"),
        ("platform", "platform stack must have succeeded"),
        ("cloud", "cloud-zone stack must have succeeded"),
        ("flux", "Flux configuration must be Compliant"),
        ("other-site", "queues are shared"),
    ],
)
def test_refuses_unmet_preconditions(
    environment: dict[str, str],
    failure: str,
    message: str,
) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=environment | {"FAIL_PRECONDITION": failure},
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode != 0
    assert message in result.stdout
    assert result.stderr == ""
