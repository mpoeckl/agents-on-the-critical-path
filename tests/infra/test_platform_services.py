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

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "infra/platform"
GUID = "12345678-9abc-4def-8123-456789abcdef"
PASSWORD = "fake-generated-password"


def build_template() -> dict[str, Any]:
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build", "--stdout", str(PLATFORM / "main.bicep")],
        capture_output=True,
        check=False,
        text=True,
    )
    if result.returncode and avm_registry_unavailable(result.stderr):
        pytest.skip("Bicep AVM restore is unavailable from this network.")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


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
    by_type = {
        resource_type: [resource for resource in resources if resource.get("type") == resource_type]
        for resource_type in {
            "Microsoft.ServiceBus/namespaces",
            "Microsoft.ServiceBus/namespaces/queues",
            "Microsoft.ServiceBus/namespaces/networkRuleSets",
            "Microsoft.ContainerRegistry/registries",
            "Microsoft.ContainerRegistry/registries/scopeMaps",
            "Microsoft.ContainerRegistry/registries/tokens",
            "Microsoft.KeyVault/vaults/keys",
            "Microsoft.Authorization/roleAssignments",
            "Microsoft.Network/privateEndpoints/privateDnsZoneGroups",
        }
    }

    namespace = by_type["Microsoft.ServiceBus/namespaces"][0]
    assert namespace["sku"]["name"] == "Premium"
    assert namespace["properties"]["disableLocalAuth"] is True
    assert namespace["properties"]["publicNetworkAccess"] == "Disabled"
    assert namespace["properties"]["minimumTlsVersion"] == "1.2"
    assert template["parameters"]["serviceBusCapacity"]["defaultValue"] == 1
    assert template["parameters"]["serviceBusCapacity"]["allowedValues"] == [1, 2, 4, 8, 16]
    network_rules = next(
        resource
        for resource in by_type["Microsoft.ServiceBus/namespaces/networkRuleSets"]
        if resource["properties"].get("defaultAction") == "Deny"
    )
    assert network_rules["properties"]["defaultAction"] == "Deny"
    assert network_rules["properties"]["trustedServiceAccessEnabled"] is False
    assert network_rules["properties"]["publicNetworkAccess"] == "Disabled"

    queues = by_type["Microsoft.ServiceBus/namespaces/queues"]
    expected_queues = {
        queue["name"]: queue
        for queue in json.loads((PLATFORM / "queues.json").read_text(encoding="utf-8"))
    }
    assert {resource["name"].rsplit("/", 1)[-1] for resource in queues} == {
        "l2c-partner-request",
        "l2c-notification-request",
        "c2l-candidate-event",
        "c2l-partner-report",
    }
    for queue in queues:
        properties = queue["properties"]
        expected = expected_queues[queue["name"].rsplit("/", 1)[-1]]
        assert properties["defaultMessageTimeToLive"] == expected["defaultMessageTimeToLive"]
        assert properties["requiresSession"] is expected["requiresSession"]
        assert properties["requiresDuplicateDetection"] is True
        assert properties["duplicateDetectionHistoryTimeWindow"] == "PT10M"
        assert properties["maxDeliveryCount"] == 5
        assert properties["lockDuration"] == "PT1M"
        assert properties["deadLetteringOnMessageExpiration"] is True
        assert properties["enablePartitioning"] is False
        assert not properties.get("forwardTo")
        assert not properties.get("forwardDeadLetteredMessagesTo")

    registry = by_type["Microsoft.ContainerRegistry/registries"][0]
    registry_properties = registry["properties"]
    assert registry["sku"]["name"] == "Premium"
    assert registry_properties["adminUserEnabled"] is False
    assert registry_properties["anonymousPullEnabled"] is False
    assert registry_properties["publicNetworkAccess"] == "Disabled"
    assert registry_properties["networkRuleBypassOptions"] == "AzureServices"
    assert registry_properties["dataEndpointEnabled"] is True
    zone_groups = by_type["Microsoft.Network/privateEndpoints/privateDnsZoneGroups"]
    assert len(zone_groups) >= 3

    scope_map = next(
        resource
        for resource in by_type["Microsoft.ContainerRegistry/registries/scopeMaps"]
        if resource["name"].endswith("/site-pull")
    )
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
    assert set(scope_map["properties"]["actions"]) == {
        action
        for repository in repositories
        for action in (
            f"repositories/{repository}/content/read",
            f"repositories/{repository}/metadata/read",
        )
    }
    token = next(
        resource
        for resource in by_type["Microsoft.ContainerRegistry/registries/tokens"]
        if resource["name"].endswith("/site-pull")
    )
    assert token["properties"]["status"] == "enabled"
    assert "passwords" not in token["properties"]
    assert "site-pull" in token["properties"]["scopeMapId"]

    key_names = {
        resource["name"].rsplit("/", 1)[-1]
        for resource in by_type["Microsoft.KeyVault/vaults/keys"]
    }
    assert key_names == {"release-signing", "platform-signing"}
    for key in by_type["Microsoft.KeyVault/vaults/keys"]:
        assert key["properties"]["kty"] == "EC"
        assert key["properties"]["curveName"] == "P-256"
        assert set(key["properties"]["keyOps"]) == {"sign", "verify"}
        assert key["properties"]["attributes"].get("exportable", False) is False

    push_assignments = [
        resource
        for resource in by_type["Microsoft.Authorization/roleAssignments"]
        if "8311e382-0749-4cb8-b61a-304f252e45ec" in resource["properties"]["roleDefinitionId"]
    ]
    assert len(push_assignments) == 1
    assert "buildIdentityPrincipalId" in push_assignments[0]["properties"]["principalId"]
    key_assignments = [
        resource
        for resource in by_type["Microsoft.Authorization/roleAssignments"]
        if "12338af0-0e69-4776-bea7-57ae8d297424" in resource["properties"]["roleDefinitionId"]
    ]
    assert len(key_assignments) == 2
    assert all(
        "buildIdentityPrincipalId" in assignment["properties"]["principalId"]
        for assignment in key_assignments
    )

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
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then
    next=$((index + 1))
    query="${!next}"
  elif [ "${!index}" = "--body" ]; then
    next=$((index + 1))
    body="${!next}"
  fi
