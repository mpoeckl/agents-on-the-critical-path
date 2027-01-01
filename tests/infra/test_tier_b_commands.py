"""Tests for the Azure operations commands that manage nested Azure Local."""

# ruff: noqa: S603, S607

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy.sh"
RUN = "r1a2b3c"
PROVIDER_ID = "11111111-2222-4333-8444-555555555555"
RUNTIME_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"
FIXTURE_VERSION = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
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
    validation_steps: list[dict[str, Any]] | None = None,
    deployment_state: str = "Succeeded",
    bootstrap_extension_state: str = "Succeeded",
    stack_tags: dict[str, str] | None = None,
    deployment_settings_present: bool = True,
    resource_show_fail: bool = False,
    vm_message: str | None = None,
    vm_progress: str = "Preparing Hyper-V host",
    quota_free: bool = True,
    quota_total_free: bool = True,
    unregistered: str = "",
    secret_exists: bool = False,
    role_assignments: list[dict[str, Any]] | None = None,
    role_list_fail: bool = False,
    extension_delete_fail: bool = False,
    secret_patch_fail: bool = False,
    secret_put_fail: bool = False,
    stack_create_fail: bool = False,
    group_deployments: dict[str, dict[str, Any]] | None = None,
    vault_template_deployment: bool = True,
    activity: list[dict[str, Any]] | None = None,
    policy_assignments: list[dict[str, Any]] | None = None,
    flux_configurations: list[dict[str, Any]] | None = None,
) -> dict[str, str]:
    config = tmp_path / "deploy.env"
    config.touch()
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

if args[:2] == ["account", "show"]:
    print("sub" if option("--query") == "id" else os.environ.get(
        "AZ_ACCOUNT_JSON", '{"id":"sub","user":{"type":"servicePrincipal","name":"app"}}'
    ))
elif args[:3] == ["ad", "sp", "show"]:
    print("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
elif args[:3] == ["stack", "group", "show"]:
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
        (os.environ["AZ_STACK_STATE"] != "missing"
         or Path(os.environ["AZ_STACK_CREATED"]).exists())
        and not Path(os.environ["AZ_STACK_REMOVED"]).exists()
    ):
        created = Path(os.environ["AZ_STACK_CREATED"]).exists()
        tag_file = Path(os.environ["AZ_STACK_TAGS"])
        stack_tags = json.loads(tag_file.read_text()) if tag_file.exists() else {}
        stack_tags.setdefault("createdAt", "2026-12-05T00:00:00Z")
        state = "Succeeded" if created else os.environ["AZ_STACK_STATE"]
        deployment_id = ("/subscriptions/sub/resourceGroups/rg/providers/"
                         "Microsoft.Resources/deployments/" + ("new" if created else "old"))
        if query == "provisioningState":
            print(state)
        elif query == "deploymentId":
            print(deployment_id)
        elif query == "resources[].id":
            print(os.environ["AZ_STACK_RESOURCE_IDS"])
        elif query:
            print("2026-12-05T00:00:00Z")
        else:
            print(json.dumps({
                "tags": stack_tags,
                "provisioningState": state,
                "deploymentId": deployment_id,
                "resources": json.loads(os.environ["AZ_STACK_RESOURCE_IDS"]),
            }))
    else:
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
elif args[:3] == ["stack", "group", "list"]:
    print(json.dumps(json.loads(os.environ["AZ_STACKS"])))
elif args[:3] == ["stack", "group", "create"]:
    parameter_arg = option("--parameters")
    if parameter_arg.startswith("@"):
        Path(os.environ["AZ_PARAMETERS_AT_STACK"]).write_text(
            Path(parameter_arg[1:]).read_text(encoding="utf-8"), encoding="utf-8"
        )
    Path(os.environ["AZ_STACK_SAW_SECRET"]).write_text(
        "true" if Path(os.environ["AZ_SECRET_STATE"]).exists() else "false",
        encoding="utf-8",
    )
    if "--tags" in args:
        start = args.index("--tags") + 1
        tags = {}
        for item in args[start:]:
            if item.startswith("--"):
                break
            key, value = item.split("=", 1)
            tags[key] = value
        Path(os.environ["AZ_STACK_TAGS"]).write_text(json.dumps(tags))
    if os.environ["AZ_STACK_CREATE_FAIL"] == "true":
        if os.environ.get("AZ_STACK_FAILURE_REPORT"):
            Path(os.environ["AZ_STACK_CREATED"]).write_text("yes", encoding="utf-8")
        raise SystemExit(1)
    Path(os.environ["AZ_STACK_CREATED"]).write_text("yes", encoding="utf-8")
    extension_state_after_create = os.environ.get("AZ_EXTENSION_STATE_AFTER_CREATE", "")
    if extension_state_after_create:
        Path(os.environ["AZ_EXTENSION_STATE"]).write_text(
            extension_state_after_create, encoding="utf-8"
        )
elif args[:2] == ["tag", "update"]:
    if os.environ.get("AZ_TAG_UPDATE_FAIL") == "true":
        print("ERROR: (ServiceUnavailable) canary", file=sys.stderr)
        raise SystemExit(1)
    path = Path(os.environ["AZ_STACK_TAGS"])
    tags = json.loads(path.read_text()) if path.exists() else {}
    key, value = option("--tags").split("=", 1)
    tags[key] = value
    path.write_text(json.dumps(tags))
elif args[:3] == ["stack", "group", "delete"]:
    if os.environ.get("AZ_STACK_DELETE_FAIL") == "true":
        raise SystemExit(1)
    value = [r for r in resources()
             if not ((r.get("tags") or {}).get("layer") == "tier-b"
                     and (r.get("tags") or {}).get("run") == os.environ["AZ_RUN"]
                     and r.get("id", "").lower() != os.environ["AZ_STACK_KEEP_ID"].lower())]
    save_resources(value)
    Path(os.environ["AZ_STACK_REMOVED"]).write_text("yes", encoding="utf-8")
elif args[:2] == ["group", "show"]:
    query = option("--query")
    tags = json.loads(os.environ["AZ_GROUP_TAGS"])
    if query == "tags":
        print(json.dumps(tags))
    elif query == "id":
        print("/subscriptions/sub/resourceGroups/rg")
    elif query.startswith("tags."):
        print(tags.get(query.removeprefix("tags."), "None"))
    else:
        print(json.dumps({"tags": tags}))
elif args[:2] == ["keyvault", "show"]:
    print(os.environ["AZ_VAULT_TEMPLATE_DEPLOYMENT"])
elif args[:2] == ["provider", "show"]:
    provider = option("--namespace")
    print("NotRegistered" if provider == os.environ["AZ_UNREGISTERED"] else "Registered")
elif args[:3] == ["vm", "list-skus", "--location"]:
    transient = int(os.environ.get("AZ_SKU_TRANSIENT_FAILURES", "0"))
    if transient:
        count = sum(1 for line in log.read_text().splitlines() if '"list-skus"' in line)
        if count <= transient:
            print("ERROR: (ServiceUnavailable) diagnostic-canary", file=sys.stderr)
            raise SystemExit(1)
    if os.environ.get("AZ_VM_SKU_ERROR"):
        print("ERROR: (" + os.environ["AZ_VM_SKU_ERROR"] + ") diagnostic-canary",
              file=sys.stderr)
        raise SystemExit(1)
    vm_size = option("--size")
    restrictions = json.loads(os.environ["AZ_VM_SKU_RESTRICTIONS"])
    if vm_size not in json.loads(os.environ["AZ_VM_SKU_AVAILABLE"]):
        print("[]")
    else:
        sku_restrictions = restrictions.get(vm_size, [])
        if not sku_restrictions:
            Path(os.environ["AZ_VM_SELECTED_SIZE"]).write_text(vm_size)
        print(json.dumps([{
            "name": vm_size,
            "restrictions": sku_restrictions,
        }]))
elif args[:3] == ["vm", "image", "show"]:
    transient = int(os.environ.get("AZ_SQL_TRANSIENT_FAILURES", "0"))
    if transient:
        count = sum(1 for line in log.read_text().splitlines() if '"image", "show"' in line)
        if count <= transient:
            print("ERROR: (ServiceUnavailable) diagnostic-canary", file=sys.stderr)
            raise SystemExit(1)
    if os.environ.get("AZ_SQL_IMAGE_ERROR"):
        print("ERROR: (" + os.environ["AZ_SQL_IMAGE_ERROR"] + ") diagnostic-canary",
              file=sys.stderr)
        raise SystemExit(1)
    if os.environ["AZ_SQL_IMAGE_AVAILABLE"] != "true":
        print("ERROR: (ResourceNotFound) image unavailable", file=sys.stderr)
        raise SystemExit(3)
    print(json.dumps({"urn": option("--urn")}))
elif args[:3] == ["vm", "list-usage", "--location"]:
    vm_size = Path(os.environ["AZ_VM_SELECTED_SIZE"]).read_text() \
        if Path(os.environ["AZ_VM_SELECTED_SIZE"]).exists() else os.environ["AZ_VM_SIZE"]
    family = "standardESv6Family"
    if vm_size == "Standard_E32s_v5":
        family = "standardESv5Family"
    family_limit = 64 if os.environ["AZ_QUOTA_FREE"] == "true" else 16
    cores_limit = 64 if os.environ["AZ_QUOTA_TOTAL_FREE"] == "true" else 16
    # The Azure CLI reports usage values as strings.
    print(json.dumps([
        {"name": {"value": family}, "currentValue": "12", "limit": str(family_limit + 12)},
        {"name": {"value": "cores"}, "currentValue": "12", "limit": str(cores_limit + 12)},
    ]))
elif args[:2] == ["resource", "list"]:
    visible = resources()
    if (os.environ.get("AZ_RESOURCES_AFTER_CREATE") == "true"
            and not Path(os.environ["AZ_STACK_CREATED"]).exists()):
        visible = []
    print(json.dumps([{key: value for key, value in resource.items() if key != "properties"}
                      for resource in visible]))
elif args[:2] == ["resource", "show"]:
    resource_id = option("--ids").lower()
    if resource_id.endswith("/deploymentsettings/default"):
        if os.environ["AZ_RESOURCE_SHOW_FAIL"] == "true":
            print("ERROR: (AuthorizationFailed) cannot read deployment settings", file=sys.stderr)
            raise SystemExit(3)
        if os.environ["AZ_DEPLOYMENT_SETTINGS_PRESENT"] != "true":
            print("ERROR: (ResourceNotFound) deployment settings do not exist", file=sys.stderr)
            raise SystemExit(3)
        print(json.dumps({"properties": {"reportedProperties": {
            "deploymentStatus": {
                "status": os.environ["AZ_DEPLOYMENT_STATE"],
                "steps": json.loads(os.environ["AZ_STEPS"]),
            },
            "validationStatus": {
                "status": "Succeeded",
                "steps": json.loads(os.environ["AZ_VALIDATION_STEPS"]),
            },
        }}}))
    else:
        found = next((resource for resource in resources()
                      if resource.get("id", "").lower() == resource_id), None)
        if found is None:
            raise SystemExit(3)
        query = option("--query")
        if query == "identity.principalId":
            print(found.get("identity", {}).get("principalId", "None"))
        else:
            print(json.dumps(found))
elif args[:2] == ["resource", "delete"]:
    resource_id = option("--ids").lower()
    found = next((r for r in resources() if r.get("id", "").lower() == resource_id), {})
    if found.get("deleteBlockedByCluster") and any(
        r["type"].lower() == "microsoft.azurestackhci/clusters" for r in resources()
    ):
        print("ERROR: (BadRequest) cluster still exists", file=sys.stderr)
        raise SystemExit(1)
    if resource_id == os.environ["AZ_DELETE_FAIL_ID"].lower():
        print(os.environ["AZ_DELETE_FAIL_ERROR"], file=sys.stderr)
        raise SystemExit(1)
    save_resources([r for r in resources() if r.get("id", "").lower() != resource_id])
elif args[:2] == ["lock", "list"]:
    print(os.environ.get("AZ_LOCKS", "[]"))
elif args[:1] == ["stack-hci-vm"]:
    if os.environ.get("AZ_HCI_DELETE_SUCCESS") == "true":
        resource_id = option("--ids").lower()
        save_resources([r for r in resources() if r.get("id", "").lower() != resource_id])
    else:
        print("ERROR: (BadRequest) resource-specific deletion refused", file=sys.stderr)
        raise SystemExit(1)
elif args[:2] == ["vm", "get-instance-view"]:
    print(os.environ["AZ_POWER_CODE"])
elif args[:2] == ["vm", "show"]:
    print(os.environ["AZ_VM_PROGRESS"])
elif args[:2] == ["vm", "extension"] and args[2] == "show":
    if option("--query") == "provisioningState":
        print(Path(os.environ["AZ_EXTENSION_STATE"]).read_text(encoding="utf-8"))
    else:
        print(json.dumps({"instanceView": {"statuses": [{"code": "ProvisioningState/succeeded"}]}}))
elif args[:3] == ["vm", "extension", "list"]:
    print(json.dumps([] if Path(os.environ["AZ_EXTENSION_REMOVED"]).exists()
                     else [{"name": "Bootstrap"}]))
elif args[:3] == ["vm", "extension", "delete"]:
    if os.environ["AZ_EXTENSION_DELETE_FAIL"] == "true":
        raise SystemExit(1)
    Path(os.environ["AZ_EXTENSION_REMOVED"]).write_text("yes", encoding="utf-8")
elif args[:3] == ["vm", "run-command", "show"]:
    command_file = Path(os.environ["AZ_VM_RUN_COMMAND_STATE"])
    if not command_file.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    command = json.loads(command_file.read_text())
    print(json.dumps({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": "Succeeded", "exitCode": 0,
            "output": command["output"], "error": "",
        }},
    }))
elif args[:3] == ["vm", "run-command", "create"]:
    command_file = Path(os.environ["AZ_VM_RUN_COMMAND_STATE"])
    command_file.write_text(json.dumps({
        "hash": option("--tags").split("=", 1)[1],
        "output": os.environ["AZ_VM_MESSAGE"],
    }))
elif args[:3] == ["vm", "run-command", "delete"]:
    Path(os.environ["AZ_VM_RUN_COMMAND_STATE"]).unlink(missing_ok=True)
