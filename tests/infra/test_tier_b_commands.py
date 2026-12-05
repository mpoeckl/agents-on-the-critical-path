"""Tests for the Azure operations commands that manage nested Azure Local."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "scripts/azure-ops.sh"
RUN = "r1a2b3c"
PROVIDER_ID = "11111111-2222-4333-8444-555555555555"
RUNTIME_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"
CUSTOM_LOCATION_ID = (
    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ExtendedLocation/"
    "customLocations/jumpstart"
)


def _environment(
    tmp_path: Path,
    *,
    platform_state: str = "Succeeded",
    tags: dict[str, str] | None = None,
    resources: list[dict[str, Any]] | None = None,
    stacks: list[dict[str, Any]] | None = None,
    stack_state: str = "missing",
    power: str = "PowerState/running",
    instance_state: str = "Succeeded",
    bridge_state: str = "Succeeded",
    steps: list[dict[str, Any]] | None = None,
    vm_message: str | None = None,
    quota_free: bool = True,
    unregistered: str = "",
    secret_exists: bool = False,
) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["AZ_LOG"])
with log.open("a", encoding="utf-8") as output:
    output.write(json.dumps(args) + "\\n")

def option(name, default=""):
    try:
        return args[args.index(name) + 1]
    except (ValueError, IndexError):
        return default

def resources():
    return json.loads(Path(os.environ["AZ_RESOURCES_FILE"]).read_text(encoding="utf-8"))

def save_resources(value):
    Path(os.environ["AZ_RESOURCES_FILE"]).write_text(json.dumps(value), encoding="utf-8")

if args[:3] == ["stack", "group", "show"]:
    name = option("--name")
    query = option("--query")
    if name == "cp-platform":
        if query == "provisioningState":
            print(os.environ["AZ_PLATFORM_STATE"])
        elif query.startswith("outputs."):
            output_name = query.removeprefix("outputs.").removesuffix(".value")
            values = {
                "platformVnetId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/"
                    "virtualNetworks/vnet-cp-platform"
                ),
                "resolverInboundIp": "10.40.0.4",
                "keyVaultId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.KeyVault/"
                    "vaults/kv-cp-platform-a1b2c3d4"
                ),
                "logAnalyticsWorkspaceId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.OperationalInsights/"
                    "workspaces/logs-cp-platform"
                ),
            }
            print(json.dumps(values[output_name]))
        elif query == "tags.createdAt":
            print("2026-12-05T00:00:00Z")
        else:
            print("{}")
    elif (
        os.environ["AZ_STACK_STATE"] != "missing"
        and not Path(os.environ["AZ_STACK_REMOVED"]).exists()
    ):
        if query == "provisioningState":
            print(os.environ["AZ_STACK_STATE"])
        elif query:
            print("2026-12-05T00:00:00Z")
        else:
            print(json.dumps({"tags": {"createdAt": "2026-12-05T00:00:00Z"}}))
    else:
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
elif args[:3] == ["stack", "group", "list"]:
    print(json.dumps(json.loads(os.environ["AZ_STACKS"])))
elif args[:3] == ["stack", "group", "create"]:
    Path(os.environ["AZ_STACK_SAW_SECRET"]).write_text(
        "true" if Path(os.environ["AZ_SECRET_STATE"]).exists() else "false",
        encoding="utf-8",
    )
elif args[:3] == ["stack", "group", "delete"]:
    value = [r for r in resources()
             if not ((r.get("tags") or {}).get("layer") == "tier-b"
                     and (r.get("tags") or {}).get("run") == os.environ["AZ_RUN"])]
    save_resources(value)
    Path(os.environ["AZ_STACK_REMOVED"]).write_text("yes", encoding="utf-8")
elif args[:2] == ["group", "show"]:
    query = option("--query")
    tags = json.loads(os.environ["AZ_GROUP_TAGS"])
    if query == "tags":
        print(json.dumps(tags))
    elif query.startswith("tags."):
        print(tags.get(query.removeprefix("tags."), "None"))
    else:
        print(json.dumps({"tags": tags}))
elif args[:2] == ["provider", "show"]:
    provider = option("--namespace")
    print("NotRegistered" if provider == os.environ["AZ_UNREGISTERED"] else "Registered")
elif args[:3] == ["vm", "list-usage", "--location"]:
    family = "standardESv6Family"
    if os.environ["AZ_VM_SIZE"] == "Standard_E32s_v5":
        family = "standardESv5Family"
    print(json.dumps([{"name": {"value": family},
                       "currentValue": 0,
                       "limit": 64 if os.environ["AZ_QUOTA_FREE"] == "true" else 16}]))
elif args[:2] == ["resource", "list"]:
    print(json.dumps(resources()))
elif args[:2] == ["resource", "show"]:
    print(json.dumps({
        "properties": {
            "deploymentStatus": {
                "steps": json.loads(os.environ["AZ_STEPS"])
            }
        }
    }))
elif args[:2] == ["resource", "delete"]:
    resource_id = option("--ids").lower()
    if resource_id == os.environ["AZ_DELETE_FAIL_ID"].lower():
        raise SystemExit(1)
    save_resources([r for r in resources() if r.get("id", "").lower() != resource_id])
elif args[:2] == ["vm", "get-instance-view"]:
    print(os.environ["AZ_POWER_CODE"])
elif args[:2] == ["vm", "extension"] and args[2] == "show":
    if option("--query") == "provisioningState":
        print("Succeeded")
    else:
        print(json.dumps({"instanceView": {"statuses": [{"code": "ProvisioningState/succeeded"}]}}))
elif args[:2] == ["vm", "run-command"]:
    print(json.dumps({"value": [{"message": os.environ["AZ_VM_MESSAGE"]}]}))
elif args[:1] == ["rest"]:
    if option("--method").lower() == "put":
        Path(os.environ["AZ_SECRET_STATE"]).write_text("present", encoding="utf-8")
elif args[:2] == ["connectedmachine", "show"]:
    raise SystemExit(3)
elif args[:3] == ["role", "assignment", "list"]:
    print("[]")
elif args[:3] == ["role", "assignment", "delete"]:
    pass
elif args[:3] == ["keyvault", "secret", "show"]:
    if not Path(os.environ["AZ_SECRET_STATE"]).exists():
        raise SystemExit(3)
    print(json.dumps({"id": "secret-id"}))
elif args[:3] == ["keyvault", "secret", "delete"]:
    Path(os.environ["AZ_SECRET_STATE"]).unlink(missing_ok=True)
    print("{}")
else:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    group_tags = (
        tags
        if tags is not None
        else {
            "cpAzureLocalProviderObjectId": PROVIDER_ID,
            "cpKubernetesRuntimeObjectId": RUNTIME_ID,
        }
    )
    resource_file = tmp_path / "resources.json"
    resource_file.write_text(json.dumps(resources or []), encoding="utf-8")
    secret_state = tmp_path / "secret-state"
    if secret_exists:
        secret_state.write_text("present", encoding="utf-8")
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_RESOURCES_FILE": str(resource_file),
        "AZ_GROUP_TAGS": json.dumps(group_tags),
        "AZ_STACKS": json.dumps(stacks or []),
        "AZ_PLATFORM_STATE": platform_state,
        "AZ_STACK_STATE": stack_state,
        "AZ_STACK_SAW_SECRET": str(tmp_path / "stack-saw-secret"),
        "AZ_STACK_REMOVED": str(tmp_path / "stack-removed"),
        "AZ_SECRET_STATE": str(secret_state),
        "AZ_POWER_CODE": power,
        "AZ_INSTANCE_STATE": instance_state,
        "AZ_BRIDGE_STATE": bridge_state,
        "AZ_STEPS": json.dumps(steps or []),
        "AZ_VM_MESSAGE": vm_message
        or "[stdout]\\n__TIERB_STEP:3/11\\n__TIERB_STEP:1/11\\n"
        "__TIERB_STEP:3/11\\n__TIERB_WRITE_ERROR:false\\n"
        "password-canary token-canary 10.99.0.4\\n[stderr]\\n",
        "AZ_QUOTA_FREE": str(quota_free).lower(),
        "AZ_UNREGISTERED": unregistered,
        "AZ_VM_SIZE": "Standard_E32s_v6",
        "AZ_DELETE_FAIL_ID": "",
        "AZ_RUN": RUN,
        "AZURE_RESOURCE_GROUP": "rg",
        "PLATFORM_RESOURCE_GROUP": "rg",
        "CLOUD_RESOURCE_GROUP": "rg",
        "SITE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
        "CP_WAIT_INTERVAL": "0",
        "TIER_B_DELETE_WAIT_SECONDS": "1",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DISPATCHER), f"/azure {command}"],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )


def _calls(env: dict[str, str]) -> list[list[str]]:
    path = Path(env["AZ_LOG"])
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _has_mutation(calls: list[list[str]]) -> bool:
    return any(
        call[:3] == ["stack", "group", "create"]
        or call[:3] == ["stack", "group", "delete"]
        or call[:2] == ["resource", "delete"]
        or (call[:2] == ["rest", "--method"] and "put" in call)
        or call[:3] == ["keyvault", "secret", "delete"]
        for call in calls
    )


@pytest.mark.parametrize(
    ("command", "options", "message"),
    [
        ("tier-b-up R1a2b3c", {}, "Invalid run ID"),
        ("tier-b-up r1a2b3c badregion", {}, "not supported by LocalBox"),
        ("tier-b-up r1a2b3c", {"tags": {}}, "bootstrap-tier-b.sh"),
        (
            "tier-b-up r1a2b3c",
            {"platform_state": "Failed"},
            "platform stack must have succeeded",
        ),
        (
            "tier-b-up r1a2b3c",
            {"unregistered": "Microsoft.KubernetesRuntime"},
            "must be registered",
        ),
        ("tier-b-up r1a2b3c", {"quota_free": False}, "free vCPUs"),
        (
            "tier-b-up r1a2b3c",
            {"stacks": [{"name": "cp-tierb-rabcdef"}]},
            "A Tier B stack already exists",
        ),
        (
            "tier-b-up r1a2b3c",
            {
                "resources": [
                    {
                        "type": "Microsoft.AzureStackHCI/clusters",
                        "name": "localboxcluster",
                        "id": (
                            "/subscriptions/sub/resourceGroups/rg/providers/"
                            "Microsoft.AzureStackHCI/clusters/localboxcluster"
                        ),
                    }
                ]
            },
            "LocalBox Azure Local resource already exists",
        ),
    ],
)
def test_tier_b_up_refuses_preconditions_before_any_change(
    tmp_path: Path,
    command: str,
    options: dict[str, Any],
    message: str,
) -> None:
    env = _environment(tmp_path, **options)
    result = _run(command, env)
    assert result.returncode != 0
    assert message in result.stdout
    assert not _has_mutation(_calls(env))


def test_tier_b_up_writes_the_secret_before_creating_the_stack(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run(f"tier-b-up {RUN} westeurope", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    secret_write = next(i for i, call in enumerate(calls) if call[:2] == ["rest", "--method"])
    stack_create = next(
        i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    )
    assert secret_write < stack_create
    assert Path(env["AZ_STACK_SAW_SECRET"]).read_text(encoding="utf-8") == "true"
    assert "Bootstrap extension" in result.stdout
    assert "westeurope" in result.stdout
    assert "7d50a3e0f50800527909a725b3dcda5d1217178f" in result.stdout
    assert "five to six hours" in result.stdout
    logged = json.dumps(calls)
    assert "adminPassword" not in logged
    assert "test-only" not in logged


@pytest.mark.parametrize(
    ("instance_state", "bridge_state", "steps", "power", "summary"),
    [
        ("Deploying", "Creating", [], "PowerState/running", "deploying"),
        (
            "Succeeded",
            "Succeeded",
            [{"name": "Validate", "status": "Succeeded"}],
            "PowerState/running",
            "deployed",
        ),
        (
            "Succeeded",
            "Succeeded",
            [
                {
                    "name": "Deploy",
                    "status": "Failed",
                    "error": {"code": "StepFailed", "message": "password-canary"},
                }
            ],
            "PowerState/running",
            "failed",
        ),
        ("Succeeded", "Succeeded", [], "PowerState/deallocated", "failed"),
    ],
)
def test_tier_b_status_limits_output_and_reports_summary(
    tmp_path: Path,
    instance_state: str,
    bridge_state: str,
    steps: list[dict[str, Any]],
    power: str,
    summary: str,
) -> None:
    resources = [
        {
            "type": "Microsoft.AzureStackHCI/clusters",
            "name": "localboxcluster",
            "id": (
                "/subscriptions/sub/resourceGroups/rg/providers/"
                "Microsoft.AzureStackHCI/clusters/localboxcluster"
            ),
            "properties": {"provisioningState": instance_state},
        },
        {
            "type": "Microsoft.HybridCompute/machines",
            "name": "AzLHOST1",
            "properties": {"status": "Connected"},
        },
        {
            "type": "Microsoft.ResourceConnector/appliances",
            "name": "localbox-appliance",
            "properties": {"provisioningState": bridge_state},
        },
        {
            "type": "Microsoft.ExtendedLocation/customLocations",
            "name": "jumpstart",
            "properties": {"provisioningState": "Succeeded"},
        },
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        instance_state=instance_state,
        bridge_state=bridge_state,
        steps=steps,
        power=power,
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.rstrip().endswith(summary)
    assert "[Build cluster - Step 1/11]" in result.stdout
    assert result.stdout.count("[Build cluster - Step 3/11]") == 1
    assert "Connected" in result.stdout
    for canary in ("password-canary", "token-canary", "10.99.0.4"):
        assert canary not in result.stdout
    if steps and steps[0]["status"] == "Failed":
        assert "StepFailed" in result.stdout
        assert "password-canary" not in result.stdout
    assert not _has_mutation(_calls(env))
    assert any(call[:2] == ["vm", "run-command"] for call in _calls(env))


def _resource(
    resource_type: str,
    name: str,
    resource_id: str,
    *,
    tags: dict[str, str] | None = None,
    properties: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "type": resource_type,
        "name": name,
        "id": resource_id,
        "tags": tags or {},
        "properties": properties or {},
    }


def test_tier_b_down_deletes_localbox_first_and_preserves_other_layers(
    tmp_path: Path,
) -> None:
    resources = [
        _resource(
            "Microsoft.AzureStackHCI/virtualMachines",
            "localvm",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/virtualMachines/localvm",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.AzureStackHCI/galleryImages",
            "localimage",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/galleryImages/localimage",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.AzureStackHCI/logicalNetworks",
            "localnetwork",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/logicalNetworks/localnetwork",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.ExtendedLocation/customLocations",
            "jumpstart",
            CUSTOM_LOCATION_ID,
            properties={"provisioningState": "Succeeded"},
        ),
        _resource(
            "Microsoft.ResourceConnector/appliances",
            "localbox-appliance",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ResourceConnector/appliances/localbox-appliance",
        ),
        _resource(
            "Microsoft.AzureStackHCI/clusters",
            "localboxcluster",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/clusters/localboxcluster",
        ),
        _resource(
            "Microsoft.HybridCompute/machines",
            "AzLHOST1",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.HybridCompute/machines/AzLHOST1",
        ),
        _resource(
            "Microsoft.KeyVault/vaults",
            "localbox-kv-a1b2c",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/localbox-kv-a1b2c",
        ),
        _resource(
            "Microsoft.Storage/storageAccounts",
            "localboxdiagsa1b2c",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Storage/storageAccounts/localboxdiagsa1b2c",
        ),
        _resource(
            "Microsoft.Compute/virtualMachines",
            f"vm-cp-tierb-{RUN}",
            f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-cp-tierb-{RUN}",
            tags={"layer": "tier-b", "run": RUN},
        ),
        _resource(
            "Microsoft.AzureStackHCI/virtualMachines",
            "other-layer",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/virtualMachines/other-layer",
            tags={"layer": "site", "run": RUN},
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        secret_exists=True,
    )
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    removed_ids = [
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    ]
    assert removed_ids.index(resources[0]["id"]) < removed_ids.index(resources[3]["id"])
    assert removed_ids.index(resources[3]["id"]) < removed_ids.index(resources[5]["id"])
    assert removed_ids.index(resources[5]["id"]) < removed_ids.index(resources[6]["id"])
    assert removed_ids.index(resources[6]["id"]) < removed_ids.index(resources[7]["id"])
    stack_delete = next(
        i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "delete"]
    )
    last_local_delete = max(i for i, call in enumerate(calls) if call[:2] == ["resource", "delete"])
    assert last_local_delete < stack_delete
    assert resources[-1]["id"] not in removed_ids
    assert "Remaining resource" not in result.stdout
    assert (
        "Removed resource: Microsoft.KeyVault/vaults/secrets tierb-r1a2b3c-admin" in result.stdout
    )


def test_tier_b_down_reports_leftovers_and_is_idempotent(tmp_path: Path) -> None:
    remaining = _resource(
        "Microsoft.KeyVault/vaults",
        "localbox-kv-a1b2c",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/localbox-kv-a1b2c",
    )
    env = _environment(
        tmp_path,
        resources=[remaining],
        stack_state="Succeeded",
    )
    env["AZ_DELETE_FAIL_ID"] = remaining["id"]
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert f"Remaining resource: {remaining['type']} {remaining['name']}" in result.stdout

    clean_path = tmp_path / "clean"
    clean_path.mkdir()
    clean_env = _environment(clean_path, stack_state="missing")
    result = _run(f"tier-b-down {RUN}", clean_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already removed" in result.stdout
