"""Tests for the nested Azure Local Tier B template."""

from __future__ import annotations

import json
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import compiled_template, require_tool

ROOT = Path(__file__).resolve().parents[2]
TIER_B = ROOT / "infra/tier-b"
LOCALBOX_COMMIT = "7d50a3e0f50800527909a725b3dcda5d1217178f"
FORBIDDEN_ROLE_IDS = {
    "8e3af657-a8ff-443c-a75c-2fe8c4bcb635",
    "18d7d88d-d35e-4fb5-a5c3-7773c20a72d9",
    "f58310d9-a9f6-439a-9e8d-f62e7b41a168",
}
REQUIRED_ROLE_IDS = {
    "b24988ac-6180-42a0-ab88-20f7382dd24c",
    "bda0d508-adf1-4af0-9c28-88919fc3ae06",
    "acdd72a7-3385-48ef-bd42-f606fba81ae7",
    "8b54135c-b56d-4d72-a534-26097cfdc8d8",
    "b86a8fe4-44ce-4948-aee5-eccb2c155cd7",
    "f25e0fa2-a7c8-4377-a976-54943a77a395",
    "17d1049b-9a84-46fb-8f53-869881c3d3ab",
    "b64e21ea-ac4e-4cdf-9dc9-5b892992bee7",
    "cd570a14-e51a-42ad-bac8-bafd67325302",
}


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


def build(bicep: str, *arguments: str) -> str:
    if len(arguments) == 3 and arguments[0:2] == ("build", "--stdout"):
        return compiled_template(arguments[2], bicep)
    result = subprocess.run(  # noqa: S603
        [bicep, *arguments],
        capture_output=True,
        check=True,
        text=True,
    )
    return result.stdout


@pytest.fixture(scope="module")
def template(bicep: str) -> dict[str, Any]:
    return json.loads(build(bicep, "build", "--stdout", str(TIER_B / "main.bicep")))


def test_tier_b_template_and_parameter_file_compile(bicep: str) -> None:
    assert json.loads(build(bicep, "build-params", str(TIER_B / "test.bicepparam"), "--stdout"))


