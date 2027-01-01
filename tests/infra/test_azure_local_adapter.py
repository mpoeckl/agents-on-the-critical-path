from __future__ import annotations

import json
import os
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any, cast

import pytest
from critical_path.core.configuration import load_yaml

from tests.infra.test_cluster_configuration import (
    EXPECTED_VARIABLES,
    _resolve_site_expression,
)
from tests.infra.tools import compiled_template, require_tool

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "infra/sites/azure-local"


def _build(bicep: str, path: Path, *, params: bool = False) -> dict[str, Any]:
    if not params:
        return json.loads(compiled_template(str(path), bicep))
    result = subprocess.run(  # noqa: S603
        [bicep, "build-params" if params else "build", str(path), "--stdout"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode and "BCP192" in result.stderr and os.getenv("INFRA_TOOLS_REQUIRED") != "1":
        pytest.skip("Bicep module restore is unavailable")
    result.check_returncode()
    assert "BCP081" not in result.stderr
    return cast(dict[str, Any], json.loads(result.stdout))


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


@pytest.fixture(scope="module")
def template(bicep: str) -> dict[str, Any]:
    return _build(bicep, SITE / "main.bicep")


@pytest.fixture(scope="module")
def example(bicep: str) -> dict[str, Any]:
    result = _build(bicep, SITE / "example.bicepparam", params=True)
    return {
        name: item["value"]
        for name, item in json.loads(result["parametersJson"])["parameters"].items()
        if "value" in item
    }


def _module_params(template: dict[str, Any], name: str) -> dict[str, Any]:
    return {
        key: value["value"]
        for key, value in template["resources"][name]["properties"]["parameters"].items()
    }


def _resources(template: dict[str, Any]) -> list[dict[str, Any]]:
    resources = template.get("resources", {})
    entries = resources.values() if isinstance(resources, dict) else resources
    result: list[dict[str, Any]] = []
    for resource in entries:
        result.append(resource)
        properties = resource.get("properties")
        if isinstance(properties, dict) and isinstance(properties.get("template"), dict):
            result.extend(_resources(properties["template"]))
    return result


def test_policy_extension_assignment_and_names_are_conditional(
    template: dict[str, Any],
) -> None:
    resources = _resources(template)
    condition = "[not(empty(parameters('policyExtensionVersion')))]"
    policy_extension = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.KubernetesConfiguration/extensions"
        and resource.get("properties", {}).get("extensionType") == "microsoft.policyinsights"
    )
    assert policy_extension["condition"] == condition

    approved_registries = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and resource.get("name") == "localZoneApprovedRegistries"
    )
    assert approved_registries["condition"] == condition

    extensions = next(
        resource
        for resource in resources
        if resource.get("type") == "Microsoft.Resources/deployments"
        and resource.get("name") == "localZoneExtensions"
    )["properties"]["template"]
    assert extensions["outputs"]["names"]["value"] == (
        "[concat(createArray('flux'), if(empty(parameters('policyExtensionVersion')), "
        "createArray(), createArray('azurepolicy')), createArray('azuremonitor-containers'))]"
    )


def test_empty_policy_extension_version_builds_from_parameter_copy(
    bicep: str, tmp_path: Path
) -> None:
    source = (SITE / "example.bicepparam").read_text(encoding="utf-8")
    using_path = "using './main.bicep'"
    assert source.count(using_path) == 1
    template_path = Path(os.path.relpath(SITE / "main.bicep", tmp_path)).as_posix()
    copied_source = source.replace(using_path, f"using '{template_path}'")
    copied_source, count = re.subn(
        r"^param policyExtensionVersion = '[^']*'$",
        "param policyExtensionVersion = ''",
        copied_source,
        count=1,
        flags=re.MULTILINE,
    )
    assert count == 1
    path = tmp_path / "empty-policy.bicepparam"
    path.write_text(copied_source, encoding="utf-8")
    compiled = _build(bicep, path, params=True)
    parameters = json.loads(compiled["parametersJson"])["parameters"]
    assert parameters["policyExtensionVersion"]["value"] == ""


def test_resource_walker_handles_expression_properties() -> None:
    template = {
        "resources": {
            "expression": {"type": "example/one", "properties": "[variables('properties')]"},
            "nested": {
                "type": "example/two",
                "properties": {
                    "template": {"resources": [{"type": "example/three", "properties": {}}]}
                },
            },
        }
    }
    assert [resource["type"] for resource in _resources(template)] == [
        "example/one",
        "example/two",
        "example/three",
    ]


