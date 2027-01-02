# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.configuration import load_yaml

from tests.infra.tools import compiled_template, provider_names, require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "infra/platform"
GUID = "12345678-9abc-4def-8123-456789abcdef"
EXPECTED_OUTPUTS = {
    "platformVnetId",
    "platformVnetName",
    "privateEndpointSubnetId",
    "privateEndpointPrefix",
    "buildSubnetId",
    "resolverInboundIp",
    "privateDnsZoneIds",
    "keyVaultId",
    "keyVaultName",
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
    "logAnalyticsWorkspaceId",
    "logAnalyticsCustomerId",
    "telemetryDataCollectionRuleId",
    "telemetryDataCollectionEndpointId",
    "telemetryLogsEndpoint",
    "telemetryTracesEndpoint",
    "telemetryMetricsEndpoint",
    "azureMonitorWorkspaceId",
    "azureMonitorWorkspaceQueryEndpoint",
    "applicationInsightsId",
    "suffix",
    "firewallPrivateIp",
    "explicitProxyUrl",
    "vpnGatewayId",
}
REQUIRED_PARAMETERS = {
    "location",
    "namePrefix",
    "generation",
    "addressSpace",
    "privateEndpointSubnetPrefix",
    "buildSubnetPrefix",
    "resolverInboundSubnetPrefix",
    "tags",
    "keyVaultPurgeProtection",
    "pullTokenRepositories",
    "buildMachineSize",
    "buildMachineImage",
    "fidelityEdge",
    "firewallSubnetPrefix",
    "gatewaySubnetPrefix",
    "fidelitySiteAddressSpace",
}


def build_template() -> dict[str, Any]:
    bicep = require_tool("bicep")
    try:
        return json.loads(compiled_template(str(PLATFORM / "main.bicep"), bicep))
    except subprocess.CalledProcessError as error:
        if avm_registry_unavailable(error.stderr or ""):
            pytest.skip("Bicep AVM restore is unavailable from this network.")
        raise


def nested_resources(template: dict[str, Any]) -> list[dict[str, Any]]:
    resources = template.get("resources", [])
    if isinstance(resources, dict):
        resources = list(resources.values())
    found = list(resources)
    for resource in resources:
        properties = resource.get("properties")
        nested_template = properties.get("template") if isinstance(properties, dict) else None
        if isinstance(nested_template, dict):
            found.extend(nested_resources(nested_template))
    return found


def deployment_parameters(
    resources: list[dict[str, Any]], name: str, required_parameter: str | None = None
) -> dict[str, Any]:
    deployment = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and name in str(resource.get("name", ""))
        and (
            required_parameter is None or required_parameter in resource["properties"]["parameters"]
        )
    )
    return deployment["properties"]["parameters"]


def build_parameters(path: Path) -> dict[str, Any]:
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build-params", str(path), "--stdout"],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {
            "AZURE_LOCATION": "swedencentral",
            "CP_GENERATION": "g123abc",
        },
    )
    if result.returncode and avm_registry_unavailable(result.stderr):
        pytest.skip("Bicep AVM restore is unavailable from this network.")
    assert result.returncode == 0, result.stderr
    return json.loads(json.loads(result.stdout)["parametersJson"])["parameters"]


def test_platform_template_parameters_and_outputs() -> None:
    template = build_template()
    parameters = template["parameters"]
    outputs = template["outputs"]

    assert set(parameters) >= REQUIRED_PARAMETERS
    assert all("defaultValue" not in parameters[name] for name in REQUIRED_PARAMETERS)
    assert parameters["keyVaultTemplateDeployment"]["defaultValue"] is False
    assert (
        template["resources"]["keyVault"]["properties"]["parameters"]["keyVaultTemplateDeployment"][
            "value"
        ]
        == "[parameters('keyVaultTemplateDeployment')]"
    )
    assert "enableVaultForTemplateDeployment: keyVaultTemplateDeployment" in (
        PLATFORM / "modules/keyvault.bicep"
    ).read_text(encoding="utf-8")
    assert parameters["keyVaultSoftDeleteDays"]["defaultValue"] == 7
    assert set(outputs) == EXPECTED_OUTPUTS
    assert all(not output["type"].lower().startswith("secure") for output in outputs.values())
    assert not any(
        re.search(r"secret|password|token|credential|connectionstring", name, re.I)
        for name in outputs
        if name != "pullTokenName"
    )


def test_platform_failure_anomalies_rule_is_managed_with_its_component() -> None:
    """Keep smart detection in the platform lifecycle, per test environment section 12.9."""
    template = build_template()
    monitoring = template["resources"]["monitoring"]["properties"]["template"]
    resources = nested_resources(monitoring)
    rules = [
        resource
        for resource in resources
        if resource["type"].lower() == "microsoft.alertsmanagement/smartdetectoralertrules"
    ]
    assert len(rules) == 1
    rule = rules[0]
    assert rule["apiVersion"] == "2021-04-01"
    assert rule["name"] == (
        "[format('Failure Anomalies - {0}', "
        "format('appi-{0}-{1}', parameters('namePrefix'), parameters('suffix')))]"
    )
    assert rule["location"] == "global"
    assert rule["properties"] == {
        "description": (
            "Failure Anomalies notifies you of an unusual rise in the rate of failed "
            "HTTP requests or dependency calls."
        ),
        "state": "Enabled",
        "severity": "Sev2",
        "frequency": "PT1M",
        "detector": {"id": "FailureAnomaliesDetector"},
        "scope": [
            "[resourceId('Microsoft.Insights/components', "
            "format('appi-{0}-{1}', parameters('namePrefix'), parameters('suffix')))]"
        ],
        "actionGroups": {"groupIds": []},
    }
    assert rule["dependsOn"] == rule["properties"]["scope"]
    assert rule["tags"] == "[parameters('tags')]"
    assert not any(
        resource["type"].lower() == "microsoft.insights/actiongroups" for resource in resources
    )


def test_platform_monitoring_resources_private_link_and_otlp_outputs() -> None:
    template = build_template()
    resources = nested_resources(template)
    monitoring = template["resources"]["monitoring"]["properties"]["template"]
    monitor_resources = monitoring["resources"]

    def resource(resource_type: str, name: str) -> dict[str, Any]:
        return next(
            item for item in resources if item["type"] == resource_type and name in item["name"]
        )

    app_insights = resource("Microsoft.Insights/components", "appi-")
    assert app_insights["apiVersion"] == "2020-02-02"
    assert app_insights["properties"]["IngestionMode"] == "LogAnalytics"
    assert app_insights["properties"]["AzureMonitorWorkspaceIngestionMode"] == "NotOptedIn"
    assert app_insights["properties"]["DisableLocalAuth"] is True
    assert app_insights["properties"]["publicNetworkAccessForIngestion"] == "Disabled"
    assert app_insights["properties"]["publicNetworkAccessForQuery"] == "Enabled"
    assert app_insights["properties"]["WorkspaceResourceId"]

    azure_monitor_workspace = resource("Microsoft.Monitor/accounts", "amw-")
    assert azure_monitor_workspace["apiVersion"] == "2025-10-03"
    assert azure_monitor_workspace["properties"]["publicNetworkAccess"] == "Enabled"

    endpoint = resource("Microsoft.Insights/dataCollectionEndpoints", "dce-")
    assert endpoint["apiVersion"] == "2024-03-11"
    assert endpoint["properties"]["networkAcls"]["publicNetworkAccess"] == "Disabled"
    rule = resource("Microsoft.Insights/dataCollectionRules", "dcr-")
    assert rule["apiVersion"] == "2024-03-11"
    properties = rule["properties"]
    assert "Microsoft.Insights/dataCollectionEndpoints" in properties["dataCollectionEndpointId"]
    assert "dataSources" not in properties
    assert set(properties["directDataSources"]) == {"otelLogs", "otelTraces", "otelMetrics"}
    assert properties["destinations"]["logAnalytics"][0]["workspaceResourceId"]
    assert properties["destinations"]["monitoringAccounts"][0]["accountResourceId"]
    assert properties["references"]["applicationInsights"][0]["resourceId"]
    assert {
        tuple(flow["streams"]): flow["destinations"][0] for flow in properties["dataFlows"]
    } == {
        ("Custom-Metrics-Otel",): "platformAzureMonitorWorkspace",
        (
            "Microsoft-OTel-Logs",
            "Microsoft-OTel-Traces-Spans",
            "Microsoft-OTel-Traces-Events",
            "Microsoft-OTel-Traces-Resources",
        ): "platformLogAnalytics",
    }
    assert {
        "Microsoft-OTel-Logs",
        "Microsoft-OTel-Traces-Spans",
        "Microsoft-OTel-Traces-Events",
        "Microsoft-OTel-Traces-Resources",
        "Custom-Metrics-Otel",
    } == {
        stream
        for source in properties["directDataSources"].values()
        for direct_source in source
        for stream in direct_source["streams"]
    }

    scope = resource("Microsoft.Insights/privateLinkScopes", "ampls-")
    assert scope["apiVersion"] == "2021-09-01"
    assert scope["location"] == "global"
    assert scope["properties"]["accessModeSettings"] == {
        "ingestionAccessMode": "Open",
        "queryAccessMode": "Open",
    }
    scoped_resources = [
        item
        for item in monitor_resources
        if item["type"] == "Microsoft.Insights/privateLinkScopes/scopedResources"
    ]
    assert len(scoped_resources) == 3
    assert {item["apiVersion"] for item in scoped_resources} == {"2021-09-01"}
    linked_ids = [item["properties"]["linkedResourceId"] for item in scoped_resources]
    assert any(
        "Microsoft.Insights/dataCollectionEndpoints" in linked_id for linked_id in linked_ids
    )
    assert any("Microsoft.Insights/components" in linked_id for linked_id in linked_ids)
    assert any("Microsoft.Resources/deployments" in linked_id for linked_id in linked_ids)
    for dependency_type in (
        "Microsoft.Insights/dataCollectionRules",
        "Microsoft.Insights/dataCollectionEndpoints",
        "Microsoft.Insights/components",
        "Microsoft.Monitor/accounts",
        "Microsoft.Resources/deployments",
    ):
        assert any(dependency_type in dependency for dependency in scope["dependsOn"])

    private_endpoint = resource("Microsoft.Network/privateEndpoints", "pe-")
    assert private_endpoint["apiVersion"] == "2026-05-01"
    assert any(
        "Microsoft.Insights/privateLinkScopes" in dependency
        for dependency in private_endpoint["dependsOn"]
    )
    connection = private_endpoint["properties"]["privateLinkServiceConnections"][0]
    assert connection["properties"]["groupIds"] == ["azuremonitor"]
    assert (
        "Microsoft.Insights/privateLinkScopes" in connection["properties"]["privateLinkServiceId"]
    )
    zone_group = resource("Microsoft.Network/privateEndpoints/privateDnsZoneGroups", "azuremonitor")
    assert zone_group["apiVersion"] == "2026-05-01"
    assert any(
        "Microsoft.Network/privateEndpoints" in dependency for dependency in zone_group["dependsOn"]
    )
    assert zone_group["properties"]["copy"][0]["count"] == (
        "[length(variables('azureMonitorDnsZones'))]"
    )
    expected_zones = {
        "privatelink.monitor.azure.com",
        "privatelink.oms.opinsights.azure.com",
        "privatelink.ods.opinsights.azure.com",
        "privatelink.agentsvc.azure-automation.net",
        "[format('privatelink.blob.{0}', environment().suffixes.storage)]",
    }
    assert set(monitoring["variables"]["azureMonitorDnsZones"]) == expected_zones
    dns = template["resources"]["dns"]["properties"]["template"]
    zone_map = dns["outputs"]["privateDnsZoneIds"]["value"]
    assert len(zone_map) == 12
    assert {
        "privatelink.monitor.azure.com",
        "privatelink.oms.opinsights.azure.com",
        "privatelink.ods.opinsights.azure.com",
        "privatelink.agentsvc.azure-automation.net",
    } <= set(zone_map)

    outputs = monitoring["outputs"]
    for key, stream in (
        ("telemetryLogsEndpoint", "Microsoft-OTLP-Logs/otlp/v1/logs"),
        ("telemetryTracesEndpoint", "Microsoft-OTLP-Traces/otlp/v1/traces"),
        ("telemetryMetricsEndpoint", "Custom-Metrics-Otel/otlp/v1/metrics"),
    ):
        endpoint_expression = outputs[key]["value"]
        assert stream in endpoint_expression
        assert "dataCollectionRules" in endpoint_expression
        assert "immutableId" in endpoint_expression
    assert "logsIngestion.endpoint" in outputs["telemetryLogsEndpoint"]["value"]
    assert "metricsIngestion.endpoint" in outputs["telemetryMetricsEndpoint"]["value"]
    query_endpoint = outputs["azureMonitorWorkspaceQueryEndpoint"]["value"]
    assert "metrics.prometheusQueryEndpoint" in query_endpoint

    workspace_deployment = deployment_parameters(
        resources, "platform-log-analytics-", required_parameter="dailyQuotaGb"
    )
    assert workspace_deployment["dailyQuotaGb"]["value"] == 1
    assert workspace_deployment["dataRetention"]["value"] == 30
    assert workspace_deployment["publicNetworkAccessForIngestion"]["value"] == "Enabled"
    assert workspace_deployment["publicNetworkAccessForQuery"]["value"] == "Enabled"