elif args[:4] == ["deployment", "operation", "group", "list"]:
    print(os.environ.get("AZ_FAILED_OPERATIONS", "[]"))
elif args[:3] == ["deployment", "group", "show"]:
    deployments = json.loads(os.environ["AZ_GROUP_DEPLOYMENTS"])
    print(json.dumps(deployments.get(option("--name"), {})))
elif args[:1] == ["rest"]:
    if option("--method").lower() == "put":
        if os.environ["AZ_SECRET_PUT_FAIL"] == "true":
            print("ERROR: (Forbidden) 403", file=sys.stderr)
            raise SystemExit(3)
        body = option("--body")
        state = "present"
        if body.startswith("@"):
            text = Path(body[1:]).read_text(encoding="utf-8")
            Path(os.environ["AZ_SECRET_BODY"]).write_text(text, encoding="utf-8")
            attributes = json.loads(text).get("properties", {}).get("attributes", {})
            if attributes.get("enabled") is False:
                state = "disabled"
        Path(os.environ["AZ_SECRET_STATE"]).write_text(state, encoding="utf-8")
        secret_name = option("--url").split("/secrets/", 1)[1].split("?", 1)[0]
        print(json.dumps({"properties": {"secretUriWithVersion": (
            "https://kv-cp-platform.vault.azure.net/secrets/"
            + secret_name + "/" + os.environ["AZ_SECRET_VERSION"]
        )}}))
    elif option("--method").lower() == "patch":
        if os.environ["AZ_SECRET_PATCH_FAIL"] == "true":
            print("ERROR: (Forbidden) 403", file=sys.stderr)
            raise SystemExit(3)
        if not Path(os.environ["AZ_SECRET_STATE"]).exists():
            print("ERROR: (NotFound) 404", file=sys.stderr)
            raise SystemExit(3)
        Path(os.environ["AZ_SECRET_STATE"]).write_text("disabled", encoding="utf-8")
elif args[:3] == ["role", "assignment", "list"]:
    if os.environ["AZ_ROLE_LIST_FAIL"] == "true":
        raise SystemExit(3)
    if "--assignee-object-id" in args:
        if os.environ.get("AZ_CALLER_ROLE_LIST_FAIL") == "true":
            raise SystemExit(3)
        print(os.environ.get("AZ_CALLER_ROLES", json.dumps([{
            "scope": "/subscriptions/sub/resourceGroups/rg",
            "roleDefinitionId": "/providers/Microsoft.Authorization/roleDefinitions/"
                                "f58310d9-a9f6-439a-9e8d-f62e7b41a168",
        }])))
    else:
        assignments = json.loads(os.environ["AZ_ROLE_ASSIGNMENTS"])
        for assignment in assignments:
            assignment.setdefault("roleDefinitionId",
                "/providers/Microsoft.Authorization/roleDefinitions/"
                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
        print(json.dumps(assignments))
elif args[:3] == ["role", "assignment", "delete"]:
    if os.environ.get("AZ_ROLE_DELETE_FAIL") == "true":
        raise SystemExit(1)
elif args[:3] == ["monitor", "activity-log", "list"]:
    print(os.environ["AZ_ACTIVITY"])
elif args[:3] == ["policy", "assignment", "list"]:
    print(os.environ["AZ_POLICY_ASSIGNMENTS"])
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(os.environ["AZ_FLUX_CONFIGURATIONS"])
elif args[:2] in [
    ["connectedk8s", "list"], ["vm", "list"], ["apim", "list"],
    ["keyvault", "list-deleted"],
] or args[:3] in [
    ["network", "application-gateway", "list"],
    ["cognitiveservices", "account", "list-deleted"],
    ["apim", "deletedservice", "list"],
]:
    print("[]")
elif args[:3] == ["storage", "account", "show"]:
    print(os.environ.get("AZ_STORAGE_ACCOUNT", "{}"))
else:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    python3 = tmp_path / "python3"
    python3.write_text(
        f"""#!/bin/bash
if [[ "$1" == "-c" && "$2" == *"urllib.request"* ]]; then
  [[ "${{AZ_SOURCE_REACHABLE:-true}}" == true ]] || exit 1
  exit 0
fi
if [[ "${{AZ_FAKE_FAST_RETRY:-false}}" == true && "$1" == "-c" &&
      "$2" == *"CP_AZ_RETRY_BUDGET"* ]]; then
  code="${{2//time.sleep(delay)/pass}}"
  shift 2
  exec {shlex.quote(sys.executable)} -c "$code" "$@"
fi
exec {shlex.quote(sys.executable)} "$@"
""",
        encoding="utf-8",
    )
    python3.chmod(0o755)
    date = tmp_path / "date"
    date.write_text(
        '#!/bin/sh\ncase "$*" in *+%H) echo "${TEST_UTC_HOUR:-10}";; '
        '*+%M) echo "${TEST_UTC_MINUTE:-00}";; '
        '*+%S) echo 00;; *) exec /bin/date "$@";; esac\n',
        encoding="utf-8",
    )
    date.chmod(0o755)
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
    vm_run_command_state = tmp_path / "vm-run-command.json"
    secret_state = tmp_path / "secret-state"
    extension_state = tmp_path / "extension-state"
    extension_state.write_text(bootstrap_extension_state, encoding="utf-8")
    if stack_tags is not None:
        (tmp_path / "stack-tags.json").write_text(json.dumps(stack_tags), encoding="utf-8")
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
        "AZ_STACK_RESOURCE_IDS": "[]",
        "AZ_STACK_KEEP_ID": "",
        "AZ_STACK_SAW_SECRET": str(tmp_path / "stack-saw-secret"),
        "AZ_PARAMETERS_AT_STACK": str(tmp_path / "parameters-at-stack.json"),
        "AZ_STACK_REMOVED": str(tmp_path / "stack-removed"),
        "AZ_STACK_CREATED": str(tmp_path / "stack-created"),
        "AZ_STACK_TAGS": str(tmp_path / "stack-tags.json"),
        "AZ_EXTENSION_REMOVED": str(tmp_path / "extension-removed"),
        "AZ_EXTENSION_STATE": str(extension_state),
        "AZ_EXTENSION_STATE_AFTER_CREATE": "",
        "AZ_DEPLOYMENT_SETTINGS_PRESENT": str(deployment_settings_present).lower(),
        "AZ_RESOURCE_SHOW_FAIL": str(resource_show_fail).lower(),
        "AZ_SECRET_VERSION": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
        "AZ_SECRET_STATE": str(secret_state),
        "AZ_SECRET_BODY": str(tmp_path / "secret-body.json"),
        "AZ_POWER_CODE": power,
        "AZ_INSTANCE_STATE": instance_state,
        "AZ_BRIDGE_STATE": bridge_state,
        "AZ_STEPS": json.dumps(steps or []),
        "AZ_VALIDATION_STEPS": json.dumps(validation_steps or []),
        "AZ_DEPLOYMENT_STATE": deployment_state,
        "AZ_VM_PROGRESS": vm_progress,
        "AZ_VM_MESSAGE": vm_message
        or "[stdout]\\n__TIERB_STEP:3/11\\n__TIERB_STEP:1/11\\n"
        "__TIERB_STEP:3/11\\n__TIERB_WRITE_ERROR:false\\n"
        "password-canary token-canary 10.99.0.4\\n[stderr]\\n",
        "AZ_VM_RUN_COMMAND_STATE": str(vm_run_command_state),
        "AZ_QUOTA_FREE": str(quota_free).lower(),
        "AZ_QUOTA_TOTAL_FREE": str(quota_total_free).lower(),
        "AZ_UNREGISTERED": unregistered,
        "AZ_ROLE_ASSIGNMENTS": json.dumps(role_assignments or []),
        "AZ_ROLE_LIST_FAIL": str(role_list_fail).lower(),
        "AZ_EXTENSION_DELETE_FAIL": str(extension_delete_fail).lower(),
        "AZ_SECRET_PATCH_FAIL": str(secret_patch_fail).lower(),
        "AZ_SECRET_PUT_FAIL": str(secret_put_fail).lower(),
        "AZ_STACK_CREATE_FAIL": str(stack_create_fail).lower(),
        "AZ_VAULT_TEMPLATE_DEPLOYMENT": str(vault_template_deployment).lower(),
        "AZ_GROUP_DEPLOYMENTS": json.dumps(
            group_deployments
            or {
                "localcluster-validate": {"properties": {"provisioningState": "Succeeded"}},
                "localcluster-deploy": {"properties": {"provisioningState": "Succeeded"}},
            }
        ),
        "AZ_VM_SIZE": "Standard_E32s_v6",
        "AZ_VM_SKU_RESTRICTIONS": "{}",
        "AZ_VM_SKU_AVAILABLE": json.dumps(["Standard_E32s_v6", "Standard_E32s_v5"]),
        "AZ_VM_SELECTED_SIZE": str(tmp_path / "selected-vm-size"),
        "AZ_SQL_IMAGE_AVAILABLE": "true",
        "AZ_SOURCE_REACHABLE": "true",
        "AZ_ACTIVITY": json.dumps(activity or []),
        "AZ_POLICY_ASSIGNMENTS": json.dumps(policy_assignments or []),
        "AZ_FLUX_CONFIGURATIONS": json.dumps(flux_configurations or []),
        "AZ_DELETE_FAIL_ID": "",
        "AZ_DELETE_FAIL_ERROR": "ERROR: (Conflict) deletion refused with diagnostic-canary",
        "AZ_RUN": RUN,
        "AZURE_RESOURCE_GROUP": "rg",
        "PLATFORM_RESOURCE_GROUP": "rg",
        "CLOUD_RESOURCE_GROUP": "rg",
        "SITE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_SUBSCRIPTION_ID": "sub",
        "CP_LOG_DIR": str(tmp_path / "logs"),
        "CP_CONFIG": str(config),
        "CP_WAIT_INTERVAL": "0",
        "CP_STALL_SECONDS": "3",
        "TIER_B_DELETE_WAIT_SECONDS": "60",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    arguments = shlex.split(command)
    return subprocess.run(
        [
            "bash",
            str(DEPLOY),
            "--subscription",
            "sub",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg",
            *arguments,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=180,
    )


def _flux_object_rows(payload: str) -> list[list[str]]:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; tier_b_flux_object_rows',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_tier_b.sh"),
        ],
        capture_output=True,
        check=True,
        text=True,
        input=payload,
        timeout=30,
    )
    return [line.split("\t") for line in result.stdout.splitlines()]


def _formatter_source(path: Path, function: str | None = None) -> str:
    source = path.read_text(encoding="utf-8")
    if function:
        source = source.partition(f"{function}() {{")[2]
    match = re.search(r"python3 -c '\n(.*?)\n'", source, re.DOTALL)
    assert match is not None
    return match.group(1)


def _mask_definitions(source: str) -> tuple[list[tuple[str, str]], ast.FunctionDef]:
    module = ast.parse(source)
    masks = next(
        statement.value
        for statement in module.body
        if isinstance(statement, ast.Assign)
        and any(
            isinstance(target, ast.Name) and target.id == "MASKS" for target in statement.targets
        )
    )
    signature = [
        (ast.literal_eval(entry.elts[0].args[0]), ast.literal_eval(entry.elts[1]))
        for entry in masks.elts
    ]
    mask_data = next(
        statement
        for statement in module.body
        if isinstance(statement, ast.FunctionDef) and statement.name == "mask_data"
    )
    return signature, mask_data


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
        or (call[:2] == ["rest", "--method"] and any(method in call for method in ("put", "patch")))
        for call in calls
    )


def test_flux_formatter_masks_match_site_node_flux() -> None:
    formatter_sources = [
        _formatter_source(ROOT / "scripts/azure-ops.d/_tier_b.sh", "tier_b_flux_object_rows"),
        _formatter_source(ROOT / "scripts/azure-ops.d/_tier_b_site.sh", "tier_b_site_cluster_rows"),
        _formatter_source(ROOT / "scripts/azure-ops.d/_site-node-flux.sh"),
    ]
    definitions = [_mask_definitions(source) for source in formatter_sources]

    assert definitions[0][0] == definitions[1][0] == definitions[2][0]
    assert all(
        ast.dump(mask_data) == ast.dump(definitions[2][1]) for _, mask_data in definitions[:2]
    )


