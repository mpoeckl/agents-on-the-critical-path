# ruff: noqa: S105, S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.configuration import load_yaml

from tests.infra.tools import compiled_template, provider_inventory_json, require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "infra/platform"
GUID = "12345678-9abc-4def-8123-456789abcdef"
PASSWORD = "fake-generated-password"


def build_template() -> dict[str, Any]:
    bicep = require_tool("bicep")
    try:
        return json.loads(compiled_template(str(PLATFORM / "main.bicep"), bicep))
    except subprocess.CalledProcessError as error:
        if avm_registry_unavailable(error.stderr or ""):
            pytest.skip("Bicep AVM restore is unavailable from this network.")
        raise


def avm_registry_unavailable(stderr: str) -> bool:
    errors = [line for line in stderr.splitlines() if ": Error " in line]
    return (
        re.search(
            r'Unable to restore the artifact with reference "br:mcr\.microsoft\.com/bicep/avm/',
            stderr,
        )
        is not None
        and bool(errors)
        and all(re.search(r": Error (?:BCP192|BCP062|BCP104):", line) for line in errors)
    )


def nested_resources(template: dict[str, Any]) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []
    template_resources = template.get("resources", [])
    if isinstance(template_resources, dict):
        template_resources = template_resources.values()
    for resource in template_resources:
        if not isinstance(resource, dict):
            continue
        resources.append(resource)
        properties = resource.get("properties")
        if not isinstance(properties, dict):
            continue
        nested_template = properties.get("template")
        if isinstance(nested_template, dict):
            resources.extend(nested_resources(nested_template))
    return resources


def deployment_parameters(resources: list[dict[str, Any]], name_prefix: str) -> dict[str, Any]:
    deployment = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and name_prefix in str(resource.get("name", ""))
    )
    return deployment["properties"]["parameters"]


def module_template(resources: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """Template of the module deployment named '<name>-<suffix>' in a Bicep file."""
    deployment = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and f"'{name}-{{0}}'" in str(resource.get("name", ""))
    )
    return deployment["properties"]["template"]