done
case "$1 $2 $3" in
  "group show "*)
    [ "$query" != "id" ] || printf '%s\\n' "$AZ_GROUP_ID"
    ;;
  "identity list "*) printf '%s\\n' "$AZ_PRINCIPAL_ID" ;;
  "role assignment list"*) printf '%s\\n' "already-assigned" ;;
  "stack group show")
    case "$query" in
      tags.generation) printf '%s\\n' "$AZ_STACK_GENERATION" ;;
      outputs.suffix.value) printf '%s\\n' "abc12345" ;;
      outputs) printf '%s\\n' "$AZ_STACK_OUTPUTS" ;;
    esac
    ;;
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
  "rest "*)
    path="${body#@}"
    printf '%s\\n' "$(stat -c '%a' "$path")" > "$AZ_FILE_MODE"
    jq -c '{value:.properties.value,expiry:.properties.attributes.exp}' "$path" > "$AZ_CAPTURE"
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    bicep = tmp_path / "bicep"
    bicep.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' '{"parametersJson":"{}"}'
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(az_log),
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
            }
        ),
        "AZ_SECRET_STATE": "",
        "AZ_SECRET_EXPIRY": "",
        "AZ_GENERATED_PASSWORD": PASSWORD,
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_CLIENT_ID": "pipeline-client-id",
        "CP_BICEP_BIN": str(bicep),
        "TMPDIR": str(tmp_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, az_log, capture


@pytest.mark.parametrize(
    ("secret_state", "expiry_offset", "expected_status", "generate"),
    [
        ("missing", 0, "created", True),
        ("exists", 5 * 24 * 60 * 60, "renewed", True),
        ("exists", 15 * 24 * 60 * 60, "current", False),
    ],
)
def test_platform_up_manages_pull_token_password_safely(
    tmp_path: Path,
    secret_state: str,
    expiry_offset: int,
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
    assert ("rest" in arguments) is generate
    assert not any(call[:2] == ["keyvault", "secret"] for call in calls)
    assert PASSWORD not in arguments
    assert PASSWORD not in az_log.read_text(encoding="utf-8")
    if generate:
        request = json.loads(capture.read_text(encoding="utf-8"))
        assert request["value"] == PASSWORD
        assert request["expiry"] > int(time.time()) + 29 * 24 * 60 * 60
        assert (tmp_path / "file-mode.txt").read_text(encoding="utf-8").strip() == "600"
    expected_files = {"az", "bicep", "az-arguments.txt"}
    if generate:
        expected_files |= {"secret-capture.json", "file-mode.txt"}
    assert {path.name for path in tmp_path.iterdir()} == expected_files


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
    }