@pytest.mark.parametrize(
    ("command", "options", "message"),
    [
        ("tier-b-up R1a2b3c", {}, "Invalid run ID"),
        ("tier-b-up r1a2b3c badregion", {}, "not supported by LocalBox"),
        ("tier-b-up r1a2b3c", {"tags": {}}, "./deploy.sh prepare"),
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
        (
            "tier-b-up r1a2b3c",
            {"vault_template_deployment": False},
            "platform vault must allow template deployment",
        ),
        ("tier-b-up r1a2b3c", {"quota_free": False}, "free regional and family vCPUs"),
        (
            "tier-b-up r1a2b3c",
            {"quota_total_free": False},
            "regional and family vCPUs",
        ),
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
    calls = _calls(env)
    assert not _has_mutation(calls)
    if options.get("tags") == {}:
        assert not any(
            call[:3] == ["stack", "group", "create"]
            or call[:2] == ["group", "update"]
            or call[:1] == ["deployment"]
            for call in calls
        )


def test_tier_b_up_stops_on_restricted_vm_skus_before_any_write(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["AZ_VM_SKU_RESTRICTIONS"] = json.dumps(
        {
            "Standard_E32s_v6": [{"type": "Location"}],
            "Standard_E32s_v5": [{"type": "Location"}],
        }
    )
    result = _run(f"tier-b-up {RUN} westeurope", env)
    assert result.returncode != 0
    assert "No supported Tier B VM size is available without restrictions" in result.stdout
    assert not _has_mutation(_calls(env))


def test_tier_b_up_falls_back_to_unrestricted_v5_vm_size(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["AZ_VM_SKU_RESTRICTIONS"] = json.dumps({"Standard_E32s_v6": [{"type": "Location"}]})
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; tier_b_select_vm_size swedencentral Standard_E32s_v6',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_tier_b.sh"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "Standard_E32s_v5"


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("tool", "Required tool bicep is unavailable"),
        ("source", "The pinned LocalBox bootstrap source is unreachable"),
        ("image", "The pinned SQL marketplace image is unavailable"),
        ("sku", "The available VM sizes in swedencentral could not be read"),
        (
            "image-read",
            "Could not read the pinned SQL marketplace image (code AuthorizationFailed)",
        ),
    ],
)
def test_tier_b_preflight_failure_stops_before_writes(
    tmp_path: Path, failure: str, message: str
) -> None:
    env = _environment(tmp_path)
    if failure == "tool":
        env["PATH"] = f"{tmp_path}:/usr/bin:/bin"
    elif failure == "source":
        env["AZ_SOURCE_REACHABLE"] = "false"
    elif failure == "image":
        env["AZ_SQL_IMAGE_AVAILABLE"] = "false"
    elif failure == "sku":
        env["AZ_VM_SKU_ERROR"] = "AuthorizationFailed"
    else:
        env["AZ_SQL_IMAGE_ERROR"] = "AuthorizationFailed"
    result = _run(f"tier-b-up {RUN} westeurope", env)
    assert result.returncode == 1
    assert message in result.stdout + result.stderr
    assert "diagnostic-canary" not in result.stdout + result.stderr
    assert not _has_mutation(_calls(env))


@pytest.mark.parametrize("target", ["sku", "image"])
def test_tier_b_preflight_retries_transient_reads(tmp_path: Path, target: str) -> None:
    env = _environment(tmp_path)
    env["AZ_FAKE_FAST_RETRY"] = "true"
    env["AZ_SKU_TRANSIENT_FAILURES" if target == "sku" else "AZ_SQL_TRANSIENT_FAILURES"] = "1"
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "export CP_AZ_RETRY=true; cp_enable_az_retries; unset CP_AZ_RETRY_NOTICE_FD; "
        + (
            "tier_b_select_vm_size swedencentral Standard_E32s_v6"
            if target == "sku"
            else "tier_b_site_require_sql_image swedencentral"
        )
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if target == "sku":
        assert result.stdout.strip() == "Standard_E32s_v6"
    assert "diagnostic-canary" not in result.stdout + result.stderr
    calls = _calls(env)
    assert (
        sum(
            call[:2] == ["vm", "list-skus"]
            if target == "sku"
            else call[:3] == ["vm", "image", "show"]
            for call in calls
        )
        == 2
    )
    assert not _has_mutation(calls)


@pytest.mark.parametrize(("days", "expected"), [("1", 1700086400), ("3", 1700259200)])
def test_tier_b_secret_expiry_uses_portable_epoch_arithmetic(days: str, expected: int) -> None:
    command = (
        "source scripts/azure-ops.d/_tier_b.sh; "
        'date() { [ "$*" = "-u +%s" ] || return 1; echo 1700000000; }; '
        f"CP_TIER_B_SECRET_EXPIRY_DAYS={days}; tier_b_secret_expiry"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == str(expected)


def test_tier_b_up_writes_the_secret_before_creating_the_stack(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        resources=[
            {
                "type": "Microsoft.AzureStackHCI/clusters",
                "name": "localboxcluster",
                "id": "/clusters/localboxcluster",
                "properties": {"provisioningState": "Succeeded"},
            },
            {
                "type": "Microsoft.ResourceConnector/appliances",
                "name": "localbox-appliance",
                "id": "/appliances/localbox-appliance",
                "properties": {"status": "Running"},
            },
            {
                "type": "Microsoft.ExtendedLocation/customLocations",
                "name": "jumpstart",
                "id": CUSTOM_LOCATION_ID,
                "properties": {"provisioningState": "Succeeded"},
            },
        ],
    )
    env["AZ_RESOURCES_AFTER_CREATE"] = "true"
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
    assert result.stdout.splitlines()[-2:] == [
        "deployed",
        "RESULT command=tier-b-up status=ok exit=0",
    ]
    logged = json.dumps(calls)
    assert "adminPassword" not in logged
    assert "test-only" not in logged
    stack_create_call = next(call for call in calls if call[:3] == ["stack", "group", "create"])
    assert stack_create_call[stack_create_call.index("--deny-settings-mode") + 1] == "none"
    assert "--deny-settings-excluded-actions" not in stack_create_call
    assert any(
        re.fullmatch(r"createdAt=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value)
        for value in stack_create_call
    )
    assert f"cp-admin-secret-version={FIXTURE_VERSION}" in stack_create_call
    parameters = json.loads(Path(env["AZ_PARAMETERS_AT_STACK"]).read_text(encoding="utf-8"))
    assert "governanceTags" not in parameters["parameters"]
    assert (
        parameters["parameters"]["adminPassword"]["reference"]["secretVersion"] == FIXTURE_VERSION
    )
    assert not any(
        value.startswith("CostControl=") or value.startswith("SecurityControl=")
        for value in stack_create_call
    )
    extension_show = next(
        i for i, call in enumerate(calls) if call[:3] == ["vm", "extension", "show"]
    )
    extension_delete = next(
        i for i, call in enumerate(calls) if call[:3] == ["vm", "extension", "delete"]
    )
    assert extension_show < extension_delete
    assert "Succeeded, removed" in result.stdout
    password = json.loads(Path(env["AZ_SECRET_BODY"]).read_text(encoding="utf-8"))["properties"][
        "value"
    ]
    assert len(password) == 48
    assert re.fullmatch(r"[A-Za-z0-9!#*+\-_?@]{48}", password)
    assert any(char in "!#*+-_?@" for char in password)


@pytest.mark.parametrize(
    "provider",
    [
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
    ],
)
def test_tier_b_up_requires_each_provider(tmp_path: Path, provider: str) -> None:
    env = _environment(tmp_path, unregistered=provider)
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    assert provider in result.stdout
    assert not _has_mutation(_calls(env))


def test_tier_b_up_fails_if_successful_extension_cannot_be_removed(tmp_path: Path) -> None:
    env = _environment(tmp_path, extension_delete_fail=True, stack_state="Succeeded")
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    assert "Tier B stack state: succeeded" in result.stdout
    assert "Could not remove the bootstrap extension." in result.stdout


def test_tier_b_up_failure_disables_secret_through_management_plane(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_create_fail=True)
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    calls = _calls(env)
    patch_call = next(
        call for call in calls if call[:2] == ["rest", "--method"] and "patch" in call
    )
    assert patch_call[patch_call.index("--url") + 1].startswith(
        "https://management.azure.com/subscriptions/sub/resourceGroups/rg/"
    )
    assert Path(env["AZ_SECRET_STATE"]).read_text(encoding="utf-8") == "disabled"
    assert (
        "Disabled resource: Microsoft.KeyVault/vaults/secrets tierb-r1a2b3c-admin" in result.stdout
    )


def test_tier_b_submit_failure_reports_operations_once(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_create_fail=True)
    env["AZ_STACK_FAILURE_REPORT"] = "true"
    env["AZ_FAILED_OPERATIONS"] = json.dumps(
        [
            {
                "properties": {
                    "provisioningState": "Failed",
                    "targetResource": {"resourceType": "Example/type", "resourceName": "item"},
                    "statusCode": "BadRequest",
                    "statusMessage": {"error": {"code": "SkuNotAvailable", "message": "failed"}},
                }
            }
        ]
    )
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode == 1
    assert result.stdout.count("| Resource type | Name | Status | Code | Message |") == 1
    assert result.stdout.count("SkuNotAvailable") == 1
    assert "Tier B stack state:" in result.stdout


def _mock_host_wait(tmp_path: Path) -> None:
    bash = tmp_path / "bash"
    bash.write_text(
        """#!/usr/bin/env python3
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
if args and args[0].endswith("/tier-b-status.sh"):
    if args[-1] == "--wait" and os.environ.get("TEST_HOST_DEADLINE") == "true":
        raise SystemExit(75)
    if args[-1] == "--wait" and os.environ.get("TEST_HOST_DEADLINE") == "no-progress":
        raise SystemExit(1)
    if len(args) == 2 and os.environ.get("TEST_SNAPSHOTS"):
        counter = Path(os.environ["AZ_LOG"] + ".snapshots")
        n = int(counter.read_text()) if counter.exists() else 0
        counter.write_text(str(n + 1))
        time.sleep(1)
        snapshots = os.environ["TEST_SNAPSHOTS"].split(",")
        value = snapshots[min(n, len(snapshots) - 1)]
        if value == "deployed" or value == "failed":
            print(value)
        else:
            print("[Build cluster - Step " + value + "/11]")
            print("deploying")
        raise SystemExit(0)
os.execv("/bin/bash", ["bash", *args])
""",
        encoding="utf-8",
    )
    bash.chmod(0o755)


@pytest.mark.parametrize("hour", ["17", "18", "23"])
def test_tier_b_up_has_no_midnight_guard(tmp_path: Path, hour: str) -> None:
    env = _environment(tmp_path, tags={})
    env["TEST_UTC_HOUR"] = hour
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    assert "nightly stop" not in result.stdout
    assert not _has_mutation(_calls(env))


def test_tier_b_up_at_2330_reaches_platform_prerequisite(tmp_path: Path) -> None:
    env = _environment(tmp_path, platform_state="Failed", tags={})
    env["TEST_UTC_HOUR"] = "23"
    env["TEST_UTC_MINUTE"] = "30"
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    assert "nightly stop" not in result.stdout
    assert "The platform stack must have succeeded" in result.stdout
    assert not _has_mutation(_calls(env))


def test_tier_b_up_force_is_accepted_no_op(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["TEST_UTC_HOUR"] = "23"
    env["TEST_HOST_DEADLINE"] = "true"
    Path(env["AZ_EXTENSION_REMOVED"]).write_text("yes", encoding="utf-8")
    _mock_host_wait(tmp_path)
    result = _run(f"tier-b-up {RUN} --force", env)
    assert result.returncode == 75, result.stdout + result.stderr
    assert "nightly stop" not in result.stdout
    assert f"Tier B reached the maximum run time; resume with tier-b-up {RUN} --force." in (
        result.stdout
    )
    assert (
        f'RESULT command=tier-b-up status=incomplete exit=75 resume="tier-b-up {RUN} --force"'
    ) in result.stdout
    assert not _has_mutation(_calls(env))
    assert not any(call[:3] == ["vm", "extension", "delete"] for call in _calls(env))


def test_tier_b_up_force_reapplies_with_the_tagged_secret_version(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        stack_state="Failed",
        bootstrap_extension_state="Failed",
        stack_tags={
            "cp-admin-secret-version": FIXTURE_VERSION,
            "cp-localbox-principals": PROVIDER_ID,
            "customTag": "keep-me",
        },
    )
    env["AZ_EXTENSION_STATE_AFTER_CREATE"] = "Succeeded"
    env["TEST_HOST_DEADLINE"] = "true"
    _mock_host_wait(tmp_path)
    result = _run(f"tier-b-up {RUN} --force", env)
    assert result.returncode == 75, result.stdout + result.stderr
    calls = _calls(env)
    assert any(call[:3] == ["stack", "group", "create"] for call in calls)
    assert not any(call[:2] == ["rest", "--method"] and "put" in call for call in calls)
    parameters = json.loads(Path(env["AZ_PARAMETERS_AT_STACK"]).read_text(encoding="utf-8"))
    assert (
        parameters["parameters"]["adminPassword"]["reference"]["secretVersion"] == FIXTURE_VERSION
    )
    tags = json.loads(Path(env["AZ_STACK_TAGS"]).read_text(encoding="utf-8"))
    assert tags["cp-admin-secret-version"] == FIXTURE_VERSION
    assert tags["cp-localbox-principals"] == PROVIDER_ID
    assert tags["customTag"] == "keep-me"


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"stack_tags": {}}, "secret version is unavailable"),
        ({"bootstrap_extension_state": "Succeeded"}, "not confirmed failed"),
        (
            {
                "resources": [
                    {
                        "type": "Microsoft.HybridCompute/machines",
                        "name": "AzLHOST2",
                        "id": "/machines/AzLHOST2",
                    }
                ]
            },
            "Azure Arc host machines exist",
        ),
        (
            {
                "resources": [
                    {
                        "type": "Microsoft.AzureStackHCI/clusters",
                        "name": "localboxcluster",
                        "id": "/subscriptions/sub/resourceGroups/rg/providers/"
                        "Microsoft.AzureStackHCI/clusters/localboxcluster",
                    }
                ]
            },
            "LocalBox deployment settings exist",
        ),
        (
            {
                "resources": [
                    {
                        "type": "Microsoft.AzureStackHCI/clusters",
                        "name": "localboxcluster",
                        "id": "/subscriptions/sub/resourceGroups/rg/providers/"
                        "Microsoft.AzureStackHCI/clusters/localboxcluster",
                    }
                ],
                "deployment_settings_present": False,
                "resource_show_fail": True,
            },
            "Could not verify LocalBox deployment settings",
        ),
    ],
)
def test_tier_b_up_force_requires_safe_reapply_evidence(
    tmp_path: Path, options: dict[str, Any], expected: str
) -> None:
    options = {
        "stack_tags": {"cp-admin-secret-version": FIXTURE_VERSION},
        "bootstrap_extension_state": "Failed",
        **options,
    }
    env = _environment(tmp_path, stack_state="Failed", **options)
    result = _run(f"tier-b-up {RUN} --force", env)
    assert result.returncode == 1, result.stdout + result.stderr
    assert expected in result.stdout
    assert f"./deploy.sh tier-b-down {RUN}" in result.stdout
    calls = _calls(env)
    assert not any(call[:3] == ["stack", "group", "create"] for call in calls)
    assert not any(call[:2] == ["rest", "--method"] and "put" in call for call in calls)


def test_tier_b_up_does_not_report_unwritten_marker(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["TEST_HOST_DEADLINE"] = "true"
    Path(env["AZ_EXTENSION_REMOVED"]).write_text("yes", encoding="utf-8")
    _mock_host_wait(tmp_path)
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode == 75
    assert (
        f'RESULT command=tier-b-up status=incomplete exit=75 resume="tier-b-up {RUN}"'
    ) in result.stdout


def test_tier_b_up_does_not_continue_without_progress(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["TEST_HOST_DEADLINE"] = "no-progress"
    Path(env["AZ_EXTENSION_REMOVED"]).write_text("yes", encoding="utf-8")
    _mock_host_wait(tmp_path)
    result = _run(f"tier-b-up {RUN}", env)
    assert result.returncode != 0
    assert not _has_mutation(_calls(env))


@pytest.mark.parametrize("mode", ["operation", "substatuses"])
def test_tier_b_bootstrap_active_operation_does_not_stall(tmp_path: Path, mode: str) -> None:
    count = tmp_path / "count"
    command = f"""
source scripts/azure-ops.d/_tier_b_site.sh
source <(sed '/^source .*_tier_b_site.sh/d; $d' scripts/azure-ops.d/tier-b-up.sh)
RG_SITE=rg; TIER_B_STACK=host; CP_STALL_SECONDS=2; CP_WAIT_INTERVAL=0
unset SECONDS; SECONDS=0
cp_remaining() {{ echo 60; }}
cp_sleep() {{ SECONDS=$((SECONDS + 1)); }}
tier_b_host_stack_state() {{
  local n=0
  [ ! -f {shlex.quote(str(count))} ] || n="$(cat {shlex.quote(str(count))})"
  printf '%s' "$((n + 1))" > {shlex.quote(str(count))}
  if (( n < 7 )); then echo deploying; else echo succeeded; fi
}}
tier_b_site_stack_progress() {{ printf 'deploying\\n[]\\n'; }}
tier_b_site_stack_observe() {{
  echo '{{"active":{str(mode == "operation").lower()},"snapshot":[]}}'
}}
tier_b_extension_present() {{ return 1; }}
az() {{
  if [ "{mode}" = substatuses ]; then
    printf '{{"instanceView":{{"substatuses":[{{"code":"Progress/%s"}}]}}}}\\n' "$SECONDS"
  else
    echo '{{}}'
  fi
}}
status=0
tier_b_wait_bootstrap {RUN} || status=$?
printf 'status=%s\\n' "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "status=0" in result.stdout
    assert int(count.read_text()) == 8
    assert "stalled" not in result.stdout


def test_tier_b_bootstrap_stall_reports_and_returns_four() -> None:
    command = f"""
source scripts/azure-ops.d/_tier_b_site.sh
source <(sed '/^source .*_tier_b_site.sh/d; $d' scripts/azure-ops.d/tier-b-up.sh)
RG_SITE=rg; TIER_B_STACK=host; CP_STALL_SECONDS=2; CP_WAIT_INTERVAL=0
unset SECONDS; SECONDS=0
cp_remaining() {{ echo 60; }}
cp_sleep() {{ SECONDS=$((SECONDS + 1)); }}
tier_b_host_stack_state() {{ echo deploying; }}
tier_b_site_stack_progress() {{ return 1; }}
tier_b_report_stack_failure() {{ echo failure-report; }}
az() {{ echo '{{}}'; }}
tier_b_wait_bootstrap {RUN}
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "Tier B bootstrap stalled" in result.stdout
    assert "failure-report" in result.stdout


def _host_wait(
    tmp_path: Path, snapshots: list[str], **settings: str
) -> subprocess.CompletedProcess[str]:
    for index, snapshot in enumerate(snapshots):
        (tmp_path / str(index)).write_text(snapshot, encoding="utf-8")
    script = """
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-status.sh)
unset SECONDS; SECONDS=0
bash() {
  local n=0
  [ ! -f "$TEST_DIR/count" ] || n="$(cat "$TEST_DIR/count")"
  printf '%s' "$((n + 1))" > "$TEST_DIR/count"
  [ -f "$TEST_DIR/$n" ] || n=$((TEST_COUNT - 1))
  if [ "$(cat "$TEST_DIR/$n")" = "__ERROR__" ]; then
    if [ -n "${TEST_FAILED_READ_DELAY:-}" ]; then /bin/sleep "$TEST_FAILED_READ_DELAY"; fi
    echo "partial-snapshot-canary"
    return 1
  fi
  cat "$TEST_DIR/$n"
}
cp_sleep() { SECONDS=$((SECONDS + 1)); }
tier_b_status_wait r1a2b3c
"""
    return subprocess.run(
        ["bash", "-c", script],
        cwd=ROOT,
        env=os.environ
        | {
            "TEST_DIR": str(tmp_path),
            "TEST_COUNT": str(len(snapshots)),
            "CP_HOST_STALL_SECONDS": "2",
            "CP_WAIT_INTERVAL": "0",
        }
        | settings,
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def test_tier_b_status_wait_tracks_deployment_steps(tmp_path: Path) -> None:
    snapshots = [
        f"## Azure Local instance\n| Deployment | Step {i} | Succeeded | |\n"
        "[Build cluster - Step 1/11]\ndeploying\n"
        for i in range(7)
    ] + ["deployed\n"]
    result = _host_wait(tmp_path, snapshots)
    assert result.returncode == 0, result.stdout + result.stderr
    assert int((tmp_path / "count").read_text()) == 8


def test_tier_b_status_wait_tracks_new_step_headers(tmp_path: Path) -> None:
    snapshots = [f"[Build cluster - Step {i}/11]\ndeploying\n" for i in range(1, 8)] + [
        "deployed\n"
    ]
    result = _host_wait(tmp_path, snapshots)
    assert result.returncode == 0, result.stdout + result.stderr
    assert int((tmp_path / "count").read_text()) == 8


def test_tier_b_status_wait_retries_failed_snapshot_read(tmp_path: Path) -> None:
    snapshots = [
        "[Build cluster - Step 1/11]\ndeploying\n",
        "__ERROR__",
        "[Build cluster - Step 2/11]\ndeploying\n",
        "deployed\n",
    ]
    result = _host_wait(tmp_path, snapshots, TEST_FAILED_READ_DELAY="3")
    assert result.returncode == 0, result.stdout + result.stderr
    assert int((tmp_path / "count").read_text()) == 4
    assert "partial-snapshot-canary" not in result.stdout + result.stderr


def test_tier_b_status_wait_failed_read_does_not_reset_stall(tmp_path: Path) -> None:
    snapshot = "[Build cluster - Step 1/11]\ndeploying\n"
    result = _host_wait(tmp_path, [snapshot, "__ERROR__", snapshot])
    assert result.returncode == 4
    assert int((tmp_path / "count").read_text()) == 3
    assert "partial-snapshot-canary" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "row",
    [
        "| localcluster-deploy | Running | |",
        "| Deployment | Running |",
        "| Operation | Updating |",
        "| Operation | Provisioning |",
    ],
)
def test_tier_b_status_wait_active_operation_does_not_stall(tmp_path: Path, row: str) -> None:
    snapshot = f"## Azure Local instance\n{row}\n[Build cluster - Step 1/11]\ndeploying\n"
    result = _host_wait(tmp_path, [snapshot] * 7 + ["deployed\n"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert int((tmp_path / "count").read_text()) == 8


def test_tier_b_status_wait_distinguishes_stall_and_deadline(tmp_path: Path) -> None:
    snapshot = "[Build cluster - Step 3/11]\ndeploying\n"
    result = _host_wait(tmp_path, [snapshot])
    assert result.returncode == 4
    assert "stalled" in result.stderr
    assert "Step 3/11" in result.stdout
    result = _host_wait(tmp_path, [snapshot], CP_MAX_MINUTES="0")
    assert result.returncode == 75
    assert "stalled" not in result.stderr


def test_tier_b_status_wait_fails_on_terminal_failure(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    _mock_host_wait(tmp_path)
    env.update(TEST_SNAPSHOTS="failed", CP_HOST_WAIT_SECONDS="10")
    result = _run(f"tier-b-status {RUN} --wait", env)
    assert result.returncode != 0
    assert result.stdout.splitlines()[-2:] == [
        "failed",
        "RESULT command=tier-b-status status=failed exit=1",
    ]
    assert "stalled" not in result.stdout


def test_localbox_principal_merge_and_tag_write_failure() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
RG_SITE=rg; TIER_B_STACK=cp-tierb-r1a2b3c
az() {
  case "$1 $2 $3" in
    "stack group show")
      echo '{"tags":{"cp-localbox-principals":"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"}}' ;;
    "resource list --resource-group")
      echo '[{"type":"Microsoft.HybridCompute/machines","name":"AzLHOST2","id":"/machine"}]' ;;
    "resource show --ids") echo bbbbbbbb-cccc-4ddd-8eee-ffffffffffff ;;
    "group show --name") echo /subscriptions/sub/resourceGroups/rg ;;
    "tag update --resource-id")
      expected=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee,bbbbbbbb-cccc-4ddd-8eee-ffffffffffff
      [[ " $* " == *" cp-localbox-principals=$expected "* ]] || return 5
      return "${TAG_FAILURE:-0}" ;;
    *) return 8 ;;
  esac
}
tier_b_save_localbox_principals || exit 10
TAG_FAILURE=1
if tier_b_save_localbox_principals; then exit 11; fi
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Could not save LocalBox machine identities" in result.stderr