def platform_test_parameters() -> dict[str, Any]:
    result = subprocess.run(
        [
            require_tool("bicep"),
            "build-params",
            str(PLATFORM / "test.bicepparam"),
            "--stdout",
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return json.loads(json.loads(result.stdout)["parametersJson"])["parameters"]


def test_queue_manifest_matches_the_message_catalogue() -> None:
    catalogue = load_yaml(ROOT / "config/exchange/message-types.yaml")["messageTypes"]
    expected = []
    for message in catalogue:
        prefix = "l2c" if message["direction"] == "local-to-cloud" else "c2l"
        ttl_seconds = 7 * 24 * 60 * 60 if message["request"] else message["timeToLiveSeconds"]
        days, remainder = divmod(ttl_seconds, 24 * 60 * 60)
        ttl = f"P{days}D" if remainder == 0 else f"PT{ttl_seconds}S"
        expected.append(
            {
                "name": f"{prefix}-{message['name']}",
                "requiresSession": message["sessions"] != "none",
                "defaultMessageTimeToLive": ttl,
            }
        )

    assert json.loads((PLATFORM / "queues.json").read_text(encoding="utf-8")) == expected


def test_platform_service_resources_and_outputs_are_configured() -> None:
    template = build_template()
    resources = nested_resources(template)
    servicebus = deployment_parameters(resources, "platform-servicebus-namespace-")
    assert servicebus["disableLocalAuth"]["value"] is True
    assert servicebus["publicNetworkAccess"]["value"] == "Disabled"
    assert servicebus["minimumTlsVersion"]["value"] == "1.2"
    assert servicebus["skuObject"]["value"]["name"] == "Premium"
    assert "serviceBusCapacity" in servicebus["skuObject"]["value"]["capacity"]
    servicebus_endpoints = servicebus["privateEndpoints"]["value"]
    assert len(servicebus_endpoints) == 1
    assert servicebus_endpoints[0]["service"] == "namespace"
    assert servicebus_endpoints[0]["privateDnsZoneGroup"]["privateDnsZoneGroupConfigs"][0][
        "privateDnsZoneResourceId"
    ]
    assert template["parameters"]["serviceBusCapacity"]["defaultValue"] == 1
    assert template["parameters"]["serviceBusCapacity"]["allowedValues"] == [1, 2, 4, 8, 16]
    network_rules = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.ServiceBus/namespaces/networkRuleSets"
        and isinstance(resource.get("properties"), dict)
        and resource["properties"].get("defaultAction") == "Deny"
    )
    assert network_rules["properties"]["defaultAction"] == "Deny"
    assert network_rules["properties"]["trustedServiceAccessEnabled"] is False
    assert network_rules["properties"]["publicNetworkAccess"] == "Disabled"

    manifest = json.loads((PLATFORM / "queues.json").read_text(encoding="utf-8"))
    assert {queue["name"] for queue in manifest} == {
        "l2c-partner-request",
        "l2c-notification-request",
        "c2l-candidate-event",
        "c2l-partner-report",
    }
    # The queues are a loop over the manifest that servicebus.bicep loads with loadJsonContent.
    assert manifest in module_template(resources, "platform-servicebus")["variables"].values()
    queue_copy = servicebus["queues"]["copy"][0]
    assert queue_copy["name"] == "value"
    queue_input = queue_copy["input"]
    assert isinstance(queue_input, str)
    assert "queues" in queue_input
    for setting in (
        "defaultMessageTimeToLive",
        "requiresSession",
        "requiresDuplicateDetection",
        "duplicateDetectionHistoryTimeWindow",
        "maxDeliveryCount",
        "lockDuration",
        "deadLetteringOnMessageExpiration",
        "enablePartitioning",
        "PT10M",
        "PT1M",
    ):
        assert setting in queue_input
    assert "5" in queue_input
    assert "true" in queue_input.lower()
    assert "false" in queue_input.lower()
    assert "forwardTo" not in queue_input
    assert "forwardDeadLetteredMessagesTo" not in queue_input

    registry = deployment_parameters(resources, "platform-registry-resource-")
    assert registry["acrSku"]["value"] == "Premium"
    assert registry["acrAdminUserEnabled"]["value"] is False
    assert registry["anonymousPullEnabled"]["value"] is False
    assert registry["publicNetworkAccess"]["value"] == "Disabled"
    assert registry["networkRuleBypassOptions"]["value"] == "AzureServices"
    assert registry["dataEndpointEnabled"]["value"] is True
    registry_endpoints = registry["privateEndpoints"]["value"]
    assert len(registry_endpoints) == 1
    assert registry_endpoints[0]["service"] == "registry"
    assert registry_endpoints[0]["privateDnsZoneGroup"]["privateDnsZoneGroupConfigs"][0][
        "privateDnsZoneResourceId"
    ]

    repositories = [
        "thirdparty/*",
        "releases/*",
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "evaluation-runner",
        "tier-a-tests",
    ]
    scope_maps = registry["scopeMaps"]["value"]
    assert len(scope_maps) == 1
    scope_map = scope_maps[0]
    assert scope_map["name"] == "site-pull"
    expected_actions = {
        action
        for repository in repositories
        for action in (
            f"repositories/{repository}/content/read",
            f"repositories/{repository}/metadata/read",
        )
    }
    actions = scope_map["actions"]
    registry_variables = module_template(resources, "platform-registry")["variables"]
    if isinstance(actions, list):
        assert set(actions) == expected_actions
    else:
        # A loop per action over pullTokenRepositories, concatenated in the variable actions.
        assert "variables('actions')" in actions
        assert "contentReadActions" in registry_variables["actions"]
        assert "metadataReadActions" in registry_variables["actions"]
        loops = {loop["name"]: loop for loop in registry_variables["copy"]}
        assert set(loops) >= {"contentReadActions", "metadataReadActions"}
        for name, action in (
            ("contentReadActions", "content/read"),
            ("metadataReadActions", "metadata/read"),
        ):
            assert "pullTokenRepositories" in loops[name]["count"]
            assert f"repositories/{{0}}/{action}" in loops[name]["input"]
            assert "write" not in loops[name]["input"]
    assert platform_test_parameters()["pullTokenRepositories"]["value"] == repositories
    tokens = registry["tokens"]["value"]
    assert len(tokens) == 1
    assert tokens[0]["name"] == "site-pull"
    assert tokens[0]["status"] == "enabled"
    scope_map_reference = tokens[0]["scopeMapResourceId"]
    if "variables('scopeMapId')" in scope_map_reference:
        scope_map_reference = registry_variables["scopeMapId"]
    assert "site-pull" in scope_map_reference
    assert "passwords" not in tokens[0]
    registry_roles = registry["roleAssignments"]["value"]
    assert len(registry_roles) == 1
    assert registry_roles[0]["roleDefinitionIdOrName"] == "AcrPush"
    assert "buildIdentityPrincipalId" in registry_roles[0]["principalId"]

    key_vault = deployment_parameters(resources, "platform-key-vault-")
    assert key_vault["publicNetworkAccess"]["value"] == "Disabled"
    assert key_vault["networkAcls"]["value"] == {"bypass": "AzureServices", "defaultAction": "Deny"}
    assert key_vault["enableVaultForTemplateDeployment"]["value"] == (
        "[parameters('keyVaultTemplateDeployment')]"
    )
    key_vault_endpoints = key_vault["privateEndpoints"]["value"]
    assert len(key_vault_endpoints) == 1
    assert key_vault_endpoints[0]["service"] == "vault"
    assert key_vault_endpoints[0]["privateDnsZoneGroup"]["privateDnsZoneGroupConfigs"][0][
        "privateDnsZoneResourceId"
    ]
    keys = key_vault["keys"]["value"]
    assert {key["name"] for key in keys} == {"release-signing", "platform-signing"}
    for key in keys:
        assert key["kty"] == "EC"
        assert key["curveName"] == "P-256"
        assert set(key["keyOps"]) == {"sign", "verify"}
        assert key.get("attributes", {}).get("exportable", False) is False
        policy = key["rotationPolicy"]
        assert policy["lifetimeActions"]
        assert all(
            action["action"]["type"] == "Notify" and action["trigger"]
            for action in policy["lifetimeActions"]
        )
        key_roles = key["roleAssignments"]
        assert len(key_roles) == 1
        assert key_roles[0]["roleDefinitionIdOrName"] == "Key Vault Crypto User"
        assert "buildIdentityPrincipalId" in key_roles[0]["principalId"]

    outputs = template["outputs"]
    assert {
        "serviceBusNamespaceId",
        "serviceBusHost",
        "queueIds",
        "registryId",
        "registryLoginServer",
        "registryDataHost",
        "pullTokenName",
        "buildIdentityId",
        "buildIdentityPrincipalId",
        "buildIdentityClientId",
        "buildMachineName",
        "releaseSigningKeyName",
        "platformSigningKeyName",
    } <= set(outputs)
    assert all(not output["type"].lower().startswith("secure") for output in outputs.values())


def make_fake_tools(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    az_log = tmp_path / "az-arguments.txt"
    capture = tmp_path / "secret-capture.json"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' '---' >> "$AZ_LOG"
printf '%s\\n' "$@" >> "$AZ_LOG"
query=""
body=""
method=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then
    next=$((index + 1))
    query="${!next}"
  elif [ "${!index}" = "--method" ]; then
    next=$((index + 1))
    method="${!next}"
  elif [ "${!index}" = "--body" ]; then
    next=$((index + 1))
    body="${!next}"
  fi
done
case "$1 $2 $3" in
  "version --output json") printf '%s\\n' '{"azure-cli":"2.85.0"}' ;;
  "provider list --output")
    printf '%s\\n' "$AZ_PROVIDER_LIST"
    ;;
  "deployment group what-if")
    printf '%s\\n' '{"changes":[]}'
    ;;
  "stack-whatif group create")
    printf '%s\\n' '{"properties":{"changes":{"resourceChanges":[]}}}'
    ;;
  "stack-whatif group delete") exit 0 ;;
  "resource list --resource-group")
    printf '%s\\n' '[]'
    ;;
  "account show -o") printf '%s\\n' '{"user":{"type":"user","name":"operator"}}' ;;
  "ad signed-in-user show") printf '%s\\n' "$AZ_PRINCIPAL_ID" ;;
  "group show "*)
    [ "$query" != "id" ] || printf '%s\\n' "$AZ_GROUP_ID"
    ;;
  "identity list "*) printf '%s\\n' "$AZ_PRINCIPAL_ID" ;;
  "role assignment list"*)
    if [[ "$query" == *Owner* ]]; then printf '%s\\n' "None"
    else printf '%s\\n' "already-assigned"
    fi
    ;;
  "stack group show")
    case "$query" in
      tags.generation) printf '%s\\n' "$AZ_STACK_GENERATION" ;;
      "resources[].id") printf '%s\\n' '[]' ;;
      outputs.suffix.value) printf '%s\\n' "abc12345" ;;
      outputs.buildMachineName.value) jq -c '.buildMachineName.value' <<<"$AZ_STACK_OUTPUTS" ;;
      outputs) printf '%s\\n' "$AZ_STACK_OUTPUTS" ;;
      deploymentId) printf '%s\\n' "${AZ_STACK_DEPLOYMENT_ID:-}" ;;
    esac
    ;;
  "stack group create")
    if [ "${AZ_STACK_CREATE_FAIL:-}" = "1" ]; then
      printf '%s\\n' 'ERROR: (DeploymentStackDeploymentFailed) A resource failed.' >&2
      exit 1
    fi
    printf '{}\\n'
    ;;
  "deployment operation group")
    name=""
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--name" ]; then next=$((index + 1)); name="${!next}"; fi
    done
    operations="${AZ_DEPLOYMENT_OPERATIONS:-}"
    [ -n "$operations" ] || operations='{}'
    jq -c --arg name "$name" '.[$name] // []' <<<"$operations"
    ;;
  "vm get-instance-view "*) printf '%s\\n' "PowerState/running" ;;
  "vm deallocate "*) exit 0 ;;
  "vm show "*) printf '%s\\n' "$AZ_BUILD_DISK_ID" ;;
  "disk show "*) printf '%s\\n' "$AZ_BUILD_DISK_SKU" ;;
  "disk update "*) exit 0 ;;
  "resource show "*)
    if [ "$AZ_SECRET_STATE" = "missing" ]; then
      printf '%s\\n' "ResourceNotFound" >&2
      exit 1
    fi
    if [ "$AZ_SECRET_STATE" = "error" ]; then
      printf '%s\\n' "AuthorizationFailed" >&2
      exit 1
    fi
    printf '{"name":"registry-pull-password","expiry":%s}\\n' "$AZ_SECRET_EXPIRY"
    ;;
  "acr token credential")
    printf '{"passwords":[{"name":"password1","value":"%s"}]}\\n' "$AZ_GENERATED_PASSWORD"
    ;;
  "acr token show")
    printf '{"name":"site-pull","credentials":{"passwords":%s}}\\n' "$AZ_TOKEN_PASSWORDS"
    ;;
  "rest "*)
    case "$method" in
      get) printf '%s\\n' '{"value":[{"actions":["*"],"notActions":[]}]}' ;;
      post) printf '%s\\n' '{"nameAvailable":true,"isSubdomainAvailable":true}' ;;
      put)
        path="${body#@}"
        printf '%s\\n' "$(stat -c '%a' "$path")" > "$AZ_FILE_MODE"
        jq -c '{value:.properties.value,expiry:.properties.attributes.exp}' "$path" > "$AZ_CAPTURE"
        ;;
    esac
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    bicep = tmp_path / "bicep"
    bicep.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