def test_fidelity_parameter_files_only_differ_by_edge_switch() -> None:
    test_parameters = build_parameters(PLATFORM / "test.bicepparam")
    fidelity_parameters = build_parameters(PLATFORM / "fidelity.bicepparam")
    switches = {"fidelityEdge"}
    assert set(fidelity_parameters) == set(test_parameters)
    assert {name: value for name, value in test_parameters.items() if name not in switches} == {
        name: value for name, value in fidelity_parameters.items() if name not in switches
    }
    assert test_parameters["fidelityEdge"]["value"] is False
    assert fidelity_parameters["fidelityEdge"]["value"] is True
    # Fidelity and Tier B sites resolve the SQL Server password of their run through Key Vault
    # references; the template keeps template deployment disabled by default.
    assert test_parameters["keyVaultTemplateDeployment"]["value"] is True
    assert fidelity_parameters["keyVaultTemplateDeployment"]["value"] is True
    main = (PLATFORM / "main.bicep").read_text(encoding="utf-8")
    assert "param keyVaultTemplateDeployment bool = false" in main
    assert test_parameters["fidelityEdge"]["value"] is False
    assert fidelity_parameters["fidelityEdge"]["value"] is True
    assert test_parameters["firewallSubnetPrefix"]["value"] == "10.40.2.0/26"
    assert test_parameters["gatewaySubnetPrefix"]["value"] == "10.40.2.64/27"
    assert test_parameters["fidelitySiteAddressSpace"]["value"] == "10.45.0.0/16"


def test_fidelity_edge_template_is_conditional_and_configured() -> None:
    template = build_template()
    resources = nested_resources(template)
    resource_types = {resource["type"].lower() for resource in resources}
    assert "microsoft.network/azurefirewalls" in resource_types
    assert "microsoft.network/firewallpolicies" in resource_types
    assert "microsoft.network/firewallpolicies/rulecollectiongroups" in resource_types
    assert "microsoft.network/virtualnetworkgateways" in resource_types

    assert template["parameters"]["firewallAvailabilityZones"]["defaultValue"] == []
    firewall_parameters = deployment_parameters(
        resources, "fidelity-firewall-", required_parameter="publicIPAddressObject"
    )
    assert firewall_parameters["azureSkuTier"]["value"] == "Standard"
    assert firewall_parameters["networkRuleCollections"]["value"] == []
    assert firewall_parameters["firewallPolicyId"]["value"]
    assert "additionalProperties" not in firewall_parameters
    assert firewall_parameters["availabilityZones"]["value"] == (
        "[parameters('firewallAvailabilityZones')]"
    )
    firewall_public_ip = firewall_parameters["publicIPAddressObject"]["value"]
    assert firewall_public_ip["publicIPAllocationMethod"] == "Static"
    assert firewall_public_ip["skuName"] == "Standard"

    policy_parameters = deployment_parameters(
        resources, "fidelity-firewall-policy", required_parameter="ruleCollectionGroups"
    )
    assert policy_parameters["enableProxy"]["value"] is True
    assert policy_parameters["tier"]["value"] == "Standard"
    assert policy_parameters["threatIntelMode"]["value"] == "Deny"
    assert policy_parameters["explicitProxy"]["value"] == {
        "enableExplicitProxy": True,
        "enablePacFile": False,
        "httpPort": 8080,
        "httpsPort": 8443,
    }

    rules = policy_parameters["ruleCollectionGroups"]["value"][0]["ruleCollections"][0]["rules"]
    rule = rules[0]
    assert rule["ruleType"] == "ApplicationRule"
    assert rule["sourceAddresses"] == ["[parameters('fidelitySiteAddressSpace')]"]
    edge_template = template["resources"]["edge"]["properties"]["template"]
    allowed_fqdns = set(edge_template["variables"]["allowedFqdns"])
    assert {
        "huggingface.co",
        "cas-bridge.xethub.hf.co",
        "cas-server.xethub.hf.co",
        "cas-server.xethub-eu.hf.co",
        "transfer.xethub.hf.co",
        "transfer.xethub-eu.hf.co",
        "us.aws.cdn.hf.co",
        "us.gcp.cdn.hf.co",
        "cdn-lfs-us-1.hf.co",
        "cdn-lfs-eu-1.hf.co",
    } <= allowed_fqdns
    assert rule["targetFqdns"] == "[variables('allowedFqdns')]"
    assert {
        "login.windows.net",
        "guestnotificationservice.azure.com",
        "*.guestnotificationservice.azure.com",
        "*.his.arc.azure.com",
        "*.servicebus.windows.net",
        "sts.windows.net",
        "mcr.microsoft.com",
        "*.data.mcr.microsoft.com",
        "linuxgeneva-microsoft.azurecr.io",
        "dl.k8s.io",
        "cdn.dl.k8s.io",
        "github.com",
        "raw.githubusercontent.com",
        "get.helm.sh",
        "archive.ubuntu.com",
        "azure.archive.ubuntu.com",
        "security.ubuntu.com",
        "packages.microsoft.com",
        "global.handler.control.monitor.azure.com",
        "*.monitoring.azure.com",
        "*.ods.opinsights.azure.com",
        "*.oms.opinsights.azure.com",
    } <= allowed_fqdns
    assert "[format('{0}.login.microsoft.com', parameters('location'))]" in allowed_fqdns
    assert (
        "[format('{0}.dp.kubernetesconfiguration.azure.com', parameters('location'))]"
        in allowed_fqdns
    )
    assert "[variables('resourceManagerFqdn')]" in allowed_fqdns
    assert "[variables('entraLoginFqdn')]" in allowed_fqdns
    assert "[format('azcliprod.blob.{0}', variables('storageDomain'))]" in allowed_fqdns
    assert (
        "[format('{0}.handler.control.monitor.azure.com', parameters('location'))]" in allowed_fqdns
    )
    assert "[format('{0}.ingest.monitor.azure.com', parameters('location'))]" in allowed_fqdns
    assert (
        not {
            "*.login.microsoft.com",
            "*.dp.kubernetesconfiguration.azure.com",
            "*.blob.core.windows.net",
            "*.guestconfiguration.azure.com",
            "*.kubernetesconfiguration.azure.com",
            "aka.ms",
        }
        & allowed_fqdns
    )
    assert all(protocol["port"] in (80, 443) for protocol in rule["protocols"])
    assert all(rule_entry["ruleType"] == "ApplicationRule" for rule_entry in rules)

    gateway_parameters = deployment_parameters(
        resources, "fidelity-vpn-gateway", required_parameter="clusterSettings"
    )
    assert gateway_parameters["gatewayType"]["value"] == "Vpn"
    assert gateway_parameters["vpnType"]["value"] == "RouteBased"
    assert gateway_parameters["vpnGatewayGeneration"]["value"] == "Generation2"
    assert gateway_parameters["skuName"]["value"] == "VpnGw1AZ"
    assert gateway_parameters["clusterSettings"]["value"] == {"clusterMode": "activePassiveNoBgp"}
    assert "microsoft.network/virtualnetworkgateways/connections" not in resource_types
    gateway_deployment = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and "fidelity-vpn-gateway" in str(resource.get("name", ""))
    )
    gateway_resources = nested_resources(gateway_deployment["properties"]["template"])
    gateway_public_ip = next(
        resource["properties"]["parameters"]
        for resource in gateway_resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and "publicIPAllocationMethod" in resource.get("properties", {}).get("parameters", {})
        and "skuName" in resource.get("properties", {}).get("parameters", {})
    )
    assert gateway_public_ip["skuName"] == (
        "[if(equals(parameters('skuName'), 'Basic'), createObject('value', 'Basic'), "
        "createObject('value', 'Standard'))]"
    )
    assert gateway_public_ip["publicIPAllocationMethod"] == (
        "[if(equals(parameters('skuName'), 'Basic'), createObject('value', 'Dynamic'), "
        "createObject('value', 'Static'))]"
    )

    edge_deployment = template["resources"]["edge"]
    assert "fidelityEdgeEnabled" in edge_deployment["condition"]
    assert all(
        "if(" in template["outputs"][name]["value"]
        for name in ("firewallPrivateIp", "explicitProxyUrl", "vpnGatewayId")
    )


def test_edge_prefix_validation_uses_fail_and_checks_containment_and_overlap() -> None:
    template = build_template()
    serialized = json.dumps(template)
    assert "fail(" in serialized
    assert "prefixIsContained" in serialized
    assert "prefixesOverlap" in serialized
    assert "parseCidr(" in serialized
    assert "broadcast" in serialized


def test_platform_module_references_are_pinned_in_bom() -> None:
    references = {
        reference
        for path in PLATFORM.rglob("*.bicep")
        for reference in re.findall(
            r"br/public:[^'\s]+",
            path.read_text(encoding="utf-8"),
        )
    }
    assert references
    bom = load_yaml(ROOT / "infra/bom.yaml")
    recorded = {entry["source"] for entry in bom["platform"]}
    assert references <= recorded
    assert all(
        re.fullmatch(r"br/public:avm/.+:\d+\.\d+\.\d+", reference) for reference in references
    )