def test_localbox_principal_live_read_skips_stack() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
RG_SITE=rg
az() {
  case "$1 $2" in
    "resource list")
      echo '[{"type":"Microsoft.HybridCompute/machines","name":"AzLHOST1","id":"/machine"}]' ;;
    "resource show") echo aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee ;;
    *) return 8 ;;
  esac
}
tier_b_localbox_principals --skip-stack || exit 10
printf '%s %s\\n' "$TIER_B_PRINCIPALS_STACK" "${TIER_B_PRINCIPALS[*]}"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "false aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def test_host_probe_tag_failure_is_fatal_and_does_not_print_snapshot() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-status.sh)
bash() { echo snapshot-canary; }
tier_b_save_localbox_principals() { echo "tag write failed" >&2; return 1; }
TIER_B_CAPTURE_PRINCIPALS=true
TIER_B_STATUS_FINGERPRINT=""
status=0
tier_b_status_probe r1a2b3c || status=$?
printf 'status=%s latest=%s\\n' "$status" "$TIER_B_STATUS_LATEST"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0
    assert result.stdout == "status=2 latest=\n"
    assert "snapshot-canary" not in result.stderr


def test_unknown_role_rows_exclude_attributed_and_other_scopes() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
RG_SITE=rg
az() {
  case "$1 $2 $3" in
    "group show --name") echo /subscriptions/sub/resourceGroups/rg ;;
    "role assignment list")
      echo '[{"name":"saved","scope":"/subscriptions/sub/resourceGroups/rg",
              "principalType":"Unknown","principalId":"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"},
             {"name":"other","scope":"/subscriptions/sub/resourceGroups/rg",
              "principalType":"Unknown","principalId":"bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"},
             {"name":"nested","scope":"/subscriptions/sub/resourceGroups/rg/nested",
              "principalType":"Unknown","principalId":"cccccccc-dddd-4eee-8fff-aaaaaaaaaaaa"},
             {"name":"known","scope":"/subscriptions/sub/resourceGroups/rg",
              "principalType":"ServicePrincipal",
              "principalId":"dddddddd-eeee-4fff-8aaa-bbbbbbbbbbbb"}]' ;;
    *) return 1 ;;
  esac
}
tier_b_unknown_role_rows '["aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"]'
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "other\treview and remove manually\n"


def test_principals_survive_interrupted_role_cleanup_without_machines() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-down.sh)
RG_SITE=rg; TIER_B_STACK=cp-tierb-r1a2b3c
SAVED_STACK_TAG=""; machines=true; fail=true; deleted=""
az() {
  case "$1 $2 $3" in
    "stack group show") printf '{"tags":{"cp-localbox-principals":"%s"}}\\n' "$SAVED_STACK_TAG" ;;
    "resource list --resource-group")
      if [ "$machines" = true ]; then
        echo '[{"type":"Microsoft.HybridCompute/machines","name":"AzLHOST1","id":"/machine"}]'
      else echo '[]'; fi ;;
    "resource show --ids") echo aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee ;;
    "group show --name")
      if [[ " $* " == *" --query tags "* ]]; then echo '{}'
      else echo /subscriptions/sub/resourceGroups/rg; fi ;;
    "tag update --resource-id")
      while [ "$1" != "--tags" ]; do shift; done
      SAVED_STACK_TAG="${2#*=}" ;;
    "role assignment list")
      echo '[{"id":"/saved","name":"saved","scope":"/subscriptions/sub/resourceGroups/rg",
              "principalType":"Unknown","principalId":"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"},
             {"id":"/other","name":"other","scope":"/subscriptions/sub/resourceGroups/rg",
              "principalType":"Unknown","principalId":"bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"}]' ;;
    "role assignment delete")
      [ "$fail" = false ] || return 1
      deleted="$deleted $5" ;;
    *) return 1 ;;
  esac
}
tier_b_read_localbox_principals || exit 10
if tier_b_remove_localbox_roles; then exit 11; fi
[[ "$SAVED_STACK_TAG" = aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee ]] || exit 12
machines=false; fail=false
tier_b_read_localbox_principals || exit 13
tier_b_remove_localbox_roles || exit 14
[[ "$deleted" = " /saved" ]] || exit 15
known="$(printf '%s\\n' "${TIER_B_ROLE_PRINCIPALS[@]}" | jq -Rsc 'split("\\n")')"
tier_b_unknown_role_rows "$known"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "other\treview and remove manually" in result.stdout
    assert "saved\treview and remove manually" not in result.stdout


