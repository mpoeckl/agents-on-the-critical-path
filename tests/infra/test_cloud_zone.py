# ruff: noqa: S603, S607

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess  # noqa: S404
import sys
from pathlib import Path

import pytest
import yaml
from critical_path.telemetry.collector import check_zone_file

from tests.infra.tools import compiled_template, provider_names, require_tool

ROOT = Path(__file__).resolve().parents[2]
CLOUD = ROOT / "infra/cloud-zone"
UP = ROOT / "scripts/azure-ops.d/cloud-zone-up.sh"
DOWN = ROOT / "scripts/azure-ops.d/cloud-zone-down.sh"
SMOKE = ROOT / "scripts/azure-ops.d/cloud-smoke.sh"
APPS = CLOUD / "modules/apps.bicep"
ZONES = {
    "privatelink.database.windows.net",
    "privatelink.blob.core.windows.net",
    "privatelink.openai.azure.com",
    "privatelink.cognitiveservices.azure.com",
    "privatelink.azure-api.net",
}
EXCLUDED_ACTIONS = {
    "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write",
    "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete",
    "Microsoft.Network/virtualNetworks/peer/action",
    "Microsoft.Authorization/roleAssignments/write",
    "Microsoft.Authorization/roleAssignments/delete",
    "Microsoft.App/jobs/start/action",
    # The operations commands read the log stream of the provisioning job.
    "Microsoft.App/jobs/getAuthToken/action",
    # Application Gateway checks these permissions of the caller at every update.
    "Microsoft.Network/virtualNetworks/subnets/join/action",
    "Microsoft.Network/publicIPAddresses/join/action",
    "Microsoft.Network/ApplicationGatewayWebApplicationFirewallPolicies/join/action",
}


def test_cloud_collector_zone_configuration() -> None:
    """Section 6.7 limits the cloud collector zone file to authenticated exports."""
    zone = yaml.safe_load((CLOUD / "collector-cloud.yaml").read_text(encoding="utf-8"))
    assert check_zone_file(zone) == []
    assert zone["extensions"]["health_check"]["endpoint"] == "0.0.0.0:13133"
    assert zone["extensions"]["azure_auth"]["managed_identity"]["client_id"] == (
        "${env:TELEMETRY_CLIENT_ID}"
    )
    assert zone["extensions"]["azure_auth"]["scopes"] == ["https://monitor.azure.com/.default"]
    exporter = zone["exporters"]["otlphttp/azuremonitor"]
    assert exporter["traces_endpoint"] == "${env:TELEMETRY_TRACES_ENDPOINT}"
    assert exporter["logs_endpoint"] == "${env:TELEMETRY_LOGS_ENDPOINT}"
    assert exporter["metrics_endpoint"] == "${env:TELEMETRY_METRICS_ENDPOINT}"
    assert exporter["auth"]["authenticator"] == "azure_auth"
    assert exporter["sending_queue"]["enabled"] is True
    assert "storage" not in exporter["sending_queue"]
    assert exporter["retry_on_failure"]["enabled"] is True
    assert zone["service"]["pipelines"]["metrics/export"]["processors"] == [
        "cumulativetodelta",
        "batch",
    ]
    assert not re.search(
        r'"(?:connection_string|instrumentation_key)"\s*:',
        json.dumps(zone),
        re.IGNORECASE,
    )


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