def test_platform_parameter_file_uses_environment_and_disables_test_purge_protection() -> None:
    bicep = require_tool("bicep")
    command = [bicep, "build-params", str(PLATFORM / "test.bicepparam"), "--stdout"]
    env_without_deployment_values = os.environ.copy()
    env_without_deployment_values.pop("AZURE_LOCATION", None)
    env_without_deployment_values.pop("CP_GENERATION", None)
    result_without_values = subprocess.run(
        command,
        capture_output=True,
        check=False,
        text=True,
        env=env_without_deployment_values,
    )
    if result_without_values.returncode and avm_registry_unavailable(result_without_values.stderr):
        pytest.skip("Bicep AVM restore is unavailable from this network.")
    assert result_without_values.returncode == 0, result_without_values.stderr
    parameters_without_values = json.loads(
        json.loads(result_without_values.stdout)["parametersJson"]
    )["parameters"]
    assert parameters_without_values["location"]["value"] == ""
    assert parameters_without_values["generation"]["value"] == "g000000"
    assert parameters_without_values["tags"]["value"]["generation"] == "g000000"

    result = subprocess.run(
        command,
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"AZURE_LOCATION": "swedencentral", "CP_GENERATION": "g123abc"},
    )
    if result.returncode and avm_registry_unavailable(result.stderr):
        pytest.skip("Bicep AVM restore is unavailable from this network.")
    assert result.returncode == 0, result.stderr
    parameters = json.loads(json.loads(result.stdout)["parametersJson"])["parameters"]
    assert parameters["location"]["value"] == "swedencentral"
    assert parameters["generation"]["value"] == "g123abc"
    assert parameters["tags"]["value"]["generation"] == "g123abc"
    assert parameters["keyVaultPurgeProtection"]["value"] is False
    assert parameters["privateEndpointSubnetPrefix"]["value"] == "10.40.0.0/24"
    assert parameters["buildSubnetPrefix"]["value"] == "10.40.1.0/27"
    assert parameters["resolverInboundSubnetPrefix"]["value"] == "10.40.1.32/28"
    assert parameters["buildMachineSize"]["value"] == "Standard_D4s_v6"
    assert parameters["buildMachineImage"]["value"] == {
        "publisher": "Canonical",
        "offer": "ubuntu-24_04-lts",
        "sku": "server",
        "version": "24.04.202611301",
    }
    assert parameters["fidelityEdge"]["value"] is False
    image = next(
        entry
        for entry in load_yaml(ROOT / "infra/bom.yaml")["platform"]
        if entry["name"] == "Ubuntu Server 24.04 LTS"
    )
    assert image["version"] == parameters["buildMachineImage"]["value"]["version"]
    assert image["source"] == "Canonical:ubuntu-24_04-lts:server:" + image["version"]


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log_path = tmp_path / "az-arguments.txt"
    parameters_path = tmp_path / "parameters.json"
    az_path = tmp_path / "az"
    bicep_path = tmp_path / "bicep"
    bicep_path.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

if sys.argv[1:] == ["--version"]:
    print("Bicep CLI version 0.40.2")
    raise SystemExit(0)
if sys.argv[1:3] == ["build", "--stdout"]:
    print(json.dumps({"resources": [{"type": "Microsoft.KeyVault/vaults", "apiVersion": "1"}]}))
    raise SystemExit(0)

output = os.environ.get("CP_BICEP_OUTPUT")
if output is None:
    parameter_file = next(
        (argument for argument in sys.argv if argument.endswith(".bicepparam")),
        "",
    )
    input_log = os.environ.get("BICEP_INPUT_LOG")
    if input_log:
        with open(input_log, "w", encoding="utf-8") as file:
            file.write(parameter_file)
    parameters = {
        "parameters": {
            "location": {"value": os.environ["AZURE_LOCATION"]},
            "namePrefix": {"value": "cp"},
            "generation": {"value": os.environ["CP_GENERATION"]},
            "buildMachineSize": {"value": "Standard_D4s_v6"},
            "fidelityEdge": {"value": parameter_file.endswith("fidelity.bicepparam")},
            "firewallSubnetPrefix": {"value": "10.40.2.0/26"},
            "gatewaySubnetPrefix": {"value": "10.40.2.64/27"},
            "fidelitySiteAddressSpace": {"value": "10.45.0.0/16"},
            "buildMachineImage": {"value": {
                "publisher": "Canonical",
                "offer": "ubuntu-24_04-lts",
                "sku": "server",
                "version": "24.04.202611301",
            }},
        }
    }
    output = json.dumps({"parametersJson": json.dumps(parameters)})
print(output)
""",
        encoding="utf-8",
    )
    bicep_path.chmod(0o755)
    az_path.write_text(
        """#!/usr/bin/env bash
    printf '%s\\n' '---' >> "$AZ_LOG"
    printf '%s\\n' "$@" >> "$AZ_LOG"
resource_group=""
query=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--resource-group" ]; then
    next=$((index + 1))
    resource_group="${!next}"
  elif [ "${!index}" = "--query" ]; then
    next=$((index + 1))
    query="${!next}"
  elif [ "${!index}" = "--parameters" ]; then
    next=$((index + 1))
    parameter_arg="${!next}"
    parameter_file="${parameter_arg#@}"
    cat "$parameter_file" > "$AZ_PARAMETERS_LOG"
  fi
done
case "$1 $2 $3" in
  "version --output json") printf '%s\\n' '{"azure-cli":"2.70.0"}' ;;
  "stack group --help") printf '%s\\n' 'Azure deployment stack commands' ;;
  "rest --method post")
    url=""
    for ((index = 1; index <= $#; index++)); do
      if [ "${!index}" = "--url" ]; then next=$((index + 1)); url="${!next}"; fi
    done
    if [[ "$url" == *"/directoryObjects/getByIds" ]]; then
      if [ "${AZ_DIRECTORY_LOOKUP_DENIED:-}" = 1 ]; then
        echo "ERROR: (Authorization_RequestDenied) Directory lookup refused." >&2
        exit 1
      fi
      directory_objects="${AZ_DIRECTORY_OBJECTS:-}"
      [ -n "$directory_objects" ] || directory_objects='{"value":[]}'
      printf '%s\\n' "$directory_objects"
      exit 0
    fi
    if [ "${AZ_NAME_AVAILABILITY_NOTICE:-}" = 1 ]; then
      echo "Azure CLI deprecation notice" >&2
    fi
    if [ -n "${AZ_NAME_AVAILABILITY:-}" ]; then printf '%s\\n' "$AZ_NAME_AVAILABILITY"
    else printf '%s\\n' '{"nameAvailable":true,"isSubdomainAvailable":true}'; fi
    ;;
  "provider list"*)
    python3 - <<'PY'
import json
import os

names = json.loads(os.environ["AZ_PROVIDER_NAMES"])
print(json.dumps([
    {"namespace": name, "registrationState": (
        "NotRegistered" if name == os.environ.get("AZ_UNREGISTERED_PROVIDER") else "Registered"
    )}
    for name in names
]))
PY
    ;;
  "provider show "*)
    if [[ "$*" == *"--query registrationState"* ]]; then printf '%s\\n' 'Registered'
    else printf '{}\\n'; fi
    ;;
  "keyvault show-deleted "*)
    if [ "${AZ_VAULT_DELETED:-}" = 1 ]; then printf '{}\\n'; exit 0; fi
    echo "ERROR: (ResourceNotFound) Key Vault was not found." >&2
    exit 1
    ;;
  "cognitiveservices account show-deleted")
    echo "ERROR: (ResourceNotFound) Azure AI account was not found." >&2
    exit 1
    ;;
  "apim deletedservice show")
    echo "ERROR: (ResourceNotFound) API Management service was not found." >&2
    exit 1
    ;;
  "account show "*)
    printf '{"user":{"type":"%s","name":"%s"}}\\n' \
      "${AZ_USER_TYPE:-servicePrincipal}" "${AZ_USER_NAME:-pipeline-client-id}"
    ;;
  "ad signed-in-user"*)
    printf '%s\\n' "${AZ_DEPLOYER_ID:-12345678-9abc-4def-8123-456789abcdef}"
    ;;
  "ad sp"*) printf '%s\\n' "${AZ_DEPLOYER_ID:-12345678-9abc-4def-8123-456789abcdef}" ;;
  "group show "*)
    if [ "$query" = "id" ]; then
      printf '%s\\n' "$AZ_GROUP_ID"
    elif [[ " $* " == *" -o json "* ]]; then
      printf '{"id":"%s","tags":{}}\\n' "$AZ_GROUP_ID"
    fi
    ;;
  "identity list "*) printf '%s\\n' "${AZ_PRINCIPAL_ID:-12345678-9abc-4def-8123-456789abcdef}" ;;
  "role assignment list")
    if [[ " $* " == *" --scope "* && " $* " == *" -o json "* ]]; then
      printf '%s\\n' "${AZ_GROUP_ASSIGNMENTS:-[]}"
    elif [[ "$query" == *"Azure Deployment Stack Owner"* ]]; then
      printf '%s\\n' "${AZ_ROLE_OWNER:-None}"
    elif [[ "$query" == *"roleDefinitionName=='Owner'"* ]]; then
      printf '%s\\n' "${AZ_DEPLOYER_OWNER:-None}"
    elif [[ "$query" == *"Monitoring Data Reader"* ]]; then
      printf '%s\\n' "${AZ_ROLE_MONITORING:-None}"
    else
      printf '%s\\n' "${AZ_ROLE_POLICY:-None}"
    fi
    ;;
  "network vnet list") printf '%s\\n' "${AZ_VNETS:-[]}" ;;
  "role assignment create") exit 0 ;;
  "stack group show")
    case "$query" in
      tags.generation)
        if [ -f "$AZ_STACK_CREATED.new" ]; then
          printf '%s\\n' "${AZ_AFTER_CREATE_GENERATION:-${AZ_STACK_GENERATION:-None}}"
        elif [ -f "$AZ_STACK_CREATED" ] &&
          [ "$(cat "$AZ_STACK_CREATED.running")" -eq 0 ] &&
          [ -n "${AZ_SETTLED_GENERATION:-}" ]; then
          printf '%s\\n' "$AZ_SETTLED_GENERATION"
        else
          printf '%s\\n' "${AZ_STACK_GENERATION:-None}"
        fi
        ;;
      tags.platformProfile)
        if [ -f "$AZ_STACK_CREATED.new" ]; then
          printf '%s\\n' "${AZ_AFTER_CREATE_PROFILE:-${AZ_STACK_PROFILE:-None}}"
        elif [ -f "$AZ_STACK_CREATED" ] &&
          [ "$(cat "$AZ_STACK_CREATED.running")" -eq 0 ] &&
          [ -n "${AZ_SETTLED_PROFILE:-}" ]; then
          printf '%s\\n' "$AZ_SETTLED_PROFILE"
        else
          printf '%s\\n' "${AZ_STACK_PROFILE:-None}"
        fi
        ;;
      tags)
        if [ -n "${AZ_SETTLED_TAGS_JSON:-}" ]; then
          printf '%s\\n' "$AZ_SETTLED_TAGS_JSON"
          exit 0
        fi
        if [ "${AZ_TAGS_DENIED:-0}" = 1 ]; then
          message="ERROR: (AuthorizationFailed) private-tag-read-details-0123456789-"
          message="${message}unredacted-content"
          echo "$message" >&2
          exit 1
        fi
        if [ "${AZ_TAGS_TRANSIENT_ONCE:-0}" = 1 ] &&
          [ ! -f "$AZ_LOG.tags-failed" ]; then
          : > "$AZ_LOG.tags-failed"
          echo "ERROR: (InternalServerError) temporary tag read failure" >&2
          exit 1
        fi
        if [ -f "$AZ_STACK_CREATED.new" ]; then
          generation="${AZ_AFTER_CREATE_GENERATION:-${AZ_STACK_GENERATION:-None}}"
          profile="${AZ_AFTER_CREATE_PROFILE:-${AZ_STACK_PROFILE:-None}}"
        elif [ -f "$AZ_STACK_CREATED" ] &&
          [ "$(cat "$AZ_STACK_CREATED.running")" -eq 0 ]; then
          generation="${AZ_SETTLED_GENERATION:-${AZ_STACK_GENERATION:-None}}"
          profile="${AZ_SETTLED_PROFILE:-${AZ_STACK_PROFILE:-None}}"
        else
          generation="${AZ_STACK_GENERATION:-None}"
          profile="${AZ_STACK_PROFILE:-None}"
        fi
        printf '{"generation":"%s","platformProfile":"%s"}\\n' "$generation" "$profile"
        ;;
      provisioningState)
        if [ -f "$AZ_STACK_CREATED" ] &&
          [ "$(cat "$AZ_STACK_CREATED.running")" -gt 0 ]; then
          remaining=$(cat "$AZ_STACK_CREATED.running")
          echo "$((remaining - 1))" > "$AZ_STACK_CREATED.running"
          printf '%s\\n' Running
        elif [ -f "$AZ_STACK_CREATED.new" ]; then
          printf '%s\\n' "${AZ_NEW_STACK_STATE:-Succeeded}"
        else
          printf '%s\\n' "${AZ_STACK_STATE:-Succeeded}"
        fi
        ;;
      deploymentId)
        if [ -n "${AZ_DEPLOYMENT_ID:-}" ]; then printf '%s\\n' "$AZ_DEPLOYMENT_ID"
        elif [ -f "$AZ_STACK_CREATED.new" ]; then printf '%s\\n' deployment-new
        else printf '%s\\n' deployment-old; fi
        ;;
      outputs.suffix.value) printf '%s\\n' "abc12345" ;;
      outputs.applicationInsightsId.value) printf '%s\\n' "${AZ_APP_INSIGHTS_ID:-null}" ;;
      outputs.buildMachineName.value) printf '%s\\n' '"vm-cp-build"' ;;
      "resources[].id") printf '%s\\n' "${AZ_MANAGED_IDS:-[]}" ;;
      outputs) printf '%s\\n' "$AZ_STACK_OUTPUTS" ;;
      "")
        if [ -f "$AZ_STACK_CREATED.new" ]; then deployment=deployment-new
        else deployment=deployment-old; fi
        stack_state="${AZ_STACK_STATE:-Succeeded}"
        if [ -f "$AZ_STACK_CREATED" ] &&
          [ "$(cat "$AZ_STACK_CREATED.running")" -gt 0 ]; then
          remaining=$(cat "$AZ_STACK_CREATED.running")
          echo "$((remaining - 1))" > "$AZ_STACK_CREATED.running"
          stack_state=Running
        elif [ -f "$AZ_STACK_CREATED.new" ]; then
          stack_state="${AZ_NEW_STACK_STATE:-Succeeded}"
        fi
        printf '{"properties":{"provisioningState":"%s","resources":[],"deploymentId":"%s"}}\\n' \
          "$stack_state" "$deployment"
        ;;
    esac
    ;;
  "stack group create")
    : > "$AZ_STACK_CREATED"
    : > "$AZ_STACK_CREATED.new"
    printf '%s\\n' "${AZ_STACK_RUNNING_READS:-0}" > "$AZ_STACK_CREATED.running"
    ;;
  "stack group list")
    variable="AZ_STACKS_${resource_group//-/_}"
    printf '%s\\n' "${!variable:-${AZ_STACKS:-[]}}"
    ;;
  "stack group delete") exit 0 ;;
  "deployment operation group")
    if [ -n "${AZ_DEPLOYMENT_OPERATIONS:-}" ]; then
      printf '%s\\n' "$AZ_DEPLOYMENT_OPERATIONS"
    elif [ -f "$AZ_STACK_CREATED" ] &&
      [ "$(cat "$AZ_STACK_CREATED.running")" -gt 0 ]; then
      printf '%s\\n' '[{"properties":{"provisioningState":"Running",'\
