from __future__ import annotations

import json
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest

from tests.infra.tools import compiled_template, require_tool

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "infra/tier-b"


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


def build(bicep: str, *arguments: str) -> dict[str, Any]:
    if len(arguments) == 3 and arguments[0:2] == ("build", "--stdout"):
        return json.loads(compiled_template(arguments[2], bicep))
    result = subprocess.run(  # noqa: S603
        [bicep, *arguments],
        capture_output=True,
        check=True,
        text=True,
    )
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def template(bicep: str) -> dict[str, Any]:
    return build(bicep, "build", "--stdout", str(SITE / "site.bicep"))


def test_site_template_and_parameter_file_compile(bicep: str) -> None:
    assert build(bicep, "build-params", "--stdout", str(SITE / "site.bicepparam"))


def test_audit_version_default_and_environment_parameter(
    bicep: str, template: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert template["parameters"]["auditExtensionVersion"]["defaultValue"] == ""
    monkeypatch.delenv("CP_AUDIT_EXTENSION_VERSION", raising=False)
    compiled = build(bicep, "build-params", "--stdout", str(SITE / "site.bicepparam"))
    assert json.loads(compiled["parametersJson"])["parameters"]["auditExtensionVersion"] == {
        "value": ""
    }
    monkeypatch.setenv("CP_AUDIT_EXTENSION_VERSION", "1.2.3")
    compiled = build(bicep, "build-params", "--stdout", str(SITE / "site.bicepparam"))
    assert json.loads(compiled["parametersJson"])["parameters"]["auditExtensionVersion"] == {
        "value": "1.2.3"
    }


def test_site_resources_are_run_tagged(template: dict[str, Any]) -> None:
    tags = template["variables"]["siteTags"]
    assert "'layer', 'tier-b-site'" in tags
    assert "'run', variables('checkedRun')" in tags
    untaggable = {
        "microsoft.authorization/roleassignments",
        "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials",
        "microsoft.network/privatednszones/a",
        "microsoft.resources/deployments",
    }
    for resource in template["resources"]:
        if resource["type"].lower() in untaggable:
            continue
        if resource["type"] == "Microsoft.Resources/deployments":
            continue
        assert resource["tags"] == "[variables('siteTags')]", resource["type"]


def test_cluster_roles_are_limited_to_the_connected_cluster(template: dict[str, Any]) -> None:
    roles = [
        resource
        for resource in template["resources"]
        if resource["type"].lower() == "microsoft.authorization/roleassignments"
    ]
    assert len(roles) == 2
    expected = [
        "00493d72-78f6-4148-b6c5-d3ce8e4799dd",
        "8393591c-06b9-48a2-a542-1bd6b377f6a2",
    ]
    assert all(
        role_id in role["properties"]["roleDefinitionId"]
        for role, role_id in zip(roles, expected, strict=True)
    )
    assert all("Microsoft.Kubernetes/connectedClusters" in role["scope"] for role in roles)
    forbidden = {
        "8e3af657-a8ff-443c-a75c-2fe8c4bcb635",
        "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9",
        "f58310d9-a9f6-439a-9e8d-f62e7b41a168",
    }
    assert not any(role_id in json.dumps(roles) for role_id in forbidden)
    assert all(role["properties"]["principalId"] == "[deployer().objectId]" for role in roles)


def test_sql_admin_password_is_secure_and_only_a_key_vault_reference(
    bicep: str, template: dict[str, Any]
) -> None:
    parameter = template["parameters"]["sqlAdminPassword"]
    assert parameter["type"].lower() == "securestring"
    assert "defaultValue" not in parameter
    compiled = build(bicep, "build-params", "--stdout", str(SITE / "site.bicepparam"))
    params = json.loads(compiled["parametersJson"])["parameters"]
    assert "reference" in params["sqlAdminPassword"]
    assert "value" not in params["sqlAdminPassword"]


def test_tier_b_adapter_uses_localbox_contract_values(template: dict[str, Any]) -> None:
    deployment = next(
        resource
        for resource in template["resources"]
        if resource["name"] == "[format('azure-local-{0}', variables('checkedRun'))]"
    )
    params = deployment["properties"]["parameters"]
    values = {name: item["value"] for name, item in params.items()}
    assert values["location"] == "[parameters('azureLocalInstanceLocation')]"
    assert values["vmSwitchName"] == "ConvergedSwitch(compute_management)"
    assert values["addressPrefix"] == "10.10.0.0/24"
    assert values["defaultGateway"] == "10.10.0.1"
    assert values["ipPoolStart"] == "10.10.0.101"
    assert values["ipPoolEnd"] == "10.10.0.199"
    assert values["controlPlaneIp"] == "10.10.0.5"
    assert values["sshPublicKey"] == "[parameters('sshPublicKey')]"
    assert values["sqlIpAddress"] == "[parameters('sqlIpAddress')]"
    assert values["identityMode"] == "workload-identity"
    assert values["configureCluster"] == "[parameters('configureCluster')]"
    assert values["kubernetesAuditEvents"] is True
    assert values["auditExtensionVersion"] == "[parameters('auditExtensionVersion')]"
    assert values["platformPath"] == "./azure-local-test"
    assert values["modelServingReleasePath"] == "./model-serving"
    assert values["localDataReleasePath"] == "./local-data-external"
    assert values["releasesSuspended"] == "[parameters('releasesSuspended')]"
    assert values["storageClass"] == "default"
    assert values["applicationNamespaces"] == [
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "evaluation-runner",
        "model-serving",
        "local-data",
    ]


def test_api_server_prefix_reaches_site_contract(template: dict[str, Any]) -> None:
    deployment = next(
        resource
        for resource in template["resources"]
        if resource["name"] == "[format('azure-local-{0}', variables('checkedRun'))]"
    )
    assert deployment["properties"]["parameters"]["addressPrefix"]["value"] == "10.10.0.0/24"
    adapter = deployment["properties"]["template"]
    prefix = "[parameters('addressPrefix')]"
    network = adapter["resources"]["logicalNetwork"]
    assert network["properties"]["parameters"]["addressPrefix"]["value"] == prefix
    assert adapter["variables"]["site"]["apiServerPrefix"] == prefix
    configuration = adapter["resources"]["clusterConfiguration"]
    assert configuration["properties"]["parameters"]["site"]["value"] == "[variables('site')]"


@pytest.mark.parametrize(
    ("path", "section"),
    [
        (ROOT / "infra/sites/azure-local/README.md", "| `apiServerPrefix` |"),
        (ROOT / "deploy/platform/README.md", "Flux post-build substitution"),
    ],
)
def test_api_server_prefix_documented_as_service_addresses(path: Path, section: str) -> None:
    content = path.read_text(encoding="utf-8")
    parts = content.splitlines() if section.startswith("|") else content.split("\n\n")
    text = next(part for part in parts if section in part)
    assert "`kubernetes` Service" in text
    assert "network policies match" in text
    assert "logical network" in text.lower()
    assert "control plane" in text


def test_operator_identity_and_private_dns(template: dict[str, Any]) -> None:
    credential = next(
        resource
        for resource in template["resources"]
        if resource["type"]
        == "Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials"
    )
    assert credential["properties"]["subject"] == (
        "system:serviceaccount:boundary-gateway:boundary-gateway"
    )
    assert credential["properties"]["audiences"] == ["api://AzureADTokenExchange"]
    assert credential["condition"] == "[not(empty(parameters('oidcIssuerUrl')))]"
    zone = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Network/privateDnsZones"
    )
    assert zone["name"] == "cp-tierb.internal"
    link = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Network/privateDnsZones/virtualNetworkLinks"
    )
    assert link["properties"]["registrationEnabled"] is False
    record = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Network/privateDnsZones/A"
    )
    assert "sqlIpAddress" in record["properties"]["aRecords"][0]["ipv4Address"]