def build(bicep: str, *arguments: str, env: dict[str, str] | None = None) -> str:
    if env is None and len(arguments) == 3 and arguments[0:2] == ("build", "--stdout"):
        return compiled_template(arguments[2], bicep)
    result = subprocess.run(  # noqa: S603
        [bicep, *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _compiled_resources(value: object) -> list[dict[str, object]]:
    found: list[dict[str, object]] = []
    if isinstance(value, dict):
        if isinstance(value.get("type"), str):
            found.append(value)
        for child in value.values():
            found.extend(_compiled_resources(child))
    elif isinstance(value, list):
        for child in value:
            found.extend(_compiled_resources(child))
    return found


def test_container_apps_subnet_admits_api_management_at_the_edge_proxy(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/network.bicep")))
    variables = template["variables"]
    rules_by_subnet = dict(zip(variables["subnetNames"], variables["securityRules"], strict=True))
    rules = {rule["name"]: rule["properties"] for rule in rules_by_subnet["container-apps"]}
    # The internal load balancer forwards HTTPS to the edge proxy on port 31443, and the
    # security group evaluates the backend port; plain HTTP from API Management is not needed.
    https = rules["allow-apim-https"]
    assert https["destinationPortRanges"] == ["443", "31443"]
    assert "destinationPortRange" not in https
    assert "apiManagementSubnetPrefix" in https["sourceAddressPrefix"]
    assert https["access"] == "Allow"
    assert https["protocol"] == "Tcp"
    assert "allow-apim-http" not in rules
    assert rules["deny-virtual-network"]["access"] == "Deny"
    assert https["priority"] < rules["deny-virtual-network"]["priority"]


def test_template_declares_required_parameters_and_outputs(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    parameters = json.loads(
        json.loads(build(bicep, "build-params", "--stdout", str(CLOUD / "test.bicepparam")))[
            "parametersJson"
        ]
    )["parameters"]
    assert parameters["deploymentEnvironment"]["value"] == "tier-a"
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
        "telemetryDataCollectionRuleId",
        "telemetryCollectorImage",
        "telemetryTracesEndpoint",
        "telemetryLogsEndpoint",
        "telemetryMetricsEndpoint",
        "deploymentEnvironment",
        "keyVaultId",
        "resolverInboundIp",
        "privateDnsZoneIds",
        "logAnalyticsWorkspaceId",
        "sqlSkuName",
        "sqlAutoPauseDelayMinutes",
        "zoneRedundant",
        "deployPartnerPath",
        "partnerGatewayDnsLabel",
        "partnerGatewayCertificate",
        "partnerClientCa",
        "partnerClientThumbprints",
        "partnerIssuerKey",
        "partnerTokenIssuer",
        "partnerTokenAudience",
        "apiManagementPublisherEmail",
        "apiManagementPublisherName",
        "apiManagementPublicNetworkAccess",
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
        "partnerGatewayHost",
        "apiManagementName",
        "apiManagementGatewayHost",
    }
    assert expected_outputs <= set(template["outputs"])
    assert not any("secret" in name.lower() for name in template["outputs"])
    assert all(
        not output.get("metadata", {}).get("secret", False)
        for output in template["outputs"].values()
    )


def test_site_probe_job_uses_workflow_host_image_without_extra_access(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(APPS)))
    probe = next(
        resource
        for resource in _compiled_resources(template)
        if resource.get("type") == "Microsoft.App/jobs"
        and "site-probe" in json.dumps(resource.get("name"))
    )
    assert probe["condition"] == "[not(empty(parameters('images')))]"
    assert probe["identity"]["type"] == "UserAssigned"
    assert len(probe["identity"]["userAssignedIdentities"]) == 1
    properties = probe["properties"]
    configuration = properties["configuration"]
    assert configuration["triggerType"] == "Manual"
    assert configuration["replicaTimeout"] == 300
    assert configuration["replicaRetryLimit"] == 0
    assert configuration["manualTriggerConfig"] == {
        "replicaCompletionCount": 1,
        "parallelism": 1,
    }
    assert configuration["registries"][0]["identity"] == ("[variables('workflowHostIdentityId')]")
    assert configuration["secrets"] == []
    container = properties["template"]["containers"][0]
    assert container["command"] == ["python", "-m", "critical_path.security.reachability"]
    assert container["resources"] == {"cpu": "[json('0.25')]", "memory": "0.5Gi"}
    assert container["env"] == [
        {"name": "PROBE_TARGETS", "value": "placeholder.invalid:22"},
        {"name": "PROBE_CONTROL", "value": "placeholder.invalid:1433"},
    ]
    assert properties["template"]["volumes"] == []


def test_partner_path_compiles_with_guarded_gateway_and_api_management_resources(
    bicep: str,
) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    resources = _compiled_resources(template)
    by_type = {}
    for resource in resources:
        by_type.setdefault(resource["type"], []).append(resource)
    assert "Microsoft.Network/applicationGateways" in by_type
    partner_module = (CLOUD / "modules/partner-path.bicep").read_text(encoding="utf-8")
    assert "sku: 'WAF_v2'" in partner_module
    assert "autoscaleMinCapacity: 0" in partner_module
    assert "autoscaleMaxCapacity: 2" in partner_module
    assert "protocol: 'Https'" in partner_module
    assert "name: 'partner-strict-mtls'" in partner_module
    assert "verifyClientCertIssuerDN: true" in partner_module
    assert "headerValue: '{var_client_certificate_fingerprint}'" in partner_module
    assert "path: '/status-0123456789abcdef'" in partner_module
    assert "backendAddresses: [{ fqdn: partnerGatewayHost }]" in partner_module

    waf = by_type["Microsoft.Network/ApplicationGatewayWebApplicationFirewallPolicies"][0]
    assert waf["properties"]["policySettings"]["mode"] == "Prevention"
    assert waf["properties"]["policySettings"]["requestBodyCheck"] is True
    assert waf["properties"]["managedRules"]["managedRuleSets"][0]["ruleSetVersion"] == "2.1"

    assert "sku: 'StandardV2'" in partner_module
    assert "skuCapacity: 1" in partner_module
    assert "virtualNetworkType: 'External'" in partner_module
    assert "publicNetworkAccess: apiManagementPublicNetworkAccess" in partner_module
    assert "Microsoft.Network/privateEndpoints" in by_type
    private_endpoint = next(
        resource
        for resource in by_type["Microsoft.Network/privateEndpoints"]
        if "apim" in json.dumps(resource["name"]).lower()
    )
    assert private_endpoint["properties"]["privateLinkServiceConnections"][0]["properties"][
        "groupIds"
    ] == ["Gateway"]
    dns_zone_groups = [
        resource
        for resource in by_type["Microsoft.Network/privateEndpoints/privateDnsZoneGroups"]
        if "apim" in json.dumps(resource["name"]).lower()
    ]
    zone_names = [
        config["name"]
        for resource in dns_zone_groups
        for config in resource["properties"]["privateDnsZoneConfigs"]
    ]
    assert zone_names == ["privatelink.azure-api.net"]
    assert "Microsoft.ApiManagement/service/namedValues" in by_type
    assert "partner-issuer-jwks" in json.dumps(by_type)
    assert "Microsoft.ApiManagement/service/apis" in by_type
    assert "partner" in json.dumps(by_type["Microsoft.ApiManagement/service/apis"])
    assert "test-issuer" in json.dumps(by_type["Microsoft.ApiManagement/service/apis"])
    assert "Microsoft.ApiManagement/service/products" in by_type
    partner_directory = yaml.safe_load(
        (ROOT / "config/exchange/partners.yaml").read_text(encoding="utf-8")
    )
    partner_module = (CLOUD / "modules/partner-path.bicep").read_text(encoding="utf-8")
    assert "loadYamlContent('../../../config/exchange/partners.yaml')" in partner_module
    assert (
        "var partnerPartitions = [for partner in partnerDirectory.partners: partner.partition]"
        in partner_module
    )
    assert "for partition in partnerPartitions" in partner_module
    assert by_type["Microsoft.ApiManagement/service/products"]
    # APIM refuses approvalRequired on products that require no subscription.
    partner_products = [
        resource
        for resource in by_type["Microsoft.ApiManagement/service/products"]
        if "partner-" in json.dumps(resource["name"])
    ]
    assert partner_products
    assert all("approvalRequired" not in resource["properties"] for resource in partner_products)
    assert "Partner-path credentials are incomplete" in json.dumps(template["variables"])
    assert all(
        application in json.dumps(template["variables"])
        for partner in partner_directory["partners"]
        for application in partner["clientApplications"]
    )

    assert "partner-api-management" in json.dumps(private_endpoint.get("dependsOn", []))
    deployments = {
        resource["name"]: resource
        for resource in by_type["Microsoft.Resources/deployments"]
        if isinstance(resource.get("name"), str)
    }
    gateway_logs = deployments["partner-application-gateway"]["properties"]["parameters"][
        "diagnosticSettings"
    ]["value"]
    assert gateway_logs[0]["logCategoriesAndGroups"] == [
        {"category": "ApplicationGatewayAccessLog"},
        {"category": "ApplicationGatewayFirewallLog"},
    ]
    assert gateway_logs[0]["logAnalyticsDestinationType"] == "Dedicated"
    api_logs = deployments["partner-api-management"]["properties"]["parameters"][
        "diagnosticSettings"
    ]["value"]
    assert api_logs[0]["logCategoriesAndGroups"] == [{"category": "GatewayLogs"}]
    assert api_logs[0]["logAnalyticsDestinationType"] == "Dedicated"
    partner_path_deployment = deployments["cloud-partner-path"]
    assert "logAnalyticsWorkspaceId" in partner_path_deployment["properties"]["parameters"]
    named_values = [
        resource
        for resource in by_type["Microsoft.ApiManagement/service/namedValues"]
        if "partnerServiceName" in json.dumps(resource["name"])
    ]
    assert named_values
    assert all(
        "partner-api-management" in json.dumps(resource.get("dependsOn", []))
        for resource in named_values
    )
    apim_policies = [
        resource
        for resource in by_type["Microsoft.ApiManagement/service/apis/policies"]
        if "partnerServiceName" in json.dumps(resource["name"])
    ]
    assert len(apim_policies) == 2
    assert all(
        "apiManagementNamedValues" in json.dumps(resource.get("dependsOn", []))
        for resource in apim_policies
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


def test_prompt_shields_private_identity_configuration() -> None:
    ai = (CLOUD / "modules/ai.bicep").read_text(encoding="utf-8")
    account = ai.split("module contentSafetyModule", 1)[1].split("\n}\n", 1)[0]
    assert "kind: 'ContentSafety'" in account
    assert "disableLocalAuth: true" in account
    assert "publicNetworkAccess: 'Disabled'" in account
    endpoint = ai.split("resource contentSafetyEndpoint", 1)[1].split("\n}\n", 1)[0]
    assert "privateLinkServiceId: contentSafety.id" in endpoint
    assert "id: privateEndpointSubnetId" in endpoint
    assert "groupIds: ['account']" in endpoint
    dns = ai.split("resource contentSafetyDnsGroup", 1)[1].split("\n}\n", 1)[0]
    assert "parent: contentSafetyEndpoint" in dns
    assert "privateDnsZoneIds['privatelink.cognitiveservices.azure.com']" in dns

    identities = (CLOUD / "modules/identities.bicep").read_text(encoding="utf-8")
    assert "'a97b65f3-24c7-4388-baec-2e87135dc908'" in identities
    role = identities.split("resource workflowSafetyRole", 1)[1].split("\n}\n", 1)[0]
    assert "if (mode == 'cloud-roles')" in role
    assert "scope: contentSafety" in role
    assert "roleDefinitionId: cognitiveUser" in role
    assert "principalId: principals['workflow-host'].principalId" in role

    apps = (CLOUD / "modules/apps.bicep").read_text(encoding="utf-8")
    workflow = apps.split("name: 'workflow-host'", 1)[1].split("\n  }\n", 1)[0]
    assert "{ name: 'SCREENING', value: 'prompt-shields' }" in workflow
    assert "{ name: 'CONTENT_SAFETY_ENDPOINT', value: contentSafetyEndpoint }" in workflow
    assert "{ name: 'SCREENING_CLIENT_ID', value: unitIdentities['workflow-host'].clientId }" in (
        workflow
    )
    assert not re.search(r"name: '[^']*(?:SAFETY|SCREENING)[^']*KEY", apps, re.IGNORECASE)


def test_all_external_modules_are_versioned_and_listed_in_bom() -> None:
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    versions = {entry["source"] for entry in bom["cloudZone"] if entry["source"].startswith("br:")}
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
printf 'CP_KEY_VAULT_ID=%s\\n' "${CP_KEY_VAULT_ID:-}" >> "$AZ_LOG"
printf 'CP_TELEMETRY_DATA_COLLECTION_RULE_ID=%s\\n' \\
  "${CP_TELEMETRY_DATA_COLLECTION_RULE_ID:-}" >> "$AZ_LOG"
printf 'CP_TELEMETRY_COLLECTOR_IMAGE=%s\\n' \\
  "${CP_TELEMETRY_COLLECTOR_IMAGE:-}" >> "$AZ_LOG"
printf 'CP_TELEMETRY_TRACES_ENDPOINT=%s\\n' \\
  "${CP_TELEMETRY_TRACES_ENDPOINT:-}" >> "$AZ_LOG"
printf 'CP_TELEMETRY_LOGS_ENDPOINT=%s\\n' \\
  "${CP_TELEMETRY_LOGS_ENDPOINT:-}" >> "$AZ_LOG"
printf 'CP_TELEMETRY_METRICS_ENDPOINT=%s\\n' \\
  "${CP_TELEMETRY_METRICS_ENDPOINT:-}" >> "$AZ_LOG"
        query=""
name=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then next=$((index + 1)); query="${!next}"; fi
  if [ "${!index}" = "--name" ]; then next=$((index + 1)); name="${!next}"; fi
done
cloud_vnet_id="${AZ_CLOUD_VNET_ID:-}"
if [ -z "$cloud_vnet_id" ]; then
  cloud_vnet_id='/subscriptions/00000000-0000-0000-0000-000000000000'
  cloud_vnet_id+='/resourceGroups/rg-test/providers/Microsoft.Network/virtualNetworks/vnet-cp-cloud'
fi
case "$1 $2 $3" in
  "network application-gateway list")
    printf '%s' '[{"id":"/subscriptions/test/resourceGroups/rg-test/providers/'
    printf '%s' 'Microsoft.Network/applicationGateways/gateway",'
    printf '%s' '"backendAddressPools":[{"backendAddresses":'
    printf '%s\\n' '[{"fqdn":"apim-cp-test.azure-api.net"}]}]}]'
    ;;
  "network application-gateway show-backend-health")
    [ "${AZ_BACKEND_NOTICE:-}" != 1 ] || echo 'Azure CLI notice' >&2
    if [ "${AZ_BACKEND_READ_FAIL:-}" = 1 ]; then
      echo 'ERROR: (AuthorizationFailed) Backend health read refused.' >&2
      exit 1
    fi
    count=0
    [ ! -f "$AZ_BACKEND_COUNT" ] || read -r count < "$AZ_BACKEND_COUNT"
    count=$((count + 1))
    printf '%s\\n' "$count" > "$AZ_BACKEND_COUNT"
    health=Healthy
    if [ "$count" -le "${AZ_BACKEND_UNHEALTHY_COUNT:-0}" ]; then health=Unhealthy; fi
    if [ -n "${AZ_BACKEND_HEALTH:-}" ]; then printf '%s\\n' "$AZ_BACKEND_HEALTH"
    else jq -cn --arg health "$health" '{backendAddressPools:[{
      backendAddressPool:{id:"/backendAddressPools/api-management"},
      backendHttpSettingsCollection:[{servers:[{health:$health}]}]}]}'; fi
    ;;
  "version --output json") printf '%s\\n' '{"azure-cli":"2.70.0"}' ;;
  "stack group --help") printf '%s\\n' 'Azure deployment stack commands' ;;
  "provider list"*)
    python3 - <<'PY'