' "timestamp":"2026-01-01T00:00:00Z"}}]'
    else
      printf '%s\\n' '[]'
    fi
    ;;
  "stack-whatif group create")
    if [[ " $* " == *" --name cp-preflight-"* ]]; then
      preview="${AZ_DEPLOYMENT_WHATIF:-}"
      [ -n "$preview" ] || preview='{"changes":[]}'
      printf '%s\\n' "$preview" |
        jq '{properties:{changes:{resourceChanges:[.changes[] |
          {changeType:((.changeType | .[0:1] | ascii_downcase) + .changeType[1:]),
           id:.resourceId}]}}}'
      exit
    fi
    if [ "${AZ_WHATIF_FAIL:-0}" = 1 ]; then
      echo "ERROR: (DenyAssignmentCheckFailed) blocked resource $AZ_GROUP_ID" >&2
      exit 1
    fi
    printf '%s\\n' "$AZ_WHATIF"
    ;;
  "stack-whatif group delete") exit 0 ;;
  "vm get-instance-view "*) printf '%s\\n' "${AZ_VM_STATE:-PowerState/running}" ;;
  "vm deallocate "*) [ "${AZ_DEALLOCATE_FAIL:-0}" != 1 ] || exit 1 ;;
  "resource show "*)
    if [ -n "${AZ_CURRENT_SECRET:-}" ]; then printf '%s\\n' "$AZ_CURRENT_SECRET"
    else printf '%s\\n' "ResourceNotFound" >&2; exit 1; fi
    ;;
  "acr token show")
    if [ -n "${AZ_TOKEN_DETAILS:-}" ]; then printf '%s\\n' "$AZ_TOKEN_DETAILS"
    else printf '{}\\n'; fi
    ;;
  "acr token credential")
    printf '%s\\n' '{"passwords":[{"name":"password1","value":"fake-password"}]}'
    ;;
  "rest "*)
    if [ "$3" = put ] && [ -n "${AZ_SECRET_BODY_CAPTURE:-}" ]; then
      for ((index = 1; index <= $#; index++)); do
        if [ "${!index}" = "--body" ]; then
          next=$((index + 1))
          parameter_arg="${!next}"
          cp "${parameter_arg#@}" "$AZ_SECRET_BODY_CAPTURE"
        fi
      done
    fi
    if [[ "$*" == *"/Microsoft.Authorization/permissions?"* ]]; then
      if [ "${AZ_PERMISSIONS_FAIL:-0}" = 1 ]; then
        echo "ERROR: (Forbidden) Permission read refused." >&2
        exit 1
      fi
      if [ -n "${AZ_PERMISSIONS_COUNTER:-}" ] && [ ! -f "$AZ_PERMISSIONS_COUNTER" ]; then
        : > "$AZ_PERMISSIONS_COUNTER"
        if [ "${AZ_PERMISSIONS_FIRST_THROTTLE:-0}" = 1 ]; then
          echo "ERROR: (TooManyRequests) Permission read throttled." >&2
          exit 1
        fi
        printf '%s\\n' '{"value":[{"actions":["Microsoft.Resources/read"],"notActions":[]}]}'
      else
        echo "Azure CLI notice" >&2
        printf '%s\\n' '{"value":[{"actions":["*"],"notActions":[]}]}'
      fi
      exit 0
    fi
    if [ -n "${AZ_REST_FAIL_MATCH:-}" ] && [[ "$*" == *"$AZ_REST_FAIL_MATCH"* ]]; then
      echo "REST listing failed" >&2
      exit 1
    fi
    if [[ "$*" == *"Microsoft.Insights/metricAlerts?"* ]]; then
      printf '%s' "${AZ_METRIC_ALERTS:-}"
    else
      printf '%s' "${AZ_SMART_RULES:-}"
    fi
    exit 0
    ;;
  "deployment group what-if")
    if [ -n "${AZ_DEPLOYMENT_WHATIF:-}" ]; then
      printf '%s\\n' "$AZ_DEPLOYMENT_WHATIF"
    else
      cat <<'JSON'
{"changes":[{"changeType":"Create","resourceId":"/subscriptions/test/resourceGroups/rg-test/providers/Microsoft.KeyVault/vaults/kv-cp-12345678"}]}
JSON
    fi
    ;;
  resource\\ list\\ *)
    if [[ " $* " == *" --tag "* && " $* " == *" --resource-group "* ]]; then
      echo "ERROR: you cannot use '--tag' with '--resource-group'" >&2
      exit 1
    fi
    if [[ " $* " == *" Microsoft.Compute/virtualMachines/runCommands "* ]] &&
      [ "${AZ_RUN_COMMAND_LIST_NOT_FOUND:-0}" = 1 ]; then
      echo "ERROR: (ResourceNotFound) build machine does not exist" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_RESOURCES:-[]}"
    ;;
  "vm run-command show")
    if [ -n "${AZ_RUN_COMMAND_RESOURCE:-}" ]; then printf '%s\\n' "$AZ_RUN_COMMAND_RESOURCE"
    else echo "ERROR: (ResourceNotFound) run command not found" >&2; exit 1; fi
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log_path),
        "AZ_STACK_CREATED": str(log_path) + ".created",
        "AZ_PARAMETERS_LOG": str(parameters_path),
        "BICEP_INPUT_LOG": str(tmp_path / "bicep-input.txt"),
        "AZ_GROUP_ID": f"/subscriptions/{GUID}/resourceGroups/rg-test",
        "AZ_STACK_OUTPUTS": json.dumps(
            {
                "suffix": {"value": "abc12345"},
                "platformVnetId": {"value": f"/subscriptions/{GUID}/vnet"},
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
        "AZ_WHATIF": json.dumps(
            {
                "properties": {
                    "changes": {
                        "resourceChanges": [
                            {
                                "id": (
                                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                                    "providers/Microsoft.Network/virtualNetworks/vnet-cp-platform"
                                ),
                                "changeType": "create",
                            },
                            {
                                "id": (
                                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                                    "providers/Microsoft.KeyVault/vaults/kv-cp-platform"
                                ),
                                "changeType": "modify",
                            },
                            {
                                "id": (
                                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                                    "providers/Microsoft.Network/virtualNetworks/vnet-cp-platform/"
                                    "subnets/snet-unchanged"
                                ),
                                "changeType": "noChange",
                            },
                            {
                                "id": (
                                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                                    "providers/Microsoft.Network/networkSecurityGroups/nsg-deleted"
                                ),
                                "changeType": "delete",
                            },
                            {
                                "id": (
                                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                                    "providers/Microsoft.Network/networkSecurityGroups/nsg-detached"
                                ),
                                "changeType": "detach",
                            },
                        ],
                        "denySettingsChange": {
                            "before": {"mode": "denyWriteAndDelete"},
                            "after": {"mode": "denyDelete"},
                            "delta": [{"path": "mode", "changeType": "modify"}],
                        },
                    }
                }
            }
        ),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZURE_CLIENT_ID": "pipeline-client-id",
        "AZ_USER_TYPE": "servicePrincipal",
        "AZ_USER_NAME": "pipeline-client-id",
        "AZ_PROVIDER_NAMES": json.dumps(provider_names()),
        "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path / "build-machine-leases"),
        "CP_BICEP_BIN": str(bicep_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, log_path


def run_azure(
    command: str, env: dict[str, str], *arguments: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / f"scripts/azure-ops.d/{command}.sh"), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def read_az_calls(log_path: Path) -> list[list[str]]:
    return [
        block.splitlines()
        for block in log_path.read_text(encoding="utf-8").split("---\n")
        if block.strip()
    ]


def hold_build_machine_lease(env: dict[str, str], machine: str) -> subprocess.Popen[str]:
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_build_machine_lease "$AZURE_RESOURCE_GROUP" "$MACHINE"; '
            "echo lease-held; read -r",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env
        | {
            "CP_LIBRARY": str(ROOT / "scripts/azure-ops.d/lib.sh"),
            "MACHINE": machine,
        },
    )
    assert process.stdout is not None
    assert process.stdout.readline().strip() == "lease-held"
    return process


def release_build_machine_lease(process: subprocess.Popen[str]) -> None:
    if process.stdin is not None:
        process.stdin.write("\n")
        process.stdin.flush()
    assert process.wait(timeout=10) == 0


def skip_if_avm_registry_blocked(result: subprocess.CompletedProcess[str]) -> None:
    if result.returncode and avm_registry_unavailable(f"{result.stdout}\n{result.stderr}"):
        pytest.skip("Bicep AVM restore is unavailable from this network.")


def avm_registry_unavailable(stderr: str) -> bool:
    errors = [line for line in stderr.splitlines() if ": Error " in line]
    return (
        "mcr.microsoft.com" in stderr
        and bool(errors)
        and all(re.search(r": Error (?:BCP192|BCP062|BCP104):", line) for line in errors)
    )


def test_platform_preflight_ignores_child_resource_names(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_DEPLOYMENT_WHATIF"] = json.dumps(
        {
            "changes": [
                {
                    "changeType": "Create",
                    "resourceId": (
                        "/subscriptions/test/resourceGroups/rg-test/providers/"
                        "Microsoft.KeyVault/vaults/vault/secrets/child"
                    ),
                },
                {
                    "changeType": "NoChange",
                    "resourceId": (
                        "/subscriptions/test/resourceGroups/rg-test/providers/"
                        "Microsoft.KeyVault/vaults/existing"
                    ),
                },
            ]
        }
    )
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(call[:2] == ["keyvault", "show-deleted"] for call in read_az_calls(log))


def test_platform_preflight_detects_lowercase_soft_deleted_vault(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_VAULT_DELETED"] = "1"
    env["AZ_DEPLOYMENT_WHATIF"] = json.dumps(
        {
            "changes": [
                {
                    "changeType": "Create",
                    "resourceId": (
                        "/subscriptions/test/resourcegroups/rg-test/providers/"
                        "microsoft.keyvault/vaults/deleted-vault"
                    ),
                }
            ]
        }
    )
    result = run_azure("platform-up", env)
    assert result.returncode == 1
    assert "deleted-vault is soft-deleted" in result.stdout
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log))


def test_platform_preflight_refuses_taken_registry(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_NAME_AVAILABILITY"] = '{"nameAvailable":false,"reason":"AlreadyExists"}'
    env["AZ_DEPLOYMENT_WHATIF"] = json.dumps(
        {
            "changes": [
                {
                    "changeType": "Create",
                    "resourceId": (
                        "/subscriptions/test/resourceGroups/rg-test/providers/"
                        "Microsoft.ContainerRegistry/registries/takenregistry"
                    ),
                }
            ]
        }
    )
    result = run_azure("platform-up", env)
    assert result.returncode == 1
    assert "takenregistry is unavailable: AlreadyExists" in result.stdout
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log))