def test_module_references_are_in_bom() -> None:
    references = {
        reference
        for path in SITE.rglob("*.bicep")
        for reference in re.findall(
            r"\bmodule\s+\w+\s+'(br/public:avm/[^']+)'", path.read_text(encoding="utf-8")
        )
    }
    entries = load_yaml(ROOT / "infra/bom.yaml")["azureLocal"]
    recorded = {entry["source"] for entry in entries if entry["source"].startswith("br/public:")}
    assert references
    assert references == recorded
    for entry in entries:
        if entry["source"] in references:
            assert entry["source"] == f"br/public:{entry['name']}:{entry['version']}"


def test_network_and_cluster(template: dict[str, Any]) -> None:
    network = _module_params(template, "logicalNetwork")
    assert network["ipAllocationMethod"] == "Static"
    assert network["ipPools"][0] == {
        "ipPoolType": "vm",
        "start": "[parameters('ipPoolStart')]",
        "end": "[parameters('ipPoolEnd')]",
    }
    assert network["ipPools"][1] == {
        "ipPoolType": "vm",
        "start": "[parameters('sqlIpAddress')]",
        "end": "[parameters('sqlIpAddress')]",
    }
    connected = template["resources"]["connectedCluster"]
    assert "existing" not in connected
    assert connected["kind"] == "ProvisionedCluster"
    assert connected["identity"]["type"] == "SystemAssigned"
    assert connected["properties"]["agentPublicKeyCertificate"] == ""
    assert connected["properties"]["aadProfile"]["enableAzureRBAC"] is True
    expected_workload_identity = "[equals(parameters('identityMode'), 'workload-identity')]"
    assert connected["properties"]["oidcIssuerProfile"]["enabled"] == expected_workload_identity
    assert (
        connected["properties"]["securityProfile"]["workloadIdentity"]["enabled"]
        == expected_workload_identity
    )
    instance = template["resources"]["cluster"]
    assert instance["type"] == "Microsoft.HybridContainerService/provisionedClusterInstances"
    assert instance["extendedLocation"] == {
        "type": "CustomLocation",
        "name": "[parameters('customLocationId')]",
    }
    cluster = instance["properties"]
    assert cluster["linuxProfile"]["ssh"]["publicKeys"][0]["keyData"] == (
        "[parameters('sshPublicKey')]"
    )
    assert cluster["networkProfile"]["networkPolicy"] == "calico"
    assert cluster["storageProfile"]["nfsCsiDriver"]["enabled"] is False
    assert cluster["storageProfile"]["smbCsiDriver"]["enabled"] is False
    assert "concat(variables('pools'), variables('gpuPools'))" in cluster["agentPoolProfiles"]
    pools = template["variables"]["pools"]
    assert [pool["name"] for pool in pools] == ["system", "app"]
    for pool in pools:
        assert "nodePoolLabels" in json.dumps(pool["nodeLabels"])
    gpu = str(template["variables"]["gpuPools"])
    assert "gpuNodeCount" in gpu and "gpu" in gpu and "nodePoolLabels" in gpu
    resources = _resources(template)
    assert any(
        item["type"].lower() == "microsoft.kubernetes/connectedclusters"
        and item.get("kind") == "ProvisionedCluster"
        for item in resources
    )
    assert any(
        item["type"].lower() == "microsoft.hybridcontainerservice/provisionedclusterinstances"
        for item in resources
    )


def test_staged_configuration_and_identity_defaults(template: dict[str, Any]) -> None:
    parameters = template["parameters"]
    assert parameters["identityMode"]["defaultValue"] == "certificate"
    assert parameters["identityMode"]["allowedValues"] == ["certificate", "workload-identity"]
    assert parameters["configureCluster"]["defaultValue"] is True
    assert parameters["platformPath"]["defaultValue"] == "./azure-local"
    assert parameters["extraNamespaceVariables"]["defaultValue"] == {}
    assert parameters["modelServingReleasePath"]["defaultValue"] == "./model-serving"
    assert parameters["localDataReleasePath"]["defaultValue"] == "./local-data"
    assert template["resources"]["clusterConfiguration"]["condition"] == (
        "[parameters('configureCluster')]"
    )
    configuration = _module_params(template, "clusterConfiguration")
    assert configuration["platformPath"] == "[parameters('platformPath')]"
    assert configuration["extraNamespaceVariables"] == "[parameters('extraNamespaceVariables')]"
    assert configuration["modelServingReleasePath"] == "[parameters('modelServingReleasePath')]"
    assert configuration["localDataReleasePath"] == "[parameters('localDataReleasePath')]"
    assert template["variables"]["site"]["identityMode"] == "[parameters('identityMode')]"