def test_tier_b_parameters_outputs_and_localbox_pin(template: dict[str, Any]) -> None:
    assert {
        "run",
        "location",
        "azureLocalInstanceLocation",
        "vmSize",
        "adminUsername",
        "adminPassword",
        "azureLocalProviderObjectId",
        "platformVnetId",
        "resolverInboundIp",
        "logAnalyticsWorkspaceName",
        "localBoxCommit",
        "localBoxSourceUrl",
        "tags",
    } <= set(template["parameters"])
    assert template["parameters"]["adminPassword"]["type"] == "securestring"
    assert set(template["outputs"]) == {
        "vmName",
        "vnetId",
        "stagingStorageAccountName",
        "azureLocalInstanceLocation",
        "localBoxCommit",
    }
    source = (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert LOCALBOX_COMMIT in source
    assert (
        "var templateBaseUrl = "
        "'https://raw.githubusercontent.com/microsoft/azure_arc/"
        "${checkedCommit}/azure_jumpstart_localbox/'"
    ) in source
    assert re.search(r"localBoxCommit string", source)
    assert "var templateUrl = checkedSourceUrl" in source


def test_tier_b_resources_are_tagged_and_network_is_private(template: dict[str, Any]) -> None:
    resources = template["resources"]
    untaggable = {
        "microsoft.authorization/roleassignments",
        "microsoft.compute/virtualmachines/extensions",
        "microsoft.network/virtualnetworks/virtualnetworkpeerings",
        "microsoft.resources/deployments",
    }
    for resource in resources:
        if resource["type"].lower() in untaggable:
            continue
        assert resource["tags"] == "[variables('tierTags')]", resource["type"]

    nsg = next(
        resource
        for resource in resources
        if resource["type"].lower().endswith("networksecuritygroups")
    )
    assert nsg["properties"]["securityRules"] == []
    nic = next(
        resource for resource in resources if resource["type"].lower().endswith("networkinterfaces")
    )
    ip_config = nic["properties"]["ipConfigurations"][0]["properties"]
    assert "publicIPAddress" not in ip_config
    assert "Microsoft.Network/natGateways" in {resource["type"] for resource in resources}
    assert "Microsoft.Network/publicIPAddresses" in {resource["type"] for resource in resources}
    storage = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Storage/storageAccounts"
    )
    assert storage["properties"]["allowBlobPublicAccess"] is False
    assert storage["properties"]["minimumTlsVersion"] == "TLS1_2"
    source = (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert "layer: 'tier-b'" in source
    assert "run: checkedRun" in source
    assert "governanceTags" not in source
    assert "CostControl" not in source
    assert "SecurityControl" not in source


def test_tier_b_peerings_and_least_privilege_roles(template: dict[str, Any]) -> None:
    resources = template["resources"]
    peerings = [
        resource
        for resource in resources
        if resource["type"].lower().endswith("virtualnetworkpeerings")
    ]
    assert len(peerings) == 1
    assert "to-platform" in peerings[0]["name"]
    remote = next(
        resource for resource in resources if resource["type"] == "Microsoft.Resources/deployments"
    )
    remote_peerings = [
        resource
        for resource in remote["properties"]["template"]["resources"]
        if resource["type"].lower().endswith("virtualnetworkpeerings")
    ]
    assert len(remote_peerings) == 1
    assert "peer-platform-to-tierb-" in remote["properties"]["parameters"]["peeringName"]["value"]

    role_ids = set(re.findall(r"'([0-9a-f-]{36})'", (TIER_B / "main.bicep").read_text()))
    assert role_ids == REQUIRED_ROLE_IDS
    assert not role_ids & FORBIDDEN_ROLE_IDS


def test_bootstrap_password_is_only_in_protected_extension_settings(
    template: dict[str, Any],
) -> None:
    extension = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Compute/virtualMachines/extensions"
    )
    assert "adminPassword" not in json.dumps(extension["properties"]["settings"])
    protected = json.dumps(extension["properties"]["protectedSettings"])
    assert "adminPassword" in protected
    assert "base64" in protected
    assert LOCALBOX_COMMIT in (TIER_B / "test.bicepparam").read_text(encoding="utf-8")
    assert "autoDeployClusterResource true" in (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert "autoUpgradeClusterResource false" in (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert "-deployAKSArc false" in (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert "-governResourceTags" not in (TIER_B / "main.bicep").read_text(encoding="utf-8")


def test_tier_b_vm_and_computer_name_fit_windows_limits(template: dict[str, Any]) -> None:
    vm = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Compute/virtualMachines"
    )
    assert vm["name"] == "[format('tierb-{0}', variables('checkedRun'))]"
    assert vm["properties"]["osProfile"]["computerName"] == vm["name"]
    assert len("tierb-rabcdef") <= 15
    source = (TIER_B / "main.bicep").read_text(encoding="utf-8")
    assert "name: 'tierb-${checkedRun}-nic'" in source
    assert "name: 'tierb-${checkedRun}-OSDisk'" in source
    assert "name: 'tierb-${checkedRun}-DataDisk_${disk}'" in source


def test_tier_b_vm_disks_are_deleted_with_the_host(template: dict[str, Any]) -> None:
    vm = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Compute/virtualMachines"
    )
    storage_profile = vm["properties"]["storageProfile"]
    assert storage_profile["osDisk"]["deleteOption"] == "Delete"
    disks = storage_profile["copy"]
    data_disks = next(disk for disk in disks if disk["name"] == "dataDisks")
    assert data_disks["count"] == "[length(range(0, 8))]"
    assert data_disks["input"]["deleteOption"] == "Delete"


def test_tier_b_bom_pins_the_nested_instance_image() -> None:
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    image = next(
        entry for entry in bom["azureLocal"] if entry["name"] == "Azure Local nested instance image"
    )
    assert image["version"] == "2608"
    assert image["source"] == "https://azlocalvhds.blob.core.windows.net/images/AzLocal2608.vhdx"
    assert image["validatedIn"] == ["tier-b"]