@pytest.mark.parametrize(
    "managed_by",
    [
        "",
        (
            "/subscriptions/test/resourceGroups/rg-test/providers/"
            "Microsoft.Compute/virtualMachines/vm-cp-build"
        ),
    ],
)
def test_platform_preflight_handles_existing_build_disk(
    fake_az: tuple[dict[str, str], Path], managed_by: str
) -> None:
    env, log = fake_az
    disk_id = f"{env['AZ_GROUP_ID']}/providers/Microsoft.Compute/disks/"
    env["AZ_RESOURCES"] = json.dumps(
        [
            {
                "id": disk_id + "vm-cp-build-disk-os-01",
                "name": "vm-cp-build-disk-os-01",
                "type": "Microsoft.Compute/disks",
                "managedBy": managed_by or None,
            }
        ]
    )
    result = run_azure("platform-up", env)
    calls = read_az_calls(log)
    if managed_by:
        assert result.returncode == 0, result.stdout + result.stderr
        assert any(call[:3] == ["stack", "group", "create"] for call in calls)
    else:
        assert result.returncode == 1
        assert "vm-cp-build-disk-os-01" in result.stdout
        assert "./deploy.sh platform-up" in result.stdout
        assert not any(call[:3] == ["stack", "group", "create"] for call in calls)


def test_platform_preflight_ignores_azure_cli_stderr_notice(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_NAME_AVAILABILITY_NOTICE"] = "1"
    env["AZ_DEPLOYMENT_WHATIF"] = json.dumps(
        {
            "changes": [
                {
                    "changeType": "Create",
                    "resourceId": (
                        "/subscriptions/test/resourceGroups/rg-test/providers/"
                        "Microsoft.ContainerRegistry/registries/available"
                    ),
                }
            ]
        }
    )
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log))


@pytest.mark.parametrize(
    ("resource_type", "action", "field"),
    [
        ("Microsoft.KeyVault/vaults", "Microsoft.KeyVault/checkNameAvailability", "name"),
        (
            "Microsoft.ContainerRegistry/registries",
            "Microsoft.ContainerRegistry/checkNameAvailability",
            "name",
        ),
        ("Microsoft.Storage/storageAccounts", "Microsoft.Storage/checkNameAvailability", "name"),
        (
            "Microsoft.ApiManagement/service",
            "Microsoft.ApiManagement/checkNameAvailability",
            "name",
        ),
        (
            "Microsoft.CognitiveServices/accounts",
            "Microsoft.CognitiveServices/checkDomainAvailability",
            "subdomainName",
        ),
    ],
)
def test_platform_preflight_checks_global_name_availability(
    fake_az: tuple[dict[str, str], Path], resource_type: str, action: str, field: str
) -> None:
    env, log = fake_az
    env["AZ_DEPLOYMENT_WHATIF"] = json.dumps(
        {
            "changes": [
                {
                    "changeType": "Create",
                    "resourceId": (
                        f"/subscriptions/test/resourceGroups/rg-test/providers/{resource_type}/example"
                    ),
                }
            ]
        }
    )
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    call = next(call for call in read_az_calls(log) if call[:3] == ["rest", "--method", "post"])
    assert action in call[call.index("--url") + 1]
    assert json.loads(call[call.index("--body") + 1])[field] == "example"


@pytest.mark.parametrize(
    ("provider", "expected"), [("Microsoft.KeyVault", 1), ("Microsoft.AzureStackHCI", 0)]
)
def test_platform_preflight_checks_only_template_providers(
    fake_az: tuple[dict[str, str], Path], provider: str, expected: int
) -> None:
    env, _ = fake_az
    env["AZ_UNREGISTERED_PROVIDER"] = provider
    result = run_azure("platform-up", env)
    assert result.returncode == expected, result.stdout + result.stderr


def test_platform_up_assigns_only_missing_roles_and_hides_identifiers(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_ROLE_OWNER": "already-assigned",
            "AZ_ROLE_MONITORING": "already-assigned",
        }
    )
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    assert "Generation: g123abc" in result.stdout
    assert "platformVnetId" in result.stdout
    assert GUID not in result.stdout.lower()
    parameters = json.loads(Path(env["AZ_PARAMETERS_LOG"]).read_text(encoding="utf-8"))[
        "parameters"
    ]
    assert parameters["location"]["value"] == "swedencentral"
    assert parameters["generation"]["value"] == "g123abc"
    assert parameters["buildMachineSize"]["value"] == "Standard_D4s_v6"
    assert parameters["buildMachineImage"]["value"]["sku"] == "server"

    calls = read_az_calls(log_path)
    arguments = [argument for call in calls for argument in call]
    role_creates = [call for call in calls if call[:3] == ["role", "assignment", "create"]]
    assert len(role_creates) == 1
    assert role_creates[0][role_creates[0].index("--role") + 1] == "Resource Policy Contributor"
    assert "Resource Policy Contributor" in arguments
    assert "Monitoring Data Reader" not in [argument for call in role_creates for argument in call]
    assert "Azure Deployment Stack Owner" not in arguments
    assert "denyWriteAndDelete" in arguments
    assert "deleteAll" in arguments
    excluded = arguments[arguments.index("--deny-settings-excluded-actions") + 1].split(" ")
    for action in (
        "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write",
        "Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete",
        "Microsoft.Network/virtualNetworks/peer/action",
        "Microsoft.Network/virtualNetworks/join/action",
        "Microsoft.Network/privateDnsZones/join/action",
        "Microsoft.Authorization/roleAssignments/write",
        "Microsoft.Authorization/roleAssignments/delete",
        "Microsoft.Compute/virtualMachines/start/action",
        "Microsoft.Compute/virtualMachines/deallocate/action",
        "Microsoft.Compute/virtualMachines/runCommand/action",
        "Microsoft.ContainerRegistry/registries/importImage/action",
        "Microsoft.ContainerRegistry/registries/push/write",
        "Microsoft.ContainerRegistry/registries/generateCredentials/action",
        "Microsoft.KeyVault/vaults/secrets/write",
        "Microsoft.KeyVault/vaults/deploy/action",
        "Microsoft.KeyVault/vaults/keys/write",
        "Microsoft.OperationalInsights/workspaces/sharedKeys/action",
        "Microsoft.Insights/dataCollectionEndpoints/write",
    ):
        assert action in excluded
    # Deleting the shared data collection endpoint stays denied.
    assert "Microsoft.Insights/dataCollectionEndpoints/delete" not in excluded
    # Azure defines no join action for virtual network gateways; an action that does not exist
    # must not be part of the deny settings.
    assert "Microsoft.Network/virtualNetworkGateways/join/action" not in excluded