import json
import os

names = json.loads(os.environ["AZ_PROVIDER_NAMES"])
print(json.dumps([{"namespace": name, "registrationState": "Registered"} for name in names]))
PY
    ;;
  "provider show "*)
    if [[ "$*" == *"--query registrationState"* ]]; then printf '%s\\n' 'Registered'
    else printf '{}\\n'; fi
    ;;
  "group show "*)
    if [ "$query" = "id" ]; then
      printf '%s\\n' '/subscriptions/test/resourceGroups/rg-test'
    elif [[ " $* " == *" -o json "* ]]; then
      printf '%s\\n' '{"id":"/subscriptions/test/resourceGroups/rg-test","tags":{}}'
    else
      printf '{}\\n'
    fi
    ;;
  "rest --method get")
    printf '%s\\n' '{"value":[{"actions":["*"],"notActions":[]}]}'
    ;;
  "rest --method post")
    url=""
    body=""
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--url" ]; then next=$((index + 1)); url="${!next}"; fi
      if [ "${!index}" = "--body" ]; then next=$((index + 1)); body="${!next}"; fi
    done
    if [[ "$url" == *"/providers/Microsoft.App/jobs/"*"/start?api-version="* ]]; then
      [ -z "${AZ_JOB_START_CAPTURE:-}" ] || cp "${body#@}" "$AZ_JOB_START_CAPTURE"
      printf '%s\\n' 'execution-1'
    else
      printf '%s\\n' '{"nameAvailable":true,"isSubdomainAvailable":true}'
    fi
    ;;
  "deployment group what-if")
    if [ -n "${AZ_DEPLOYMENT_WHATIF:-}" ]; then
      printf '%s\\n' "$AZ_DEPLOYMENT_WHATIF"
    else
      cat <<'JSON'
{"changes":[{"changeType":"Create","resourceId":"/subscriptions/test/resourceGroups/rg-test/providers/Microsoft.CognitiveServices/accounts/oai-cp-test"},{"changeType":"Create","resourceId":"/subscriptions/test/resourceGroups/rg-test/providers/Microsoft.ApiManagement/service/apim-cp-test"}]}
JSON
    fi
    ;;
  "stack-whatif group create")
    preview="${AZ_DEPLOYMENT_WHATIF:-}"
    if [ -z "$preview" ]; then
      preview='{"changes":[{"changeType":"Create","resourceId":'
      preview+='"/subscriptions/test/resourceGroups/rg-test/providers/'
      preview+='Microsoft.CognitiveServices/accounts/oai-cp-test"}]}'
    fi
    printf '%s\\n' "$preview" |
      jq '{properties:{changes:{resourceChanges:[.changes[] |
        {changeType:((.changeType | .[0:1] | ascii_downcase) + .changeType[1:]),
         id:.resourceId}]}}}'
    ;;
  "stack-whatif group delete") exit 0 ;;
  "cognitiveservices account show-deleted")
    requested=""
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--name" ]; then next=$((index + 1)); requested="${!next}"; fi
    done
    if jq -e --arg name "$requested" 'any(.[]; .name == $name)' \
      <<<"${AZ_DELETED_AI:-[]}" >/dev/null; then
      jq -c --arg name "$requested" '.[] | select(.name == $name)' <<<"$AZ_DELETED_AI"
    else
      echo "ERROR: (ResourceNotFound) Azure AI account was not found." >&2
      exit 1
    fi
    ;;
  "keyvault show-deleted"| "apim deletedservice show")
    echo "ERROR: (ResourceNotFound) Resource was not found." >&2
    exit 1
    ;;
  "stack group show")
    if [ "$query" = "tags.generation" ]; then printf '%s\\n' "${AZ_CLOUD_GENERATION:-None}"
    elif [ "$query" = "resources[].id" ]; then printf '%s\\n' '[]'
    elif [ "$query" = "provisioningState" ]; then
      if [ "$name" = "cp-platform" ]; then printf '%s\\n' "${AZ_PLATFORM_STATE:-Succeeded}"
      elif [[ "$name" == cp-site-* ]]; then printf '%s\\n' "${AZ_SITE_STATE:-Succeeded}"
      else printf '%s\\n' "${AZ_CLOUD_STATE:-Succeeded}"; fi
    elif [ -z "$query" ]; then
      state="${AZ_CLOUD_STATE:-Succeeded}"
      [[ "$name" == cp-platform ]] && state="${AZ_PLATFORM_STATE:-Succeeded}"
      [[ "$name" == cp-site-* ]] && state="${AZ_SITE_STATE:-Succeeded}"
      jq -cn --arg state "$state" '{properties:{provisioningState:$state,
        deploymentId:"/subscriptions/test/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/deploy-cp-cloud",
        resources:[]},outputs:{cloudVnetName:{value:"vnet-cp-cloud-12345678"}}}'
    elif [ "$query" = "deploymentId" ]; then
      deployment='/subscriptions/test/resourceGroups/rg-test/providers/'
      deployment+='Microsoft.Resources/deployments/deploy-cp-cloud'
      printf '%s\\n' "$deployment"
    elif [ "$query" = "resources" ]; then
      if [ -n "${AZ_CLOUD_STACK_READ_FAIL:-}" ]; then
        echo "Stack resources read refused." >&2
        exit 1
      fi
      printf '%s\\n' "${AZ_CLOUD_STACK_RESOURCES:-[]}"
    elif [ "$query" = "outputs.${AZ_MISSING_OUTPUT:-never}.value" ]; then printf 'null\\n'
    elif [ "$query" = "outputs.openAiAccountName.value" ]; then printf '%s\\n' '"oai-cp-test"'
    elif [ "$query" = "outputs.openAiDeploymentName.value" ]; then printf '%s\\n' '"gpt-5.4-mini"'
    elif [ "$query" = "outputs.platformVnetId.value" ]; then printf '%s\\n' '"<platform-vnet>"'
    elif [ "$query" = "outputs.keyVaultId.value" ]; then
      key_vault_id='"/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test/'
      key_vault_id+='providers/Microsoft.KeyVault/vaults/kv-test"'
      printf '%s\\n' "$key_vault_id"
    elif [ "$query" = "outputs.resolverInboundIp.value" ]; then printf '%s\\n' '"10.40.1.34"'
    elif [ "$query" = "outputs.privateDnsZoneIds.value" ]; then
      printf '%s\\n' '{"privatelink.database.windows.net":"<sql-zone>",'
      printf '%s\\n' '"privatelink.blob.core.windows.net":"<blob-zone>",'
      printf '%s\\n' '"privatelink.openai.azure.com":"<openai-zone>",'
      printf '%s\\n' '"privatelink.cognitiveservices.azure.com":"<safety-zone>",'
      printf '%s\\n' '"privatelink.azure-api.net":"<apim-zone>"}'
    elif [ "$query" = "outputs.logAnalyticsWorkspaceId.value" ]; then printf '%s\\n' '"<workspace>"'
    elif [ "$query" = "outputs.logAnalyticsCustomerId.value" ]; then
      printf '%s\\n' '"<workspace-id>"'
    elif [ "$query" = "outputs.serviceBusHost.value" ]; then
      printf '%s\\n' "\\"${AZ_SERVICE_BUS_HOST:-sb.example.test}\\""
    elif [ "$query" = "outputs.queueIds.value" ]; then printf '%s\\n' '{"l2c-example":"<queue>"}'
    elif [ "$query" = "outputs.cloudVnetId.value" ]; then
      jq -cn --arg value "$cloud_vnet_id" '$value'
    elif [ "$query" = "outputs.sqlServerFqdn.value" ]; then
      printf '%s\\n' '"sql-cp-test.database.windows.net"'
    elif [ "$query" = "outputs.registryId.value" ]; then printf '%s\\n' '"<registry>"'
    elif [ "$query" = "outputs.registryLoginServer.value" ]; then
      printf '%s\\n' '"registry.example.test"'
    elif [ "$query" = "outputs.telemetryDataCollectionRuleId.value" ]; then
      data_collection_rule_id='"/subscriptions/test/'
      data_collection_rule_id+='resourceGroups/rg-platform/'
      data_collection_rule_id+='providers/Microsoft.Insights/dataCollectionRules/dcr-platform"'
      printf '%s\\n' "$data_collection_rule_id"
    elif [ "$query" = "outputs.telemetryTracesEndpoint.value" ]; then
      printf '%s\\n' '"https://telemetry.example.test/traces"'
    elif [ "$query" = "outputs.telemetryLogsEndpoint.value" ]; then
      printf '%s\\n' '"https://telemetry.example.test/logs"'
    elif [ "$query" = "outputs.telemetryMetricsEndpoint.value" ]; then
      printf '%s\\n' '"https://telemetry.example.test/metrics"'
    elif [ "$query" = "outputs.apiManagementName.value" ]; then
      if [ -n "${AZ_EXISTING_APIM:-}" ] || [ -f "$AZ_STACK_UPDATES" ]; then
        printf '%s\\n' '"apim-cp-test"'
      else printf 'null\\n'; fi
    elif [ "$query" = "outputs.partnerGatewayHost.value" ]; then
      printf '%s\\n' '"cpg123abcpartner.swedencentral.cloudapp.azure.com"'
    elif [ "$query" = "outputs.apiManagementGatewayHost.value" ]; then
      printf '%s\\n' '"apim-cp-test.azure-api.net"'
    elif [ "$query" = "outputs.appsEnvironmentDefaultDomain.value" ]; then
      printf '%s\\n' '"environment.test"'
    else printf '%s\\n' '{"outputs":{"cloudVnetName":{"value":"vnet-cp-cloud-12345678"}}}'; fi
    ;;
  "stack group create")
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--parameters" ]; then
        next=$((index + 1))
        parameter_argument="${!next}"
        parameter_file="${parameter_argument#@}"
        cp "$parameter_file" "$AZ_PARAMETER_CAPTURE"
        count=0
        [ ! -f "$AZ_STACK_UPDATES" ] || read -r count <"$AZ_STACK_UPDATES"
        count=$((count + 1))
        printf '%s\\n' "$count" >"$AZ_STACK_UPDATES"
        cp "$parameter_file" "$AZ_PARAMETER_CAPTURE.$count"
      fi
    done
    exit 0
    ;;
  "rest --method put")
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--url" ]; then next=$((index + 1)); url="${!next}"; fi
      if [ "${!index}" = "--body" ]; then next=$((index + 1)); body="${!next}"; fi
    done
    count=0
    [ ! -f "$AZ_SECRET_COUNT" ] || read -r count <"$AZ_SECRET_COUNT"
    count=$((count + 1))
    printf '%s\\n' "$count" >"$AZ_SECRET_COUNT"
    cp "${body#@}" "$AZ_SECRET_CAPTURE_DIR/secret-$count.json"
    stat -c '%a' "${body#@}" >>"$AZ_FILE_MODE_CAPTURE"
    dirname "${body#@}" >"$AZ_TEMP_DIR_CAPTURE"
    secret="${url%%\\?*}"; secret="${secret##*/}"
    if [ "$secret" = "${AZ_FAIL_WRITE_NAME:-}" ]; then
      echo "ERROR: (Forbidden) Secret write refused." >&2
      exit 1
    fi
    if [ "$secret" = partner-gateway-tls ]; then
      printf '%s\\n' '{"properties":{"secretUriWithVersion":"https://kv-test.vault.azure.net/secrets/partner-gateway-tls/version-1","attributes":{"exp":1798848000}}}'
    else
      printf '%s\\n' '{"properties":{"attributes":{"exp":1798848000}}}'
    fi
    ;;
  "apim show "*)
    printf '%s\\n' "${AZ_APIM_PUBLIC_NETWORK_ACCESS:-Disabled}"
    ;;
  "stack group delete") exit 0 ;;
  "stack group list") printf '%s\\n' "${AZ_SITE_STACKS:-[]}" ;;
  "network vnet list")
    printf '%s\\n' "${AZ_VNETS:-[]}"
    ;;
  "network vnet peering list")
    printf '%s\\n' "${AZ_VNET_PEERINGS:-[]}"
    ;;
  "network vnet show")
    if [ "${AZ_REMOTE_VNET_MISSING:-}" = 1 ]; then
      echo "ERROR: (ResourceNotFound) Virtual network was not found." >&2
      exit 1
    fi
    printf '{}\\n'
    ;;
  "role assignment list")
    if [[ " $* " == *" --scope "* && " $* " == *" -o json "* ]]; then
      printf '%s\\n' "${AZ_GROUP_ASSIGNMENTS:-[]}"
    fi
    ;;
  resource\\ list\\ *)
    if [[ " $* " == *" --tag "* && " $* " == *" --resource-group "* ]]; then
      echo "ERROR: you cannot use '--tag' with '--resource-group'" >&2
      exit 1
    fi
    if [[ " $* " == *" --tag run="* ]]; then
      printf '%s\\n' "${AZ_SITE_RUN_RESOURCES:-[]}"
    elif [ "${AZ_RESOURCE_LIST_EMPTY_AFTER_FIRST:-}" = "1" ]; then
      count=0
      [ ! -f "$AZ_RESOURCE_LIST_COUNT" ] || read -r count <"$AZ_RESOURCE_LIST_COUNT"
      count=$((count + 1))
      printf '%s\\n' "$count" >"$AZ_RESOURCE_LIST_COUNT"
      if (( count > 1 )); then printf '[]\\n'
      else printf '%s\\n' "${AZ_REMAINING_RESOURCES:-[]}"; fi
    else
      printf '%s\\n' "${AZ_REMAINING_RESOURCES:-[]}"
    fi
    ;;
  "vm show "*)
    printf '%s\\n' '["nic-site"]'
    ;;
  "network nic show")
    printf '%s\\n' '["10.44.0.4"]'
    ;;
  "network vnet peering")
    if [ "$4" = list ]; then
      printf '%s\\n' "${AZ_VNET_PEERINGS:-[]}"
    else
      jq -cn --arg state "${AZ_SITE_PEERING_STATE:-Connected}" \
        --arg remote "$cloud_vnet_id" \
        '[{peeringState:$state,remoteVirtualNetwork:{id:$remote}}]'
    fi
    ;;
  "network vnet subnet")
    if [ "$query" = "addressPrefix || addressPrefixes[0]" ]; then
      printf '%s\\n' '10.41.1.64/26'
    else
      printf '{}\\n'
    fi
    ;;
  "network private-dns record-set")
    printf '%s\\n' "${AZ_DNS_RECORDS:-[]}"
    ;;
  "containerapp job show")
    probe_query="{id: id, container: properties.template.containers"
    probe_query+="[?name=='site-probe'] | [0]}"
    if [ "$query" = 'properties.template.containers[0].image' ]; then
      printf '%s\\n' "${AZ_PROVISIONING_IMAGE:-registry.example.test/provision:current}"
    elif [ "$query" = "$probe_query" ]; then
      if [ -n "${AZ_SITE_PROBE_DEFINITION:-}" ]; then
        printf '%s\\n' "$AZ_SITE_PROBE_DEFINITION"
      else
        job_id='/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-test'
        job_id+='/providers/Microsoft.App/jobs/cp-site-probe'
        jq -cn --arg id "$job_id" '{id:$id,container:{name:"site-probe",
          image:"registry.example.test/workflow-host:release",
          command:["python","-m","critical_path.security.reachability"],
          resources:{cpu:0.25,memory:"0.5Gi",ephemeralStorage:"1Gi"},
          env:[{name:"PROBE_TARGETS",value:"placeholder.invalid:22"},
            {name:"PROBE_CONTROL",value:"placeholder.invalid:1433"}]}}'
      fi
    else
      printf '%s\\n' '{}'
    fi
    ;;
  "containerapp job start") printf '%s\\n' 'execution-1' ;;
  "containerapp job execution")
    if [ "$4" = list ]; then
      printf '%s\\n' "${AZ_EXECUTION_LIST:-[]}"
    else
      status="${AZ_EXECUTION_STATUS:-Succeeded}"
      if [ -n "${AZ_EXECUTION_SEQUENCE:-}" ]; then
        IFS=, read -r -a statuses <<<"$AZ_EXECUTION_SEQUENCE"
        count=0
        [ ! -f "$AZ_EXECUTION_COUNT" ] || read -r count <"$AZ_EXECUTION_COUNT"
        index=$count
        (( index < ${#statuses[@]} )) || index=$((${#statuses[@]} - 1))
        status="${statuses[index]}"
        printf '%s\\n' "$((count + 1))" >"$AZ_EXECUTION_COUNT"
      fi
      if [ "$query" = "properties.status" ]; then
        printf '%s\\n' "$status"
      else
        jq -cn --arg status "$status" '{properties:{status:$status,
          startTime:"2026-12-22T00:00:00Z",endTime:""}}'
      fi
    fi
    ;;
  "account get-access-token") printf '%s\\n' "${AZ_TOKEN_VALUE:-test-token-canary}" ;;
  "cognitiveservices account deployment")
    printf '%s\\n' '{"modelName":"gpt-5.4-mini","modelVersion":"2026-03-17",'
    printf '%s\\n' '"provisioningState":"Succeeded"}'
    ;;
  "containerapp job logs")
    printf '%s\\n' 'failed:provisioning step=connection error=RuntimeError'
    ;;
  "containerapp show "*)
    if [ "$query" = "properties.template.containers" ]; then
      if [ "${AZ_APP_THROTTLE_ONCE:-}" = "$name" ] &&
        [ ! -f "$AZ_APP_THROTTLE_STATE" ]; then
        : >"$AZ_APP_THROTTLE_STATE"
        echo "ERROR: (TooManyRequests) Request was throttled." >&2
        exit 1
      fi
      if [ "${AZ_APP_IMAGE_FAIL:-}" = "$name" ]; then
        echo "Container app read failed." >&2
        exit 1
      fi
      unit="${name#cp-}"
      digest='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
      repository="$unit"
      [ "$unit" != telemetry-collector ] || repository='thirdparty/opentelemetry-collector-contrib'
      jq -cn --arg unit "$unit" --arg image "registry.example.test/$repository@sha256:$digest" \\
        '[{name:$unit,image:$image}]'
    else printf '%s\\n' 'revision-1'; fi
    ;;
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
from pathlib import Path