def test_host_probe_retries_transient_identity_read_without_signal() -> None:
    command = """
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-status.sh)
RG_SITE=rg; TIER_B_CAPTURE_PRINCIPALS=true; TIER_B_STATUS_FINGERPRINT=prior
az() { echo 'ERROR: (ServiceUnavailable) untrusted-canary' >&2; return 1; }
bash() { echo snapshot-canary; }
status=0
tier_b_status_probe r1a2b3c || status=$?
printf 'status=%s latest=%s\\n' "$status" "$TIER_B_STATUS_LATEST"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0
    assert result.stdout == "prior\nstatus=1 latest=\n"
    assert "canary" not in result.stderr


@pytest.mark.parametrize(
    (
        "instance_state",
        "deployment_state",
        "bridge_state",
        "custom_state",
        "steps",
        "validation_steps",
        "power",
        "summary",
    ),
    [
        (
            "Deploying",
            "InProgress",
            "Creating",
            "Creating",
            [],
            [],
            "PowerState/running",
            "deploying",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [{"name": "Deploy", "status": "Error", "error": {"code": "StepFailed"}}],
            [],
            "PowerState/running",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [{"name": "Deploy", "status": "Success"}],
            [{"name": "Validate", "status": "Failed", "error": {"code": "ValidationFailed"}}],
            "PowerState/running",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [{"name": "Validate", "status": "Succeeded"}],
            [],
            "PowerState/running",
            "deployed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Creating",
            [{"name": "Validate", "status": "Succeeded"}],
            [],
            "PowerState/running",
            "deploying",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "PowerState/deallocated",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "PowerState/deallocating",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "PowerState/stopped",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "PowerState/stopping",
            "failed",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "PowerState/starting",
            "deploying",
        ),
        (
            "Succeeded",
            "Succeeded",
            "Running",
            "Succeeded",
            [],
            [],
            "",
            "deploying",
        ),
    ],
)
def test_tier_b_status_limits_output_and_reports_summary(
    tmp_path: Path,
    instance_state: str,
    deployment_state: str,
    bridge_state: str,
    custom_state: str,
    steps: list[dict[str, Any]],
    validation_steps: list[dict[str, Any]],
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
            "id": (
                "/subscriptions/sub/resourceGroups/rg/providers/"
                "Microsoft.HybridCompute/machines/AzLHOST1"
            ),
            "properties": {"status": "Connected"},
        },
        {
            "type": "Microsoft.ResourceConnector/appliances",
            "name": "localbox-appliance",
            "id": (
                "/subscriptions/sub/resourceGroups/rg/providers/"
                "Microsoft.ResourceConnector/appliances/localbox-appliance"
            ),
            "properties": {"status": bridge_state},
        },
        {
            "type": "Microsoft.ExtendedLocation/customLocations",
            "name": "jumpstart",
            "id": CUSTOM_LOCATION_ID,
            "properties": {"provisioningState": custom_state},
        },
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        instance_state=instance_state,
        bridge_state=bridge_state,
        steps=steps,
        validation_steps=validation_steps,
        deployment_state=deployment_state,
        power=power,
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-2:] == [
        summary,
        "RESULT command=tier-b-status status=ok exit=0",
    ]
    assert "[Build cluster - Step 1/11]" in result.stdout
    assert result.stdout.count("[Build cluster - Step 3/11]") == 1
    assert "Connected" in result.stdout
    for canary in ("password-canary", "token-canary", "10.99.0.4"):
        assert canary not in result.stdout
    if any(step["status"] in {"Error", "Failed"} for step in [*steps, *validation_steps]):
        assert "StepFailed" in result.stdout or "ValidationFailed" in result.stdout
        assert "password-canary" not in result.stdout
    assert not _has_mutation(_calls(env))
    calls = _calls(env)
    assert sum(call[:2] == ["resource", "show"] for call in calls) >= 4
    assert any(call[:2] == ["vm", "run-command"] for call in calls)


def test_tier_b_flux_object_rows_reports_only_noncompliant_objects() -> None:
    configurations = [
        {
            "name": "platform",
            "statuses": [
                {
                    "kind": "Kustomization",
                    "namespace": "flux-system",
                    "name": "ready-app",
                    "complianceState": "Compliant",
                },
                {
                    "kind": "Kustomization",
                    "namespace": "flux-system",
                    "name": "broken-app",
                    "complianceState": "NonCompliant",
                    "statusConditions": [
                        {
                            "type": "Healthy",
                            "status": "False",
                            "reason": "DependencyNotReady",
                            "message": "dependency has not reconciled",
                        },
                        {
                            "type": "Ready",
                            "status": "False",
                            "reason": "BuildFailed",
                            "message": "unable to build source",
                        },
                        {
                            "type": "Reconciling",
                            "status": "True",
                            "reason": "Progressing",
                            "message": "not a failure",
                        },
                    ],
                },
                {
                    "kind": "HelmRelease",
                    "namespace": "apps",
                    "name": "broken-chart",
                    "complianceState": "NonCompliant",
                    "statusConditions": [
                        {
                            "type": "Ready",
                            "status": "True",
                            "reason": "ReconciliationSucceeded",
                            "message": "release is ready",
                        }
                    ],
                    "helmReleaseProperties": {"failureCount": 2},
                },
            ],
        }
    ]

    assert _flux_object_rows(json.dumps(configurations)) == [
        [
            "platform",
            "Kustomization flux-system/broken-app",
            "NonCompliant",
            "Ready False BuildFailed: unable to build source; "
            "Healthy False DependencyNotReady: dependency has not reconciled",
        ],
        [
            "platform",
            "HelmRelease apps/broken-chart",
            "NonCompliant",
            "Ready True ReconciliationSucceeded: release is ready (Helm failures: 2)",
        ],
    ]


def test_tier_b_flux_object_rows_reports_configuration_errors() -> None:
    configurations = [
        {
            "name": "platform",
            "complianceState": "Failed",
            "errorMessage": "configuration could not be retrieved",
        }
    ]

    assert _flux_object_rows(json.dumps(configurations)) == [
        ["platform", "configuration", "Failed", "configuration could not be retrieved"]
    ]


def test_tier_b_flux_object_rows_sanitises_and_limits_each_value() -> None:
    long_value = "x" * 450
    long_message = "diagnostic phrase " * 30
    configuration = {
        "name": long_value,
        "statuses": [
            {
                "kind": long_value,
                "namespace": long_value,
                "name": long_value,
                "complianceState": long_value,
                "statusConditions": [
                    {
                        "type": "Ready",
                        "status": "False",
                        "reason": "Failed",
                        "message": "one|two\tthree`four\nfive " + long_message,
                    }
                ],
            }
        ],
    }

    rows = _flux_object_rows(json.dumps([configuration]))
    assert len(rows) == 1
    assert [len(value) for value in rows[0]] == [400, 400, 400, 400]
    assert all(not any(char in value for char in "|`\r\n") for value in rows[0])
    assert "one two three four five" in rows[0][3]


@pytest.mark.parametrize("payload", ["not JSON", "[]"])
def test_tier_b_flux_object_rows_ignores_invalid_or_empty_input(payload: str) -> None:
    assert _flux_object_rows(payload) == []


def test_tier_b_flux_object_rows_accepts_one_configuration_object() -> None:
    configuration = {
        "name": "platform",
        "statuses": [
            {
                "kind": "Kustomization",
                "namespace": "flux-system",
                "name": "apps",
                "complianceState": "NonCompliant",
            }
        ],
    }

    assert _flux_object_rows(json.dumps(configuration)) == [
        ["platform", "Kustomization flux-system/apps", "NonCompliant", "-"]
    ]


def test_tier_b_flux_object_rows_limits_output_to_twenty_objects() -> None:
    configuration = {
        "name": "platform",
        "statuses": [
            {
                "kind": "Kustomization",
                "namespace": "apps",
                "name": str(index),
                "complianceState": "NonCompliant",
            }
            for index in range(25)
        ],
    }

    rows = _flux_object_rows(json.dumps([configuration]))
    assert len(rows) == 20
    assert rows[0][1] == "Kustomization apps/0"
    assert rows[-1][1] == "Kustomization apps/19"


@pytest.mark.parametrize(
    ("compliance_state", "has_object_table"),
    [("Compliant", False), ("NonCompliant", True)],
)
def test_tier_b_status_prints_flux_object_table_only_for_noncompliant_objects(
    tmp_path: Path, compliance_state: str, has_object_table: bool
) -> None:
    object_path = "Kustomization/" + "n" * 25 + "/" + "a" * 25
    encoded_value = "A" * 48
    token = "eyJ" + "A" * 8 + ".payload"
    identifier = "11111111-2222-4333-8444-555555555555"
    address = "192.0.2.7"
    diagnostic_message = (
        f"reconcile failed for {object_path} with {token}, {identifier}, {address}, "
        f"and {encoded_value}"
    )
    env = _environment(
        tmp_path,
        stack_state="Succeeded",
        flux_configurations=[
            {
                "name": "platform",
                "complianceState": compliance_state,
                "statuses": [
                    {
                        "kind": "Kustomization",
                        "namespace": "flux-system",
                        "name": "apps",
                        "complianceState": compliance_state,
                        "statusConditions": [
                            {
                                "type": "Ready",
                                "status": "False",
                                "reason": "BuildFailed",
                                "message": diagnostic_message,
                            },
                            {
                                "type": "Healthy",
                                "status": "False",
                                "reason": "unsafe reason",
                                "message": diagnostic_message,
                            },
                        ],
                    }
                ],
            }
        ],
    )

    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ("Object not compliant" in result.stdout) is has_object_table
    if has_object_table:
        assert "Kustomization flux-system/apps" in result.stdout
        assert "BuildFailed" in result.stdout
        assert "Healthy False withheld:" in result.stdout
        assert object_path in result.stdout
        for value in (token, identifier, address, encoded_value):
            assert value not in result.stdout
        for replacement in ("<token>", "<id>", "<ip>", "<data>"):
            assert replacement in result.stdout
    else:
        assert "Kustomization flux-system/apps" not in result.stdout


def test_tier_b_status_logs_only_error_categories(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        stack_state="Succeeded",
        vm_message=(
            "__TIERB_STEP:2/11\\n__TIERB_ERROR:is corrupt\\n"
            "__TIERB_ERROR:Write-Error\\npassword-canary token-canary 10.99.0.4"
        ),
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0
    assert "Errors in logs: yes" in result.stdout
    assert "Log error categories: is corrupt, Write-Error" in result.stdout
    for canary in ("password-canary", "token-canary", "10.99.0.4"):
        assert canary not in result.stdout


def test_tier_b_status_allows_documented_progress_and_step_names(tmp_path: Path) -> None:
    resources = [
        _resource(
            "Microsoft.AzureStackHCI/clusters",
            "localboxcluster",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/clusters/localboxcluster",
            properties={"provisioningState": "Deploying"},
        ),
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        vm_progress="Creating Management VM (AzLMGMT)",
        steps=[{"name": "Create VM (AzLMGMT), 'nested':", "status": "InProgress"}],
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Creating Management VM (AzLMGMT)" in result.stdout
    assert "Create VM (AzLMGMT), 'nested':" in result.stdout


def test_tier_b_status_reports_localbox_resource_group_deployments(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        stack_state="Succeeded",
        group_deployments={
            "localcluster-validate": {
                "properties": {
                    "provisioningState": "Failed",
                    "error": {"code": "ValidationDeploymentFailed", "message": "secret-canary"},
                }
            },
            "localcluster-deploy": {"properties": {"provisioningState": "Running"}},
        },
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "localcluster-validate" in result.stdout
    assert "ValidationDeploymentFailed" in result.stdout
    assert "localcluster-deploy" in result.stdout
    assert "secret-canary" not in result.stdout
    assert result.stdout.splitlines()[-2:] == [
        "failed",
        "RESULT command=tier-b-status status=ok exit=0",
    ]


def test_tier_b_status_reports_host_power_events(tmp_path: Path) -> None:
    vm_id = (
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/"
        f"virtualMachines/tierb-{RUN}"
    )
    schedule_name = f"shutdown-computevm-tierb-{RUN}"
    resources = [
        _resource("Microsoft.Compute/virtualMachines", f"tierb-{RUN}", vm_id),
        _resource(
            "Microsoft.DevTestLab/schedules",
            schedule_name,
            f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.DevTestLab/schedules/{schedule_name}",
            properties={
                "status": "Enabled",
                "dailyRecurrence": {"time": "0100"},
                "timeZoneId": "W. Europe Standard Time",
                "targetResourceId": vm_id,
            },
        ),
    ]
    deallocate = "Microsoft.Compute/virtualMachines/deallocate/action"
    application = "0f0e0d0c-0b0a-0908-0706-050403020100"
    activity = [
        {
            "eventTimestamp": "2026-12-06T00:00:12.5Z",
            "operationName": {"value": deallocate},
            "status": {"value": "Succeeded"},
            "caller": application,
        },
        {
            "eventTimestamp": "2026-12-06T00:00:01Z",
            "operationName": {"value": deallocate},
            "status": {"value": "Started"},
            "caller": application,
        },
        {
            "eventTimestamp": "2026-12-05T22:10:00Z",
            "operationName": {"value": "Microsoft.Compute/virtualMachines/start/action"},
            "status": {"value": "Succeeded"},
            "caller": "person-canary@example.com",
        },
        {
            "eventTimestamp": "2026-12-05T22:20:00Z",
            "operationName": {"value": "Microsoft.Compute/virtualMachines/write"},
            "status": {"value": "Succeeded"},
            "caller": "person-canary@example.com",
        },
    ]
    policies = [
        {
            "displayName": "Configure virtual machines to shut down daily",
            "enforcementMode": "Default",
            "scope": "/providers/Microsoft.Management/managementGroups/mg",
        },
        {
            "displayName": "Require a tag on resources",
            "enforcementMode": "Default",
            "scope": "/subscriptions/sub",
        },
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        power="PowerState/deallocated",
        activity=activity,
        policy_assignments=policies,
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| 2026-12-06 00:00:12 | deallocate | Succeeded | application |" in result.stdout
    assert "| 2026-12-05 22:10:00 | start | Succeeded | user |" in result.stdout
    assert result.stdout.count("| deallocate |") == 1
    assert "person-canary" not in result.stdout
    assert application not in result.stdout
    assert (
        f"| {schedule_name} | Enabled | 0100 | W. Europe Standard Time | tierb-{RUN} |"
        in result.stdout
    )
    assert (
        "| Configure virtual machines to shut down daily | Default | management group |"
        in result.stdout
    )
    assert "Require a tag" not in result.stdout
    assert result.stdout.splitlines()[-2:] == [
        "failed",
        "RESULT command=tier-b-status status=ok exit=0",
    ]
    assert not _has_mutation(_calls(env))
    activity_calls = [
        call for call in _calls(env) if call[:3] == ["monitor", "activity-log", "list"]
    ]
    assert activity_calls
    assert activity_calls[0][activity_calls[0].index("--resource-id") + 1] == vm_id


def _resource(
    resource_type: str,
    name: str,
    resource_id: str,
    *,
    tags: dict[str, str] | None = None,
    properties: dict[str, Any] | None = None,
    identity: dict[str, Any] | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    resource = {
        "type": resource_type,
        "name": name,
        "id": resource_id,
        "tags": tags or {},
        "properties": properties or {},
    }
    if identity is not None:
        resource["identity"] = identity
    if kind is not None:
        resource["kind"] = kind
    if "extendedLocation" in resource["properties"]:
        resource["extendedLocation"] = resource["properties"]["extendedLocation"]
    return resource


def test_tier_b_cleanup_targets_find_orphans_and_preserve_other_runs(tmp_path: Path) -> None:
    kinds_and_names = [
        ("Microsoft.AzureStackHCI/logicalNetworks", "localboxcluster-InfraLNET"),
        ("Microsoft.AzureStackHCI/storageContainers", "UserStorage1-test"),
        ("Microsoft.AzureStackHCI/galleryImages", "localimage"),
        ("Microsoft.Attestation/attestationProviders", "localb123abc"),
        ("Microsoft.AzureArcData/SqlServerInstances", f"sql-t{RUN[1:]}"),
        ("Microsoft.AzureArcData/SqlServerInstances", f"sql-t{RUN[1:]}_SSIS_2025"),
        ("Microsoft.AzureArcData/SqlServerInstances", f"sql-tb{RUN[1:]}"),
        ("Microsoft.AzureArcData/SqlServerInstances", f"sql-tb{RUN[1:]}_MSAS17_MSSQLSERVER"),
    ]
    resources = [
        _resource(
            kind,
            name,
            f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID.upper()}},
        )
        if index < 3
        else _resource(kind, name, f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}")
        for index, (kind, name) in enumerate(kinds_and_names)
    ]
    expected_ids = {resource["id"] for resource in resources}
    for kind, name in kinds_and_names:
        for tags in ({"layer": "platform"}, {"layer": "tier-b", "run": "rffffff"}):
            resources.append(
                _resource(
                    kind,
                    name,
                    f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}-protected-{len(resources)}",
                    tags=tags,
                    properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
                )
            )
    for kind, name in (
        ("Microsoft.AzureArcData/SqlServerInstances", "sql-tffffff"),
        ("Microsoft.AzureArcData/SqlServerInstances", "sql-tffffff_SSIS_2025"),
        ("Microsoft.AzureArcData/SqlServerInstances", "sql-tbffffff"),
        ("Microsoft.AzureArcData/SqlServerInstances", f"sql-t{RUN[1:]}extra"),
        ("Microsoft.AzureArcData/SqlServerInstances/Databases", f"sql-t{RUN[1:]}/master"),
        ("Microsoft.Attestation/attestationProviders", "localbnothex"),
        ("Microsoft.AzureStackHCI/logicalNetworks", "other-network"),
    ):
        resources.append(
            _resource(kind, name, f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}")
        )
    env = _environment(tmp_path, resources=resources)
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_SITE=rg; tier_b_cleanup_targets "$2"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_tier_b.sh"),
            RUN,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {row.split("\t")[2] for row in result.stdout.splitlines()} == expected_ids


def test_tier_b_cleanup_targets_order_site_children(tmp_path: Path) -> None:
    resources = [
        _resource(
            kind,
            name,
            f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
            tags={"layer": "tier-b-site", "run": RUN},
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        )
        for kind, name in (
            ("Microsoft.AzureStackHCI/networkInterfaces", "site-nic"),
            ("Microsoft.AzureStackHCI/virtualMachineInstances", "site-vm"),
            ("Microsoft.AzureStackHCI/logicalNetworks", "site-lnet"),
        )
    ]
    env = _environment(tmp_path, resources=resources)
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_SITE=rg; tier_b_cleanup_targets "$2" tier-b-site',
            "bash",
            str(ROOT / "scripts/azure-ops.d/_tier_b.sh"),
            RUN,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    ids = [row.split("\t")[2] for row in result.stdout.splitlines()]
    assert ids == [resource["id"] for resource in (resources[1], resources[0], resources[2])]


def test_tier_b_down_deletes_localbox_first_and_preserves_other_layers(
    tmp_path: Path,
) -> None:
    resources = [
        _resource(
            "Microsoft.AzureStackHCI/virtualMachines",
            "localvm",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/virtualMachines/localvm",
            properties={
                "extendedLocation": {
                    "name": CUSTOM_LOCATION_ID.replace("resourceGroups", "resourcegroups")
                }
            },
        ),
        _resource(
            "Microsoft.AzureStackHCI/galleryImages",
            "localimage",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/galleryImages/localimage",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.AzureStackHCI/galleryImages",
            f"sql-{RUN[1:]}",
            f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/galleryImages/sql-{RUN[1:]}",
            tags={"layer": "tier-b-site", "run": RUN},
        ),
        _resource(
            "Microsoft.AzureStackHCI/logicalNetworks",
            "localnetwork",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/logicalNetworks/localnetwork",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.AzureStackHCI/storageContainers",
            "localstorage",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/storageContainers/localstorage",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        ),
        _resource(
            "Microsoft.Kubernetes/connectedClusters",
            "localbox-aks",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Kubernetes/connectedClusters/localbox-aks",
            tags={"layer": "tier-b"},
            kind="ProvisionedCluster",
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
            f"tierb-{RUN}",
            f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/tierb-{RUN}",
            tags={"layer": "tier-b", "run": RUN},
        ),
        _resource(
            "Microsoft.Compute/virtualMachines",
            "tierb-host",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/tierb-host",
            tags={"layer": "tier-b", "run": RUN},
        ),
        _resource(
            "Microsoft.Network/networkInterfaces",
            "tierb-host-nic",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/networkInterfaces/tierb-host-nic",
            tags={"layer": "tier-b", "run": RUN},
        ),
        _resource(
            "Microsoft.Compute/disks",
            "tierb-host-disk",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/disks/tierb-host-disk",
            tags={"layer": "tier-b", "run": RUN},
        ),
        _resource(
            "Microsoft.AzureStackHCI/virtualMachines",
            "other-layer",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/virtualMachines/other-layer",
            tags={"layer": "site", "run": RUN},
            properties={
                "extendedLocation": {"name": CUSTOM_LOCATION_ID.replace("/rg/", "/other/")}
            },
        ),
    ]
    # The host stack manages the host machine and its network interface; the disk is managed by
    # the machine, and a one-by-one deletion of the interface would be refused.
    resources[15]["managedBy"] = resources[13]["id"]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        secret_exists=True,
    )
    env["AZ_STACK_RESOURCE_IDS"] = json.dumps([resources[13]["id"], resources[14]["id"]])
    env["AZ_DELETE_FAIL_ID"] = resources[14]["id"]
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    removed_ids = [
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    ]
    assert removed_ids.index(resources[5]["id"]) < removed_ids.index(resources[6]["id"])
    assert removed_ids.index(resources[0]["id"]) < removed_ids.index(resources[6]["id"])
    assert removed_ids.index(resources[4]["id"]) < removed_ids.index(resources[6]["id"])
    assert removed_ids.index(resources[2]["id"]) < removed_ids.index(resources[3]["id"])
    assert removed_ids.index(resources[2]["id"]) < removed_ids.index(resources[3]["id"])
    assert removed_ids.index(resources[3]["id"]) < removed_ids.index(resources[6]["id"])
    assert removed_ids.index(resources[6]["id"]) < removed_ids.index(resources[7]["id"])
    assert removed_ids.index(resources[7]["id"]) < removed_ids.index(resources[8]["id"])
    stack_delete = next(
        i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "delete"]
    )
    assert not {resources[13]["id"], resources[14]["id"], resources[15]["id"]} & set(removed_ids)
    last_local_delete = max(i for i, call in enumerate(calls) if call[:2] == ["resource", "delete"])
    assert last_local_delete < stack_delete
    role_deletes = [
        i for i, call in enumerate(calls) if call[:3] == ["role", "assignment", "delete"]
    ]
    assert not role_deletes or min(role_deletes) < stack_delete
    assert resources[-1]["id"] not in removed_ids
    assert "Remaining resource" not in result.stdout
    assert (
        "Disabled resource: Microsoft.KeyVault/vaults/secrets tierb-r1a2b3c-admin" in result.stdout
    )
    assert Path(env["AZ_SECRET_STATE"]).read_text(encoding="utf-8") == "disabled"
    assert not any(call[:3] == ["keyvault", "secret", "show"] for call in calls)
    assert not any(call[:3] == ["keyvault", "secret", "delete"] for call in calls)


def test_tier_b_down_keeps_parents_when_a_dependency_is_blocked(tmp_path: Path) -> None:
    resources = [
        _resource(
            kind,
            name,
            f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
        )
        for kind, name in [
            ("Microsoft.AzureStackHCI/storageContainers", "UserStorage1-test"),
            ("Microsoft.ExtendedLocation/customLocations", "jumpstart"),
            ("Microsoft.ResourceConnector/appliances", "localboxcluster-arcbridge"),
            ("Microsoft.AzureStackHCI/clusters", "localboxcluster"),
        ]
    ]
    storage, custom, bridge, cluster = resources
    storage["extendedLocation"] = {"name": custom["id"]}
    protected = _resource(
        "Microsoft.AzureStackHCI/galleryImages",
        "other-run",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/galleryImages/other-run",
        tags={"layer": "tier-b", "run": "rffffff"},
        properties={"extendedLocation": {"name": custom["id"]}},
    )
    resources.append(protected)
    env = _environment(tmp_path, resources=resources, stack_state="Succeeded")
    env["AZ_DELETE_FAIL_ID"] = storage["id"]
    env["CP_MAX_MINUTES"] = "60"
    marker = tmp_path / "continuation"
    script = ROOT / "scripts/azure-ops.d/tier-b-down.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b.sh; "
            'source <(sed -n \'/^TIER_B_ROLE_CLEANUP=false/,/^main "\\$@"/p\' "$1" | sed "$d"); '
            'cp_command_start tier-b-down "tier-b-down $2"; '
            'cp_sleep() { SECONDS=$CP_DEADLINE; }; main "$2"',
            "bash",
            str(script),
            RUN,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    calls = _calls(env)
    removed_ids = [
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    ]
    assert removed_ids.count(storage["id"]) >= 2
    assert not {custom["id"], bridge["id"], cluster["id"]} & set(removed_ids)
    assert protected["id"] not in removed_ids
    assert not any(call[:3] == ["stack", "group", "delete"] for call in calls)
    assert f"Blocking resource: {storage['type']} {storage['name']}" in result.stdout
    assert f"Blocking resource: {protected['type']} {protected['name']}" in result.stdout
    assert not marker.exists()
    assert result.returncode == 75
    assert (
        f'RESULT command=tier-b-down status=incomplete exit=75 resume="tier-b-down {RUN}"'
    ) in result.stdout


def test_tier_b_down_removes_orphans_with_resource_specific_cli(tmp_path: Path) -> None:
    resources = [
        _resource(
            kind,
            name,
            f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        )
        for kind, name in [
            ("Microsoft.AzureStackHCI/logicalNetworks", "localboxcluster-InfraLNET"),
            ("Microsoft.AzureStackHCI/storageContainers", "UserStorage1-test"),
        ]
    ]
    env = _environment(tmp_path, resources=resources)
    env["AZ_HCI_DELETE_SUCCESS"] = "true"
    env["AZ_LOCKS"] = '[{"name":"existing-lock","level":"CanNotDelete"}]'
    result = _run(f"tier-b-down {RUN}", env)
    calls = _calls(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tier B resources removed." in result.stdout
    assert "Management lock: existing-lock [CanNotDelete]" in result.stdout
    for resource, command in zip(resources, ["network", "storagepath"], strict=True):
        delete = next(i for i, call in enumerate(calls) if call[:2] == ["stack-hci-vm", command])
        assert calls[delete - 1][:2] == ["lock", "list"]
        assert resource["id"] in calls[delete]
        assert "--yes" in calls[delete]
    assert not any(call[:2] == ["resource", "delete"] for call in calls)
    assert not any(call[:2] == ["lock", "delete"] for call in calls)


def test_tier_b_down_reports_orphan_manual_action_after_both_deletes_fail(tmp_path: Path) -> None:
    kind, name = "Microsoft.AzureStackHCI/logicalNetworks", "localboxcluster-InfraLNET"
    resource = _resource(
        kind,
        name,
        f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
        properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
    )
    env = _environment(tmp_path, resources=[resource])
    env["AZ_DELETE_FAIL_ID"] = resource["id"]
    result = _run(f"tier-b-down {RUN}", env)
    calls = _calls(env)
    for i, call in enumerate(calls):
        if call[:1] == ["stack-hci-vm"] or call[:2] == ["resource", "delete"]:
            assert calls[i - 1][:2] == ["lock", "list"]
    assert "resource-specific deletion refused" in result.stdout
    assert f"Remaining resource: {kind} {name}" in result.stdout
    assert "remove the resource in the Azure portal; open a support request" in result.stdout
    assert "Tier B cleanup is incomplete." in result.stdout
    assert result.returncode != 0


def test_tier_b_down_falls_back_to_arm_for_orphan(tmp_path: Path) -> None:
    kind, name = "Microsoft.AzureStackHCI/storageContainers", "UserStorage1-test"
    resource = _resource(
        kind,
        name,
        f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}",
        properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
    )
    env = _environment(tmp_path, resources=[resource])
    result = _run(f"tier-b-down {RUN}", env)
    calls = _calls(env)
    cli = next(i for i, call in enumerate(calls) if call[:2] == ["stack-hci-vm", "storagepath"])
    arm = next(i for i, call in enumerate(calls) if call[:2] == ["resource", "delete"])
    assert calls[cli - 1][:2] == calls[arm - 1][:2] == ["lock", "list"]
    assert cli < arm
    assert resource["id"] in calls[cli] and resource["id"] in calls[arm]
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tier B resources removed." in result.stdout


def test_tier_b_cleanup_orders_local_children_before_parents(tmp_path: Path) -> None:
    kinds = [
        "Microsoft.AzureStackHCI/logicalNetworks",
        "Microsoft.AzureStackHCI/storageContainers",
        "Microsoft.AzureStackHCI/galleryImages",
        "Microsoft.AzureStackHCI/virtualMachineInstances",
        "Microsoft.AzureStackHCI/networkInterfaces",
    ]
    resources = [
        _resource(
            kind,
            f"item{index}",
            f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/item{index}",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        )
        for index, kind in enumerate(kinds)
    ]
    resources.extend(
        _resource(kind, name, f"/subscriptions/sub/resourceGroups/rg/providers/{kind}/{name}")
        for kind, name in [
            ("Microsoft.ExtendedLocation/customLocations", "jumpstart"),
            ("Microsoft.ResourceConnector/appliances", "localboxcluster-arcbridge"),
            ("Microsoft.AzureStackHCI/clusters", "localboxcluster"),
        ]
    )
    env = _environment(tmp_path, resources=resources)
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    removed = [
        call[call.index("--ids") + 1] for call in _calls(env) if call[:2] == ["resource", "delete"]
    ]
    positions = [removed.index(resource["id"]) for resource in resources]
    assert positions[3] < positions[4]
    assert max(positions[3:5]) < positions[2] < positions[1] < positions[0]
    assert positions[0] < positions[5] < positions[6] < positions[7]


def test_tier_b_orphan_nic_is_retried_after_local_vm_removal() -> None:
    vm_id = (
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/"
        "virtualMachineInstances/site-vm"
    )
    nic_id = (
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/"
        "networkInterfaces/site-nic"
    )
    resource_json = json.dumps(
        [
            {
                "type": "Microsoft.AzureStackHCI/virtualMachineInstances",
                "name": "site-vm",
                "id": vm_id,
                "extendedLocation": {"name": CUSTOM_LOCATION_ID},
            },
            {
                "type": "Microsoft.AzureStackHCI/networkInterfaces",
                "name": "site-nic",
                "id": nic_id,
                "extendedLocation": {"name": CUSTOM_LOCATION_ID},
            },
        ]
    )
    command = f"""
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-down.sh)
RG_SITE=rg
fixture_resources={shlex.quote(resource_json)}
calls=""
nic_failed=false
cp_remaining() {{ echo 60; }}
cp_sleep() {{ :; }}
az() {{ printf '%s\\n' "$fixture_resources"; }}
tier_b_timed_az() {{ shift; az "$@"; }}
tier_b_cleanup_targets() {{
  printf '%s\\t%s\\t%s\\n' \\
    Microsoft.AzureStackHCI/virtualMachineInstances site-vm {shlex.quote(vm_id)}
  printf '%s\\t%s\\t%s\\n' Microsoft.AzureStackHCI/networkInterfaces site-nic {shlex.quote(nic_id)}
}}
tier_b_remove_resource() {{
  local type="$1" id="$3"
  if [ "$type" = Microsoft.AzureStackHCI/networkInterfaces ] && [ "$nic_failed" = false ]; then
    nic_failed=true
    TIER_B_DELETE_LAST_CODE=Conflict
    calls+=$'nic-failed\\n'
    return 1
  fi
  if [ "$type" = Microsoft.AzureStackHCI/virtualMachineInstances ]; then
    calls+=$'vm-delete\\n'
  else
    calls+=$'nic-delete\\n'
  fi
  fixture_resources="$(jq --arg id "$id" '[.[] | select(.id != $id)]' <<<"$fixture_resources")"
  return 0
}}
tier_b_cleanup_gate {RUN}
status=$?
printf 'status=%s\\n%s' "$status" "$calls"
"""
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Retrying in-use resource" in result.stdout
    assert result.stdout.endswith("status=0\nvm-delete\nnic-failed\nnic-delete\n")


def test_tier_b_orphan_retry_stalls_when_lower_rank_never_disappears() -> None:
    resources = [
        _resource(
            f"Microsoft.AzureStackHCI/{kind}",
            name,
            f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/{kind}/{name}",
            properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
        )
        for kind, name in [
            ("virtualMachineInstances", "site-vm"),
            ("networkInterfaces", "site-nic"),
        ]
    ]
    command = f"""
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-down.sh)
RG_SITE=rg
unset SECONDS; SECONDS=0
CP_STALL_SECONDS=2; CP_WAIT_INTERVAL=0
fixture_resources={shlex.quote(json.dumps(resources))}
cp_remaining() {{ echo 60; }}
cp_sleep() {{ SECONDS=$((SECONDS + 1)); }}
tier_b_timed_az() {{ printf '%s\\n' "$fixture_resources"; }}
tier_b_cleanup_targets() {{
  jq -r '.[] | [.type, .name, .id] | @tsv' <<<"$fixture_resources"
}}
tier_b_remove_resource() {{
  if [ "$2" = site-nic ]; then
    TIER_B_DELETE_LAST_CODE=Conflict
    return 1
  fi
  return 0
}}
status=0
tier_b_gate_or_finish {RUN} || status=$?
printf 'status=%s\\n' "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Retrying in-use resource" in result.stdout
    assert "Tier B cleanup stalled" in result.stdout
    assert (
        "Remaining resource: Microsoft.AzureStackHCI/virtualMachineInstances site-vm"
        in result.stdout
    )
    assert "status=4" in result.stdout