def test_kubernetes_audit_resources(template: dict[str, Any], example: dict[str, Any]) -> None:
    parameters = template["parameters"]
    assert parameters["kubernetesAuditEvents"]["defaultValue"] is True
    assert parameters["auditExtensionVersion"]["defaultValue"] == ""
    assert example["kubernetesAuditEvents"] is True
    assert example["auditExtensionVersion"] == ""
    extension = template["resources"]["auditExtension"]
    diagnostics = template["resources"]["auditDiagnostics"]
    condition = "[and(parameters('configureCluster'), parameters('kubernetesAuditEvents'))]"
    scope = template["resources"]["arcNetworking"]["scope"]
    for resource in (extension, diagnostics):
        assert resource["condition"] == condition
        assert resource["scope"] == scope
    assert extension["type"] == "Microsoft.KubernetesConfiguration/extensions"
    assert extension["apiVersion"] == "2025-03-01"
    assert extension["name"] == "aksarc-azuremonitor"
    assert extension["identity"] == {"type": "SystemAssigned"}
    assert extension["properties"] == {
        "extensionType": "Microsoft.AKSArc.AzureMonitor",
        "releaseTrain": "stable",
        "autoUpgradeMinorVersion": "[empty(parameters('auditExtensionVersion'))]",
        "version": "[if(empty(parameters('auditExtensionVersion')), null(), "
        "parameters('auditExtensionVersion'))]",
    }
    assert "cluster" in extension["dependsOn"]
    assert "arcNetworking" in extension["dependsOn"]
    assert "clusterConfiguration" in extension["dependsOn"]
    assert diagnostics["type"] == "Microsoft.Insights/diagnosticSettings"
    assert diagnostics["apiVersion"] == "2021-05-01-preview"
    assert diagnostics["name"] == "kubernetes-audit"
    assert diagnostics["properties"] == {
        "workspaceId": "[parameters('logAnalyticsWorkspaceId')]",
        "logAnalyticsDestinationType": "Dedicated",
        "logs": [{"category": "kube-audit-admin", "enabled": True}],
    }
    assert "auditExtension" in diagnostics["dependsOn"]


def test_networking_and_sql(template: dict[str, Any]) -> None:
    network = template["resources"]["arcNetworking"]["properties"]
    assert network["extensionType"] == "microsoft.arcnetworking"
    assert network["releaseTrain"] == "stable"
    assert network["autoUpgradeMinorVersion"] is False
    assert network["version"] == "[parameters('arcNetworkingExtensionVersion')]"
    assert template["parameters"]["arcNetworkingExtensionVersion"]["minLength"] == 1
    assert network["configurationSettings"]["k8sRuntimeFpaObjectId"] == (
        "[parameters('k8sRuntimeFpaObjectId')]"
    )
    resources = _resources(template)
    assert "sqlNetworkInterface" in template["resources"]["cluster"]["dependsOn"]
    lb = next(
        item
        for item in resources
        if item["type"].lower() == "microsoft.kubernetesruntime/loadbalancers"
    )
    assert lb["properties"]["addresses"] == "[parameters('loadBalancerAddresses')]"
    assert lb["properties"]["advertiseMode"] == "[parameters('advertiseMode')]"
    machine = template["resources"]["sqlMachine"]
    assert machine["kind"] == "HCI"
    assert machine["identity"]["type"] == "SystemAssigned"
    vm = template["resources"]["sqlVm"]["properties"]
    assert vm["securityProfile"]["uefiSettings"]["secureBootEnabled"] is True
    assert vm["securityProfile"]["securityType"] == "TrustedLaunch"
    assert vm["securityProfile"]["enableTPM"] is True
    assert vm["storageProfile"]["osDisk"]["osType"] == "Windows"
    assert "linuxConfiguration" not in vm["osProfile"]
    assert vm["osProfile"]["windowsConfiguration"] == {
        "provisionVMAgent": True,
        "provisionVMConfigAgent": True,
        "enableAutomaticUpdates": False,
    }
    extension = _module_params(template, "sqlExtension")
    assert extension["publisher"] == "Microsoft.AzureData"
    assert extension["name"] == extension["type"] == "WindowsAgent.SqlServer"
    assert extension["typeHandlerVersion"] == "[parameters('sqlExtensionVersion')]"
    assert extension["settings"]["LicenseType"] == "[parameters('sqlLicenseType')]"
    assert extension["settings"]["SqlManagement"] == {"IsEnabled": True}
    assert extension["autoUpgradeMinorVersion"] is False
    assert extension["enableAutomaticUpgrade"] is False


def test_sql_admin_password_is_secure_and_used_only_for_vm(template: dict[str, Any]) -> None:
    def keys(value: Any) -> list[str]:
        if isinstance(value, dict):
            return list(value) + [key for child in value.values() for key in keys(child)]
        if isinstance(value, list):
            return [key for child in value for key in keys(child)]
        return []

    parameter = template["parameters"]["sqlAdminPassword"]
    assert parameter["type"].lower() == "securestring"
    assert "defaultValue" not in parameter
    assert template["resources"]["sqlVm"]["properties"]["osProfile"]["adminPassword"] == (
        "[parameters('sqlAdminPassword')]"
    )
    assert json.dumps(template).count("parameters('sqlAdminPassword')") == 1
    assert "sqlAdminPassword" not in json.dumps(template["outputs"])
    assert {key for key in keys(template) if "password" in key.lower()} == {
        "sqlAdminPassword",
        "adminPassword",
    }