if sys.argv[1:] == ["--version"]:
    print("Bicep CLI version 0.30.0")
    raise SystemExit(0)
if sys.argv[1:3] == ["build", "--stdout"]:
    print(json.dumps({"resources": [
        {"type": "Microsoft.CognitiveServices/accounts", "apiVersion": "1"}
    ]}))
    raise SystemExit(0)
if (sys.argv[1] == "build-params"
        and sys.argv[2].endswith("/infra/cloud-zone/test.bicepparam")
        and sys.argv[3] in ("--stdout", "--outfile")):
    parameters = {"parameters": {"namePrefix": {"value": os.environ.get("TEST_NAME_PREFIX", "cp")}}}
    if sys.argv[3] == "--outfile":
        Path(sys.argv[4]).write_text(json.dumps(parameters))
    else:
        print(json.dumps({"parametersJson": json.dumps(parameters)}))
    raise SystemExit(0)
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
    "telemetryDataCollectionRuleId": os.environ["CP_TELEMETRY_DATA_COLLECTION_RULE_ID"],
    "telemetryCollectorImage": os.environ["CP_TELEMETRY_COLLECTOR_IMAGE"],
    "telemetryTracesEndpoint": os.environ["CP_TELEMETRY_TRACES_ENDPOINT"],
    "telemetryLogsEndpoint": os.environ["CP_TELEMETRY_LOGS_ENDPOINT"],
    "telemetryMetricsEndpoint": os.environ["CP_TELEMETRY_METRICS_ENDPOINT"],
    "deploymentEnvironment": "tier-a",
    "images": json.loads(os.environ["CP_CLOUD_IMAGES"]),
    "workerImages": json.loads(os.environ["CP_WORKER_IMAGES"]),
    "deployApps": json.loads(os.environ["CP_DEPLOY_APPS"]),
    "keyVaultId": os.environ["CP_KEY_VAULT_ID"],
    "deployPartnerPath": True,
    "partnerGatewayDnsLabel": os.environ["CP_PARTNER_GATEWAY_DNS_LABEL"],
    "partnerGatewayCertificate": os.environ["CP_PARTNER_GATEWAY_CERTIFICATE"],
    "partnerClientCa": os.environ["CP_PARTNER_CLIENT_CA"],
    "partnerClientThumbprints": json.loads(os.environ["CP_PARTNER_CLIENT_THUMBPRINTS"]),
    "partnerIssuerKey": json.loads(os.environ["CP_PARTNER_ISSUER_KEY"]),
    "partnerTokenIssuer": os.environ["CP_PARTNER_TOKEN_ISSUER"],
    "partnerTokenAudience": os.environ["CP_PARTNER_TOKEN_AUDIENCE"],
    "apiManagementPublisherEmail": "operations@example.org",
    "apiManagementPublisherName": "Agents on the critical path test",
    "apiManagementPublicNetworkAccess": os.environ["CP_APIM_PUBLIC_NETWORK_ACCESS"],
}
parameters = {"parameters": {key: {"value": value} for key, value in values.items()}}
print(json.dumps({"parametersJson": json.dumps(parameters), "templateSpecId": None}))
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    curl = tmp_path / "curl"
    curl.write_text(
        """#!/usr/bin/env python3
import base64
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

args = sys.argv[1:]
with open(os.environ["CURL_ARGUMENT_CAPTURE"], "a", encoding="utf-8") as capture:
    json.dump(args, capture)
    capture.write("\\n")
ca_file = args[args.index("--cacert") + 1] if "--cacert" in args else ""
if ca_file:
    ca_valid = os.path.isfile(ca_file)
    with open(os.environ["CURL_CA_VALIDATION_CAPTURE"], "a", encoding="utf-8") as capture:
        capture.write(f"{ca_valid}\\n")
    if not ca_valid:
        print("000")
        raise SystemExit(77)
url = args[-1]
fail = os.environ.get("CURL_FAIL", "")
output = args[args.index("--output") + 1] if "--output" in args else None
has_certificate = "--cert" in args
certificate = args[args.index("--cert") + 1] if has_certificate else ""
header_argument = next(
    (args[index + 1] for index, arg in enumerate(args[:-1]) if arg == "--header"), ""
)
extra_partner_header = next(
    (
        args[index + 1].split(":", 1)[1].strip()
        for index, arg in enumerate(args[:-1])
        if arg == "--header" and args[index + 1].startswith("X-Partner-Id:")
    ),
    "",
)
body_argument = next(
    (args[index + 1] for index, arg in enumerate(args[:-1]) if arg == "--data-binary"), ""
)
body = {}
if body_argument.startswith("@"):
    with open(body_argument[1:], encoding="utf-8") as body_file:
        body = json.load(body_file)
with open(os.environ["CURL_PARTNER_REQUEST_CAPTURE"], "a", encoding="utf-8") as capture:
    json.dump({"body": body, "partnerHeader": extra_partner_header}, capture)
    capture.write("\\n")
authorization = ""
if header_argument.startswith("@"):
    with open(header_argument[1:], encoding="utf-8") as header_file:
        authorization = header_file.read().strip()
    mode = os.stat(header_argument[1:]).st_mode & 0o777
    with open(os.environ["CURL_HEADER_MODE_CAPTURE"], "a", encoding="utf-8") as capture:
        capture.write(f"{mode:o}\\n")
unknown_client = False
if authorization:
    token = authorization.rsplit(" ", 1)[-1]
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    claims = json.loads(base64.urlsafe_b64decode(payload))
    unknown_client = claims.get("azp") == "00000000-0000-4000-8000-000000000000"

screening_response = False
if has_certificate and not authorization:
    if os.environ.get("CURL_READINESS_NOTICE"):
        print("curl notice", file=sys.stderr)
    counter_path = Path(os.environ["CURL_READINESS_COUNT"])
    count = int(counter_path.read_text()) if counter_path.exists() else 0
    counter_path.write_text(str(count + 1))
    with open(os.environ["CURL_PARTNER_CONTRACT"], encoding="utf-8") as contract_file:
        paths = yaml.safe_load(contract_file)["paths"]
    method = (
        args[args.index("--request") + 1].lower() if "--request" in args
        else args[args.index("-X") + 1].lower() if "-X" in args
        else "head" if "--head" in args or "-I" in args
        else "post" if "--data-binary" in args else "get"
    )
    path = urlsplit(url).path
    matched = any(
        re.fullmatch(
            "".join(
                "[^/]+" if part.startswith("{") and part.endswith("}") else re.escape(part)
                for part in re.split(r"(\\{[^{}]+\\})", template)
            ),
            path,
        ) and method in operations
        for template, operations in paths.items()
    )
    status = 404 if not matched else (
        502 if count < int(os.environ.get("CURL_READINESS_502_COUNT", "0")) else 401
    )
    if matched:
        status = int(os.environ.get("CURL_READINESS_STATUS", status))
    if output and status == 401:
        with open(output, "w", encoding="utf-8") as response:
            json.dump({"statusCode": 401}, response)
    if output and status == 404:
        with open(output, "w", encoding="utf-8") as response:
            response.write(os.environ.get("CURL_READINESS_404_BODY", "not found"))
elif f"://{os.environ.get('TEST_NAME_PREFIX', 'cp')}-partner-exchange." in url:
    status = 200 if fail == "direct partner-exchange" else 7
elif "azure-api.net" in url:
    status = 200 if fail == "direct API Management" else 403
elif not has_certificate:
    status = 200 if fail == "no client certificate" else 400
elif "wrong-client" in certificate:
    status = 200 if fail == "wrong certificate" else 400
elif unknown_client:
    status = 200 if fail == "token of another partner" else 403
elif fail == "partner call":
    status = 500
elif fail == "partner in body" and "partner" in body:
    status = 500
elif fail == "partner in header" and extra_partner_header:
    status = 500
elif fail == "partner in body status" and url.endswith("/msg-01ARZ3NDEKTSV4RRFFQ69G5FAV"):
    status = 500
elif fail == "partner in header status" and url.endswith("/msg-01ARZ3NDEKTSV4RRFFQ69G5FAV"):
    status = 500
elif body_argument.endswith("/screening-injected.json") and os.environ.get(
    "CURL_SCREENING_GATEWAY_REFUSAL"
):
    status = 403
    screening_response = True
    with open(output, "w", encoding="utf-8") as response:
        response.write("<html>Microsoft-Azure-Application-Gateway private body</html>")
elif body_argument.endswith(("/screening-sample.json", "/screening-injected.json")):
    status = 202
    screening_response = True
    message_id = "injected-message-id" if "injected" in body_argument else "benign-message-id"
    with open(output, "w", encoding="utf-8") as response:
        json.dump({"messageId": message_id}, response)
elif url.endswith(("/injected-message-id", "/benign-message-id")):
    status = 200
    screening_response = True
    injected = url.endswith("/injected-message-id")
    value = os.environ.get("CURL_SCREENING_INJECTED_STATUS" if injected
                           else "CURL_SCREENING_BENIGN_STATUS",
                           "held" if injected else "received")
    if injected and os.environ.get("CURL_SCREENING_FIRST_RECEIVED"):
        with open(os.environ["CURL_ARGUMENT_CAPTURE"], encoding="utf-8") as capture:
            count = sum("/injected-message-id" in line for line in capture)
        if count == 1:
            value = "received"
    with open(output, "w", encoding="utf-8") as response:
        json.dump({"messageId": "private-message-id", "status": value}, response)
elif url.endswith("/partner/v1/messages"):
    status = int(
        os.environ.get(
            "CURL_PARTNER_BODY_STATUS" if "partner" in body else "CURL_PARTNER_HEADER_STATUS"
            if extra_partner_header
            else "CURL_PARTNER_STATUS",
            "202",
        )
    )
    if output:
        if status == 202:
            with open(output, "w", encoding="utf-8") as response:
                json.dump({"messageId": "msg-01ARZ3NDEKTSV4RRFFQ69G5FAV"}, response)
else:
    status = 200

if screening_response:
    pass
elif output == "/dev/null":
    pass
elif output and status in (202, 401, 404):
    pass
elif output:
    open(output, "w", encoding="utf-8").close()
if status == 7:
    raise SystemExit(7)
print(status)
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log),
        "AZ_PARAMETER_CAPTURE": str(tmp_path / "parameters.json"),
        "AZ_STACK_UPDATES": str(tmp_path / "stack-updates"),
        "AZ_RESOURCE_LIST_COUNT": str(tmp_path / "resource-list-count"),
        "AZ_SECRET_COUNT": str(tmp_path / "secret-count"),
        "AZ_SECRET_CAPTURE_DIR": str(tmp_path),
        "AZ_EXECUTION_COUNT": str(tmp_path / "execution-count"),
        "AZ_APP_THROTTLE_STATE": str(tmp_path / "app-throttle-state"),
        "AZ_BACKEND_COUNT": str(tmp_path / "backend-count"),
        "AZ_FILE_MODE_CAPTURE": str(tmp_path / "secret-file-modes"),
        "AZ_TEMP_DIR_CAPTURE": str(tmp_path / "temporary-directory"),
        "CURL_ARGUMENT_CAPTURE": str(tmp_path / "curl-arguments"),
        "CURL_CA_VALIDATION_CAPTURE": str(tmp_path / "curl-ca-validation"),
        "AZ_SITE_RUN_RESOURCES": (
            '[{"id":"/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/'
            'rg-test/providers/Microsoft.Compute/virtualMachines/vm-cp-site-r123abc-0",'
            '"name":"vm-cp-site-r123abc-0","type":"Microsoft.Compute/virtualMachines",'
            '"tags":{"run":"r123abc"}},'
            '{"id":"/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/'
            'rg-test/providers/Microsoft.Network/virtualNetworks/vnet-cp-site-r123abc",'
            '"name":"vnet-cp-site-r123abc","type":"Microsoft.Network/virtualNetworks",'
            '"tags":{"run":"r123abc"}}]'
        ),
        "CURL_PARTNER_REQUEST_CAPTURE": str(tmp_path / "curl-partner-requests"),
        "CURL_PARTNER_CONTRACT": str(ROOT / "contracts/api/partner-api.openapi.yaml"),
        "CURL_READINESS_COUNT": str(tmp_path / "curl-readiness-count"),
        "CURL_HEADER_MODE_CAPTURE": str(tmp_path / "curl-header-modes"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZ_PROVIDER_NAMES": json.dumps(provider_names()),
        "PATH": f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}",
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
    assert "Run ./deploy.sh platform-up first" in result.stdout
    assert "unbound variable" not in result.stdout + result.stderr
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_cloud_zone_up_stops_when_gateway_secret_write_fails(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_FAIL_WRITE_NAME"] = "partner-gateway-tls"
    result = run_command(UP, env)
    assert result.returncode == 1
    assert "partner-gateway-tls" in result.stdout
    assert "Secret write refused" in result.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_cloud_zone_up_preserves_stall_exit_status_and_result(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _log = fake_az
    env.update(
        {
            "AZ_CLOUD_STATE": "Deploying",
            "CP_STALL_SECONDS": "1",
            "CP_WAIT_INTERVAL": "0",
            "CP_PROGRESS_SECONDS": "1",
        }
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/cloud-zone-up.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=10,
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "stalled" in result.stdout
    assert "Failed resource:" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("records", "expected"),
    [
        ('[{"name":"sql","arecords":[{"ipv4Address":"10.41.1.65"}]}]', "| sql | yes |"),
        (
            '[{"name":"sql","properties":{"aRecords":[{"ipv4Address":"10.41.1.65"}]}}]',
            "| sql | yes |",
        ),
        ('[{"name":"sql","aRecords":[{"ipv4Address":"10.40.9.4"}]}]', "| sql | no |"),
        ('[{"name":"sql"}]', "| sql | no address |"),
    ],
)
def test_cloud_zone_up_reports_private_endpoint_records(
    fake_az: tuple[dict[str, str], Path], records: str, expected: str
) -> None:
    env, _log = fake_az
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_GENERATION"] = "g123abc"
    env["AZ_DNS_RECORDS"] = records
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"| privatelink.database.windows.net {expected}" in result.stdout


def test_cloud_zone_up_reuses_generation_and_passes_stack_protections(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    # Azure returns the provisioning state of a deployment stack in lower case.
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_GENERATION"] = "g123abc"
    env["AZ_DNS_RECORDS"] = '[{"name":"sql","aRecords":[{"ipv4Address":"10.41.1.65"}]}]'
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| privatelink.database.windows.net | sql | yes |" in result.stdout
    assert "Generation: g123abc" in result.stdout
    assert result.stdout.count("written (") == 3
    assert "API Management public network access" in result.stdout
    assert "Disabled" in result.stdout
    log_text = log.read_text(encoding="utf-8")
    assert "CP_PLATFORM_VNET_ID=<platform-vnet>" in log_text
    assert "CP_RESOLVER_INBOUND_IP=10.40.1.34" in log_text
    assert 'CP_PRIVATE_DNS_ZONE_IDS={"privatelink.database.windows.net"' in log_text
    assert "CP_LOG_ANALYTICS_WORKSPACE_ID=<workspace>" in log_text
    assert "CP_KEY_VAULT_ID=/subscriptions/" in log_text
    assert log_text.count("stack group create") == 2
    compiled_parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert compiled_parameters["parameters"]["generation"]["value"] == "g123abc"
    assert compiled_parameters["parameters"]["platformVnetId"]["value"] == "<platform-vnet>"
    assert compiled_parameters["parameters"]["resolverInboundIp"]["value"] == "10.40.1.34"
    assert (
        compiled_parameters["parameters"]["apiManagementPublicNetworkAccess"]["value"] == "Disabled"
    )
    assert (
        compiled_parameters["parameters"]["partnerGatewayDnsLabel"]["value"] == "cpg123abcpartner"
    )
    assert (
        compiled_parameters["parameters"]["partnerGatewayCertificate"]["value"]
        == "https://kv-test.vault.azure.net/secrets/partner-gateway-tls/version-1"
    )
    assert Path(env["AZ_PARAMETER_CAPTURE"] + ".1").exists()
    initial_parameters = json.loads(
        Path(env["AZ_PARAMETER_CAPTURE"] + ".1").read_text(encoding="utf-8")
    )
    assert (
        initial_parameters["parameters"]["apiManagementPublicNetworkAccess"]["value"] == "Enabled"
    )
    temporary_directory = Path(Path(env["AZ_TEMP_DIR_CAPTURE"]).read_text(encoding="utf-8").strip())
    assert not temporary_directory.exists()
    assert "--parameters @" in log_text
    assert ".bicepparam" not in log_text
    args = log_text
    assert "denyWriteAndDelete" in args
    assert "deleteAll" in args
    assert all(action in args for action in EXCLUDED_ACTIONS)
    preview = next(
        line for line in log_text.splitlines() if line.startswith("stack-whatif group create")
    )
    assert "--deny-settings-mode denyWriteAndDelete" in preview
    assert "--action-on-unmanage deleteAll" in preview
    assert all(action in preview for action in EXCLUDED_ACTIONS)
    assert "<platform-vnet>" not in result.stdout
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, flags=re.IGNORECASE)


def test_cloud_zone_up_with_existing_apim_uses_one_disabled_update(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_EXISTING_APIM"] = "apim-cp-test"
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert commands.count("stack group create") == 1
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert parameters["parameters"]["apiManagementPublicNetworkAccess"]["value"] == "Disabled"


def test_cloud_zone_up_refuses_soft_deleted_computed_openai_name(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_DELETED_AI"] = json.dumps([{"name": "oai-cp-test", "location": "swedencentral"}])
    result = run_command(UP, env)
    assert result.returncode == 1
    assert "Computed Azure AI account name oai-cp-test is soft-deleted" in result.stdout
    calls = log.read_text(encoding="utf-8").splitlines()
    assert not any(call.startswith("stack group create") for call in calls)


def test_cloud_zone_up_refuses_apim_public_network_access(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_APIM_PUBLIC_NETWORK_ACCESS"] = "Enabled"
    result = run_command(UP, env)
    assert result.returncode == 1
    assert "public network access is not disabled" in result.stdout


def test_cloud_zone_up_generates_a_valid_generation_when_missing(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    result = run_command(UP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    match = re.search(r"Generation: (g[0-9a-f]{6})", result.stdout)
    assert match
    generation = match.group(1)
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert parameters["parameters"]["generation"]["value"] == generation
    # A new stack carries the generation of its template, so that the next run reuses it.
    creates = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("stack group create")
    ]
    assert creates
    assert all(f"generation={generation}" in line for line in creates)


@pytest.mark.parametrize("name", ["cp-site-r1a2b3c", "cp-tierb-r123abc", "cp-tierb-site-r123abc"])
def test_cloud_zone_down_refuses_site_stack(
    fake_az: tuple[dict[str, str], Path], name: str
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps([{"name": name}])
    result = run_command(DOWN, env)
    assert result.returncode == 1
    assert "Run ./deploy.sh sweep --all first" in result.stdout
    assert name in result.stdout
    assert "./deploy.sh tier-b-down <run>" in result.stdout
    assert "stack group delete" not in log.read_text(encoding="utf-8")


def test_cloud_zone_down_deletes_and_detects_remaining_resources(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    result = run_command(DOWN, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "deleteAll" in log.read_text(encoding="utf-8")


def test_cloud_zone_down_ignores_automatic_smart_detection_for_live_platform(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    base = "/subscriptions/test/resourceGroups/rg-test/providers"
    component = f"{base}/Microsoft.Insights/components/appi-cp-abc12345"
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "id": f"{base}/Microsoft.Resources/deploymentStacks/cp-platform",
                "name": "cp-platform",
                "resources": [{"id": component}],
            }
        ]
    )
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {
                "id": component,
                "name": "appi-cp-abc12345",
                "type": "Microsoft.Insights/components",
            },
            {
                "id": (
                    f"{base}/Microsoft.Insights/actionGroups/Application Insights Smart Detection"
                ),
                "name": "Application Insights Smart Detection",
                "type": "Microsoft.Insights/actionGroups",
            },
            {
                "id": (
                    f"{base}/Microsoft.AlertsManagement/smartDetectorAlertRules/"
                    "Failure Anomalies - appi-cp-abc12345"
                ),
                "name": "Failure Anomalies - appi-cp-abc12345",
                "type": "Microsoft.AlertsManagement/smartDetectorAlertRules",
            },
        ]
    )
    env["AZ_VNETS"] = json.dumps([{"name": "vnet-platform"}])
    env["AZ_VNET_PEERINGS"] = "[]"
    result = run_command(DOWN, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Soft-deleted Azure AI services accounts" in result.stdout
    assert "Unmanaged resource:" not in result.stdout
    assert "Virtual network peering:" not in result.stdout


def test_cloud_zone_down_reports_untagged_leftover_after_soft_delete_section(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {
                "id": (
                    "/subscriptions/test/resourceGroups/rg-test/providers/Example/resource/orphan"
                ),
                "name": "orphan",
                "type": "Example/resource",
                "tags": None,
            }
        ]
    )
    result = run_command(DOWN, env)
    assert result.returncode == 1
    assert "Soft-deleted Azure AI services accounts" in result.stdout
    assert "Unmanaged resource: Example/resource orphan" in result.stdout


@pytest.mark.parametrize(
    ("peer_state", "remote_missing", "message"),
    [
        ("Disconnected", False, "Disconnected virtual network peering"),
        ("Connected", True, "Virtual network peering has a missing remote network"),
    ],
)
def test_cloud_zone_down_reports_broken_platform_peering(
    fake_az: tuple[dict[str, str], Path],
    peer_state: str,
    remote_missing: bool,
    message: str,
) -> None:
    env, _ = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "id": "/platform/stack",
                "name": "cp-platform",
                "resources": [{"id": "/platform/vnet"}],
            }
        ]
    )
    env["AZ_REMAINING_RESOURCES"] = "[]"
    env["AZ_VNETS"] = json.dumps([{"name": "vnet-platform"}])
    env["AZ_VNET_PEERINGS"] = json.dumps(
        [
            {
                "name": "peer-platform-to-cloud-g123abc",
                "remoteVirtualNetwork": {"id": "/cloud/vnet"},
                "peeringState": peer_state,
            }
        ]
    )
    env["AZ_REMOTE_VNET_MISSING"] = "1" if remote_missing else "0"
    result = run_command(DOWN, env)
    assert result.returncode == 1
    assert message in result.stdout
    assert "vnet-platform/peer-platform-to-cloud-g123abc" in result.stdout


def test_cloud_zone_down_waits_for_resource_removal(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [{"name": "removing", "type": "Example/resource", "tags": {"layer": "cloud-zone"}}]
    )
    env["AZ_RESOURCE_LIST_EMPTY_AFTER_FIRST"] = "1"
    env["CP_CLOUD_DOWN_WAIT_SECONDS"] = "60"
    env["CP_WAIT_INTERVAL"] = "1"
    result = run_command(DOWN, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Remaining cloud-zone resource:" not in result.stdout


def test_cloud_zone_down_reports_resources_that_remain_after_wait(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {"name": "leftover", "type": "Example/resource", "tags": {"layer": "cloud-zone"}},
            {"name": "unrelated", "type": "Example/resource", "tags": None},
        ]
    )
    env["CP_CLOUD_DOWN_WAIT_SECONDS"] = "1"
    env["CP_WAIT_INTERVAL"] = "1"
    failed = run_command(DOWN, env)
    assert failed.returncode == 1
    assert "Timed out waiting for cloud-zone resources to be removed" in failed.stdout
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


def test_cloud_zone_up_waits_for_the_collector_with_the_workers() -> None:
    script = UP.read_text(encoding="utf-8")
    apps = script.split("CLOUD_APPS=(", 1)[1].split(")", 1)[0].split()
    assert apps == [
        "workflow-host",
        "exchange-relay",
        "notification-service",
        "partner-exchange",
        "telemetry-collector",
    ]
    for function in ("apps_healthy() {", "report_app_states() {"):
        body = script.split(function, 1)[1].split("\n}\n", 1)[0]
        assert 'for unit in "${CLOUD_APPS[@]}"; do' in body


def test_apps_healthy_uses_configured_prefix() -> None:
    script = UP.read_text(encoding="utf-8")
    body = "apps_healthy() {" + script.split("apps_healthy() {", 1)[1].split("\n}\n", 1)[0] + "\n}"
    result = subprocess.run(
        [
            "bash",
            "-c",
            "CP_CLOUD_NAME_PREFIX=xy; CLOUD_APPS=(workflow-host telemetry-collector); "
            "revision() { printf '%s\\n' \"$1\" >&2; "
            'printf \'{"properties":{"healthState":"Healthy"}}\\n\'; }; ' + body + "; apps_healthy",
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == ["xy-workflow-host", "xy-telemetry-collector"]


def test_existing_resources_are_not_read_before_the_deployment_creates_them() -> None:
    # A template compiled with symbolic names reads an existing resource as soon as its
    # runtime properties are used, before the module that creates the resource has run.
    for path in sorted(CLOUD.rglob("*.bicep")):
        source = path.read_text(encoding="utf-8")
        names = re.findall(r"^resource (\w+) '[^']+' existing", source, flags=re.MULTILINE)
        for name in names:
            assert not re.search(rf"\b{name}(\[[^\]]*\])?\.properties", source), (
                f"{path.name}: {name}.properties"
            )
    data = (CLOUD / "modules/data.bicep").read_text(encoding="utf-8")
    assert "environment().suffixes.sqlServerHostname" in data
    assert "output sqlAdminPrincipalId string = sqlAdminIdentity.outputs.principalId" in data
    assert "output sqlAdminClientId string = sqlAdminIdentity.outputs.clientId" in data