def test_tier_b_down_propagates_site_removal_continuation() -> None:
    command = f"""
source scripts/azure-ops.d/_tier_b.sh
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-down.sh)
cp_init() {{ RG_SITE=rg; }}
cp_deadline() {{ :; }}
tier_b_read_localbox_principals() {{ :; }}
tier_b_privileged_role_preflight() {{ :; }}
az() {{ printf '[{{"name":"cp-tierb-site-{RUN}"}}]\\n'; }}
bash() {{ return 75; }}
status=0
main {RUN} || status=$?
printf 'status=%s\\n' "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "status=75" in result.stdout
    assert "Tier B cleanup reached the maximum run time" in result.stdout


def test_tier_b_down_removes_site_leftovers_without_site_stack(tmp_path: Path) -> None:
    nic = _resource(
        "Microsoft.AzureStackHCI/networkInterfaces",
        "site-nic",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/networkInterfaces/site-nic",
        tags={"layer": "tier-b-site", "run": RUN},
        properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
    )
    logical_network = _resource(
        "Microsoft.AzureStackHCI/logicalNetworks",
        "site-lnet",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/logicalNetworks/site-lnet",
        tags={"layer": "tier-b-site", "run": RUN},
        properties={"extendedLocation": {"name": CUSTOM_LOCATION_ID}},
    )
    custom_location = _resource(
        "Microsoft.ExtendedLocation/customLocations", "jumpstart", CUSTOM_LOCATION_ID
    )
    bridge = _resource(
        "Microsoft.ResourceConnector/appliances",
        "jumpstartbridge",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ResourceConnector/appliances/jumpstartbridge",
    )
    env = _environment(
        tmp_path, resources=[logical_network, nic, custom_location, bridge], stack_state="missing"
    )
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    deleted = [
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    ]
    assert deleted.index(nic["id"]) < deleted.index(logical_network["id"])


def test_tier_b_down_removes_host_resource_left_by_stack_after_stack_deletion(
    tmp_path: Path,
) -> None:
    host = _resource(
        "Microsoft.Compute/virtualMachines",
        "tierb-host",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/tierb-host",
        tags={"layer": "tier-b", "run": RUN},
    )
    env = _environment(tmp_path, resources=[host], stack_state="Succeeded")
    env["AZ_STACK_RESOURCE_IDS"] = json.dumps([host["id"]])
    env["AZ_STACK_KEEP_ID"] = host["id"]
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    stack_delete = next(
        i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "delete"]
    )
    host_delete = next(
        i
        for i, call in enumerate(calls)
        if call[:2] == ["resource", "delete"] and host["id"] in call
    )
    assert stack_delete < host_delete
    assert "Tier B resources removed." in result.stdout


def test_tier_b_down_reports_the_message_of_a_refused_deletion(tmp_path: Path) -> None:
    resource = _resource(
        "Microsoft.KeyVault/vaults",
        "localbox-kv-a1b2c",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.KeyVault/vaults/localbox-kv-a1b2c",
    )
    env = _environment(tmp_path, resources=[resource], stack_state="missing")
    env["AZ_DELETE_FAIL_ID"] = resource["id"]
    env["AZ_DELETE_FAIL_ERROR"] = "ERROR: (Forbidden) confidential diagnostic-canary"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert f"Could not remove resource: {resource['type']} {resource['name']} [Forbidden]" in (
        result.stdout
    )
    assert "confidential diagnostic-canary" in result.stdout
    assert "ERROR:" not in result.stdout


def test_tier_b_down_removes_role_assignments_for_localbox_principals(tmp_path: Path) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    machine_one = _resource(
        "Microsoft.HybridCompute/machines",
        "AzLHOST1",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.HybridCompute/machines/AzLHOST1",
        identity={"principalId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"},
    )
    machine_two = _resource(
        "Microsoft.HybridCompute/machines",
        "AzLHOST2",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.HybridCompute/machines/AzLHOST2",
        identity={"principalId": "bbbbbbbb-cccc-4ddd-8eee-ffffffffffff"},
    )
    assignments = [
        {
            "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/{name}",
            "scope": scope,
            "principalId": principal,
            "roleDefinitionName": name,
        }
        for name, principal in [
            ("provider-role", PROVIDER_ID),
            ("machine-role-one", machine_one["identity"]["principalId"]),
            ("machine-role-two", machine_two["identity"]["principalId"]),
            ("unrelated-role", "99999999-9999-4999-8999-999999999999"),
        ]
    ]
    env = _environment(
        tmp_path,
        resources=[machine_one, machine_two],
        role_assignments=assignments,
        stack_state="Succeeded",
    )
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    listed = next(call for call in calls if call[:3] == ["role", "assignment", "list"])
    assert listed[listed.index("--scope") + 1] == scope
    assert listed[listed.index("--fill-principal-name") + 1] == "false"
    assert "--all" not in listed
    removed = {
        call[call.index("--ids") + 1]
        for call in calls
        if call[:3] == ["role", "assignment", "delete"]
    }
    assert removed == {assignment["id"] for assignment in assignments[:3]}
    assert any(call[:2] == ["resource", "show"] and "AzLHOST1" in call[3] for call in calls)
    assert any(call[:2] == ["resource", "show"] and "AzLHOST2" in call[3] for call in calls)
    first_role_delete = next(
        i for i, call in enumerate(calls) if call[:3] == ["role", "assignment", "delete"]
    )
    first_machine_delete = next(
        i
        for i, call in enumerate(calls)
        if call[:2] == ["resource", "delete"] and "AzLHOST1" in call[call.index("--ids") + 1]
    )
    assert first_role_delete < first_machine_delete


@pytest.mark.parametrize(
    ("target_role", "target_id"),
    [
        ("Owner", "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"),
        ("User Access Administrator", "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9"),
        ("Role Based Access Control Administrator", "f58310d9-a9f6-439a-9e8d-f62e7b41a168"),
    ],
)
@pytest.mark.parametrize("condition", ["", "restricted"])
def test_tier_b_privileged_role_preflight(target_role: str, target_id: str, condition: str) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    target = [
        {
            "scope": scope,
            "principalId": PROVIDER_ID,
            "roleDefinitionName": target_role,
            "roleDefinitionId": f"/providers/Microsoft.Authorization/roleDefinitions/{target_id}",
        }
    ]
    authorised = [
        {
            "scope": "/subscriptions/sub",
            "roleDefinitionId": (
                "/providers/Microsoft.Authorization/roleDefinitions/"
                "f58310d9-a9f6-439a-9e8d-f62e7b41a168"
            ),
            "condition": condition,
        }
    ]
    command = """
