# ruff: noqa: S603, S607

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess  # noqa: S404
from pathlib import Path

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
CLOUD = ROOT / "infra/cloud-zone"
UP = ROOT / "scripts/azure-ops.d/cloud-zone-up.sh"
DOWN = ROOT / "scripts/azure-ops.d/cloud-zone-down.sh"
SMOKE = ROOT / "scripts/azure-ops.d/cloud-smoke.sh"
ZONES = {
    "privatelink.database.windows.net",
    "privatelink.blob.core.windows.net",
    "privatelink.openai.azure.com",
    "privatelink.cognitiveservices.azure.com",
}
EXCLUDED_ACTIONS = {
    "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write",
    "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete",
    "Microsoft.Network/virtualNetworks/peer/action",
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.Authorization/roleAssignments/delete",
    "Microsoft.App/jobs/start/action",
}


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


def build(bicep: str, *arguments: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(  # noqa: S603
        [bicep, *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_template_declares_required_parameters_and_outputs(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    expected_parameters = {
        "location",
        "namePrefix",
        "generation",
        "addressSpace",
        "appGatewaySubnetPrefix",
        "apiManagementSubnetPrefix",
        "containerAppsSubnetPrefix",
        "privateEndpointSubnetPrefix",
        "platformVnetId",
        "resolverInboundIp",
        "privateDnsZoneIds",
        "logAnalyticsWorkspaceId",
        "sqlSkuName",
        "sqlAutoPauseDelayMinutes",
        "zoneRedundant",
        "archiveRetentionDays",
        "openAiDeploymentName",
        "openAiModelName",
        "openAiModelVersion",
        "openAiDeploymentSku",
        "openAiCapacity",
        "tags",
    }
    assert expected_parameters <= set(template["parameters"])
    assert all("defaultValue" not in template["parameters"][name] for name in expected_parameters)
    expected_outputs = {
        "cloudVnetId",
        "cloudVnetName",
        "cloudAddressSpace",
        "appGatewaySubnetId",
        "apiManagementSubnetId",
        "containerAppsSubnetId",
        "privateEndpointSubnetId",
        "suffix",
        "sqlServerId",
        "sqlServerName",
        "sqlServerFqdn",
        "sqlDatabaseName",
        "sqlAdminIdentityId",
        "sqlAdminIdentityName",
        "storageAccountId",
        "storageAccountName",
        "blobEndpoint",
        "archiveContainerName",
        "openAiAccountId",
        "openAiAccountName",
        "openAiEndpoint",
        "openAiDeploymentName",
        "contentSafetyAccountId",
        "contentSafetyAccountName",
        "contentSafetyEndpoint",
    }
    assert expected_outputs <= set(template["outputs"])
    assert not any("secret" in name.lower() for name in template["outputs"])
    assert all(
        not output.get("metadata", {}).get("secret", False)
        for output in template["outputs"].values()
    )


def test_ai_private_endpoints_wait_for_their_accounts(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/ai.bicep")))
    resources = template["resources"]
    values = resources.values() if isinstance(resources, dict) else resources
    endpoints = {
        json.dumps(resource["name"]): json.dumps(resource.get("dependsOn", []))
        for resource in values
        if resource.get("type") == "Microsoft.Network/privateEndpoints"
    }
    assert len(endpoints) == 2
    for name, depends_on in endpoints.items():
        # Symbolic names or resource IDs, depending on the language version of the template.
        if "-openai-" in name:
            assert "openAiModule" in depends_on or "openai-account" in depends_on
        else:
            assert "contentSafetyModule" in depends_on or "content-safety-account" in depends_on


def test_content_safety_sets_no_trusted_services() -> None:
    # Azure refuses a bypass setting for the kind ContentSafety ("does not support Trusted
    # Services"); the OpenAI account keeps bypass None.
    source = (CLOUD / "modules/ai.bicep").read_text(encoding="utf-8")
    content_safety = source[source.index("module contentSafetyModule") :]
    content_safety = content_safety[: content_safety.index("\n}\n")]
    open_ai = source[source.index("module openAiModule") :]
    open_ai = open_ai[: open_ai.index("\n}\n")]
    assert "bypass:" not in content_safety
    assert "defaultAction: 'Deny'" in content_safety
    assert "bypass: 'None'" in open_ai


def test_all_external_modules_are_versioned_and_listed_in_bom() -> None:
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    versions = {entry["source"] for entry in bom["cloudZone"]}
    references = set()
    for path in CLOUD.rglob("*.bicep"):
        references.update(
            re.findall(
                r"""['"](br:[^'"]+)['"]""",
                path.read_text(encoding="utf-8"),
            )
        )
    assert references
    assert all(
        re.fullmatch(r"br:mcr\.microsoft\.com/bicep/avm/.+:\d+\.\d+\.\d+", item)
        for item in references
    )
    assert references == versions


def test_test_parameters_build_with_empty_and_placeholder_environment(bicep: str) -> None:
    path = str(CLOUD / "test.bicepparam")
    default_parameters = json.loads(
        json.loads(build(bicep, "build-params", path, "--stdout"))["parametersJson"]
    )
    placeholder_environment = os.environ | {
        "AZURE_LOCATION": "swedencentral",
        "CP_GENERATION": "g123abc",
        "CP_PLATFORM_VNET_ID": (
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/"
            "providers/Microsoft.Network/virtualNetworks/vnet-test"
        ),
        "CP_RESOLVER_INBOUND_IP": "10.40.1.34",
        "CP_PRIVATE_DNS_ZONE_IDS": json.dumps(
            {zone: f"/subscriptions/00000000-0000-0000-0000-000000000000/{zone}" for zone in ZONES}
        ),
        "CP_LOG_ANALYTICS_WORKSPACE_ID": (
            "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/"
            "providers/Microsoft.OperationalInsights/workspaces/logs"
        ),
    }
    configured = json.loads(
        json.loads(build(bicep, "build-params", path, "--stdout", env=placeholder_environment))[
            "parametersJson"
        ]
    )
    assert "parameters" in default_parameters
    assert configured["parameters"]["zoneRedundant"]["value"] is False
    assert configured["parameters"]["openAiDeploymentName"]["value"] == "gpt-5.4-mini"
    assert configured["parameters"]["openAiModelName"]["value"] == "gpt-5.4-mini"
    assert configured["parameters"]["openAiModelVersion"]["value"] == "2026-03-17"
    assert configured["parameters"]["openAiDeploymentSku"]["value"] == "DataZoneStandard"
    assert configured["parameters"]["openAiCapacity"]["value"] == 10


def test_address_plan_is_disjoint_and_has_delegated_subnet_sizes() -> None:
    text = (CLOUD / "test.bicepparam").read_text(encoding="utf-8")
    values = dict(re.findall(r"^param (\w+) = '([^']+)'$", text, flags=re.MULTILINE))
    address_space = ipaddress.ip_network(values["addressSpace"])
    prefixes = [
        ipaddress.ip_network(values[name])
        for name in (
            "appGatewaySubnetPrefix",
            "apiManagementSubnetPrefix",
            "containerAppsSubnetPrefix",
            "privateEndpointSubnetPrefix",
        )
    ]
    assert all(prefix.subnet_of(address_space) for prefix in prefixes)
    assert all(
        not left.overlaps(right)
        for index, left in enumerate(prefixes)
        for right in prefixes[index + 1 :]
    )
    assert all(prefix.prefixlen <= 27 for prefix in prefixes[1:3])
    assert all(not prefix.overlaps(ipaddress.ip_network("10.40.0.0/22")) for prefix in prefixes)


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log = tmp_path / "az.log"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
printf 'CP_PLATFORM_VNET_ID=%s\\n' "${CP_PLATFORM_VNET_ID:-}" >> "$AZ_LOG"
printf 'CP_RESOLVER_INBOUND_IP=%s\\n' "${CP_RESOLVER_INBOUND_IP:-}" >> "$AZ_LOG"
printf 'CP_PRIVATE_DNS_ZONE_IDS=%s\\n' "${CP_PRIVATE_DNS_ZONE_IDS:-}" >> "$AZ_LOG"
printf 'CP_LOG_ANALYTICS_WORKSPACE_ID=%s\\n' "${CP_LOG_ANALYTICS_WORKSPACE_ID:-}" >> "$AZ_LOG"
printf 'CP_DEPLOY_APPS=%s\\n' "${CP_DEPLOY_APPS:-}" >> "$AZ_LOG"
printf 'CP_CLOUD_IMAGES=%s\\n' "${CP_CLOUD_IMAGES:-}" >> "$AZ_LOG"
        query=""
name=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then next=$((index + 1)); query="${!next}"; fi
  if [ "${!index}" = "--name" ]; then next=$((index + 1)); name="${!next}"; fi
done
case "$1 $2 $3" in
  "stack group show")
    if [ "$query" = "tags.generation" ]; then printf '%s\\n' "${AZ_CLOUD_GENERATION:-None}"
    elif [ "$query" = "provisioningState" ]; then
      if [ "$name" = "cp-platform" ]; then printf '%s\\n' "${AZ_PLATFORM_STATE:-Succeeded}"
      else printf '%s\\n' "${AZ_CLOUD_STATE:-Succeeded}"; fi
    elif [ "$query" = "outputs.${AZ_MISSING_OUTPUT:-never}.value" ]; then printf 'null\\n'
    elif [ "$query" = "outputs.openAiAccountName.value" ]; then printf '%s\\n' '"oai-cp-test"'
    elif [ "$query" = "outputs.openAiDeploymentName.value" ]; then printf '%s\\n' '"gpt-5.4-mini"'
    elif [ "$query" = "outputs.platformVnetId.value" ]; then printf '%s\\n' '"<platform-vnet>"'
    elif [ "$query" = "outputs.resolverInboundIp.value" ]; then printf '%s\\n' '"10.40.1.34"'
    elif [ "$query" = "outputs.privateDnsZoneIds.value" ]; then
      printf '%s\\n' '{"privatelink.database.windows.net":"<sql-zone>",'
      printf '%s\\n' '"privatelink.blob.core.windows.net":"<blob-zone>",'
      printf '%s\\n' '"privatelink.openai.azure.com":"<openai-zone>",'
      printf '%s\\n' '"privatelink.cognitiveservices.azure.com":"<safety-zone>"}'
    elif [ "$query" = "outputs.logAnalyticsWorkspaceId.value" ]; then printf '%s\\n' '"<workspace>"'
    elif [ "$query" = "outputs.logAnalyticsCustomerId.value" ]; then
      printf '%s\\n' '"<workspace-id>"'
    elif [ "$query" = "outputs.serviceBusHost.value" ]; then printf '%s\\n' '"sb.example.test"'
    elif [ "$query" = "outputs.queueIds.value" ]; then printf '%s\\n' '{"l2c-example":"<queue>"}'
    elif [ "$query" = "outputs.registryId.value" ]; then printf '%s\\n' '"<registry>"'
    elif [ "$query" = "outputs.registryLoginServer.value" ]; then
      printf '%s\\n' '"registry.example.test"'
    else printf '%s\\n' '{"outputs":{"cloudVnetName":{"value":"vnet-cp-cloud-12345678"}}}'; fi
    ;;
  "stack group create")
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--parameters" ]; then
        next=$((index + 1))
        parameter_argument="${!next}"
        parameter_file="${parameter_argument#@}"
        cp "$parameter_file" "$AZ_PARAMETER_CAPTURE"
      fi
    done
    exit 0
    ;;
  "stack group delete") exit 0 ;;
  "stack group list") printf '%s\\n' "${AZ_SITE_STACKS:-[]}" ;;
  resource\\ list\\ *)
    if [[ " $* " == *" --tag "* && " $* " == *" --resource-group "* ]]; then
      echo "ERROR: you cannot use '--tag' with '--resource-group'" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_REMAINING_RESOURCES:-[]}"
    ;;
  "network vnet subnet")
    if [ "$query" = "addressPrefix" ]; then printf '%s\\n' '10.41.1.64/26'; else printf '{}\\n'; fi
    ;;
  "network private-dns record-set")
    printf '%s\\n' "${AZ_DNS_RECORDS:-[]}"
    ;;
  "containerapp job start") printf '%s\\n' 'execution-1' ;;
  "containerapp job execution") printf '%s\\n' "${AZ_EXECUTION_STATUS:-Succeeded}" ;;
  "cognitiveservices account deployment")
    printf '%s\\n' '{"modelName":"gpt-5.4-mini","modelVersion":"2026-03-17",'
    printf '%s\\n' '"provisioningState":"Succeeded"}'
    ;;
  "containerapp job logs")
    printf '%s\\n' 'failed:provisioning step=connection error=RuntimeError'
    ;;
  "containerapp show "*) printf '%s\\n' 'revision-1' ;;
  "containerapp revision show")
    printf '%s' '{"properties":{"provisioningState":"Provisioned",'
    printf '%s\\n' '"runningState":"Running","healthState":"Healthy"}}'
    ;;
  "cognitiveservices account list-deleted") printf '%s\\n' "${AZ_DELETED_AI:-[]}" ;;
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

