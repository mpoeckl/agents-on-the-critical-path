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

from tests.infra.tools import require_tool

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
  "group show "*)
    if [ "$query" = "id" ]; then
      printf '%s\\n' "$AZ_GROUP_ID"
    fi
    ;;
  "identity list "*) printf '%s\\n' "${AZ_PRINCIPAL_ID:-12345678-9abc-4def-8123-456789abcdef}" ;;
  "role assignment list")
    if [[ "$query" == *"Azure Deployment Stack Owner"* ]]; then
      printf '%s\\n' "${AZ_ROLE_OWNER:-None}"
    else
      printf '%s\\n' "${AZ_ROLE_POLICY:-None}"
    fi
    ;;
  "role assignment create") exit 0 ;;
  "stack group show")
    case "$query" in
      tags.generation) printf '%s\\n' "${AZ_STACK_GENERATION:-None}" ;;
      provisioningState) printf '%s\\n' "${AZ_STACK_STATE:-Succeeded}" ;;
      outputs.suffix.value) printf '%s\\n' "abc12345" ;;
      outputs) printf '%s\\n' "$AZ_STACK_OUTPUTS" ;;
    esac
    ;;
  "stack group list")
    variable="AZ_STACKS_${resource_group//-/_}"
    printf '%s\\n' "${!variable:-${AZ_STACKS:-[]}}"
    ;;
  "stack group delete") exit 0 ;;
  "stack-whatif group create")
    if [ "${AZ_WHATIF_FAIL:-0}" = 1 ]; then
      echo "ERROR: (DenyAssignmentCheckFailed) blocked resource $AZ_GROUP_ID" >&2
      exit 1
    fi
    printf '%s\\n' "$AZ_WHATIF"
    ;;
  "stack-whatif group delete") exit 0 ;;
  "vm get-instance-view "*) printf '%s\\n' "${AZ_VM_STATE:-PowerState/running}" ;;
  "vm deallocate "*) [ "${AZ_DEALLOCATE_FAIL:-0}" != 1 ] || exit 1 ;;
  "resource show "*) printf '%s\\n' "ResourceNotFound" >&2; exit 1 ;;
  "acr token credential")
    printf '%s\\n' '{"passwords":[{"name":"password1","value":"fake-password"}]}'
    ;;
  "rest "*) exit 0 ;;
  "deployment group what-if")
    printf '%s\\n' "$AZ_WHATIF"
    ;;
  resource\\ list\\ *)
    if [[ " $* " == *" --tag "* && " $* " == *" --resource-group "* ]]; then
      echo "ERROR: you cannot use '--tag' with '--resource-group'" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_RESOURCES:-[]}"
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log_path),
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


def test_platform_up_assigns_only_missing_roles_and_hides_identifiers(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env.update({"AZ_STACK_GENERATION": "g123abc", "AZ_ROLE_OWNER": "already-assigned"})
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
    assert "Resource Policy Contributor" in arguments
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
    ):
        assert action in excluded
    # Azure defines no join action for virtual network gateways; an action that does not exist
    # must not be part of the deny settings.
    assert "Microsoft.Network/virtualNetworkGateways/join/action" not in excluded


def test_platform_up_generates_a_generation_and_grants_both_roles_when_missing(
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
    assert len(role_creates) == 2
    assert GUID not in result.stdout.lower()


@pytest.mark.parametrize(
    "stacks",
    [
        '[{"name":"cp-cloud"}]',
        '[{"name":"cp-site-r1a2b3c"}]',
    ],
)
def test_platform_down_refuses_while_dependent_stacks_exist(
    fake_az: tuple[dict[str, str], Path], stacks: str
) -> None:
    env, log_path = fake_az
    env["AZ_STACKS_rg_test"] = stacks
    result = run_azure("platform-down", env)
    assert result.returncode == 1
    assert "/azure sweep --all" in result.stdout
    assert "/azure cloud-zone-down" in result.stdout
    assert not any(call[:3] == ["stack", "group", "delete"] for call in read_az_calls(log_path))


def test_platform_down_lists_remaining_platform_resources(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    env["AZ_RESOURCES"] = json.dumps(
        [
            {
                "name": "kv-cp-abc12345",
                "type": "Microsoft.KeyVault/vaults",
                "tags": {"layer": "platform"},
            },
            {"name": "unrelated", "type": "Example/resource", "tags": None},
        ]
    )
    result = run_azure("platform-down", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(call[:3] == ["stack", "group", "delete"] for call in read_az_calls(log_path))
    assert "| kv-cp-abc12345 | Microsoft.KeyVault/vaults |" in result.stdout
    assert "unrelated" not in result.stdout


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
    whatif_call = next(call for call in calls if call[:3] == ["stack-whatif", "group", "create"])
    assert (
        up_call[up_call.index("--deny-settings-mode") + 1]
        == whatif_call[whatif_call.index("--deny-settings-mode") + 1]
        == "denyWriteAndDelete"
    )
    assert (
        up_call[up_call.index("--deny-settings-excluded-actions") + 1]
        == whatif_call[whatif_call.index("--deny-settings-excluded-actions") + 1]
    )
    assert up_call[-2:] == ["--action-on-unmanage", "deleteAll"]
    assert (
        up_call[up_call.index("--action-on-unmanage") + 1]
        == whatif_call[whatif_call.index("--action-on-unmanage") + 1]
        == "deleteAll"
    )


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
    assert "Usage: /azure platform-whatif [fidelity]" in result.stdout
    assert not log_path.exists()


def test_platform_up_refuses_profile_argument(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    result = run_azure("platform-up", env, "fidelity")
    assert result.returncode == 1
    assert "Usage: /azure platform-up" in result.stdout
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