parameters = {
    "parameters": {
        "namePrefix": {"value": "cp"},
        "buildMachineSize": {"value": "Standard_D4s_v6"},
        "buildMachineImage": {"value": {
            "publisher": "Canonical",
            "offer": "ubuntu-24_04-lts",
            "sku": "server",
            "version": "24.04.202411150",
        }},
    }
}
if sys.argv[1] == "build":
    print(json.dumps({"resources": [{
        "type": "Microsoft.KeyVault/vaults",
        "apiVersion": "2024-11-01",
    }]}))
    raise SystemExit(0)
if os.environ.get("FAKE_WITHOUT_NAME_PREFIX"):
    del parameters["parameters"]["namePrefix"]
print(json.dumps({"parametersJson": json.dumps(parameters)}))
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(az_log),
        "AZ_PROVIDER_LIST": provider_inventory_json("platform"),
        "AZ_CAPTURE": str(capture),
        "AZ_FILE_MODE": str(tmp_path / "file-mode.txt"),
        "AZ_GROUP_ID": f"/subscriptions/{GUID}/resourceGroups/rg-test",
        "AZ_PRINCIPAL_ID": GUID,
        "AZ_STACK_GENERATION": "g123abc",
        "AZ_STACK_OUTPUTS": json.dumps(
            {
                "suffix": {"value": "abc12345"},
                "keyVaultId": {
                    "value": (
                        f"/subscriptions/{GUID}/resourceGroups/rg-test/providers/"
                        "Microsoft.KeyVault/vaults/kv-cp-abc12345"
                    )
                },
                "registryLoginServer": {"value": "crcpabc12345.azurecr.io"},
                "pullTokenName": {"value": "site-pull"},
                "buildMachineName": {"value": "vm-cp-build"},
            }
        ),
        "AZ_SECRET_STATE": "",
        "AZ_SECRET_EXPIRY": "",
        "AZ_GENERATED_PASSWORD": PASSWORD,
        "AZ_TOKEN_PASSWORDS": '[{"name":"password1","expiry":"2027-01-02T00:00:00Z"}]',
        "AZ_BUILD_DISK_ID": (
            f"/subscriptions/{GUID}/resourceGroups/rg-test/providers/"
            "Microsoft.Compute/disks/vm-cp-build-disk-os-01"
        ),
        "AZ_BUILD_DISK_SKU": "Premium_LRS",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_CLIENT_ID": "pipeline-client-id",
        "CP_BICEP_BIN": str(bicep),
        "TMPDIR": str(tmp_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, az_log, capture


@pytest.mark.parametrize(
    ("secret_state", "expiry_offset", "token_passwords", "expected_status", "generate"),
    [
        ("missing", 0, "[]", "created", True),
        ("exists", 5 * 24 * 60 * 60, None, "renewed", True),
        ("exists", 15 * 24 * 60 * 60, None, "current", False),
        ("exists", 15 * 24 * 60 * 60, "[]", "regenerated", True),
        ("exists", 15 * 24 * 60 * 60, "null", "regenerated", True),
    ],
)
def test_platform_up_manages_pull_token_password_safely(
    tmp_path: Path,
    secret_state: str,
    expiry_offset: int,
    token_passwords: str | None,
    expected_status: str,
    generate: bool,
) -> None:
    env, az_log, capture = make_fake_tools(tmp_path)
    expiry = int(time.time()) + expiry_offset
    env.update(
        {
            "AZ_SECRET_STATE": secret_state,
            "AZ_SECRET_EXPIRY": str(expiry) if secret_state != "missing" else "",
        }
    )
    if token_passwords is not None:
        env["AZ_TOKEN_PASSWORDS"] = token_passwords
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert f"registry-pull-password | {expected_status}" in result.stdout
    assert PASSWORD not in result.stdout + result.stderr
    assert GUID not in result.stdout.lower()
    calls = [
        call.splitlines()
        for call in az_log.read_text(encoding="utf-8").split("---\n")
        if call.strip()
    ]
    arguments = [argument for call in calls for argument in call]
    assert ("acr" in arguments and "credential" in arguments) is generate
    rest_writes = any(call[:3] == ["rest", "--method", "put"] for call in calls)
    assert rest_writes is generate
    assert not any(call[:2] == ["keyvault", "secret"] for call in calls)
    assert PASSWORD not in arguments
    assert PASSWORD not in az_log.read_text(encoding="utf-8")
    if generate:
        request = json.loads(capture.read_text(encoding="utf-8"))
        assert request["value"] == PASSWORD
        assert request["expiry"] > int(time.time()) + 29 * 24 * 60 * 60
        assert (tmp_path / "file-mode.txt").read_text(encoding="utf-8").strip() == "600"
    expected_files = {"az", "bicep", "az-arguments.txt"}
    expected_files.add("build-machine-leases")
    if generate:
        expected_files |= {"secret-capture.json", "file-mode.txt"}
    assert {path.name for path in tmp_path.iterdir()} == expected_files


def _current_pull_password() -> dict[str, str]:
    return {
        "AZ_SECRET_STATE": "exists",
        "AZ_SECRET_EXPIRY": str(int(time.time()) + 15 * 24 * 60 * 60),
    }


@pytest.mark.parametrize(
    ("disk_id", "sku", "expected_row", "restored"),
    [
        (None, "Premium_LRS", "build machine disk | unchanged", False),
        (None, "StandardSSD_LRS", "build machine disk | restored from StandardSSD_LRS", True),
        ("", "Standard_LRS", "build machine disk | unchanged", False),
    ],
)
def test_platform_up_restores_the_build_machine_disk_type_before_the_stack_update(
    tmp_path: Path, disk_id: str | None, sku: str, expected_row: str, restored: bool
) -> None:
    env, az_log, _ = make_fake_tools(tmp_path)
    env.update(_current_pull_password())
    env["AZ_BUILD_DISK_SKU"] = sku
    if disk_id is not None:
        env["AZ_BUILD_DISK_ID"] = disk_id
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert expected_row in result.stdout
    assert GUID not in result.stdout.lower()
    calls = [
        call.splitlines()
        for call in az_log.read_text(encoding="utf-8").split("---\n")
        if call.strip()
    ]
    updates = [index for index, call in enumerate(calls) if call[:2] == ["disk", "update"]]
    stack = next(
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    )
    if restored:
        assert len(updates) == 1 and updates[0] < stack
        update = calls[updates[0]]
        assert update[update.index("--sku") + 1] == "Premium_LRS"
        deallocations = [
            index for index, call in enumerate(calls) if call[:2] == ["vm", "deallocate"]
        ]
        assert deallocations and deallocations[0] < updates[0]
    else:
        assert updates == []


def test_platform_up_leaves_the_disk_to_the_stack_without_a_name_prefix(
    tmp_path: Path,
) -> None:
    env, az_log, _ = make_fake_tools(tmp_path)
    env.update(_current_pull_password())
    env["AZ_BUILD_DISK_SKU"] = "StandardSSD_LRS"
    env["FAKE_WITHOUT_NAME_PREFIX"] = "1"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 0, result.stderr
    assert "build machine disk | not checked" in result.stdout
    calls = [
        call.splitlines()
        for call in az_log.read_text(encoding="utf-8").split("---\n")
        if call.strip()
    ]
    assert not any(call[:2] in (["vm", "show"], ["disk", "update"]) for call in calls)


def test_platform_up_without_prefix_or_existing_stack_names_the_parameter_fix(
    tmp_path: Path,
) -> None:
    env, az_log, _ = make_fake_tools(tmp_path)
    env["FAKE_WITHOUT_NAME_PREFIX"] = "1"
    outputs = json.loads(env["AZ_STACK_OUTPUTS"])
    outputs.pop("buildMachineName")
    env["AZ_STACK_OUTPUTS"] = json.dumps(outputs)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    assert "set namePrefix in the platform parameter file" in result.stdout
    calls = az_log.read_text(encoding="utf-8")
    assert "stack group create" not in calls
    assert "vm get-instance-view" not in calls


def test_platform_up_fails_closed_when_secret_attributes_cannot_be_read(
    tmp_path: Path,
) -> None:
    env, az_log, _ = make_fake_tools(tmp_path)
    env["AZ_SECRET_STATE"] = "error"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    assert "Could not read the site pull token secret attributes." in result.stdout
    assert PASSWORD not in result.stdout + result.stderr
    arguments = az_log.read_text(encoding="utf-8")
    assert "credential" not in arguments
    assert {path.name for path in tmp_path.iterdir()} == {
        "az",
        "bicep",
        "az-arguments.txt",
        "build-machine-leases",
    }


def test_platform_up_reports_failed_deployment_operations(tmp_path: Path) -> None:
    env, _, _ = make_fake_tools(tmp_path)
    group = f"/subscriptions/{GUID}/resourceGroups/rg-test/providers/Microsoft.Resources"
    env.update(
        {
            "AZ_STACK_CREATE_FAIL": "1",
            "AZ_STACK_DEPLOYMENT_ID": f"{group}/deployments/cp-platform-1",
            "AZ_DEPLOYMENT_OPERATIONS": json.dumps(
                {
                    "cp-platform-1": [
                        {
                            "properties": {
                                "provisioningState": "Succeeded",
                                "targetResource": {
                                    "resourceType": "Microsoft.Network/virtualNetworks",
                                    "resourceName": "vnet-cp",
                                },
                            },
                        },
                        {
                            "properties": {
                                "provisioningState": "Failed",
                                "targetResource": {
                                    "id": f"{group}/deployments/platform-monitoring",
                                    "resourceType": "Microsoft.Resources/deployments",
                                    "resourceName": "platform-monitoring",
                                },
                            },
                        },
                    ],
                    "platform-monitoring": [
                        {
                            "properties": {
                                "provisioningState": "Failed",
                                "statusCode": "InternalServerError",
                                "statusMessage": {
                                    "error": {
                                        "code": "InternalServerError",
                                        "message": "An error occurred.",
                                    },
                                },
                                "targetResource": {
                                    "resourceType": "Microsoft.Monitor/accounts",
                                    "resourceName": "amw-cp-abc12345",
                                },
                            },
                        },
                    ],
                }
            ),
        }
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/platform-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )

    assert result.returncode == 1
    assert (
        "| Microsoft.Monitor/accounts | amw-cp-abc12345 | InternalServerError "
        "| InternalServerError | An error occurred. |"
    ) in result.stdout
    assert "Microsoft.Network/virtualNetworks" not in result.stdout
    assert "The platform stack update failed." in result.stdout
    assert GUID not in result.stdout.lower()