if sys.argv[1:] != ["build-params", "infra/cloud-zone/test.bicepparam", "--stdout"]:
    raise SystemExit(2)
values = {
    "generation": os.environ["CP_GENERATION"],
    "platformVnetId": os.environ["CP_PLATFORM_VNET_ID"],
    "resolverInboundIp": os.environ["CP_RESOLVER_INBOUND_IP"],
    "privateDnsZoneIds": json.loads(os.environ["CP_PRIVATE_DNS_ZONE_IDS"]),
    "logAnalyticsWorkspaceId": os.environ["CP_LOG_ANALYTICS_WORKSPACE_ID"],
    "serviceBusHost": os.environ["CP_SERVICE_BUS_HOST"],
    "queueIds": json.loads(os.environ["CP_QUEUE_IDS"]),
    "registryId": os.environ["CP_REGISTRY_ID"],
    "registryLoginServer": os.environ["CP_REGISTRY_LOGIN_SERVER"],
    "images": json.loads(os.environ["CP_CLOUD_IMAGES"]),
    "deployApps": json.loads(os.environ["CP_DEPLOY_APPS"]),
}
parameters = {"parameters": {key: {"value": value} for key, value in values.items()}}
print(json.dumps({"parametersJson": json.dumps(parameters), "templateSpecId": None}))
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log),
        "AZ_PARAMETER_CAPTURE": str(tmp_path / "parameters.json"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, log


def run_command(path: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(path)],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


def test_cloud_zone_up_requires_platform_success(fake_az: tuple[dict[str, str], Path]) -> None:
    env, log = fake_az
    env["AZ_PLATFORM_STATE"] = "Failed"
    result = run_command(UP, env)
    assert result.returncode == 1
    assert "Run /azure platform-up first" in result.stdout
    assert "unbound variable" not in result.stdout + result.stderr
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_cloud_zone_up_reuses_generation_and_passes_stack_protections(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    # Azure returns the provisioning state of a deployment stack in lower case.
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_GENERATION"] = "g123abc"
    env["AZ_DNS_RECORDS"] = '[{"name":"sql","arecords":[{"ipv4Address":"10.41.1.65"}]}]'
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Generation: g123abc" in result.stdout
    log_text = log.read_text(encoding="utf-8")
    assert "CP_PLATFORM_VNET_ID=<platform-vnet>" in log_text
    assert "CP_RESOLVER_INBOUND_IP=10.40.1.34" in log_text
    assert 'CP_PRIVATE_DNS_ZONE_IDS={"privatelink.database.windows.net"' in log_text
    assert "CP_LOG_ANALYTICS_WORKSPACE_ID=<workspace>" in log_text
    compiled_parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert compiled_parameters["parameters"]["generation"]["value"] == "g123abc"
    assert compiled_parameters["parameters"]["platformVnetId"]["value"] == "<platform-vnet>"
    assert compiled_parameters["parameters"]["resolverInboundIp"]["value"] == "10.40.1.34"
    assert "--parameters @" in log_text
    assert ".bicepparam" not in log_text
    args = log_text
    assert "denyWriteAndDelete" in args
    assert "deleteAll" in args
    assert all(action in args for action in EXCLUDED_ACTIONS)
    assert "<platform-vnet>" not in result.stdout
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, flags=re.IGNORECASE)


def test_cloud_zone_up_generates_a_valid_generation_when_missing(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"Generation: (g[0-9a-f]{6})", result.stdout)
    assert match


def test_cloud_zone_down_refuses_site_stack(fake_az: tuple[dict[str, str], Path]) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = '[{"name":"cp-site-r1a2b3c"}]'
    result = run_command(DOWN, env)
    assert result.returncode == 1
    assert "Run /azure sweep --all first" in result.stdout
    assert "stack group delete" not in log.read_text(encoding="utf-8")


def test_cloud_zone_down_deletes_and_detects_remaining_resources(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    result = run_command(DOWN, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "deleteAll" in log.read_text(encoding="utf-8")
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {"name": "leftover", "type": "Example/resource", "tags": {"layer": "cloud-zone"}},
            {"name": "unrelated", "type": "Example/resource", "tags": None},
        ]
    )
    failed = run_command(DOWN, env)
    assert failed.returncode == 1
    assert "Remaining cloud-zone resource: Example/resource leftover" in failed.stdout
    assert "unrelated" not in failed.stdout


def test_cloud_smoke_starts_waits_and_prints_deployment_table(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    result = run_command(SMOKE, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Model smoke job" in result.stdout
    assert "Model deployment" in result.stdout
    assert "Succeeded" in result.stdout
    assert "gpt-5.4-mini 2026-03-17" in result.stdout
    assert "<workspace-id>" not in result.stdout
    assert "oai-cp-test" not in result.stdout
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, flags=re.IGNORECASE)
    text = log.read_text(encoding="utf-8")
    assert "containerapp job start --name cp-model-smoke" in text
    assert "containerapp job execution show" in text
    assert "outputs.openAiAccountName.value" in text
    assert "outputs.openAiDeploymentName.value" in text
    assert "cognitiveservices account deployment show" in text
    assert "monitor log-analytics query" not in text


@pytest.mark.parametrize(("status", "expected_code"), [("Failed", 1), ("Succeeded", 0)])
def test_cloud_smoke_exit_matches_execution_status(
    fake_az: tuple[dict[str, str], Path], status: str, expected_code: int
) -> None:
    env, _ = fake_az
    env["AZ_EXECUTION_STATUS"] = status
    result = run_command(SMOKE, env)
    assert result.returncode == expected_code, result.stdout + result.stderr


def test_cloud_smoke_timeout_has_failed_exit_without_waiting(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_EXECUTION_STATUS"] = "Running"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; wait_for_execution() { return 1; }; main',
            "cloud-smoke",
            str(SMOKE),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )
    assert result.returncode == 1
    assert "Model smoke job" in result.stdout
    assert "Running" in result.stdout


def test_cloud_zone_up_lists_resources_of_its_generation(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_CLOUD_GENERATION"] = "g123abc"
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {
                "name": "current",
                "type": "Example/resource",
                "provisioningState": "Succeeded",
                "tags": {"layer": "cloud-zone", "generation": "g123abc"},
            },
            {
                "name": "previous",
                "type": "Example/resource",
                "provisioningState": "Succeeded",
                "tags": {"layer": "cloud-zone", "generation": "g000000"},
            },
        ]
    )
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Example/resource | current | Succeeded |" in result.stdout
    assert "previous" not in result.stdout