source <(sed '/^source .*_tier_b.sh/d; $d' scripts/azure-ops.d/tier-b-down.sh)
RG_SITE=rg
TIER_B_ROLE_PRINCIPALS=("$1")
CP_DEPLOYER_OBJECT_ID=aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee
az() {
  case "$1 $2 $3" in
    "group show --name") echo /subscriptions/sub/resourceGroups/rg ;;
    "account show -o") echo '{"user":{"type":"servicePrincipal"}}' ;;
    "role assignment list")
      if [[ " $* " == *" --assignee-object-id "* ]]; then echo "$AUTHORISED"
      else echo "$TARGET"; fi ;;
    *) return 1 ;;
  esac
}
tier_b_privileged_role_preflight
"""
    result = subprocess.run(
        ["bash", "-c", command, "bash", PROVIDER_ID],
        cwd=ROOT,
        env={**os.environ, "TARGET": json.dumps(target), "AUTHORISED": json.dumps(authorised)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if not condition else 3), result.stdout + result.stderr
    requirement = (
        "unconditioned Owner, User Access Administrator, or Role Based Access Control Administrator"
    )
    assert (requirement in result.stdout) is bool(condition)


def test_tier_b_privileged_role_preflight_reports_unreadable_caller_assignments(
    tmp_path: Path,
) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    env = _environment(
        tmp_path,
        role_assignments=[
            {
                "scope": scope,
                "principalId": PROVIDER_ID,
                "roleDefinitionName": "Owner",
                "roleDefinitionId": (
                    "/providers/Microsoft.Authorization/roleDefinitions/"
                    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
                ),
            }
        ],
    )
    env["AZ_CALLER_ROLE_LIST_FAIL"] = "true"
    result = _run(f"tier-b-down --preflight {RUN}", env)
    assert result.returncode == 3
    assert "Could not read the signed-in principal's role assignments" in result.stdout
    assert "unconditioned Owner" not in result.stdout


def test_tier_b_privileged_role_stops_before_site_or_tag_mutation(tmp_path: Path) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    machine = _resource(
        "Microsoft.HybridCompute/machines",
        "AzLHOST1",
        f"{scope}/providers/Microsoft.HybridCompute/machines/AzLHOST1",
        identity={"principalId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"},
    )
    env = _environment(
        tmp_path,
        resources=[machine],
        stacks=[{"name": f"cp-tierb-site-{RUN}"}],
        stack_state="Succeeded",
        role_assignments=[
            {
                "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/owner",
                "scope": scope,
                "principalId": PROVIDER_ID,
                "roleDefinitionId": (
                    "/providers/Microsoft.Authorization/roleDefinitions/"
                    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
                ),
            }
        ],
    )
    env["AZ_ACCOUNT_JSON"] = '{"user":{"type":"servicePrincipal","name":"app"}}'
    env["AZ_CALLER_ROLES"] = "[]"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert "unconditioned Owner" in result.stdout
    assert not any(
        call[:2] in (["tag", "update"], ["resource", "delete"])
        or call[:3] in (["role", "assignment", "delete"], ["stack", "group", "delete"])
        for call in _calls(env)
    )


@pytest.mark.parametrize(
    ("target", "caller", "expected"),
    [
        ("ordinary", "setup", True),
        ("ordinary", "different", False),
        ("ordinary", "wrong-version", False),
        ("ordinary", "none", False),
        ("privileged", "setup", False),
        ("ordinary", "unconditioned", True),
        ("privileged", "owner", True),
        ("privileged", "uaa", True),
        ("ordinary", "conditioned-uaa", False),
    ],
)
def test_tier_b_role_preflight_checks_setup_condition(
    tmp_path: Path, target: str, caller: str, expected: bool
) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    rbac = "f58310d9-a9f6-439a-9e8d-f62e7b41a168"
    privileged = (
        "8e3af657-a8ff-443c-a75c-2fe8c4bcb635, 18d7d88d-d35e-4fb5-a5c3-7773c20a72d9, " + rbac
    )
    condition = (
        "((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR "
        "(@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] "
        f"ForAnyOfAllValues:GuidNotEquals {{{privileged}}})) AND "
        "((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR "
        "(@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] "
        f"ForAnyOfAllValues:GuidNotEquals {{{privileged}}}))"
    )
    caller_id = {
        "owner": "8e3af657-a8ff-443c-a75c-2fe8c4bcb635",
        "uaa": "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9",
        "conditioned-uaa": "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9",
    }.get(caller, rbac)
    caller_assignment = {
        "scope": scope,
        "roleDefinitionId": f"/providers/Microsoft.Authorization/roleDefinitions/{caller_id}",
        "condition": "" if caller in ("unconditioned", "owner", "uaa") else condition,
        "conditionVersion": "1.0" if caller == "wrong-version" else "2.0",
    }
    if caller == "different":
        caller_assignment["condition"] = "different"
    role_id = (
        "8e3af657-a8ff-443c-a75c-2fe8c4bcb635"
        if target == "privileged"
        else "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    )
    env = _environment(
        tmp_path,
        role_assignments=[
            {
                "scope": scope,
                "principalId": PROVIDER_ID,
                "roleDefinitionId": f"/providers/Microsoft.Authorization/roleDefinitions/{role_id}",
            }
        ],
    )
    env["AZ_CALLER_ROLES"] = json.dumps([] if caller == "none" else [caller_assignment])
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-down.sh"), "--preflight", RUN],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert (result.returncode == 0) is expected, result.stdout + result.stderr
    assert not any(
        call[:2] in (["tag", "update"], ["resource", "delete"])
        or call[:3] in (["role", "assignment", "delete"], ["stack", "group", "delete"])
        for call in _calls(env)
    )


def test_tier_b_down_recovers_saved_principals_after_interruption(tmp_path: Path) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    principal = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    unrelated = "99999999-9999-4999-8999-999999999999"
    machine = _resource(
        "Microsoft.HybridCompute/machines",
        "AzLHOST1",
        f"{scope}/providers/Microsoft.HybridCompute/machines/AzLHOST1",
        identity={"principalId": principal},
    )
    assignments = [
        {
            "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/{name}",
            "scope": scope,
            "principalId": identity,
            "principalType": "Unknown",
            "roleDefinitionName": name,
        }
        for name, identity in [("localbox", principal), ("unrelated", unrelated)]
    ]
    env = _environment(
        tmp_path, resources=[machine], role_assignments=assignments, stack_state="Succeeded"
    )
    env["AZ_ROLE_DELETE_FAIL"] = "true"
    first = _run(f"tier-b-down {RUN}", env)
    assert first.returncode != 0
    tags = json.loads(Path(env["AZ_STACK_TAGS"]).read_text())
    assert tags["cp-localbox-principals"] == principal
    assert PROVIDER_ID not in tags["cp-localbox-principals"]
    Path(env["AZ_RESOURCES_FILE"]).write_text("[]")
    env["AZ_ROLE_DELETE_FAIL"] = "false"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    deleted = [
        call[call.index("--ids") + 1]
        for call in _calls(env)
        if call[:3] == ["role", "assignment", "delete"]
    ]
    assert deleted == [assignments[0]["id"], assignments[0]["id"]]
    assert "unrelated; action: review and remove manually" in result.stdout
    assert "localbox; action: review and remove manually" not in result.stdout


def test_tier_b_tag_write_failure_stops_before_deletion(tmp_path: Path) -> None:
    machine = _resource(
        "Microsoft.HybridCompute/machines",
        "AzLHOST1",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.HybridCompute/machines/AzLHOST1",
        identity={"principalId": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"},
    )
    env = _environment(tmp_path, resources=[machine], stack_state="Succeeded")
    env["AZ_TAG_UPDATE_FAIL"] = "true"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert "Could not save LocalBox machine identities" in result.stdout
    assert not any(
        call[:3] in (["role", "assignment", "delete"], ["stack", "group", "delete"])
        or call[:2] == ["resource", "delete"]
        for call in _calls(env)
    )


def test_status_lists_unknown_assignments_without_removing_them(tmp_path: Path) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    assignment = {
        "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/unrelated",
        "scope": scope,
        "principalId": "99999999-9999-4999-8999-999999999999",
        "principalType": "Unknown",
    }
    env = _environment(tmp_path, role_assignments=[assignment])
    result = _run("status", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "unrelated" in result.stdout
    assert "review and remove manually" in result.stdout
    assert not any(call[:3] == ["role", "assignment", "delete"] for call in _calls(env))
    assert not any("cp-tierb-no-host-stack" in call for call in _calls(env))


def test_tier_b_down_fails_when_role_assignment_listing_fails(tmp_path: Path) -> None:
    env = _environment(tmp_path, role_list_fail=True, stack_state="missing")
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert "Could not list role assignments" in result.stdout


def test_tier_b_down_fails_when_role_assignment_removal_fails(tmp_path: Path) -> None:
    scope = "/subscriptions/sub/resourceGroups/rg"
    env = _environment(
        tmp_path,
        role_assignments=[
            {
                "id": f"{scope}/providers/Microsoft.Authorization/roleAssignments/provider-role",
                "scope": scope,
                "principalId": PROVIDER_ID,
                "roleDefinitionName": "provider-role",
            }
        ],
    )
    env["AZ_ROLE_DELETE_FAIL"] = "true"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert "Could not remove resource: Microsoft.Authorization/roleAssignments" in result.stdout
    assert (
        f"LocalBox role cleanup is incomplete. Run ./deploy.sh tier-b-down {RUN} again."
        in result.stdout
    )
    assert "Tier B resources removed." not in result.stdout


def test_tier_b_down_reports_a_remaining_host_stack(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["AZ_STACK_DELETE_FAIL"] = "true"
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert (
        f"Remaining resource: Microsoft.Resources/deploymentStacks cp-tierb-{RUN}" in result.stdout
    )
    assert "Tier B cleanup is incomplete." in result.stdout


def test_tier_b_down_continues_when_only_host_stack_remains_at_deadline(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["CP_MAX_MINUTES"] = "60"
    marker = tmp_path / "continuation"
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b.sh; "
            'source <(sed -n \'/^TIER_B_ROLE_CLEANUP=false/,/^main "\\$@"/p\' "$1" | sed "$d"); '
            'cp_command_start tier-b-down "tier-b-down $2"; '
            'cp_stack_down() { SECONDS=$CP_DEADLINE; return 1; }; main "$2"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/tier-b-down.sh"),
            RUN,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 75
    assert "Remaining resource: Microsoft.Resources/deploymentStacks" in result.stdout
    assert not marker.exists()
    assert (
        f'RESULT command=tier-b-down status=incomplete exit=75 resume="tier-b-down {RUN}"'
    ) in result.stdout
    assert "Tier B cleanup is incomplete." not in result.stdout


def test_tier_b_down_prints_manual_continuation_without_marker(tmp_path: Path) -> None:
    env = _environment(tmp_path, stack_state="Succeeded")
    env["CP_MAX_MINUTES"] = "60"
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b.sh; "
            'source <(sed -n \'/^TIER_B_ROLE_CLEANUP=false/,/^main "\\$@"/p\' "$1" | sed "$d"); '
            'cp_command_start tier-b-down "tier-b-down $2"; '
            'cp_stack_down() { SECONDS=$CP_DEADLINE; return 1; }; main "$2"',
            "bash",
            str(ROOT / "scripts/azure-ops.d/tier-b-down.sh"),
            RUN,
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 75
    assert f"Tier B cleanup reached the maximum run time; resume with tier-b-down {RUN}." in (
        result.stdout
    )
    assert (
        f'RESULT command=tier-b-down status=incomplete exit=75 resume="tier-b-down {RUN}"'
    ) in result.stdout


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
    assert "Tier B cleanup is incomplete." in result.stdout
    assert "Tier B resources removed." not in result.stdout

    clean_path = tmp_path / "clean"
    clean_path.mkdir()
    clean_env = _environment(clean_path, stack_state="missing")
    result = _run(f"tier-b-down {RUN}", clean_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tier B resources removed." in result.stdout


def test_tier_b_down_removes_and_reports_run_gallery_image(tmp_path: Path) -> None:
    image = _resource(
        "Microsoft.AzureStackHCI/galleryImages",
        f"sql-{RUN[1:]}",
        f"/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/galleryImages/sql-{RUN[1:]}",
        tags={"layer": "tier-b-site", "run": RUN},
    )
    env = _environment(tmp_path, resources=[image], stack_state="missing")
    env["AZ_DELETE_FAIL_ID"] = image["id"]
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert f"Remaining resource: {image['type']} {image['name']}" in result.stdout

    retry = tmp_path / "retry"
    retry.mkdir()
    env = _environment(retry, resources=[image], stack_state="missing")
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _calls(env)
    image_delete = next(
        index
        for index, call in enumerate(calls)
        if call[:2] == ["resource", "delete"] and image["id"] in call
    )
    assert image_delete >= 0


def test_tier_b_down_skips_roles_when_owner_setup_tags_are_missing(tmp_path: Path) -> None:
    env = _environment(tmp_path, tags={}, stack_state="missing")
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Provider role cleanup skipped: the owner setup tags are missing." in result.stdout
    assert not any(call[:3] == ["role", "assignment", "delete"] for call in _calls(env))


def test_tier_b_down_replaces_the_secret_when_its_update_is_refused(tmp_path: Path) -> None:
    env = _environment(tmp_path, secret_exists=True, secret_patch_fail=True, stack_state="missing")
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Key Vault secret update error code: Forbidden" in result.stdout
    assert "replaced with a disabled random value" in result.stdout
    assert (
        f"Disabled resource: Microsoft.KeyVault/vaults/secrets tierb-{RUN}-admin" in result.stdout
    )
    assert Path(env["AZ_SECRET_STATE"]).read_text(encoding="utf-8") == "disabled"
    body = json.loads(Path(env["AZ_SECRET_BODY"]).read_text(encoding="utf-8"))
    assert body["properties"]["attributes"] == {"enabled": False}
    assert re.fullmatch(r"[0-9a-f]{64}", body["properties"]["value"])
    assert body["properties"]["value"] not in result.stdout


def test_tier_b_down_fails_if_the_secret_cannot_be_disabled(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        secret_exists=True,
        secret_patch_fail=True,
        secret_put_fail=True,
        stack_state="missing",
    )
    result = _run(f"tier-b-down {RUN}", env)
    assert result.returncode != 0
    assert "Could not disable the Tier B administrator secret." in result.stdout
    assert "Key Vault secret update error code: Forbidden" in result.stdout


def test_tier_b_status_reports_witness_storage_and_failure_categories(tmp_path: Path) -> None:
    account = f"localbox{RUN}x1"
    account_id = (
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Storage/"
        f"storageAccounts/{account}"
    )
    resources = [
        _resource(
            "Microsoft.AzureStackHCI/clusters",
            "localboxcluster",
            "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.AzureStackHCI/clusters/localboxcluster",
            properties={"provisioningState": "Succeeded"},
        ),
        _resource("Microsoft.Storage/storageAccounts", account, account_id),
    ]
    activity = [
        {
            "eventTimestamp": "2026-12-06T04:10:00.1Z",
            "operationName": {"value": "Microsoft.Storage/storageAccounts/write"},
            "status": {"value": "Succeeded"},
            "caller": "0f0e0d0c-0b0a-0908-0706-050403020100",
            "claims": {"appid": "0f0e0d0c-0b0a-0908-0706-050403020100", "idtyp": "app"},
        }
    ]
    policies = [
        {
            "name": "storage-assignment",
            "displayName": "Storage accounts should prevent shared key access",
            "enforcementMode": "Default",
            "scope": "/subscriptions/sub",
        }
    ]
    env = _environment(
        tmp_path,
        resources=resources,
        stack_state="Succeeded",
        validation_steps=[
            {
                "name": "Azure Local Cluster Witness",
                "status": "Error",
                "exception": [
                    "Key based authentication is not permitted on this account secret-canary"
                ],
            },
            {
                "name": "Azure Local DNS",
                "status": "Success",
                "steps": [{"name": "Nested check", "status": "Failed", "exception": []}],
            },
        ],
        activity=activity,
        policy_assignments=policies,
    )
    env["AZ_STORAGE_ACCOUNT"] = json.dumps(
        {
            "name": account,
            "allowSharedKeyAccess": False,
            "publicNetworkAccess": "Enabled",
            "networkRuleSet": {"defaultAction": "Allow"},
            "minimumTlsVersion": "TLS1_2",
        }
    )
    result = _run(f"tier-b-status {RUN}", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Azure Local Cluster Witness | shared key access |" in result.stdout
    assert "| Nested check | no detail |" in result.stdout
    assert f"| {account} | false | Enabled | Allow | TLS1_2 |" in result.stdout
    assert "| 2026-12-06T04:10:00 | Succeeded | application |" in result.stdout
    assert (
        "| Storage accounts should prevent shared key access | Default | subscription |"
        in result.stdout
    )
    assert "secret-canary" not in result.stdout
    assert "0f0e0d0c-0b0a-0908-0706-050403020100" not in result.stdout