def test_example_password_is_a_key_vault_reference(bicep: str) -> None:
    result = _build(bicep, SITE / "example.bicepparam", params=True)
    password = json.loads(result["parametersJson"])["parameters"]["sqlAdminPassword"]
    assert password == {
        "reference": {
            "keyVault": {
                "id": "/subscriptions/00000000-0000-0000-0000-000000000000"
                "/resourceGroups/example-rg/providers/Microsoft.KeyVault/vaults/example-vault"
            },
            "secretName": "sql-admin-password",
        }
    }


def test_contract_and_example_variables(
    bicep: str, template: dict[str, Any], example: dict[str, Any]
) -> None:
    site = template["variables"]["site"]
    assert site["identityMode"] == "[parameters('identityMode')]"
    assert site["gatewayClass"] == "istio"
    assert site["apiServerPrefix"] == "[parameters('addressPrefix')]"
    assert "sqlHostName" in site["sqlEndpoint"] and ",1433" in site["sqlEndpoint"]
    assert _module_params(template, "clusterConfiguration")["site"] == "[variables('site')]"
    assert (
        _module_params(template, "clusterConfiguration")["releasesSuspended"]
        == "[parameters('releasesSuspended')]"
    )
    assert example.get("releasesSuspended", False) is False
    assert set(template["outputs"]) == {
        "clusterResourceId",
        "extensionNames",
        "fluxConfigurationNames",
    }
    evaluated_site = {
        **{
            key: example[key]
            for key in (
                "nodePoolLabels",
                "storageClass",
                "loadBalancerClass",
                "modelServingNamespace",
                "modelEndpoints",
                "registry",
                "egress",
                "dnsServers",
                "privateEndpointPrefix",
                "operatorNetworkPrefix",
                "exchangeNamespace",
                "gatewayTenantId",
                "gatewayClientId",
            )
        },
        "gatewayClass": "istio",
        "identityMode": example["identityMode"],
        "sqlEndpoint": f"{example['sqlHostName']},1433",
        "sqlServerPrefix": f"{example['sqlIpAddress']}/32",
        "sqlAuthentication": "sql-login",
        "apiServerPrefix": example["addressPrefix"],
    }
    for key in evaluated_site.keys() - {
        "gatewayClass",
        "identityMode",
        "sqlEndpoint",
        "sqlAuthentication",
        "sqlServerPrefix",
        "apiServerPrefix",
    }:
        assert site[key] == f"[parameters('{key}')]"
    assert "sqlIpAddress" in site["sqlServerPrefix"] and "/32" in site["sqlServerPrefix"]
    contract = _build(bicep, ROOT / "infra/local-zone/contract.bicep")
    expressions = next(
        function["members"]["siteVariables"]["output"]["value"]
        for function in contract["functions"]
        if "siteVariables" in function["members"]
    )
    assert set(expressions) == EXPECTED_VARIABLES
    variables = {
        name: _resolve_site_expression(expression, evaluated_site)
        for name, expression in expressions.items()
    }
    assert len(variables) == 30
    assert variables["SITE_QUOTE"] == '"'
    assert variables["SITE_EGRESS_PROXY_PREFIX"] == "192.0.2.0/24"
    assert variables["SITE_EGRESS_PROXY_PORT"] == "3128"
    assert variables["SITE_IDENTITY_MODE"] == "certificate"
    assert variables["SITE_GATEWAY_CLASS"] == "istio"
    assert variables["SITE_SQL_ENDPOINT"] == "sql.example.invalid,1433"
    assert variables["SITE_SQL_SERVER_PREFIX"] == "192.0.2.11/32"
    assert variables["SITE_MODEL_SERVING_NAMESPACE"] == "foundry-local"
    assert variables["SITE_API_SERVER_PREFIX"] == "192.0.2.0/24"
    assert example["gpuNodeCount"] == 0


def test_tier_b_contract_includes_release_namespaces_and_azure_local_storage(
    bicep: str,
) -> None:
    template = _build(bicep, ROOT / "infra/tier-b/site.bicep")
    resources = template["resources"]
    entries = resources.values() if isinstance(resources, dict) else resources
    deployment = next(
        entry
        for entry in entries
        if entry.get("type") == "Microsoft.Resources/deployments"
        and "storageClass" in entry.get("properties", {}).get("parameters", {})
    )
    parameters = deployment["properties"]["parameters"]
    assert parameters["storageClass"]["value"] == "default"
    namespaces = parameters["applicationNamespaces"]["value"]
    assert "model-serving" in namespaces
    assert "local-data" in namespaces
    assert "release-check" not in namespaces