def test_platform_up_generates_a_generation_and_grants_all_missing_roles(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    generation = re.search(r"Generation: (g[0-9a-f]{6})", result.stdout)
    assert generation
    parameters = json.loads(Path(env["AZ_PARAMETERS_LOG"]).read_text(encoding="utf-8"))[
        "parameters"
    ]
    assert parameters["generation"]["value"] == generation.group(1)
    role_creates = [
        call for call in read_az_calls(log_path) if call[:3] == ["role", "assignment", "create"]
    ]
    assigned_roles = {call[call.index("--role") + 1] for call in role_creates if "--role" in call}
    assert assigned_roles == {
        "Azure Deployment Stack Owner",
        "Resource Policy Contributor",
        "Monitoring Data Reader",
    }
    assert all(
        call[call.index("--scope") + 1] == env["AZ_GROUP_ID"]
        for call in role_creates
        if "--scope" in call
    )
    assert GUID not in result.stdout.lower()


def test_platform_up_waits_for_deployment_stack_permission(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log_path = fake_az
    env["AZ_PERMISSIONS_COUNTER"] = str(tmp_path / "permission-read")
    env["CP_WAIT_INTERVAL"] = "0"
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_az_calls(log_path)
    permission_reads = [
        index
        for index, call in enumerate(calls)
        if call[:2] == ["rest", "--method"]
        and any("Microsoft.Authorization/permissions?" in arg for arg in call)
    ]
    create = next(
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    )
    assert len(permission_reads) == 2
    assert permission_reads[-1] < create
    assert "Deployment stack permission" in result.stdout


def test_platform_up_stops_when_permission_read_fails(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_PERMISSIONS_FAIL"] = "1"
    result = run_azure("platform-up", env)
    assert result.returncode == 1
    assert "Permission read refused" in result.stdout
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


def test_platform_up_retries_throttled_permission_read(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log_path = fake_az
    env["AZ_PERMISSIONS_COUNTER"] = str(tmp_path / "permission-read")
    env["AZ_PERMISSIONS_FIRST_THROTTLE"] = "1"
    env["CP_WAIT_INTERVAL"] = "0"
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_az_calls(log_path)
    permission_reads = [
        index
        for index, call in enumerate(calls)
        if call[:2] == ["rest", "--method"]
        and any("Microsoft.Authorization/permissions?" in arg for arg in call)
    ]
    create = next(
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    )
    assert len(permission_reads) == 2
    assert permission_reads[-1] < create


@pytest.mark.parametrize("name", ["cp-site-r123abc", "cp-tierb-r123abc", "cp-tierb-site-r123abc"])
def test_platform_up_refuses_to_rotate_site_token_without_force(
    fake_az: tuple[dict[str, str], Path], name: str
) -> None:
    env, log_path = fake_az
    env["AZ_STACKS_rg_test"] = json.dumps([{"name": name}])
    result = run_azure("platform-up", env)
    assert result.returncode == 1
    assert name in result.stdout
    assert "./deploy.sh platform-up --force" in result.stdout
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


def test_platform_up_keeps_current_token_password(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_CURRENT_SECRET"] = json.dumps({"name": "registry-pull-password", "expiry": 4102444800})
    env["AZ_TOKEN_DETAILS"] = json.dumps({"credentials": {"passwords": [{"name": "password1"}]}})
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not any(
        call[:4] == ["acr", "token", "credential", "generate"] for call in read_az_calls(log_path)
    )


def test_platform_up_replaces_missing_password_with_current_secret(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log_path = fake_az
    body = tmp_path / "secret.json"
    env["AZ_CURRENT_SECRET"] = json.dumps({"name": "registry-pull-password", "expiry": 4102444800})
    env["AZ_TOKEN_DETAILS"] = json.dumps({"credentials": {"passwords": []}})
    env["AZ_SECRET_BODY_CAPTURE"] = str(body)
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "regenerated" in result.stdout
    calls = read_az_calls(log_path)
    assert sum(call[:4] == ["acr", "token", "credential", "generate"] for call in calls) == 1
    assert any(
        call[:3] == ["rest", "--method", "put"]
        and any("/secrets/registry-pull-password?" in arg for arg in call)
        for call in calls
    )
    assert json.loads(body.read_text(encoding="utf-8"))["properties"]["value"] == "fake-password"


def test_platform_up_force_warns_about_site_pulls(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACKS_rg_test"] = '[{"name":"cp-tierb-r123abc"}]'
    result = run_azure("platform-up", env, "--force")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "interrupt image pulls" in result.stdout
    assert any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


def test_platform_up_assigns_deployer_object_without_client_id(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.pop("AZURE_CLIENT_ID")
    env.update(
        {
            "CP_DEPLOYER_OBJECT_ID": GUID,
            "AZ_USER_TYPE": "servicePrincipal",
        }
    )
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    role_creates = [
        call for call in read_az_calls(log_path) if call[:3] == ["role", "assignment", "create"]
    ]
    assert len(role_creates) == 3
    assert all(
        call[call.index("--assignee-object-id") + 1] == GUID
        and call[call.index("--assignee-principal-type") + 1] == "ServicePrincipal"
        for call in role_creates
    )
    assert not any(call[:2] == ["identity", "list"] for call in read_az_calls(log_path))


def test_platform_up_resolves_service_principal_without_override(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.pop("AZURE_CLIENT_ID", None)
    env.pop("CP_DEPLOYER_OBJECT_ID", None)
    env["AZ_USER_TYPE"] = "servicePrincipal"
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_az_calls(log_path)
    assert any(call[:3] == ["ad", "sp", "show"] for call in calls)
    roles = [call for call in calls if call[:3] == ["role", "assignment", "create"]]
    assert roles
    assert all(
        call[call.index("--assignee-principal-type") + 1] == "ServicePrincipal" for call in roles
    )


def test_platform_up_uses_user_principal_type(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.pop("AZURE_CLIENT_ID")
    env["AZ_USER_TYPE"] = "user"
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    role_creates = [
        call for call in read_az_calls(log_path) if call[:3] == ["role", "assignment", "create"]
    ]
    assert len(role_creates) == 3
    assert all(call[call.index("--assignee-principal-type") + 1] == "User" for call in role_creates)


def test_platform_up_skips_role_assignments_for_owner(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.pop("AZURE_CLIENT_ID")
    env.update({"CP_DEPLOYER_OBJECT_ID": GUID, "AZ_DEPLOYER_OWNER": "owner-assignment"})
    result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    assert "Deployer is Owner" in result.stdout
    assert not any(call[:3] == ["role", "assignment", "create"] for call in read_az_calls(log_path))


@pytest.mark.parametrize(
    "stacks",
    [
        '[{"name":"cp-cloud"}]',
        '[{"name":"cp-site-r1a2b3c"}]',
        '[{"name":"cp-tierb-r123abc"}]',
        '[{"name":"cp-tierb-site-r123abc"}]',
    ],
)
def test_platform_down_refuses_while_dependent_stacks_exist(
    fake_az: tuple[dict[str, str], Path], stacks: str
) -> None:
    env, log_path = fake_az
    env["AZ_STACKS_rg_test"] = stacks
    result = run_azure("platform-down", env)
    assert result.returncode == 1
    assert "./deploy.sh sweep --all" in result.stdout
    assert "./deploy.sh cloud-zone-down" in result.stdout
    assert "./deploy.sh tier-b-down <run>" in result.stdout
    assert not any(call[:3] == ["stack", "group", "delete"] for call in read_az_calls(log_path))


def test_platform_down_lists_untagged_disk_leftover_and_fails(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_RESOURCES"] = json.dumps(
        [
            {
                "id": f"{env['AZ_GROUP_ID']}/providers/Microsoft.Compute/disks/orphan-disk",
                "name": "orphan-disk",
                "type": "Microsoft.Compute/disks",
                "tags": None,
            }
        ]
    )
    result = run_azure("platform-down", env)
    assert result.returncode == 1, result.stdout + result.stderr
    assert any(call[:3] == ["stack", "group", "delete"] for call in read_az_calls(log_path))
    assert "Unmanaged resource: Microsoft.Compute/disks orphan-disk" in result.stdout
    assert "not empty" not in result.stdout.lower()


def test_verify_empty_reports_orphaned_group_role_assignments(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    existing_principal = "87654321-9abc-4def-8123-456789abcdef"
    env["AZ_DIRECTORY_OBJECTS"] = json.dumps(
        {"value": [{"id": existing_principal, "type": "ServicePrincipal"}]}
    )
    assignments_path = f"{env['AZ_GROUP_ID']}/providers/Microsoft.Authorization/roleAssignments"
    env["AZ_GROUP_ASSIGNMENTS"] = json.dumps(
        [
            {
                "id": f"{assignments_path}/orphan",
                "name": "orphan",
                "scope": env["AZ_GROUP_ID"],
                "principalType": "ServicePrincipal",
                "principalId": GUID,
                "roleDefinitionName": "Reader",
            },
            {
                "id": f"{assignments_path}/live",
                "name": "live",
                "scope": env["AZ_GROUP_ID"],
                "principalType": "ServicePrincipal",
                "principalId": existing_principal,
                "roleDefinitionName": "Reader",
            },
            {
                "id": f"{assignments_path}/inherited",
                "name": "inherited",
                "scope": "/subscriptions/active-subscription",
                "principalType": "ServicePrincipal",
                "principalId": existing_principal,
                "roleDefinitionName": "Reader",
            },
        ]
    )
    result = run_azure("verify-empty", env)
    assert result.returncode == 1
    assert "Orphaned role assignment: Reader" in result.stdout
    assert result.stdout.count("Orphaned role assignment:") == 1
    assert "assignment orphan" in result.stdout
    assert "inherited" not in result.stdout


def test_verify_empty_does_not_fail_when_directory_lookup_is_denied(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_DIRECTORY_LOOKUP_DENIED"] = "1"
    env["AZ_GROUP_ASSIGNMENTS"] = json.dumps(
        [
            {
                "id": (
                    f"{env['AZ_GROUP_ID']}/providers/Microsoft.Authorization/roleAssignments/live"
                ),
                "name": "live",
                "scope": env["AZ_GROUP_ID"],
                "principalType": "ServicePrincipal",
                "principalId": GUID,
                "roleDefinitionName": "Reader",
            }
        ]
    )
    result = run_azure("verify-empty", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("Orphaned role assignments were not verified") == 1


@pytest.mark.parametrize("shared_group", [False, True])
@pytest.mark.parametrize("mismatch", [None, "scope", "name", "type", "detector", "managed"])
def test_platform_down_removes_only_own_automatic_smart_detection(
    fake_az: tuple[dict[str, str], Path], shared_group: bool, mismatch: str | None
) -> None:
    """Limit automatic smart detection cleanup to the platform component, per section 12.9."""
    env, log_path = fake_az
    base = f"/subscriptions/{GUID}/resourceGroups/rg-test/providers"
    application_id = f"{base}/Microsoft.Insights/components/appi-cp-abc12345"
    rule_type = "Microsoft.AlertsManagement/smartDetectorAlertRules"
    group_type = "Microsoft.Insights/actionGroups"
    group_id = f"{base}/{group_type}/Application Insights Smart Detection"
    own_rule = {
        "id": f"{base}/{rule_type}/Failure Anomalies - appi-cp-abc12345",
        "name": "Failure Anomalies - appi-cp-abc12345",
        "type": rule_type,
        "properties": {
            "detector": {"id": "FailureAnomaliesDetector"},
            "scope": [application_id],
            "actionGroups": {"groupIds": []},
        },
    }
    if mismatch == "scope":
        own_rule["properties"]["scope"] = [application_id + "-other"]
    elif mismatch == "detector":
        own_rule["properties"]["detector"]["id"] = "OtherDetector"
    elif mismatch == "managed":
        env["AZ_MANAGED_IDS"] = json.dumps([own_rule["id"]])
    elif mismatch is not None:
        own_rule[mismatch] += "-other"
    other_rule = {
        "id": f"{base}/{rule_type}/Failure Anomalies - other",
        "name": "Failure Anomalies - other",
        "type": rule_type,
        "properties": {
            "detector": {"id": "FailureAnomaliesDetector"},
            "scope": [f"{base}/Microsoft.Insights/components/other"],
            "actionGroups": {"groupIds": []},
        },
    }
    env["AZ_APP_INSIGHTS_ID"] = json.dumps(application_id)
    env["AZ_SMART_RULES"] = json.dumps({"value": [own_rule, other_rule]})
    env["AZ_METRIC_ALERTS"] = json.dumps(
        {
            "value": [
                {
                    "id": f"/subscriptions/{GUID}/resourceGroups/other/providers/"
                    "Microsoft.Insights/metricAlerts/other",
                    "properties": {"actions": [{"actionGroupId": group_id.upper()}]},
                }
            ]
            if shared_group
            else []
        }
    )
    env["AZ_RESOURCES"] = json.dumps(
        [
            own_rule,
            other_rule,
            {"id": group_id, "name": "Application Insights Smart Detection", "type": group_type},
            {
                "id": group_id + "-other",
                "name": "Application Insights Smart Detection-other",
                "type": group_type,
            },
            {
                "id": f"{base}/Example/resources/Application Insights Smart Detection",
                "name": "Application Insights Smart Detection",
                "type": "Example/resources",
            },
        ]
    )
    result = run_azure("platform-down", env)
    assert result.returncode == 1, result.stdout + result.stderr
    calls = read_az_calls(log_path)
    deleted = {
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    }
    expected = {own_rule["id"]} if mismatch is None else set()
    if mismatch in (None, "managed") and not shared_group:
        expected.add(group_id)
    assert deleted == expected
    if mismatch is None and not shared_group:
        assert [
            call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
        ] == [group_id, own_rule["id"]]
        assert f"Deleted {group_type} Application Insights Smart Detection" in result.stdout
        assert f"Deleted {rule_type} Failure Anomalies - appi-cp-abc12345" in result.stdout
        assert group_id not in result.stdout
        assert own_rule["id"] not in result.stdout
    assert "Unmanaged resource:" in result.stdout
    stack_delete = next(
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "delete"]
    )
    assert all(
        index < stack_delete
        for index, call in enumerate(calls)
        if call[:2] == ["resource", "delete"]
    )
    assert GUID not in result.stdout.lower()


@pytest.mark.parametrize(
    "inventory", [{"value": [], "nextLink": "next-page"}, {"value": None}, None]
)
def test_platform_down_keeps_group_when_alert_references_cannot_be_listed(
    fake_az: tuple[dict[str, str], Path], inventory: dict[str, Any] | None
) -> None:
    """Keep an unverified action group without blocking teardown, per section 12.9."""
    env, log_path = fake_az
    base = f"/subscriptions/{GUID}/resourceGroups/rg-test/providers"
    application_id = f"{base}/Microsoft.Insights/components/appi-cp-abc12345"
    env["AZ_APP_INSIGHTS_ID"] = json.dumps(application_id)
    own_rule = {
        "id": f"{base}/Microsoft.AlertsManagement/smartDetectorAlertRules/"
        "Failure Anomalies - appi-cp-abc12345",
        "name": "Failure Anomalies - appi-cp-abc12345",
        "type": "Microsoft.AlertsManagement/smartDetectorAlertRules",
        "properties": {
            "detector": {"id": "FailureAnomaliesDetector"},
            "scope": [application_id],
            "actionGroups": {"groupIds": []},
        },
    }
    env["AZ_SMART_RULES"] = json.dumps({"value": [own_rule]})
    env["AZ_RESOURCES"] = json.dumps(
        [
            {
                "id": (
                    f"{base}/Microsoft.Insights/actionGroups/Application Insights Smart Detection"
                ),
                "name": "Application Insights Smart Detection",
                "type": "Microsoft.Insights/actionGroups",
            },
            own_rule,
        ]
    )
    if inventory is None:
        env["AZ_REST_FAIL_MATCH"] = "Microsoft.Insights/metricAlerts?"
    else:
        env["AZ_METRIC_ALERTS"] = json.dumps(inventory)
    result = run_azure("platform-down", env)
    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "Microsoft.Insights/actionGroups Application Insights Smart Detection kept because "
        "its references could not be verified."
    ) in result.stdout
    calls = read_az_calls(log_path)
    deletes = [call for call in calls if call[:2] == ["resource", "delete"]]
    assert [call[call.index("--ids") + 1] for call in deletes] == [own_rule["id"]]
    assert any(call[:3] == ["stack", "group", "delete"] for call in calls)
    assert "REST listing failed" not in result.stdout
    assert "Unmanaged resource: Microsoft.Insights/actionGroups" in result.stdout


@pytest.mark.parametrize(
    "inventory", [{"value": [], "nextLink": "next-page"}, {"value": None}, None]
)
def test_platform_down_keeps_smart_detection_when_rules_cannot_be_listed(
    fake_az: tuple[dict[str, str], Path], inventory: dict[str, Any] | None
) -> None:
    """Leave smart detection resources when their rules cannot be listed, per section 12.9."""
    env, log_path = fake_az
    env["AZ_APP_INSIGHTS_ID"] = json.dumps(
        f"/subscriptions/{GUID}/resourceGroups/rg-test/providers/"
        "Microsoft.Insights/components/appi-cp-abc12345"
    )
    if inventory is None:
        env["AZ_REST_FAIL_MATCH"] = "resourceGroups/rg-test/providers/Microsoft.AlertsManagement"
    else:
        env["AZ_SMART_RULES"] = json.dumps(inventory)
    result = run_azure("platform-down", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Smart detection resources kept because the rules could not be listed." in result.stdout
    assert "REST listing failed" not in result.stdout
    calls = read_az_calls(log_path)
    assert not any(call[:2] == ["resource", "delete"] for call in calls)
    assert any(call[:3] == ["stack", "group", "delete"] for call in calls)


def test_platform_whatif_prints_resource_names_types_and_change_types(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    result = run_azure("platform-whatif", env)
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    assert "vnet-cp-platform" in result.stdout
    assert "| vnet-cp-platform | Microsoft.Network/virtualNetworks | Create |" in result.stdout
    assert "| kv-cp-platform | Microsoft.KeyVault/vaults | Modify |" in result.stdout
    assert (
        "| snet-unchanged | Microsoft.Network/virtualNetworks/subnets | NoChange |" in result.stdout
    )
    assert "| nsg-deleted | Microsoft.Network/networkSecurityGroups | Delete |" in result.stdout
    assert "| nsg-detached | Microsoft.Network/networkSecurityGroups | Detach |" in result.stdout
    assert (
        "| cp-platform deny settings | Microsoft.Resources/deploymentStacks | Modify |"
        in result.stdout
    )
    assert GUID not in result.stdout.lower()
    parameters = json.loads(Path(env["AZ_PARAMETERS_LOG"]).read_text(encoding="utf-8"))[
        "parameters"
    ]
    assert parameters["location"]["value"] == "swedencentral"
    assert parameters["generation"]["value"] == "g123abc"
    calls = read_az_calls(log_path)
    whatif_call = next(call for call in calls if call[:3] == ["stack-whatif", "group", "create"])
    result_name = whatif_call[whatif_call.index("--name") + 1]
    assert re.fullmatch(r"cp-platform-whatif-[0-9a-f]{12}", result_name)
    assert whatif_call[whatif_call.index("--stack-id") + 1] == (
        f"{env['AZ_GROUP_ID']}/providers/Microsoft.Resources/deploymentStacks/cp-platform"
    )
    assert whatif_call[whatif_call.index("--template-file") + 1].endswith(
        "/infra/platform/main.bicep"
    )
    assert whatif_call[whatif_call.index("--parameters") + 1].startswith("@")
    assert whatif_call[whatif_call.index("--retention-interval") + 1] == "P1D"
    assert "--no-pretty-print" in whatif_call
    assert "-o" in whatif_call and whatif_call[whatif_call.index("-o") + 1] == "json"
    deletes = [call for call in calls if call[:3] == ["stack-whatif", "group", "delete"]]
    assert len(deletes) == 1
    assert deletes[0][deletes[0].index("--name") + 1] == result_name
    assert "--yes" in deletes[0]
    assert (
        Path(env["BICEP_INPUT_LOG"])
        .read_text(encoding="utf-8")
        .endswith("infra/platform/test.bicepparam")
    )


def test_platform_whatif_fidelity_uses_fidelity_parameters(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    result = run_azure("platform-whatif", env, "fidelity")
    skip_if_avm_registry_blocked(result)
    assert result.returncode == 0, result.stderr
    parameters = json.loads(Path(env["AZ_PARAMETERS_LOG"]).read_text(encoding="utf-8"))[
        "parameters"
    ]
    assert parameters["fidelityEdge"]["value"] is True
    call = next(
        call for call in read_az_calls(log_path) if call[:3] == ["stack-whatif", "group", "create"]
    )
    assert call[call.index("--parameters") + 1].startswith("@")
    assert (
        Path(env["BICEP_INPUT_LOG"])
        .read_text(encoding="utf-8")
        .endswith("infra/platform/fidelity.bicepparam")
    )


def test_platform_up_fidelity_uses_fidelity_parameters_and_progress_wait(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    env["AZ_STACK_RUNNING_READS"] = "2"
    env["CP_STALL_SECONDS"] = "1"
    env["CP_WAIT_INTERVAL"] = "0"
    timeout_path = Path(env["PATH"].split(os.pathsep)[0]) / "timeout"
    timeout_path.write_text(
        """#!/usr/bin/env bash
if [ "$2" = bash ] && [ "$3" = -c ]; then
  echo "Fixed deployment timeout was used." >&2
  exit 124
fi
exec /usr/bin/timeout "$@"
""",
        encoding="utf-8",
    )
    timeout_path.chmod(0o755)

    result = run_azure("platform-up", env, "fidelity")
    skip_if_avm_registry_blocked(result)

    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        Path(env["BICEP_INPUT_LOG"])
        .read_text(encoding="utf-8")
        .endswith("infra/platform/fidelity.bicepparam")
    )
    calls = read_az_calls(log_path)
    stack_create = next(call for call in calls if call[:3] == ["stack", "group", "create"])
    assert "--no-wait" in stack_create
    assert "platformProfile=fidelity" in stack_create
    assert any(
        call[:3] == ["stack", "group", "show"]
        and "--query" not in call
        and calls.index(call) > calls.index(stack_create)
        for call in calls
    )


def test_platform_up_fidelity_resumes_in_flight_stack_without_recreating(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    env["AZ_STACK_PROFILE"] = "fidelity"
    env["AZ_STACK_RUNNING_READS"] = "100000"
    env["CP_MAX_MINUTES"] = "1"
    env["CP_MAX_END_EPOCH"] = "4102444800"
    env["CP_STALL_SECONDS"] = "1200"
    env["CP_WAIT_INTERVAL"] = "0"
    date_path = Path(env["PATH"].split(os.pathsep)[0]) / "date"
    date_path.write_text(
        """#!/usr/bin/env bash
if [ "$1" = +%s ] && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
  [ -f "$AZ_STACK_CREATED.new" ]; then
  printf '%s\\n' "$CP_MAX_END_EPOCH"
else
  exec /usr/bin/date "$@"
fi
""",
        encoding="utf-8",
    )
    date_path.chmod(0o755)

    first_result = run_azure("platform-up", env, "fidelity")

    assert first_result.returncode == 75, first_result.stdout + first_result.stderr
    assert Path(env["AZ_STACK_CREATED"] + ".running").read_text().strip() != "0"
    first_creates = [
        call for call in read_az_calls(log_path) if call[:3] == ["stack", "group", "create"]
    ]
    assert len(first_creates) == 1

    Path(env["AZ_STACK_CREATED"] + ".running").write_text("3\n", encoding="utf-8")
    env["AZ_STACK_RUNNING_READS"] = "0"
    env.pop("CP_MAX_END_EPOCH")
    env.pop("CP_MAX_MINUTES")

    resumed_result = run_azure("platform-up", env, "fidelity")

    assert resumed_result.returncode == 0, resumed_result.stdout + resumed_result.stderr
    calls = read_az_calls(log_path)
    assert len([call for call in calls if call[:3] == ["stack", "group", "create"]]) == 1


def test_platform_up_fidelity_recreates_when_settled_generation_differs(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    env["AZ_STACK_PROFILE"] = "fidelity"
    env["AZ_SETTLED_GENERATION"] = "g456def"
    env["AZ_SETTLED_PROFILE"] = "fidelity"
    env["AZ_AFTER_CREATE_GENERATION"] = "g123abc"
    env["AZ_AFTER_CREATE_PROFILE"] = "fidelity"
    env["AZ_STACK_RUNNING_READS"] = "2"
    env["CP_WAIT_INTERVAL"] = "0"
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("2\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 0, result.stdout + result.stderr
    creates = [call for call in read_az_calls(log_path) if call[:3] == ["stack", "group", "create"]]
    assert len(creates) == 1
    assert "generation=g123abc" in creates[0]


def test_platform_up_fidelity_recreates_when_settled_tags_are_null(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_STACK_PROFILE": "fidelity",
            "AZ_STACK_RUNNING_READS": "2",
            "AZ_SETTLED_TAGS_JSON": "null",
            "CP_WAIT_INTERVAL": "0",
        }
    )
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("2\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 0, result.stdout + result.stderr
    creates = [call for call in read_az_calls(log_path) if call[:3] == ["stack", "group", "create"]]
    assert len(creates) == 1


@pytest.mark.parametrize("tags", ["[]", '"invalid"'])
def test_platform_up_fidelity_rejects_non_object_settled_tags(
    fake_az: tuple[dict[str, str], Path], tags: str
) -> None:
    env, log_path = fake_az
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_STACK_PROFILE": "fidelity",
            "AZ_STACK_RUNNING_READS": "2",
            "AZ_SETTLED_TAGS_JSON": tags,
            "CP_WAIT_INTERVAL": "0",
        }
    )
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("2\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 1
    assert "invalid tag data" in result.stdout + result.stderr
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


def test_platform_up_fidelity_retries_transient_settled_tag_read(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_STACK_PROFILE": "fidelity",
            "AZ_STACK_RUNNING_READS": "2",
            "AZ_TAGS_TRANSIENT_ONCE": "1",
            "CP_AZ_RETRY": "true",
            "CP_AZ_RETRY_DELAYS": "0 0 0",
            "CP_WAIT_INTERVAL": "0",
        }
    )
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("2\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 0, result.stdout + result.stderr
    calls = read_az_calls(log_path)
    tag_reads = [
        call
        for call in calls
        if call[:3] == ["stack", "group", "show"]
        and "--query" in call
        and call[call.index("--query") + 1] == "tags"
    ]
    assert len(tag_reads) == 2
    assert len([call for call in calls if call[:3] == ["stack", "group", "create"]]) == 0


def test_platform_up_fidelity_reports_permanent_settled_tag_read_failure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_STACK_PROFILE": "fidelity",
            "AZ_STACK_RUNNING_READS": "2",
            "AZ_TAGS_DENIED": "1",
            "CP_WAIT_INTERVAL": "0",
        }
    )
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("2\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert "Could not read settled tags for deployment stack cp-platform" in output
    assert "AuthorizationFailed" in output
    assert "<redacted>" in output
    assert "private-tag-read-details-0123456789-unredacted-content" not in output
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


@pytest.mark.parametrize("failed_state", ["Failed", "Canceled"])
def test_platform_up_fidelity_reports_and_retries_failed_in_flight_stack(
    fake_az: tuple[dict[str, str], Path], failed_state: str
) -> None:
    env, log_path = fake_az
    operation_details = "private-operation-message-that-must-not-be-printed-0123456789"
    env.update(
        {
            "AZ_STACK_GENERATION": "g123abc",
            "AZ_STACK_PROFILE": "fidelity",
            "AZ_STACK_STATE": failed_state,
            "AZ_STACK_RUNNING_READS": "1",
            "CP_WAIT_INTERVAL": "0",
            "AZ_DEPLOYMENT_ID": (
                "/subscriptions/test/resourceGroups/rg-test/providers/"
                "Microsoft.Resources/deployments/platform-deploy"
            ),
            "AZ_DEPLOYMENT_OPERATIONS": json.dumps(
                [
                    {
                        "properties": {
                            "provisioningState": "Failed",
                            "targetResource": {
                                "resourceType": "Microsoft.Network/virtualNetworks",
                                "resourceName": "vnet-test",
                            },
                            "statusCode": "BadRequest",
                            "statusMessage": {
                                "error": {
                                    "code": "BadRequest",
                                    "message": operation_details,
                                }
                            },
                        }
                    }
                ]
            ),
        }
    )
    Path(env["AZ_STACK_CREATED"]).touch()
    Path(env["AZ_STACK_CREATED"] + ".running").write_text("1\n", encoding="utf-8")

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 0, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert f"ended in state {failed_state.lower()}; retrying the update" in output
    assert "<redacted>" in output
    assert operation_details not in output
    assert (
        len([call for call in read_az_calls(log_path) if call[:3] == ["stack", "group", "create"]])
        == 1
    )


def test_platform_up_refuses_profile_change_while_site_stack_exists(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_PROFILE"] = "fidelity"
    env["AZ_STACKS_rg_test"] = '[{"name":"cp-site-r123abc"}]'

    result = run_azure("platform-up", env)

    assert result.returncode == 1
    assert "platform profile from fidelity" in result.stdout
    assert "Remove the sites and rerun ./deploy.sh platform-up fidelity" in result.stdout
    assert not any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log_path))


def test_platform_up_allows_rerunning_current_fidelity_profile(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_PROFILE"] = "fidelity"

    result = run_azure("platform-up", env, "fidelity")

    assert result.returncode == 0, result.stdout + result.stderr
    stack_create = next(
        call for call in read_az_calls(log_path) if call[:3] == ["stack", "group", "create"]
    )
    assert "platformProfile=fidelity" in stack_create


def test_platform_whatif_uses_the_platform_stack_settings_from_platform_up(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_STACK_GENERATION"] = "g123abc"
    up_result = run_azure("platform-up", env)
    skip_if_avm_registry_blocked(up_result)
    assert up_result.returncode == 0, up_result.stderr
    whatif_result = run_azure("platform-whatif", env)
    skip_if_avm_registry_blocked(whatif_result)
    assert whatif_result.returncode == 0, whatif_result.stderr

    calls = read_az_calls(log_path)
    up_call = next(call for call in calls if call[:3] == ["stack", "group", "create"])
    whatif_calls = [call for call in calls if call[:3] == ["stack-whatif", "group", "create"]]
    assert len(whatif_calls) == 2
    for whatif_call in whatif_calls:
        assert (
            up_call[up_call.index("--deny-settings-mode") + 1]
            == whatif_call[whatif_call.index("--deny-settings-mode") + 1]
            == "denyWriteAndDelete"
        )
        assert (
            up_call[up_call.index("--deny-settings-excluded-actions") + 1]
            == whatif_call[whatif_call.index("--deny-settings-excluded-actions") + 1]
        )
        assert (
            up_call[up_call.index("--action-on-unmanage") + 1]
            == whatif_call[whatif_call.index("--action-on-unmanage") + 1]
            == "deleteAll"
        )
    assert up_call[-2:] == ["--action-on-unmanage", "deleteAll"]


def test_platform_whatif_deletes_result_after_failure_without_exposing_identifiers(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_WHATIF_FAIL"] = "1"
    result = run_azure("platform-whatif", env)
    assert result.returncode == 1
    assert result.stdout.strip() == "DenyAssignmentCheckFailed"
    assert not result.stderr
    assert GUID not in (result.stdout + result.stderr).lower()
    calls = read_az_calls(log_path)
    assert any(call[:3] == ["stack-whatif", "group", "delete"] for call in calls)


def test_platform_whatif_omits_unchanged_deny_settings(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result_payload = json.loads(env["AZ_WHATIF"])
    result_payload["properties"]["changes"]["denySettingsChange"]["delta"] = []
    env["AZ_WHATIF"] = json.dumps(result_payload)

    result = run_azure("platform-whatif", env)
    assert result.returncode == 0, result.stderr
    assert "cp-platform deny settings" not in result.stdout
    assert "vnet-cp-platform" in result.stdout


def test_platform_whatif_uses_symbolic_name_without_resource_id(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result_payload = json.loads(env["AZ_WHATIF"])
    result_payload["properties"]["changes"]["resourceChanges"].append(
        {"symbolicName": "extensionResource", "changeType": "create"}
    )
    env["AZ_WHATIF"] = json.dumps(result_payload)

    result = run_azure("platform-whatif", env)
    assert result.returncode == 0, result.stderr
    assert "| extensionResource | unresolved | Create |" in result.stdout


def test_platform_whatif_hides_computed_names_and_explains_unsupported_changes(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result_payload = json.loads(env["AZ_WHATIF"])
    result_payload["properties"]["changes"]["resourceChanges"].extend(
        [
            {
                "id": (
                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                    "providers/Microsoft.Authorization/roleAssignments/[guid(...)]"
                ),
                "type": "Microsoft.Authorization/roleAssignments",
                "changeType": "unsupported",
            },
            {
                "id": (
                    f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                    "providers/Microsoft.Network/privateEndpoints/[format(...)]"
                ),
                "type": "Microsoft.Network/privateEndpoints",
                "changeType": "create",
            },
        ]
    )
    env["AZ_WHATIF"] = json.dumps(result_payload)

    result = run_azure("platform-whatif", env)
    assert result.returncode == 0, result.stderr
    assert "| unresolved | Microsoft.Authorization/roleAssignments | Unsupported |" in result.stdout
    assert "| unresolved | Microsoft.Network/privateEndpoints | Create |" in result.stdout
    assert "Rows marked Unsupported are role assignments" in result.stdout
    assert "[guid(...)]" not in result.stdout
    assert "[format(...)]" not in result.stdout


def test_platform_whatif_reports_error_in_result_properties(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result_payload = json.loads(env["AZ_WHATIF"])
    result_payload["properties"]["error"] = {"code": "DeploymentStackWhatIfFailed"}
    env["AZ_WHATIF"] = json.dumps(result_payload)

    result = run_azure("platform-whatif", env)
    assert result.returncode == 1
    assert result.stdout.strip() == "DeploymentStackWhatIfFailed"
    assert "vnet-cp-platform" not in result.stdout


def test_platform_whatif_rejects_an_unknown_result_shape_and_deletes_result(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_WHATIF"] = "{}"
    result = run_azure("platform-whatif", env)
    assert result.returncode == 1
    assert "unknown shape" in result.stdout
    assert any(call[:3] == ["stack-whatif", "group", "delete"] for call in read_az_calls(log_path))


def test_platform_whatif_rejects_unknown_profile(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    result = run_azure("platform-whatif", env, "unknown")
    assert result.returncode == 1
    assert "Usage: ./deploy.sh platform-whatif [fidelity]" in result.stdout
    assert not log_path.exists()


def test_platform_up_rejects_unknown_profile(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    result = run_azure("platform-up", env, "unknown")
    assert result.returncode == 1
    assert "Usage: ./deploy.sh platform-up [fidelity] [--force]" in result.stdout
    assert not log_path.exists()


@pytest.mark.parametrize("command", ["platform-up", "platform-whatif"])
def test_platform_commands_reject_invalid_bicep_parameters_without_exposing_output(
    fake_az: tuple[dict[str, str], Path],
    command: str,
) -> None:
    env, _ = fake_az
    env["CP_BICEP_OUTPUT"] = '{"parametersJson":{"secret":"sensitive payload"}}'
    result = run_azure(command, env)
    assert result.returncode == 1
    assert "Could not compile platform parameters." in result.stdout
    assert "sensitive payload" not in result.stdout + result.stderr
