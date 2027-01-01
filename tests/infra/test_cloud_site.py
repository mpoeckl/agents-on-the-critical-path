# ruff: noqa: S603, S607

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess  # noqa: S404
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from tests.infra.tools import compiled_template, require_tool

ROOT = Path(__file__).resolve().parents[2]
CLOUD = ROOT / "infra/sites/cloud"
UP = ROOT / "scripts/azure-ops.d/site-up.sh"
DOWN = ROOT / "scripts/azure-ops.d/site-down.sh"
SWEEP = ROOT / "scripts/azure-ops.d/sweep.sh"
RUN = "r1a2b3c"
SITE_VARIABLES = {
    "SITE_QUOTE",
    "SITE_NODE_POOL_LABELS_SYSTEM_KEY",
    "SITE_NODE_POOL_LABELS_SYSTEM_VALUE",
    "SITE_NODE_POOL_LABELS_APP_KEY",
    "SITE_NODE_POOL_LABELS_APP_VALUE",
    "SITE_NODE_POOL_LABELS_GPU_KEY",
    "SITE_NODE_POOL_LABELS_GPU_VALUE",
    "SITE_STORAGE_CLASS",
    "SITE_GATEWAY_CLASS",
    "SITE_LOAD_BALANCER_CLASS",
    "SITE_SQL_ENDPOINT",
    "SITE_SQL_SERVER_PREFIX",
    "SITE_SQL_AUTHENTICATION",
    "SITE_MODEL_SERVING_NAMESPACE",
    "SITE_MODEL_ENDPOINTS_REASONING",
    "SITE_MODEL_ENDPOINTS_EMBEDDING",
    "SITE_REGISTRY",
    "SITE_EGRESS_MODE",
    "SITE_EGRESS_PROXY",
    "SITE_EGRESS_PROXY_PREFIX",
    "SITE_EGRESS_PROXY_PORT",
    "SITE_EGRESS_NO_PROXY",
    "SITE_DNS_SERVERS",
    "SITE_PRIVATE_ENDPOINT_PREFIX",
    "SITE_API_SERVER_PREFIX",
    "SITE_OPERATOR_NETWORK_PREFIX",
    "SITE_EXCHANGE_NAMESPACE",
    "SITE_IDENTITY_MODE",
    "SITE_GATEWAY_TENANT_ID",
    "SITE_GATEWAY_CLIENT_ID",
}


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


def build(bicep: str, *arguments: str, env: dict[str, str] | None = None) -> str:
    if env is None and len(arguments) == 3 and arguments[0:2] == ("build", "--stdout"):
        return compiled_template(arguments[2], bicep)
    result = subprocess.run(  # noqa: S603
        [bicep, *arguments],
        capture_output=True,
        check=True,
        text=True,
        env=env,
    )
    return result.stdout


def utc_iso(value: datetime) -> str:
    return value.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_cloud_site_template_declares_inputs_outputs_and_resources(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    expected_parameters = {
        "location",
        "namePrefix",
        "run",
        "profile",
        "addressSpace",
        "nodeSubnetPrefix",
        "gatewaySubnetPrefix",
        "sqlSubnetPrefix",
        "platformVnetId",
        "cloudVnetId",
        "resolverInboundIp",
        "privateEndpointPrefix",
        "keyVaultId",
        "keyVaultName",
        "logAnalyticsWorkspaceId",
        "dataCollectionEndpointId",
        "telemetryDataCollectionRuleId",
        "telemetryLogsEndpoint",
        "telemetryTracesEndpoint",
        "telemetryMetricsEndpoint",
        "serviceBusHost",
        "queueIds",
        "registryId",
        "registryLoginServer",
        "pullTokenName",
        "nodeSize",
        "sqlVmSize",
        "sqlImage",
        "vpnSharedKey",
        "sqlAdminPassword",
        "agentPools",
        "nodeImage",
        "customData",
        "identityMode",
        "gatewayPrincipalId",
        "gatewayClientId",
        "gatewayTenantId",
        "oidcIssuerUrl",
        "configureCluster",
        "releasesSuspended",
        "release",
        "extraNamespaceVariables",
        "fluxExtensionVersion",
        "policyExtensionVersion",
        "monitorExtensionVersion",
        "tags",
    }
    assert expected_parameters <= set(template["parameters"])
    assert template["parameters"]["releasesSuspended"]["defaultValue"] is False
    assert template["parameters"]["customData"]["type"] == "securestring"
    assert template["parameters"]["vpnSharedKey"]["type"] == "securestring"
    assert template["parameters"]["sqlAdminPassword"]["type"] == "securestring"
    assert template["parameters"]["dataCollectionEndpointId"]["defaultValue"] == ""
    for name in (
        "telemetryDataCollectionRuleId",
        "telemetryLogsEndpoint",
        "telemetryTracesEndpoint",
        "telemetryMetricsEndpoint",
    ):
        assert template["parameters"][name]["defaultValue"] == ""
    assert (
        template["resources"]["clusterConfiguration"]["properties"]["parameters"][
            "dataCollectionEndpointId"
        ]["value"]
        == "[parameters('dataCollectionEndpointId')]"
    )
    assert {"clusterName", "nodeName", "bootstrapIdentityName", "gatewayIdentityName"} <= set(
        template["outputs"]
    )
    assert not any("secret" in name.lower() for name in template["outputs"])

    main = (CLOUD / "main.bicep").read_text(encoding="utf-8")
    identities = (CLOUD / "modules/identities.bicep").read_text(encoding="utf-8")
    sources = "\n".join(path.read_text(encoding="utf-8") for path in CLOUD.rglob("*.bicep"))
    assert "kill-switch" in sources
    assert "defaultOutboundAccess: false" in sources
    assert "remoteVirtualNetwork" in sources
    assert "Kubernetes Cluster - Azure Arc Onboarding" not in sources
    assert "34e09817-6cbe-4d01-b1a2-e0eac5743d41" in sources
    assert "4633458b-17de-408a-b874-0445c86b69e6" in sources
    assert "69a216fc-b8fb-44d8-bc22-1f3c2cd27a39" in sources
    assert "4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0" in sources
    assert "system:serviceaccount:boundary-gateway:boundary-gateway" in sources
    assert "system:serviceaccount:telemetry-collector:telemetry-collector" in sources
    assert "api://AzureADTokenExchange" in sources
    assert "3913510d-42f4-4e42-8a64-420c390055eb" in sources
    assert "scope: dataCollectionRule" in sources
    assert "id-${namePrefix}-telemetry-${run}" in identities
    assert "gatewayFederatedCredential" in identities
    assert "telemetryFederatedCredential" in identities
    assert "principalId: identities.outputs.telemetryPrincipalId" in main
    assert "telemetryDataCollectionRuleId" in main
    assert all(
        name in main
        for name in (
            "SITE_TELEMETRY_CLIENT_ID",
            "SITE_TELEMETRY_TENANT_ID",
            "SITE_TELEMETRY_LOGS_ENDPOINT",
            "SITE_TELEMETRY_TRACES_ENDPOINT",
            "SITE_TELEMETRY_METRICS_ENDPOINT",
        )
    )
    application_namespaces = main.split("applicationNamespaces: [", 1)[1].split("]", 1)[0]
    assert "telemetry-collector" not in application_namespaces
    assert main.count("'telemetry-collector': {") == 1
    cluster_parameters = template["resources"]["clusterConfiguration"]["properties"]["parameters"]
    assert "telemetry-collector" not in cluster_parameters["applicationNamespaces"]["value"]
    telemetry_variables = cluster_parameters["extraNamespaceVariables"]["value"]
    assert "parameters('identityMode')" in telemetry_variables
    assert "'workload-identity'" in telemetry_variables
    assert "createObject('telemetry-collector'" in telemetry_variables
    assert "createObject()))" in telemetry_variables
    assert "TrustedLaunch" in sources
    assert "secureBootEnabled: true" in sources
    assert "vTpmEnabled: true" in sources
    assert "disablePasswordAuthentication: true" in sources
    assert (CLOUD / "node-lock.pub").read_text(encoding="utf-8").startswith("ssh-ed25519 ")
    node = (CLOUD / "modules/node.bicep").read_text(encoding="utf-8")
    assert "node-lock.pub" in node
    assert "publicIPAddress" not in node
    assert "if (configureCluster)" in (CLOUD / "main.bicep").read_text(encoding="utf-8")
    assert "name: 'site-network-${checkedRun}'" in main
    assert "name: 'platform-site-peering-${checkedRun}'" in main
    assert "name: 'cloud-site-peering-${checkedRun}'" in main
    assert "dependsOn: [\n    network\n  ]" in main
    assert "dependsOn: [\n    gateway\n  ]" in identities


def test_cloud_site_parameter_file_and_contract_values(bicep: str) -> None:
    path = str(CLOUD / "test.bicepparam")
    default_parameters = json.loads(
        json.loads(build(bicep, "build-params", path, "--stdout"))["parametersJson"]
    )
    platform_vnet_id = (
        "/subscriptions/sub/resourceGroups/rg-test/"
        "providers/Microsoft.Network/virtualNetworks/platform"
    )
    cloud_vnet_id = (
        "/subscriptions/sub/resourceGroups/rg-test/"
        "providers/Microsoft.Network/virtualNetworks/cloud"
    )
    key_vault_id = (
        "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.KeyVault/vaults/kv-test"
    )
    workspace_id = (
        "/subscriptions/sub/resourceGroups/rg-test/"
        "providers/Microsoft.OperationalInsights/workspaces/logs"
    )
    queue_id = (
        "/subscriptions/sub/resourceGroups/rg-test/"
        "providers/Microsoft.ServiceBus/namespaces/sb-test/queues/l2c-test"
    )
    registry_id = (
        "/subscriptions/sub/resourceGroups/rg-test/"
        "providers/Microsoft.ContainerRegistry/registries/registry"
    )
    env = os.environ | {
        "AZURE_LOCATION": "swedencentral",
        "CP_RUN_ID": RUN,
        "CP_PLATFORM_VNET_ID": platform_vnet_id,
        "CP_CLOUD_VNET_ID": cloud_vnet_id,
        "CP_RESOLVER_INBOUND_IP": "10.40.1.34",
        "CP_PRIVATE_ENDPOINT_PREFIX": "10.40.2.0/24",
        "CP_KEY_VAULT_ID": key_vault_id,
        "CP_KEY_VAULT_NAME": "kv-test",
        "CP_LOG_ANALYTICS_WORKSPACE_ID": workspace_id,
        "CP_DATA_COLLECTION_ENDPOINT_ID": (
            "/subscriptions/sub/resourceGroups/rg-test/"
            "providers/Microsoft.Insights/dataCollectionEndpoints/otlp"
        ),
        "CP_TELEMETRY_DATA_COLLECTION_RULE_ID": (
            "/subscriptions/sub/resourceGroups/rg-test/"
            "providers/Microsoft.Insights/dataCollectionRules/telemetry"
        ),
        "CP_TELEMETRY_LOGS_ENDPOINT": "https://logs.monitor.azure.com",
        "CP_TELEMETRY_TRACES_ENDPOINT": "https://traces.monitor.azure.com",
        "CP_TELEMETRY_METRICS_ENDPOINT": "https://metrics.monitor.azure.com",
        "CP_SERVICE_BUS_HOST": "sb-test.servicebus.windows.net",
        "CP_EXTRA_NAMESPACE_VARIABLES": json.dumps(
            {
                "tier-a-tests": {
                    "SITE_TEST_RUN": "t123abc",
                    "SITE_REGISTRY_DATA_HOST": "registry-data.azurecr.io",
                }
            }
        ),
        "CP_RELEASE_ARTEFACT_OVERRIDES": json.dumps({"release-check": {"tag": "v1-invalid"}}),
        "CP_QUEUE_IDS": json.dumps({"l2c-test": queue_id}),
        "CP_REGISTRY_ID": registry_id,
        "CP_REGISTRY_LOGIN_SERVER": "registry.azurecr.io",
        "CP_PULL_TOKEN_NAME": "registry-pull",
        "CP_CUSTOM_DATA": "#cloud-config\n",
    }
    configured = json.loads(
        json.loads(build(bicep, "build-params", path, "--stdout", env=env))["parametersJson"]
    )["parameters"]
    assert "parameters" in default_parameters
    assert configured["addressSpace"]["value"] == "10.44.0.0/22"
    assert configured["nodeSubnetPrefix"]["value"] == "10.44.0.0/24"
    assert configured["nodeSize"]["value"] == "Standard_D8s_v6"
    assert configured["agentPools"]["value"] == []
    assert configured["nodeImage"]["value"]["publisher"] == "Canonical"
    assert configured["nodeImage"]["value"]["version"] != "latest"
    assert configured["profile"]["value"] == "lean"
    assert configured["dataCollectionEndpointId"]["value"] == env["CP_DATA_COLLECTION_ENDPOINT_ID"]
    assert (
        configured["telemetryDataCollectionRuleId"]["value"]
        == env["CP_TELEMETRY_DATA_COLLECTION_RULE_ID"]
    )
    assert configured["telemetryLogsEndpoint"]["value"] == env["CP_TELEMETRY_LOGS_ENDPOINT"]
    assert configured["telemetryTracesEndpoint"]["value"] == env["CP_TELEMETRY_TRACES_ENDPOINT"]
    assert configured["telemetryMetricsEndpoint"]["value"] == env["CP_TELEMETRY_METRICS_ENDPOINT"]
    assert configured["extraNamespaceVariables"]["value"] == {
        "tier-a-tests": {
            "SITE_TEST_RUN": "t123abc",
            "SITE_REGISTRY_DATA_HOST": "registry-data.azurecr.io",
        }
    }
    assert configured["releaseArtefactOverrides"]["value"] == {
        "release-check": {"tag": "v1-invalid"}
    }
    contract = (ROOT / "infra/local-zone/contract.bicep").read_text(encoding="utf-8")
    assert set(re.findall(r"^\s+(SITE_[A-Z_]+):", contract, re.MULTILINE)) == SITE_VARIABLES
    main = (CLOUD / "main.bicep").read_text(encoding="utf-8")
    assert "storageClass: 'local-path'" in main
    assert "gatewayClass: 'istio'" in main
    assert (
        "sqlEndpoint: checkedProfile == 'fidelity' ? '${sqlAddress},1433' : "
        "'sql.local-data.svc.cluster.local,1433'" in main
    )
    assert (
        "sqlServerPrefix: checkedProfile == 'fidelity' ? sqlSubnetPrefix : nodeSubnetPrefix" in main
    )
    assert "modelServingNamespace: 'model-serving'" in main
    assert "https://model-reasoning.model-serving.svc.cluster.local:8443/v1" in main
    assert "https://model-embedding.model-serving.svc.cluster.local:8443/v1" in main


@pytest.mark.parametrize(
    ("parameter_file", "suspended"),
    [
        ("test.bicepparam", "true"),
        ("gpu.bicepparam", "true"),
        ("fidelity.bicepparam", "true"),
    ],
)
def test_cloud_site_profiles_pass_release_suspension(
    bicep: str, parameter_file: str, suspended: str
) -> None:
    result = json.loads(
        build(
            bicep,
            "build-params",
            str(CLOUD / parameter_file),
            "--stdout",
            env=os.environ | {"CP_RELEASES_SUSPENDED": suspended},
        )
    )
    parameters = json.loads(result["parametersJson"])["parameters"]
    assert parameters["releasesSuspended"]["value"] is True


def test_node_template_renders_server_and_agent_settings(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/node.bicep")))
    assert template["parameters"]["customData"]["type"] == "securestring"
    assert template["parameters"]["role"]["allowedValues"] == ["server", "agent"]
    nic, vm = template["resources"]
    ip = nic["properties"]["ipConfigurations"][0]["properties"]
    assert "'Static', 'Dynamic'" in ip["privateIPAllocationMethod"]
    assert "parameters('serverAddress')" in ip["privateIPAddress"]
    assert "parameters('role')" in template["variables"]["nodeSuffix"]
    assert "parameters('pool')" in template["variables"]["nodeSuffix"]
    assert "parameters('index')" in template["variables"]["nodeSuffix"]
    # An existing machine keeps the custom data it was created with; Azure refuses a change.
    assert template["parameters"]["existingNodeNames"]["type"] == "array"
    assert template["parameters"]["existingNodeNames"]["defaultValue"] == []
    assert vm["properties"]["osProfile"]["customData"] == (
        "[if(contains(parameters('existingNodeNames'), variables('nodeName')), null(), "
        "base64(variables('nodeCustomData')))]"
    )
    assert vm["properties"]["securityProfile"]["securityType"] == "TrustedLaunch"
    assert vm["properties"]["diagnosticsProfile"]["bootDiagnostics"]["enabled"] is True
    assert {item["marker"] for item in template["variables"]["settings"]} == set(
        template["variables"]["markers"]
    )
    assert "parameters('nodeLabels')" in str(template["variables"]["settings"])
    assert "parameters('nodeTaints')" in str(template["variables"]["settings"])
    assert "lambdaVariables('setting').marker" in template["variables"]["nodeCustomData"]
    assert "fail(" in template["variables"]["checkedCustomData"]
    assert "fail(" in template["variables"]["checkedAgentData"]
    assert template["variables"]["serverBlockStart"] == "      # BEGIN SERVER ONLY\n"
    assert template["variables"]["serverBlockEnd"] == "      # END SERVER ONLY\n"
    assert template["variables"]["serverToolsStart"] == "      # BEGIN SERVER TOOLS\n"
    assert template["variables"]["serverToolsEnd"] == "      # END SERVER TOOLS\n"
    assert template["variables"]["secretFileStart"] == "  # BEGIN SERVER SECRET FILE\n"
    assert template["variables"]["secretFileEnd"] == "  # END SERVER SECRET FILE\n"
    assert "parameters('role')" in template["variables"]["withoutServerBlock"]
    assert "parameters('role')" in template["variables"]["withoutServerTools"]
    assert "parameters('role')" in template["variables"]["roleCustomData"]


def test_agent_pool_validation_and_secret_scope_are_required() -> None:
    main = (CLOUD / "main.bicep").read_text(encoding="utf-8")
    identities = (CLOUD / "modules/identities.bicep").read_text(encoding="utf-8")
    assert "var checkedPools = validPools ? agentPools : fail(" in main
    assert "pool.count < 0 || pool.count > 5" in main
    assert "length(pool.name) < 1 || length(pool.name) > 8" in main
    assert "length(union(poolNames, poolNames)) == length(poolNames)" in main
    assert "cidrHost(checkedNodeSubnetPrefix, 4)" in main
    assert "checkedNodeSubnetPrefix = validNodeSubnetPrefix ? nodeSubnetPrefix : fail(" in main
    assert "flatten(map(profilePools" in main
    assert "profilePoolsValid ? checkedPools : fail(" in main
    assert "empty(checkedPools)" in main
    assert "checkedPools[0].name == 'gpu'" in main
    assert "checkedPools[0].count == 1" in main
    assert "contains(checkedPools[0].labels, 'critical-path/gpu=true')" in main
    assert "contains(checkedPools[0].taints, 'nvidia.com/gpu=present:NoSchedule')" in main
    assert "startsWith(label, 'critical-path/gpu=')" in main
    assert "startsWith(taint, 'nvidia.com/gpu=')" in main
    assert "checkedPools[0].name == 'app'" in main
    assert "checkedPools[0].count >= 2 && checkedPools[0].count <= 5" in main
    assert "contains(checkedPools[0].labels, 'critical-path/app=true')" in main
    assert "startsWith(label, 'critical-path/app=')" in main
    assert "empty(checkedPools[0].taints)" in main
    assert "modelServingReleasePath: profile == 'gpu' ? './model-serving-gpu'" in main
    assert (
        "localDataReleasePath: profile == 'fidelity' ? './local-data-external' : './local-data'"
        in main
    )
    assert "var joinSecretName = 'site-${checkedRun}-join'" in main
    assert "module agentNodes" in main
    assert "dependsOn: [\n    node\n  ]" in main
    assert "module joinSecretRole './secret-role.bicep' = {" in identities
    assert "secretName: 'site-${run}-join'" in identities
    assert "scope: resourceGroup(split(keyVaultId" in identities


def test_fidelity_profile_is_available_in_template(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    assert template["parameters"]["profile"]["allowedValues"] == ["lean", "gpu", "fidelity"]
    assert "fidelity requires one app pool" in template["variables"]["profilePools"]
    assert "critical-path/system=true,critical-path/app=true" in str(template["resources"])


def test_fidelity_network_isolated_and_gateway_subnet_checked(bicep: str) -> None:
    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/network.bicep")))
    resources = template["resources"]
    for name in ("publicIp", "natGateway"):
        resource = resources[name]
        assert resource["condition"] == "[not(equals(parameters('profile'), 'fidelity'))]"
    vnet = resources["vnetModule"]
    subnets = vnet["properties"]["parameters"]["subnets"]["value"]
    assert "defaultOutboundAccess" in subnets
    assert "GatewaySubnet" in subnets
    assert "snet-sql" in subnets
    assert "sqlSubnetPrefix" in str(subnets)
    sql_nsg = resources["sqlNsg"]["properties"]["parameters"]["securityRules"]["value"]
    assert resources["sqlNsg"]["condition"] == "[equals(parameters('profile'), 'fidelity')]"
    assert sql_nsg[0]["name"] == "allow-node-sql"
    assert sql_nsg[0]["properties"]["sourceAddressPrefix"] == "[parameters('nodeSubnetPrefix')]"
    assert sql_nsg[0]["properties"]["destinationPortRange"] == "1433"
    assert sql_nsg[1]["properties"]["access"] == "Deny"
    assert sql_nsg[1]["properties"]["sourceAddressPrefix"] == "VirtualNetwork"
    assert "natGatewayResourceId" in subnets
    assert "checkedGatewaySubnet" in subnets
    validation = template["variables"]["validGatewaySubnet"]
    assert "prefixIsCanonicalIpv4" in validation
    assert "addressSpace" in validation and "nodeSubnetPrefix" in validation
    assert "empty(parameters('gatewaySubnetPrefix'))" in validation
    assert "fail(" in template["variables"]["checkedGatewaySubnet"]
    assert "sqlSubnetPrefix" in template["variables"]["validSqlSubnet"]
    assert "GatewaySubnet" in template["variables"]["checkedSqlSubnet"]
    network_source = (CLOUD / "modules/network.bicep").read_text(encoding="utf-8")
    assert "parseCidr(gatewaySubnetPrefix).cidr <= 27" in network_source
    assert "parseCidr(sqlSubnetPrefix).cidr <= 28" in network_source
    assert "parseCidr(prefix).cidr <= 27" not in network_source
    subnet_validation = json.dumps(template["variables"]["validGatewaySubnet"]) + json.dumps(
        template["variables"]["validSqlSubnet"]
    )
    assert "lessOrEquals" in subnet_validation


def test_fidelity_vpn_and_peering_conditions(bicep: str) -> None:
    vpn = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/vpn.bicep")))
    assert vpn["parameters"]["vpnSharedKey"]["type"] == "securestring"
    assert "outputs" not in vpn
    gateway = next(
        item for item in vpn["resources"] if item["type"] == "Microsoft.Resources/deployments"
    )
    parameters = gateway["properties"]["parameters"]
    assert parameters["clusterSettings"]["value"] == {"clusterMode": "activePassiveNoBgp"}
    assert parameters["skuName"]["value"] == "VpnGw1AZ"
    assert parameters["vpnGatewayGeneration"]["value"] == "Generation2"
    assert parameters["vpnType"]["value"] == "RouteBased"
    connections = [
        item for item in vpn["resources"] if item["type"] == "Microsoft.Network/connections"
    ]
    assert len(connections) == 2
    first, second = [item["properties"] for item in connections]
    for connection in (first, second):
        assert connection["connectionType"] == "Vnet2Vnet"
        assert connection["connectionProtocol"] == "IKEv2"
        assert connection["enableBgp"] is False
        assert connection["sharedKey"] == "[parameters('vpnSharedKey')]"
    assert first["virtualNetworkGateway1"] == second["virtualNetworkGateway2"]
    assert first["virtualNetworkGateway2"] == second["virtualNetworkGateway1"]

    main = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    assert main["parameters"]["vpnSharedKey"]["type"] == "securestring"
    assert main["parameters"]["vpnSharedKey"]["defaultValue"] == ""
    assert main["parameters"]["sqlAdminPassword"]["defaultValue"] == ""
    assert "vpnSharedKey" not in main["outputs"]
    for name in ("platformPeering", "platformRemotePeering"):
        assert "checkedProfile" in main["resources"][name]["condition"]
    assert "checkedProfile" in main["resources"]["vpn"]["condition"]
    assert "condition" not in main["resources"]["cloudPeering"]
    assert "condition" not in main["resources"]["cloudRemotePeering"]
    profile_failure = main["variables"]["checkedProfile"]
    assert "fail(" in profile_failure
    for requirement in (
        "sqlSubnetPrefix",
        "vpnSharedKey",
        "sqlAdminPassword",
        "empty otherwise",
    ):
        assert requirement in profile_failure


def test_fidelity_sql_vm_and_contract(bicep: str) -> None:
    main = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    sql_vm = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/sql-vm.bicep")))
    nic = sql_vm["resources"]["nic"]
    vm = sql_vm["resources"]["vm"]
    sql = sql_vm["resources"]["sqlVm"]
    assert (
        main["resources"]["sqlVm"]["condition"]
        == "[equals(variables('checkedProfile'), 'fidelity')]"
    )
    assert "sqlVm" in json.dumps(main["resources"]["clusterConfiguration"].get("dependsOn", []))
    assert (
        nic["properties"]["ipConfigurations"][0]["properties"]["privateIPAllocationMethod"]
        == "Static"
    )
    assert (
        nic["properties"]["ipConfigurations"][0]["properties"]["privateIPAddress"]
        == "[parameters('address')]"
    )
    assert "publicIPAddress" not in json.dumps(nic)
    assert vm["properties"]["hardwareProfile"]["vmSize"] == "[parameters('vmSize')]"
    assert (
        vm["properties"]["storageProfile"]["imageReference"]["publisher"]
        == "[parameters('image').publisher]"
    )
    assert vm["properties"]["securityProfile"]["securityType"] == "TrustedLaunch"
    assert vm["properties"]["securityProfile"]["uefiSettings"] == {
        "secureBootEnabled": True,
        "vTpmEnabled": True,
    }
    assert vm["properties"]["osProfile"]["adminUsername"] == "[parameters('adminLogin')]"
    assert vm["properties"]["osProfile"]["computerName"] == "[format('sql-{0}', parameters('run'))]"
    assert sql_vm["parameters"]["adminLogin"]["defaultValue"] == "cpadmin"
    for run in ("r000000", "r123abc", "rffffff"):
        assert len(f"sql-{run}") <= 15
    assert vm["properties"]["diagnosticsProfile"]["bootDiagnostics"]["enabled"] is True
    assert (
        vm["properties"]["storageProfile"]["osDisk"]["managedDisk"]["storageAccountType"]
        == "Premium_LRS"
    )
    assert vm["properties"]["storageProfile"]["osDisk"]["deleteOption"] == "Delete"
    assert [disk["lun"] for disk in vm["properties"]["storageProfile"]["dataDisks"]] == [0, 1]
    assert all(
        disk["deleteOption"] == "Delete" for disk in vm["properties"]["storageProfile"]["dataDisks"]
    )
    assert sql["properties"]["sqlServerLicenseType"] == "PAYG"
    connectivity = sql["properties"]["serverConfigurationsManagementSettings"][
        "sqlConnectivityUpdateSettings"
    ]
    assert connectivity["connectivityType"] == "PRIVATE"
    assert connectivity["port"] == 1433
    assert connectivity["sqlAuthUpdateUserName"] == "[parameters('adminLogin')]"
    assert connectivity["sqlAuthUpdatePassword"] == "[parameters('adminPassword')]"
    assert sql["properties"]["storageConfigurationSettings"]["sqlDataSettings"]["luns"] == [0]
    assert sql["properties"]["storageConfigurationSettings"]["sqlLogSettings"]["luns"] == [1]
    source = (CLOUD / "main.bicep").read_text(encoding="utf-8")
    assert "cidrHost(sqlSubnetPrefix, 3)" in source
    assert "sqlEndpoint: checkedProfile == 'fidelity'" in source
    assert (
        "sqlServerPrefix: checkedProfile == 'fidelity' ? sqlSubnetPrefix : nodeSubnetPrefix"
        in source
    )
    assert "profile == 'fidelity' ? [" in source
    assert not any(
        "password" in name.lower() or "secret" in name.lower() for name in main["outputs"]
    )

    params = json.loads(
        build(bicep, "build-params", str(CLOUD / "fidelity.bicepparam"), "--stdout")
    )
    fidelity = json.loads(params["parametersJson"])["parameters"]
    assert fidelity["sqlSubnetPrefix"]["value"] == "10.45.1.0/27"
    assert main["parameters"]["sqlImage"]["defaultValue"]["sku"] == "entdev-gen2"
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    sql_image = next(entry for entry in bom["site"] if entry["name"].startswith("SQL Server 2025"))
    assert main["parameters"]["sqlImage"]["defaultValue"]["version"] == ""
    assert any(
        isinstance(value, dict)
        and value.get("name") == sql_image["name"]
        and value.get("version") == sql_image["version"]
        for value in main["variables"].values()
    )


def test_fidelity_first_boot_network_matches_profile_parameters(bicep: str) -> None:
    params = json.loads(
        build(bicep, "build-params", str(CLOUD / "fidelity.bicepparam"), "--stdout")
    )
    parameters = json.loads(params["parametersJson"])["parameters"]
    node_subnet = parameters["nodeSubnetPrefix"]["value"]
    sql_subnet = parameters["sqlSubnetPrefix"]["value"]

    site_script = (ROOT / "scripts/azure-ops.d/_site.sh").read_text(encoding="utf-8")
    fidelity_values = site_script.split('if [ "$CP_SITE_PROFILE" = fidelity ]; then', 1)[1].split(
        "\n  fi", 1
    )[0]
    values = dict(
        re.findall(
            r"^\s*(server_address|node_subnet|sql_endpoint)=([^\n]+)$",
            fidelity_values,
            re.M,
        )
    )

    assert values["server_address"] == str(ipaddress.ip_network(node_subnet)[4])
    assert values["node_subnet"] == node_subnet
    assert values["sql_endpoint"] == f"{ipaddress.ip_network(sql_subnet)[4]},1433"
    assert "cidrHost(sqlSubnetPrefix, 3)" in (CLOUD / "main.bicep").read_text(encoding="utf-8")


def test_fidelity_egress_contract_is_shared_and_validated(bicep: str) -> None:
    main = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "main.bicep")))
    egress = json.dumps(main["variables"]["siteEgress"]) + json.dumps(
        main["variables"]["fidelityNoProxy"]
    )
    for value in (
        "direct",
        "proxy",
        "egressProxyUrl",
        "registryLoginServer",
        "registryDataHost",
        "serviceBusHost",
        "keyvaultDns",
        "169.254.169.254",
        "directEgressNoProxy",
        "sqlAddress",
        "telemetryLogsEndpoint",
        "telemetryMetricsEndpoint",
    ):
        assert value in egress
    assert "union(" in egress
    assert "filter(" in egress
    assert "map(" in egress
    assert "validProxy" in main["variables"]["checkedProfile"]
    assert "platformVpnGatewayId" in main["variables"]["checkedProfile"]
    assert "siteEgress" in json.dumps(main["resources"]["clusterConfiguration"])
    assert "siteEgress" in json.dumps(main["outputs"]["siteContract"])


def test_gpu_parameters_match_lean_except_profile_and_pool(bicep: str) -> None:
    def parameters(name: str) -> dict:
        result = json.loads(build(bicep, "build-params", str(CLOUD / name), "--stdout"))
        return json.loads(result["parametersJson"])["parameters"]

    lean = parameters("test.bicepparam")
    gpu = parameters("gpu.bicepparam")
    assert gpu.pop("profile") == {"value": "gpu"}
    assert lean.pop("profile") == {"value": "lean"}
    assert lean.pop("agentPools") == {"value": []}
    assert gpu.pop("agentPools") == {
        "value": [
            {
                "name": "gpu",
                "count": 1,
                "size": "Standard_NC24ads_A100_v4",
                "labels": ["critical-path/gpu=true"],
                "taints": ["nvidia.com/gpu=present:NoSchedule"],
            }
        ]
    }
    assert gpu == lean


def test_fidelity_parameters_select_three_nodes_and_edge_values(bicep: str) -> None:
    env = os.environ | {
        "CP_PLATFORM_VPN_GATEWAY_ID": (
            "/subscriptions/sub/resourceGroups/rg/providers/"
            "Microsoft.Network/virtualNetworkGateways/gateway"
        ),
        "CP_EGRESS_PROXY_URL": "http://10.40.2.4:8080",
        "CP_REGISTRY_DATA_HOST": "registry.region.data.azurecr.io",
    }
    result = json.loads(
        build(bicep, "build-params", str(CLOUD / "fidelity.bicepparam"), "--stdout", env=env)
    )
    parameters = json.loads(result["parametersJson"])["parameters"]
    assert parameters["profile"]["value"] == "fidelity"
    assert parameters["addressSpace"]["value"] == "10.45.0.0/22"
    assert parameters["nodeSubnetPrefix"]["value"] == "10.45.0.0/24"
    assert parameters["gatewaySubnetPrefix"]["value"] == "10.45.3.0/27"
    assert parameters["sqlSubnetPrefix"]["value"] == "10.45.1.0/27"
    assert parameters["platformVpnGatewayId"]["value"] == env["CP_PLATFORM_VPN_GATEWAY_ID"]
    assert parameters["egressProxyUrl"]["value"] == env["CP_EGRESS_PROXY_URL"]
    assert parameters["registryDataHost"]["value"] == env["CP_REGISTRY_DATA_HOST"]
    assert parameters["releaseArtefactOverrides"]["value"] == {}
    assert parameters["agentPools"]["value"] == [
        {
            "name": "app",
            "count": 2,
            "size": "Standard_D4s_v6",
            "labels": ["critical-path/app=true"],
            "taints": [],
        }
    ]


def test_agent_markers_match_live_renderer(bicep: str) -> None:
    from tests.infra.test_first_boot import SETTINGS

    template = json.loads(build(bicep, "build", "--stdout", str(CLOUD / "modules/node.bicep")))
    result = subprocess.run(
        ["bash", str(CLOUD / "first-boot/render.sh")],
        capture_output=True,
        check=True,
        text=True,
        env=os.environ | SETTINGS,
    )
    document = result.stdout
    settings = template["variables"]["settings"]
    values = {
        "SITE_NODE_ROLE": "agent",
        "SITE_SERVER_ADDRESS": "10.44.0.4",
        "SITE_NODE_SUBNET_PREFIX": "10.44.0.0/24",
        "SITE_NODE_COUNT": "3",
        "SITE_NODE_POOL_LABELS": "critical-path/app=true",
        "SITE_NODE_POOL_TAINTS": "critical-path/gpu=true:NoSchedule",
        "SITE_JOIN_SECRET": "site-r123abc-join",
        "SITE_EGRESS_PROXY": "http://10.40.2.4:8080",
        "SITE_EGRESS_NO_PROXY": "10.45.0.0/22,.svc",
    }
    for setting in settings:
        marker, key = setting["marker"], setting["key"]
        lines = [line for line in document.splitlines() if marker in line]
        assert len(lines) == 1
        line = lines[0]
        assert f"{key}=" in line
        document = document.replace(line, f"{line.split(key + '=')[0]}{key}='{values[key]}'")
    for start, end in (
        ("serverBlockStart", "serverBlockEnd"),
        ("serverToolsStart", "serverToolsEnd"),
        ("secretFileStart", "secretFileEnd"),
    ):
        begin, finish = template["variables"][start], template["variables"][end]
        assert document.count(begin) == document.count(finish) == 1
        before, after = document.split(begin)[0], document.split(finish)[1]
        document = before + after
    cloud_init = yaml.safe_load(document)
    paths = {entry["path"] for entry in cloud_init["write_files"]}
    assert "/opt/critical-path/site-secrets.sh" not in paths
    script = next(
        entry["content"]
        for entry in cloud_init["write_files"]
        if entry["path"] == "/opt/critical-path/first-boot.sh"
    )
    assert "start calico" not in script
    assert "az connectedk8s connect" not in script
    assert "helm" not in script
    rendered_settings = next(
        entry["content"]
        for entry in cloud_init["write_files"]
        if entry["path"] == "/opt/critical-path/settings"
    )
    for key, value in values.items():
        assert f"{key}='{value}'" in rendered_settings


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log = tmp_path / "az.log"
    state = tmp_path / "state"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
query=""
name=""
vm_name=""
tags=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then next=$((index + 1)); query="${!next}"; fi
  if [ "${!index}" = "--name" ]; then next=$((index + 1)); name="${!next}"; fi
  if [ "${!index}" = "--vm-name" ]; then next=$((index + 1)); vm_name="${!next}"; fi
  if [ "${!index}" = "--tags" ]; then next=$((index + 1)); tags="${!next}"; fi
done
case "$1 $2 $3" in
  "extension show "*)
    if [ "$query" = "version" ]; then echo None
    else echo '{}'; fi
    ;;
  "extension add "*)
    ;;
  "account show "*)
    if [ "$query" = "id" ]; then echo test-subscription
    else echo test-tenant; fi
    ;;
  "stack group list") printf '%s\\n' "${AZ_SITE_STACKS:-[]}" ;;
  "deployment operation group")
    polls="$(cat "$AZ_LOG.polls" 2>/dev/null || echo 0)"
    if [ "$polls" -le "${AZ_SITE_PENDING_POLLS:-0}" ] &&
      [ "${AZ_SITE_PENDING_POLLS:-0}" -gt 0 ]; then
      printf '[{"properties":{"provisioningState":"Running","timestamp":"%s"}}]\\n' "$polls"
    else
      echo '[]'
    fi
    ;;
  "stack group show")
    if [ "$name" = "${AZ_ABSENT_PERSISTENT_STACK:-}" ]; then
      echo 'ERROR: (ResourceNotFound) stack not found' >&2
      exit 1
    fi
    if [ "${AZ_THROTTLE_FIRST_STACK_READ:-0}" = 1 ] &&
       [ "$query" = provisioningState ] && [ ! -f "$AZ_LOG.throttled" ]; then
      touch "$AZ_LOG.throttled"
      echo 'ERROR: (TooManyRequests) throttled' >&2
      exit 1
    fi
    if [ -f "$AZ_LOG.deleted.$name" ]; then
      echo 'ERROR: (ResourceNotFound) stack not found' >&2
      exit 1
    fi
    case "$query" in
      tags.generation) echo g123abc ;;
      tags.createdAt) echo "${AZ_CREATED_AT:-2026-12-01T00:00:00Z}" ;;
      provisioningState)
        if [ "$name" = "cp-platform" ]; then echo "${AZ_PLATFORM_STATE:-Succeeded}"
        elif [ "$name" = "cp-cloud" ]; then echo "${AZ_CLOUD_STATE:-Succeeded}"
        else
          polls="$(cat "$AZ_LOG.polls" 2>/dev/null || echo 0)"
          if [ "$polls" -lt "${AZ_SITE_PENDING_POLLS:-0}" ]; then echo deploying
          else echo "${AZ_SITE_STATE:-Succeeded}"; fi
        fi
        ;;
      outputs.platformVnetId.value) printf '"%s"\\n' "$AZ_PLATFORM_VNET_ID" ;;
      outputs.resolverInboundIp.value) echo '"10.40.1.34"' ;;
      outputs.privateEndpointPrefix.value) echo '"10.40.2.0/24"' ;;
      outputs.keyVaultId.value) printf '"%s"\\n' "$AZ_KEY_VAULT_ID" ;;
      parameters.keyVaultId.value) printf '"%s"\\n' "$AZ_KEY_VAULT_ID" ;;
      outputs.keyVaultName.value) echo '"kv-test"' ;;
      outputs.logAnalyticsWorkspaceId.value) printf '"%s"\\n' "$AZ_WORKSPACE_ID" ;;
      outputs.telemetryDataCollectionEndpointId.value)
        if [ "${AZ_MISSING_DATA_COLLECTION_ENDPOINT_ID:-0}" = "1" ]; then echo '{}'
        else printf '"%s"\\n' "$AZ_DATA_COLLECTION_ENDPOINT_ID"
        fi
        ;;
      outputs.telemetryDataCollectionRuleId.value)
        if [ "${AZ_MISSING_TELEMETRY_DATA_COLLECTION_RULE_ID:-0}" = "1" ]; then echo '{}'
        else printf '"%s"\\n' "$AZ_TELEMETRY_DATA_COLLECTION_RULE_ID"
        fi
        ;;
      outputs.telemetryLogsEndpoint.value)
        if [ "${AZ_MISSING_TELEMETRY_LOGS_ENDPOINT:-0}" = "1" ]; then echo '{}'
        else printf '"%s"\\n' "$AZ_TELEMETRY_LOGS_ENDPOINT"
        fi
        ;;
      outputs.telemetryTracesEndpoint.value)
        if [ "${AZ_MISSING_TELEMETRY_TRACES_ENDPOINT:-0}" = "1" ]; then echo '{}'
        else printf '"%s"\\n' "$AZ_TELEMETRY_TRACES_ENDPOINT"
        fi
        ;;
      outputs.telemetryMetricsEndpoint.value)
        if [ "${AZ_MISSING_TELEMETRY_METRICS_ENDPOINT:-0}" = "1" ]; then echo '{}'
        else printf '"%s"\\n' "$AZ_TELEMETRY_METRICS_ENDPOINT"
        fi
        ;;
      outputs.serviceBusHost.value) echo '"sb-test.servicebus.windows.net"' ;;
      outputs.registryDataHost.value) echo '"registry.region.data.azurecr.io"' ;;
      outputs.queueIds.value) printf '%s\\n' "$AZ_QUEUE_IDS" ;;
      outputs.registryId.value) printf '"%s"\\n' "$AZ_REGISTRY_ID" ;;
      outputs.registryLoginServer.value) echo '"registry.azurecr.io"' ;;
      outputs.vpnGatewayId.value) printf '"%s"\\n' "${AZ_VPN_GATEWAY_ID:-}" ;;
      outputs.explicitProxyUrl.value) printf '"%s"\\n' "${AZ_PROXY_URL:-}" ;;
      outputs.suffix.value) echo '"abcd1234"' ;;
      outputs.pullTokenName.value) echo '"registry-pull"' ;;
      outputs.cloudVnetId.value) printf '"%s"\\n' "$AZ_CLOUD_VNET_ID" ;;
      outputs.clusterConfigurationApplied.value)
        [ -n "${AZ_SITE_NO_OUTPUTS:-}" ] || echo "${AZ_SITE_CONFIGURED:-false}"
        ;;
      outputs.identityMode.value)
        [ -n "${AZ_SITE_NO_OUTPUTS:-}" ] ||
          printf '"%s"\\n' "${AZ_SITE_IDENTITY_MODE:-workload-identity}"
        ;;
      outputs.oidcIssuerUrl.value)
        [ -n "${AZ_SITE_NO_OUTPUTS:-}" ] || echo '"${AZ_SITE_ISSUER:-https://issuer.test}"'
        ;;
      parameters.configureCluster.value) echo "${AZ_SITE_CONFIGURED:-false}" ;;
      parameters.identityMode.value)
        printf '"%s"\\n' "${AZ_SITE_IDENTITY_MODE:-workload-identity}"
        ;;
      parameters.oidcIssuerUrl.value) echo '"https://issuer-parameter.test"' ;;
      outputs.clusterName.value)
        printf '"arc-%s-%s"\\n' "${CP_NAME_PREFIX:-cp}" "${AZ_RUN:-r1a2b3c}"
        ;;
      outputs.nodeName.value)
        printf '"vm-%s-site-%s-0"\\n' "${CP_NAME_PREFIX:-cp}" "${AZ_RUN:-r1a2b3c}"
        ;;
      "")
        counter="$(cat "$AZ_LOG.creates" 2>/dev/null || echo 0)"
        state="${AZ_SITE_STATE:-Succeeded}"
        polls="$(cat "$AZ_LOG.polls" 2>/dev/null || echo 0)"
        if [ "$polls" -lt "${AZ_SITE_PENDING_POLLS:-0}" ]; then state=deploying; fi
        echo "$((polls + 1))" > "$AZ_LOG.polls"
        jq -cn --arg deployment "/deployments/site-$counter" \
          --arg state "$state" \
          '{properties:{provisioningState:$state,deploymentId:$deployment,resources:[]}}'
        ;;
      *) echo '{}' ;;
    esac
    ;;
  "stack group create")
    counter="$(cat "$AZ_LOG.creates" 2>/dev/null || echo 0)"
    echo "$((counter + 1))" > "$AZ_LOG.creates"
    if [ -n "${AZ_SITE_PARAMETERS_COPY:-}" ]; then
      for ((index = 1; index <= $#; index++)); do
        if [ "${!index}" = "--parameters" ]; then
          next=$((index + 1)); path="${!next}"; cp "${path#@}" "$AZ_SITE_PARAMETERS_COPY"
        fi
      done
    fi
    if [ "${AZ_CREATE_FAIL:-0}" = "1" ]; then exit 1; fi
    if [ "${AZ_CREATE_FAIL_AT:-0}" = "$((counter + 1))" ]; then exit 1; fi
    rm -f "$AZ_LOG.deleted.$name"
    ;;
  "rest --method put") ;;
  "resource show "*) echo 4102444800 ;;
  "network vnet peering")
    if [ -f "$AZ_LOG.deleted.cp-site-r111111" ] && [ -n "${AZ_PEERINGS_AFTER_SWEEP:-}" ]; then
      printf '%s\\n' "$AZ_PEERINGS_AFTER_SWEEP"
    else printf '%s\\n' "${AZ_PEERINGS:-[]}"; fi
    ;;
  "provider show "*) echo Registered ;;
  "vm image show")
    if [ "${AZ_IMAGE_MISSING:-0}" = 1 ]; then
      echo "ERROR: (ResourceNotFound) image unavailable" >&2; exit 1
    fi
    ;;
  "vm list-skus "*)
    echo '[{"name":"Standard_D8s_v6","family":"standardDSv6Family","restrictions":[],
      "capabilities":[{"name":"vCPUs","value":"8"},
      {"name":"HyperVGenerations","value":"V1,V2"}]}]'
    ;;
  "vm list-usage "*)
    printf '%s\\n' "${AZ_VM_USAGE:-}"
    ;;
  "stack group delete") touch "$AZ_LOG.deleted.$name" ;;
  "disk list "*) printf '%s\\n' "${AZ_DISKS:-[]}" ;;
  "identity list "*|"identity federated-credential list"|"role assignment list")
    echo '[]'
    ;;
  "connectedk8s list "*)
    if [ -f "$AZ_STATE_FILE" ]; then echo '[]'
    elif [ "${AZ_CLUSTER_EXISTS:-0}" = "1" ]; then
      cluster_id="/subscriptions/sub/resourceGroups/rg-site/providers/"
      cluster_id+="Microsoft.Kubernetes/connectedClusters/arc-cp-${AZ_RUN}"
      printf '[{"id":"%s","name":"arc-cp-%s","tags":{"run":"%s","layer":"site"}}]\\n' \
        "$cluster_id" "$AZ_RUN" "$AZ_RUN"
    else echo '[]'; fi
    ;;
  "connectedk8s show "*)
    if [ -f "$AZ_STATE_FILE" ]; then exit 1; fi
    case "$query" in
      connectivityStatus) echo "${AZ_CONNECTED_STATUS:-Connected}" ;;
      oidcIssuerProfile.issuerUrl) echo "${AZ_SITE_ISSUER:-https://issuer.test}" ;;
      *) echo "arc-cp-${AZ_RUN:-r1a2b3c}" ;;
    esac
    ;;
  "resource delete "*)
    if [[ "$*" == *"Microsoft.Kubernetes/connectedClusters/"* ]]; then
      touch "$AZ_STATE_FILE"
    fi
    ;;
  "k8s-configuration flux list")
    printf '%s\\n' "$AZ_FLUX_CONFIGURATIONS"
    ;;
  "k8s-configuration flux show")
    echo 'ERROR: (ResourceNotFound) not found' >&2
    exit 1
    ;;
  "k8s-extension list "*) echo '[{"name":"flux"}]' ;;
  "vm boot-diagnostics get-boot-log") echo "${AZ_BOOT_LOG:-first-boot: ready}" ;;
  "vm get-instance-view "*) echo "${AZ_NODE_POWER_STATE:-PowerState/running}" ;;
  "vm run-command show")
    if [ ! -f "$AZ_LOG.$vm_name.run-command" ]; then
      echo "ERROR: (ResourceNotFound) run command not found" >&2
      exit 1
    fi
    output="$(jq -r '.value[0].message // empty
      | sub("^\\\\[stdout\\\\]\\n"; "") | sub("\\n\\\\[stderr\\\\]\\n$"; "")' \
      <<<"${AZ_BOOT_RESPONSE:-'{}'}")"
    jq -cn --arg hash "$(<"$AZ_LOG.$vm_name.run-command")" --arg output "$output" \
      '{tags:{"cp-script-hash":$hash},properties:{provisioningState:"Succeeded",instanceView:{executionState:"Succeeded",exitCode:0,output:$output,error:""}}}'
    ;;
  "vm run-command create") printf '%s' "${tags#cp-script-hash=}" > "$AZ_LOG.$vm_name.run-command" ;;
  "vm run-command delete") rm -f "$AZ_LOG.$vm_name.run-command" ;;
  "vm list "*) printf '%s\\n' "${AZ_EXISTING_VMS:-[]}" ;;
  resource\\ list\\ *)
    if [[ " $* " == *" --tag "* && " $* " == *" --resource-group "* ]]; then
      echo "ERROR: you cannot use '--tag' with '--resource-group'" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_REMAINING_RESOURCES:-[]}"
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
    if [ -n "${AZ_EXISTING_NODES_COPY:-}" ]; then
      printf '%s' "${CP_EXISTING_NODE_NAMES:-}" > "$AZ_EXISTING_NODES_COPY"
    fi
    printf 'build-params:%s:%s:%s:' \\
      "${CP_CONFIGURE_CLUSTER:-}" "${CP_OIDC_ISSUER_URL:-}" \\
      "${CP_RELEASES_SUSPENDED:-}" >> "$AZ_LOG"
    printf '%s\\n' "${CP_RELEASE_JSON:-}" >> "$AZ_LOG"
    printf 'data-collection-endpoint:%s\\n' "${CP_DATA_COLLECTION_ENDPOINT_ID:-}" >> "$AZ_LOG"
    printf 'telemetry-platform-values:%s:%s:%s:%s\\n' \\
      "${CP_TELEMETRY_DATA_COLLECTION_RULE_ID:-}" "${CP_TELEMETRY_LOGS_ENDPOINT:-}" \\
      "${CP_TELEMETRY_TRACES_ENDPOINT:-}" "${CP_TELEMETRY_METRICS_ENDPOINT:-}" >> "$AZ_LOG"
case "$2" in
  *fidelity.bicepparam) params='{"profile":"fidelity"}' ;;
  *gpu.bicepparam) params='{"profile":"gpu"}' ;;
  *) params='{"profile":"lean"}' ;;
esac
params="$(jq -c '. + {addressSpace:"10.44.0.0/22",nodeSize:"Standard_D8s_v6",agentPools:[],
  nodeImage:{publisher:"Canonical",offer:"ubuntu-24_04-lts",sku:"server",
  version:"24.04.202611301"}}' <<<"$params")"
jq -n --arg params "$params" '{parametersJson:$params,templateSpecId:null}'
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    renderer = tmp_path / "renderer"
    renderer.write_text(
        """#!/usr/bin/env bash
env | grep '^SITE_' | sort > "$(dirname "$0")/renderer.env"
printf '#cloud-config\\nwrite_files: []\\n'
""",
        encoding="utf-8",
    )
    renderer.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log),
        "AZ_STATE_FILE": str(state),
        "AZ_RUN": RUN,
        "AZ_PLATFORM_VNET_ID": (
            "/subscriptions/sub/resourceGroups/rg-platform/"
            "providers/Microsoft.Network/virtualNetworks/platform"
        ),
        "AZ_CLOUD_VNET_ID": (
            "/subscriptions/sub/resourceGroups/rg-cloud/"
            "providers/Microsoft.Network/virtualNetworks/cloud"
        ),
        "AZ_KEY_VAULT_ID": (
            "/subscriptions/test-subscription/resourceGroups/rg-site/"
            "providers/Microsoft.KeyVault/vaults/kv-test"
        ),
        "AZ_WORKSPACE_ID": (
            "/subscriptions/sub/resourceGroups/rg-platform/"
            "providers/Microsoft.OperationalInsights/workspaces/logs"
        ),
        "AZ_DATA_COLLECTION_ENDPOINT_ID": (
            "/subscriptions/sub/resourceGroups/rg-platform/"
            "providers/Microsoft.Insights/dataCollectionEndpoints/otlp"
        ),
        "AZ_TELEMETRY_DATA_COLLECTION_RULE_ID": (
            "/subscriptions/sub/resourceGroups/rg-platform/"
            "providers/Microsoft.Insights/dataCollectionRules/telemetry"
        ),
        "AZ_TELEMETRY_LOGS_ENDPOINT": "https://logs.monitor.azure.com",
        "AZ_TELEMETRY_TRACES_ENDPOINT": "https://traces.monitor.azure.com",
        "AZ_TELEMETRY_METRICS_ENDPOINT": "https://metrics.monitor.azure.com",
        "AZ_QUEUE_IDS": json.dumps(
            {
                "l2c-test": (
                    "/subscriptions/sub/resourceGroups/rg-platform/"
                    "providers/Microsoft.ServiceBus/namespaces/sb-test/queues/l2c-test"
                ),
                "c2l-test": (
                    "/subscriptions/sub/resourceGroups/rg-platform/"
                    "providers/Microsoft.ServiceBus/namespaces/sb-test/queues/c2l-test"
                ),
            }
        ),
        "AZ_REGISTRY_ID": (
            "/subscriptions/sub/resourceGroups/rg-platform/"
            "providers/Microsoft.ContainerRegistry/registries/registry"
        ),
        "AZ_FLUX_CONFIGURATIONS": ('[{"name":"platform","complianceState":"Compliant"}]'),
        "AZ_VM_USAGE": json.dumps(
            [
                {"name": {"value": family}, "limit": 100, "currentValue": 0}
                for family in ("cores", "standardDSv6Family")
            ]
        ),
        "CP_WAIT_INTERVAL": "0",
        "CP_STALL_SECONDS": "1",
        "CP_FIRST_BOOT_RENDERER": str(renderer),
        "AZURE_RESOURCE_GROUP": "rg-site",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{ROOT / '.tools/bin'}:{os.environ['PATH']}",
    }
    return env, log


def run_command(
    path: Path,
    env: dict[str, str],
    *arguments: str,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(path), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
        timeout=30,
    )


def test_site_up_isolates_stale_run_settings(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r111111",
                "tags": {
                    "run": "r111111",
                    "createdAt": utc_iso(datetime.now(UTC) - timedelta(days=2)),
                },
                "provisioningState": "succeeded",
            }
        ]
    )
    env["AZ_RUN"] = "r222222"
    result = run_command(UP, env, "r222222")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stack group create --name cp-site-r222222" in log.read_text()
    settings = (Path(env["CP_FIRST_BOOT_RENDERER"]).parent / "renderer.env").read_text()
    assert "SITE_CLUSTER_NAME=arc-cp-r222222\n" in settings


@pytest.mark.parametrize("failed_phase", [1, 2])
def test_site_up_retains_existing_run_after_failed_update(
    fake_az: tuple[dict[str, str], Path],
    failed_phase: int,
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": f"cp-site-{RUN}",
                "tags": {"run": RUN, "createdAt": utc_iso(datetime.now(UTC))},
                "provisioningState": "succeeded",
            }
        ]
    )
    env["AZ_CREATE_FAIL_AT"] = str(failed_phase)
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    commands = log.read_text()
    assert "stack group create" in commands
    assert "stack group delete" not in commands
    assert "resource delete" not in commands
    assert f"./deploy.sh site-down {RUN}" in result.stdout


def test_site_up_does_not_sweep_its_old_existing_run(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": f"cp-site-{RUN}",
                "tags": {
                    "run": RUN,
                    "createdAt": utc_iso(datetime.now(UTC) - timedelta(days=2)),
                },
                "provisioningState": "succeeded",
            }
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "stack group create" in log.read_text()
    assert "stack group delete" not in log.read_text()


def test_site_up_continues_after_stale_removal_failure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": f"cp-site-{run}",
                "tags": {
                    "run": run,
                    "createdAt": utc_iso(datetime.now(UTC) - timedelta(days=2)),
                },
                "provisioningState": "succeeded",
            }
            for run in ("r111111", "r222222")
        ]
    )
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {
                "id": "/leftover",
                "name": "leftover",
                "type": "Example/resource",
                "tags": {"run": "r111111"},
            }
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text()
    first = commands.index("stack group delete --name cp-site-r111111")
    second = commands.index("stack group delete --name cp-site-r222222")
    phase_one = commands.index(f"stack group create --name cp-site-{RUN}")
    assert first < second < phase_one
    assert "| r111111 | older than 24 hours | failed |" in result.stdout
    assert "| r222222 | older than 24 hours | removed |" in result.stdout
    assert "Some stale runs could not be removed" in result.stdout


def test_site_up_rejects_an_address_space_conflict_before_changes(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_PEERINGS"] = json.dumps(
        [
            {
                "name": "peer-platform-to-site-r111111",
                "remoteAddressSpace": {"addressPrefixes": ["10.44.0.0/22"]},
            }
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert "address space 10.44.0.0/22 in use by run r111111" in result.stdout
    commands = log.read_text()
    assert "rest --method put" not in commands
    assert "stack group create" not in commands
    assert " delete " not in commands


def test_site_up_preflights_stale_peering_before_sweeping(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r111111",
                "tags": {
                    "run": "r111111",
                    "createdAt": utc_iso(datetime.now(UTC) - timedelta(days=2)),
                },
                "provisioningState": "succeeded",
            }
        ]
    )
    env["AZ_PEERINGS"] = json.dumps(
        [
            {
                "name": "peer-platform-to-site-r111111",
                "remoteAddressSpace": {"addressPrefixes": ["10.44.0.0/22"]},
            }
        ]
    )
    env["AZ_PEERINGS_AFTER_SWEEP"] = "[]"
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text()
    assert commands.index("vm image show") < commands.index("stack group delete")
    assert commands.index("stack group delete") < commands.index("stack group create")


def test_site_up_refuses_a_stale_peering_that_remains_after_sweep(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r111111",
                "tags": {
                    "run": "r111111",
                    "createdAt": utc_iso(datetime.now(UTC) - timedelta(days=2)),
                },
                "provisioningState": "succeeded",
            }
        ]
    )
    env["AZ_PEERINGS"] = json.dumps(
        [
            {
                "name": "peer-platform-to-site-r111111",
                "remoteAddressSpace": {"addressPrefixes": ["10.44.0.0/22"]},
            }
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert "address space 10.44.0.0/22 in use by run r111111" in result.stdout
    commands = log.read_text()
    assert "stack group delete --name cp-site-r111111" in commands
    assert "rest --method put" not in commands
    assert "stack group create" not in commands


def test_site_up_checks_the_pinned_image_before_changes(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_IMAGE_MISSING"] = "1"
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert "Site preflight: node image" in result.stdout
    commands = log.read_text()
    assert "24.04.202611301" in commands
    assert "rest --method put" not in commands
    assert "stack group create" not in commands


@pytest.mark.parametrize(
    ("power", "boot_log", "message"),
    [
        ("PowerState/deallocated", "first-boot: ready", "stopped outside the pipeline"),
        ("PowerState/running", "first-boot: arc failed", "first-boot: arc failed"),
    ],
)
def test_site_up_ends_arc_wait_on_node_failure(
    fake_az: tuple[dict[str, str], Path],
    power: str,
    boot_log: str,
    message: str,
) -> None:
    env, log = fake_az
    env["AZ_EXISTING_VMS"] = json.dumps(
        [{"name": f"vm-cp-site-{RUN}-0", "tags": {"layer": "site", "run": RUN}}]
    )
    env["AZ_NODE_POWER_STATE"] = power
    env["AZ_BOOT_LOG"] = boot_log
    env["AZ_CONNECTED_STATUS"] = "Connecting"
    env["CP_SITE_REMOVE_ON_FAILURE"] = "false"
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert message in result.stdout
    assert f"vm-cp-site-{RUN}-0" in result.stdout
    assert "Failed phase: wait for Azure Arc connection" in result.stdout
    assert log.read_text().count("stack group create") == 1
    if power == "PowerState/deallocated":
        assert "vm run-command create" not in log.read_text()


def test_site_node_diagnostics_obey_remaining_budget(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"""
source "{ROOT / "scripts/azure-ops.d/_site.sh"}"
CP_DEADLINE=$((SECONDS + 60))
CP_RUN_ID={RUN}
RG_SITE=rg-site
site_nodes_running() {{ return 0; }}
cp_vm_run_command() {{
  echo "limit:$CP_VM_RUN_COMMAND_TIMEOUT_SECONDS" >&2
  echo '{{"value":[{{"message":"[stdout]\\nready\\n[stderr]"}}]}}'
}}
site_node_script vm-example "{ROOT / "scripts/azure-ops.d/_site-node-states.sh"}"
site_node_diagnostics vm-example
""",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    limits = [int(limit) for limit in re.findall(r"limit:(\d+)", result.stderr)]
    assert len(limits) == 2
    assert all(0 < limit <= 60 for limit in limits)


def test_site_up_polls_its_active_stack_before_submission(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_PENDING_POLLS"] = "2"
    env["AZ_SITE_STACKS"] = json.dumps(
        [{"name": f"cp-site-{RUN}", "provisioningState": "deploying", "tags": {"run": RUN}}]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = log.read_text().splitlines()
    first_create = next(i for i, call in enumerate(calls) if "stack group create" in call)
    polls = [call for call in calls[:first_create] if f"show --name cp-site-{RUN}" in call]
    assert len(polls) >= 3
    assert "deployment stack" in result.stdout


def test_site_up_polls_another_active_stack_before_submission(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_PENDING_POLLS"] = "2"
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r222222",
                "provisioningState": "deploying",
                "tags": {"run": "r222222", "createdAt": utc_iso(datetime.now(UTC))},
            }
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = log.read_text().splitlines()
    first_create = next(i for i, call in enumerate(calls) if "stack group create" in call)
    polls = [call for call in calls[:first_create] if "show --name cp-site-r222222" in call]
    assert len(polls) >= 3
    assert "deployment stack cp-site-r222222" in result.stdout


def test_existing_site_update_does_not_require_duplicate_vm_quota(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": f"cp-site-{RUN}",
                "provisioningState": "succeeded",
                "tags": {"run": RUN, "createdAt": utc_iso(datetime.now(UTC))},
            }
        ]
    )
    env["AZ_EXISTING_VMS"] = json.dumps(
        [
            {
                "name": f"vm-cp-site-{RUN}-0",
                "hardwareProfile": {"vmSize": "Standard_D8s_v6"},
            }
        ]
    )
    env["AZ_VM_USAGE"] = json.dumps(
        [
            {"name": {"value": family}, "limit": 8, "currentValue": 8}
            for family in ("cores", "standardDSv6Family")
        ]
    )
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("progress", [True, False])
def test_site_stack_wait_tracks_progress_not_elapsed_time(tmp_path: Path, progress: bool) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1"
CP_WAIT_INTERVAL=0
CP_STALL_SECONDS=1
CP_DEADLINE=1
SECONDS=100000
az() {
  local count=0 state=deploying
  [ ! -f "$STATE_DIR/polls" ] || count="$(cat "$STATE_DIR/polls")"
  echo "$((count + 1))" > "$STATE_DIR/polls"
  if [ "$PROGRESS" = true ]; then
    [ "$count" -lt 3 ] || state=succeeded
  else
    count=0
  fi
  if [[ "$*" == *"--query provisioningState"* ]]; then
    echo "$state"
    return
  fi
  jq -cn --arg state "$state" --arg count "$count" \
    '{properties:{provisioningState:$state,resources:[range(0;($count|tonumber))]}}'
}
cp_stack_settle cp-site-r111111 rg-site
""",
            "bash",
            str(ROOT / "scripts/azure-ops.d/_site.sh"),
        ],
        env=os.environ | {"STATE_DIR": str(tmp_path), "PROGRESS": str(progress).lower()},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if progress:
        assert result.returncode == 0, result.stdout + result.stderr
        assert int((tmp_path / "polls").read_text()) >= 4
    else:
        assert result.returncode == 4
        assert "stalled" in result.stderr


@pytest.mark.parametrize("progress", [True, False])
@pytest.mark.parametrize("probe", ["site_flux_settled", "site_flux_platform_settled"])
def test_site_flux_wait_tracks_individual_object_compliance(progress: bool, probe: str) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1"
CP_WAIT_INTERVAL=0
CP_PROGRESS_SECONDS=1
polls=0
site_nodes_running() {
  polls=$((polls + 1))
  SECONDS=$((SECONDS + 2))
}
site_cluster_name() { echo arc-cp-r111111; }
az() {
  local compliant=0 state=Non-Compliant
  if [ "$PROGRESS" = true ]; then
    compliant=$((polls - 1))
    [ "$compliant" -lt 3 ] || state=Compliant
  fi
  jq -cn --arg state "$state" --argjson count "$compliant" '
    [{name:"platform",complianceState:$state,
      statuses:[range(0;3) | {
        kind:"Deployment",
        complianceState:(if . < $count then "Compliant" else "Non-Compliant" end),
        statusConditions:[{type:"Ready",reason:"Reconciling"}]
      }]}]'
}
cp_wait_progress "Flux" 3 "$PROBE"
""",
            "bash",
            str(ROOT / "scripts/azure-ops.d/_site.sh"),
        ],
        env=os.environ | {"PROGRESS": str(progress).lower(), "PROBE": probe, "RG_SITE": "rg-site"},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if progress:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 4
        assert "Flux: stalled" in result.stderr


def test_site_up_rejects_bad_run_and_release_without_azure_calls(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    assert UP.read_text(encoding="utf-8").splitlines()[1] == (
        "# Usage: ./deploy.sh site-up <run> [<release version>] [<profile>]"
    )
    env, log = fake_az
    invalid_run = run_command(UP, env, "bad")
    invalid_release = run_command(UP, env, RUN, "invalid/version")
    assert invalid_run.returncode == 1
    assert invalid_release.returncode == 3
    assert "Invalid release version." in invalid_release.stderr
    assert not log.exists()


def test_site_up_requires_persistent_stacks_and_renderer(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_PLATFORM_STATE"] = "Failed"
    failed_stack = run_command(UP, env, RUN)
    assert failed_stack.returncode == 1
    assert "cp-platform stack must have succeeded" in failed_stack.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")

    env.pop("AZ_PLATFORM_STATE")
    # A renderer path that does not exist; the real renderer of M6-13b is tested in
    # tests/infra/test_first_boot.py.
    env["CP_FIRST_BOOT_RENDERER"] = str(
        Path(env["CP_FIRST_BOOT_RENDERER"]).with_name("missing-renderer.sh")
    )
    missing_renderer = run_command(UP, env, RUN)
    assert missing_renderer.returncode == 1
    assert "Install M6-13b" in missing_renderer.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_site_up_reports_missing_release_summary_function(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    script = tmp_path / "site-up.sh"
    script.write_text(UP.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "_site.sh").write_text(
        f'source "{ROOT / "scripts/azure-ops.d/_site.sh"}"\nunset -f cp_release_summary\n',
        encoding="utf-8",
    )
    result = run_command(script, env, RUN, "abcdef0-1")
    assert result.returncode == 1
    assert "cp_release_summary is unavailable" in result.stdout
    assert "./deploy.sh site-up" in result.stdout
    assert "./deploy.sh build-release" in result.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_site_up_requires_platform_data_collection_endpoint_output(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_MISSING_DATA_COLLECTION_ENDPOINT_ID"] = "1"
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert "Platform output telemetryDataCollectionEndpointId is missing." in result.stdout
    assert "Run ./deploy.sh platform-up." in result.stdout
    assert log.read_text(encoding="utf-8").count("vm list-skus") == 2
    assert "stack group create" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("output", "environment"),
    [
        ("telemetryDataCollectionRuleId", "AZ_MISSING_TELEMETRY_DATA_COLLECTION_RULE_ID"),
        ("telemetryLogsEndpoint", "AZ_MISSING_TELEMETRY_LOGS_ENDPOINT"),
        ("telemetryTracesEndpoint", "AZ_MISSING_TELEMETRY_TRACES_ENDPOINT"),
        ("telemetryMetricsEndpoint", "AZ_MISSING_TELEMETRY_METRICS_ENDPOINT"),
    ],
)
def test_site_up_requires_each_telemetry_platform_output(
    fake_az: tuple[dict[str, str], Path], output: str, environment: str
) -> None:
    env, log = fake_az
    env[environment] = "1"
    result = run_command(UP, env, RUN)
    assert result.returncode == 1
    assert f"Platform output {output} is missing. Run ./deploy.sh platform-up." in (
        result.stdout + result.stderr
    )
    assert log.read_text(encoding="utf-8").count("vm list-skus") == 2
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_site_up_renders_exact_settings_and_runs_both_phases(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    # Azure returns the provisioning state of a deployment stack in lower case.
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_STATE"] = "succeeded"
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert (
        "data-collection-endpoint:"
        "/subscriptions/sub/resourceGroups/rg-platform/providers/"
        "Microsoft.Insights/dataCollectionEndpoints/otlp"
    ) in lines
    assert (
        "telemetry-platform-values:"
        "/subscriptions/sub/resourceGroups/rg-platform/providers/"
        "Microsoft.Insights/dataCollectionRules/telemetry:"
        "https://logs.monitor.azure.com:https://traces.monitor.azure.com:"
        "https://metrics.monitor.azure.com"
    ) in lines
    creates = [line for line in lines if line.startswith("stack group create")]
    assert len(creates) == 2
    assert all("--deny-settings-mode none" in line for line in creates)
    assert all("--deny-settings-excluded-actions" not in line for line in creates)
    assert next(i for i, line in enumerate(lines) if line.startswith("stack group show")) < next(
        i for i, line in enumerate(lines) if line.startswith("stack group list")
    )
    assert lines.index("build-params:false::false:{}") < lines.index(
        "build-params:false:https://issuer.test:false:{}"
    )
    renderer_output = Path(env["CP_FIRST_BOOT_RENDERER"]).with_name("renderer.env")
    rendered = renderer_output.read_text(encoding="utf-8").splitlines()
    assert {line.partition("=")[0] for line in rendered} == {
        "SITE_RUN",
        "SITE_CLUSTER_NAME",
        "SITE_RESOURCE_GROUP",
        "SITE_LOCATION",
        "SITE_SUBSCRIPTION_ID",
        "SITE_TENANT_ID",
        "SITE_REGISTRY",
        "SITE_REGISTRY_TOKEN",
        "SITE_KEY_VAULT_NAME",
        "SITE_REGISTRY_SECRET",
        "SITE_IDENTITY_MODE",
        "SITE_EXCHANGE_CERTIFICATE_SECRET",
        "SITE_NODE_LABELS",
        "SITE_NODE_ROLE",
        "SITE_SERVER_ADDRESS",
        "SITE_NODE_SUBNET_PREFIX",
        "SITE_NODE_COUNT",
        "SITE_NODE_POOL_LABELS",
        "SITE_NODE_POOL_TAINTS",
        "SITE_JOIN_SECRET",
        "SITE_EGRESS_PROXY",
        "SITE_EGRESS_NO_PROXY",
        "SITE_SQL_ENDPOINT",
        "SITE_SQL_ADMIN_SECRET",
        "SITE_EXCHANGE_NAMESPACE",
        "SITE_PRIVATE_ENDPOINT_PREFIX",
        "SITE_GATEWAY_CLIENT_ID",
        "SITE_GATEWAY_TENANT_ID",
    }
    assert "SITE_CLUSTER_NAME=arc-cp-r1a2b3c" in rendered
    assert "SITE_REGISTRY=registry.azurecr.io" in rendered
    assert "SITE_NODE_LABELS=critical-path/system=true,critical-path/app=true" in rendered
    assert "SITE_NODE_ROLE=server" in rendered
    assert "SITE_SERVER_ADDRESS=10.44.0.4" in rendered
    assert "SITE_NODE_SUBNET_PREFIX=10.44.0.0/24" in rendered
    assert "SITE_NODE_COUNT=1" in rendered
    assert "SITE_NODE_POOL_LABELS=critical-path/system=true,critical-path/app=true" in rendered
    assert "SITE_NODE_POOL_TAINTS=" in rendered
    assert "SITE_JOIN_SECRET=site-r1a2b3c-join" in rendered
    assert "SITE_SQL_ADMIN_SECRET=" in rendered
    assert "SITE_EXCHANGE_NAMESPACE=sb-test.servicebus.windows.net" in rendered
    assert "SITE_PRIVATE_ENDPOINT_PREFIX=10.40.2.0/24" in rendered
    assert "SITE_GATEWAY_CLIENT_ID=" in rendered
    assert "SITE_GATEWAY_TENANT_ID=" in rendered
    assert any(
        line.startswith("extension add --name connectedk8s --version 1.11.6 --yes")
        for line in lines
    )
    assert any(
        line.startswith("extension add --name k8s-configuration --version 2.3.0 --yes")
        for line in lines
    )
    assert "| phase one (infrastructure) | Succeeded |" in result.stdout
    assert "| Arc connection | Connected |" in result.stdout
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, re.IGNORECASE)


def test_existing_nodes_keep_their_custom_data() -> None:
    main = (CLOUD / "main.bicep").read_text(encoding="utf-8")
    assert "param existingNodeNames array = []" in main
    assert main.count("    existingNodeNames: existingNodeNames\n") == 2
    for name in ("test", "gpu", "fidelity"):
        parameters = (CLOUD / f"{name}.bicepparam").read_text(encoding="utf-8")
        assert (
            "param existingNodeNames = "
            "json(readEnvironmentVariable('CP_EXISTING_NODE_NAMES', '[]'))"
        ) in parameters
    site = (ROOT / "scripts/azure-ops.d/_site.sh").read_text(encoding="utf-8")
    assert 'CP_EXISTING_NODE_NAMES="$(site_existing_node_names)"' in site
    # The link-loss check restores the site configuration through the shared site functions,
    # which leave out the custom data of existing machines.
    link_loss = (ROOT / "scripts/azure-ops.d/link-loss-check.sh").read_text(encoding="utf-8")
    assert 'site_prepare "$CP_RUN_ID"' in link_loss
    assert "site_build_parameters true" in link_loss


def test_site_up_passes_custom_data_for_new_nodes(
    fake_az: tuple[dict[str, str], Path],
    tmp_path: Path,
) -> None:
    env, log = fake_az
    copy = tmp_path / "existing-nodes"
    env["AZ_EXISTING_NODES_COPY"] = str(copy)
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(copy.read_text(encoding="utf-8")) == []
    assert "keep the first-boot document" not in result.stdout
    assert (
        f"vm list --resource-group rg-site --query [?starts_with(name, 'vm-cp-site-{RUN}-')].name"
        in log.read_text(encoding="utf-8")
    )


def test_site_up_leaves_out_custom_data_for_existing_nodes(
    fake_az: tuple[dict[str, str], Path],
    tmp_path: Path,
) -> None:
    env, _ = fake_az
    copy = tmp_path / "existing-nodes"
    env["AZ_EXISTING_NODES_COPY"] = str(copy)
    # Azure refuses to change the custom data of an existing machine, so a later deployment
    # of the run leaves it out and the machine keeps the document it was created with.
    env["AZ_EXISTING_VMS"] = json.dumps([f"vm-cp-site-{RUN}-0"])
    result = run_command(UP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(copy.read_text(encoding="utf-8")) == [f"vm-cp-site-{RUN}-0"]
    assert "Existing node machines keep the first-boot document they were created with." in (
        result.stdout
    )

    # A machine list that cannot be read counts as empty.
    env["AZ_EXISTING_VMS"] = "{}"
    unreadable = run_command(UP, env, RUN)
    assert unreadable.returncode == 0, unreadable.stdout + unreadable.stderr
    assert json.loads(copy.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("remove_on_failure", [None, "false"])
def test_site_up_requires_release_summary_and_reports_failed_creation(
    fake_az: tuple[dict[str, str], Path],
    tmp_path: Path,
    remove_on_failure: str | None,
) -> None:
    env, log = fake_az
    env.pop("CP_SITE_REMOVE_ON_FAILURE", None)
    if remove_on_failure is not None:
        env["CP_SITE_REMOVE_ON_FAILURE"] = remove_on_failure
    missing_summary = run_command(UP, env, RUN, "abcdef0-1")
    assert missing_summary.returncode == 1
    assert "Required release platform outputs are missing." in (
        missing_summary.stdout + missing_summary.stderr
    )
    assert "stack group create" not in log.read_text(encoding="utf-8")

    env["AZ_CREATE_FAIL"] = "1"
    failed = run_command(UP, env, RUN)
    assert failed.returncode == 1
    commands = log.read_text(encoding="utf-8")
    assert ("stack group delete" in commands) == (remove_on_failure is None)
    assert "Failed phase: deploy site resources (phase one)" in failed.stdout

    release_stub = tmp_path / "release-summary.sh"
    release_stub.write_text(
        """cp_release_summary() {
  printf '%s\\n' '{"platformRepository":"oci://registry/releases/platform","releaseRepository":"oci://registry/releases/local-zone","platformArtefact":{"tag":"v1"},"releaseArtefact":{"tag":"v1"},"platformPublicKey":"platform-key","releasePublicKey":"release-key"}'
}
""",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(release_stub)
    env.pop("AZ_CREATE_FAIL")
    with_release = run_command(UP, env, RUN, "abcdef0-1")
    assert with_release.returncode == 0, with_release.stdout + with_release.stderr
    release_parameters = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("build-params:true:")
    ]
    assert len(release_parameters) == 2
    assert ":true:" in release_parameters[0]
    assert ":false:" in release_parameters[1]
    assert "| Flux | Compliant |" in with_release.stdout


@pytest.mark.parametrize("response", [True, False])
def test_failed_arc_wait_reports_existing_nodes_before_failure_and_cleanup(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, response: bool
) -> None:
    env, log = fake_az
    env["AZ_CONNECTED_STATUS"] = "Offline"
    env["AZ_EXISTING_VMS"] = json.dumps(
        [
            {"name": f"vm-cp-site-{RUN}-{suffix}", "tags": {"run": RUN, "layer": "site"}}
            for suffix in ("0", "app-0")
        ]
    )
    env["AZ_BOOT_RESPONSE"] = json.dumps(
        {
            "value": [
                {
                    "message": "[stdout]\nboot\tfirst-failed-stage\tarc\n[stderr]\n"
                    if response
                    else "[stdout]\nsecret-canary\n[stderr]\n"
                }
            ]
        }
    )
    # Keep the real site-up and exit trap, but make the unsuccessful Arc poll immediate.
    script = tmp_path / "site-up.sh"
    script.write_text(UP.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "_site.sh").write_text(
        f'source "{ROOT / "scripts/azure-ops.d/_site.sh"}"\n'
        'cp_wait_progress() { shift 2; "$@"; }\n',
        encoding="utf-8",
    )
    result = run_command(script, env, RUN)
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.index("| Node | Boot check | State |") < result.stdout.index(
        "Failed phase: wait for Azure Arc connection"
    )
    for i in range(1, 3):
        expected = (
            f"| {i} | first-failed-stage | arc |"
            if response
            else (f"| {i} | Run Command | unavailable |")
        )
        assert expected in result.stdout
    assert "secret-canary" not in result.stdout
    calls = log.read_text(encoding="utf-8").splitlines()
    probes = [i for i, call in enumerate(calls) if call.startswith("vm run-command create")]
    assert len(probes) == 2
    assert all("cp-site-node-boot" in calls[i] for i in probes)
    assert max(probes) < next(i for i, call in enumerate(calls) if "stack group delete" in call)


def test_site_up_orders_suspended_platform_and_resumed_release_updates(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_STATE"] = "succeeded"
    release_stub = tmp_path / "release-summary.sh"
    release_stub.write_text(
        """cp_release_summary() {
  printf '%s\\n' '{"platformRepository":"oci://registry/releases/platform","releaseRepository":"oci://registry/releases/local-zone","platformArtefact":{"tag":"v1"},"releaseArtefact":{"tag":"v1"},"platformPublicKey":"platform-key","releasePublicKey":"release-key"}'
}
""",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(release_stub)

    result = run_command(UP, env, RUN, "abcdef0-1")
    assert result.returncode == 0, result.stdout + result.stderr

    lines = log.read_text(encoding="utf-8").splitlines()
    events = [
        "parameters"
        if line.startswith("build-params:")
        else "stack"
        if line.startswith("stack group create")
        else "flux"
        if line.startswith("k8s-configuration flux list")
        else None
        for line in lines
    ]
    assert [event for event in events if event is not None] == [
        "parameters",
        "parameters",
        "parameters",
        "stack",
        "parameters",
        "stack",
        "flux",
        "parameters",
        "stack",
        "flux",
    ]
    parameters = [line for line in lines if line.startswith("build-params:")]
    assert parameters[3].startswith("build-params:true:https://issuer.test:true:")
    assert parameters[4].startswith("build-params:true:https://issuer.test:false:")
    for phase in ("phase two (platform)", "Flux platform", "phase two (releases)", "Flux"):
        assert f"| {phase} |" in result.stdout


@pytest.mark.parametrize("budgeted", [True, False])
def test_site_up_wait_budget_and_failure_report(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, budgeted: bool
) -> None:
    env, log = fake_az
    env["AZ_FLUX_CONFIGURATIONS"] = json.dumps(
        [
            {"name": "platform", "complianceState": "Compliant"},
            {
                "name": "release-decision-service",
                "complianceState": "Non-Compliant" if budgeted else "Compliant",
            },
        ]
    )
    env["CP_SITE_REMOVE_ON_FAILURE"] = "false"
    env["CP_STALL_SECONDS"] = "1"
    release_stub = tmp_path / "release-summary.sh"
    release_stub.write_text(
        """cp_release_summary() {
  printf '%s\\n' '{"platformRepository":"oci://registry/releases/platform","releaseRepository":"oci://registry/releases/local-zone","platformArtefact":{"tag":"v1"},"releaseArtefact":{"tag":"v1"},"platformPublicKey":"platform-key","releasePublicKey":"release-key"}'
}
""",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(release_stub)
    script = tmp_path / "site-up.sh"
    script.write_text(UP.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "_site.sh").write_text(
        f"""source "{ROOT / "scripts/azure-ops.d/_site.sh"}"
eval "$(declare -f cp_wait_progress | sed '1s/cp_wait_progress/cp_wait_progress_original/')"
cp_wait_progress() {{
  case "$1" in
    "Azure Arc"*|"Flux"*) echo "wait-limit:$2" >> "$AZ_LOG" ;;
  esac
  cp_wait_progress_original "$@"
}}
""",
        encoding="utf-8",
    )

    result = run_command(script, env, RUN, "abcdef0-1")
    lines = log.read_text(encoding="utf-8").splitlines()
    limits = [
        int(line.removeprefix("wait-limit:")) for line in lines if line.startswith("wait-limit:")
    ]
    assert len(limits) == 3
    if budgeted:
        assert result.returncode == 4
        assert limits == [1, 1, 1]
        assert "stalled" in result.stdout
        assert "Failed phase: wait for Flux compliance" in result.stdout
        assert "Flux release-decision-service: Non-Compliant" in result.stdout
        assert "Site stack state:" in result.stdout
        assert not any(line.startswith("stack group delete") for line in lines)
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert limits == [1, 1, 1]


def test_site_up_does_not_resume_releases_when_platform_wait_fails(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    env["AZ_PLATFORM_STATE"] = "succeeded"
    env["AZ_CLOUD_STATE"] = "succeeded"
    env["AZ_FLUX_CONFIGURATIONS"] = json.dumps(
        [
            {
                "name": "platform",
                "complianceState": "Non-Compliant",
                "statuses": [
                    {
                        "kind": "OCIRepository",
                        "statusConditions": [{"reason": "VerificationError"}],
                    }
                ],
            }
        ]
    )
    env["SITE_VERIFICATION_GRACE"] = "0"
    release_stub = tmp_path / "release-summary.sh"
    release_stub.write_text(
        """cp_release_summary() {
  printf '%s\\n' '{"platformRepository":"oci://registry/releases/platform","releaseRepository":"oci://registry/releases/local-zone","platformArtefact":{"tag":"v1"},"releaseArtefact":{"tag":"v1"},"platformPublicKey":"platform-key","releasePublicKey":"release-key"}'
}
""",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(release_stub)

    result = run_command(UP, env, RUN, "abcdef0-1")
    assert result.returncode == 1
    assert "Failed phase: wait for Flux platform compliance" in result.stdout
    assert "wait ended early" in result.stdout
    release_parameters = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("build-params:true:")
    ]
    assert len(release_parameters) == 1
    assert ":true:" in release_parameters[0]


@pytest.mark.parametrize("final_state", ["succeeded", "not-found", "deletingresources"])
def test_site_removal_waits_for_a_terminal_stack(tmp_path: Path, final_state: str) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source "$1"
SITE_STACK=cp-site-r1a2b3c
CP_RUN_ID=r1a2b3c
RG_SITE="$STATE_DIR"
cp_stack_state() {
  local polls=0
  [ ! -f "$STATE_DIR/polled" ] || read -r polls < "$STATE_DIR/polled"
  if [ "$polls" -ge 3 ]; then echo "$FINAL_STATE"; else echo deletingresources; fi
}
cp_stack_settle_probe() {
  local polls=0
  [ ! -f "$STATE_DIR/polled" ] || read -r polls < "$STATE_DIR/polled"
  polls=$((polls + 1))
  echo "$polls" > "$STATE_DIR/polled"
  if [ "$FINAL_STATE" = deletingresources ]; then
    echo deletingresources
    return 1
  fi
  if [ "$polls" -lt 3 ]; then
    echo "deletingresources|$polls"
    return 1
  fi
  echo "$FINAL_STATE|0"
}
site_stack_setting() { :; }
az() {
  case "$1 $2" in
    "account show") echo test-subscription ;;
    "resource list"|"identity list"|"role assignment list") echo '[]' ;;
    *) echo '{}' ;;
  esac
}
site_remove_cluster() {
  [ "$(cat "$STATE_DIR/polled")" -ge 3 ] || return 1
  echo cluster-removed
}
cp_stack_down() {
  [ "$(cat "$STATE_DIR/polled")" -ge 3 ] || return 1
  echo stack-removed
}
site_tagged_resources() { echo verified >&2; }
site_remove_run
""",
            "bash",
            str(ROOT / "scripts/azure-ops.d/_site.sh"),
        ],
        env={
            **os.environ,
            "STATE_DIR": str(tmp_path),
            "FINAL_STATE": final_state,
            "CP_WAIT_INTERVAL": "0",
            "CP_STALL_SECONDS": "1",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if final_state == "deletingresources":
        assert result.returncode == 4
        assert "Waiting for site stack operation in state deletingresources." in result.stdout
        assert "Site removal failed while waiting for site stack state deletingresources." in (
            result.stdout
        )
        assert "removed" not in result.stdout
        assert "verified" not in result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert int((tmp_path / "polled").read_text(encoding="utf-8")) >= 3
        assert "Waiting for site stack operation" in result.stdout
        assert "cluster-removed\nstack-removed" in result.stdout
        assert "configuration-removed" not in result.stdout
        assert "verified" in result.stderr


def test_site_down_retries_throttled_stack_read(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    (tmp_path / "sitecustomize.py").write_text(
        'import sys\nimport time\nif sys.argv[0] == "-c":\n    time.sleep = lambda _: None\n',
        encoding="utf-8",
    )
    env["PYTHONPATH"] = str(tmp_path)
    env["AZ_THROTTLE_FIRST_STACK_READ"] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "TooManyRequests" in result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    reads = [
        i
        for i, line in enumerate(commands)
        if line.startswith("stack group show") and "--query provisioningState" in line
    ]
    assert len(reads) >= 2
    assert commands[reads[0]] == commands[reads[1]]
    assert any(line.startswith("stack group delete") for line in commands)


def test_site_down_orders_configuration_cluster_and_stack_cleanup(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    # Direct removal replaces the former configuration redeployment.
    env, log = fake_az
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_CLUSTER_EXISTS"] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("stack group create") for line in commands)
    extension_delete = next(
        index for index, line in enumerate(commands) if line.startswith("k8s-extension delete")
    )
    cluster_delete = next(
        index for index, line in enumerate(commands) if line.startswith("resource delete --ids")
    )
    stack_delete = next(
        index for index, line in enumerate(commands) if line.startswith("stack group delete")
    )
    assert extension_delete < cluster_delete < stack_delete
    flux_deletes = [line for line in commands if line.startswith("k8s-configuration flux delete")]
    assert flux_deletes and all("--force" in line for line in flux_deletes)
    assert all(commands.index(line) < extension_delete for line in flux_deletes)
    assert "--force" in commands[extension_delete]
    secret_deletes = [
        index for index, line in enumerate(commands) if line.startswith("rest --method delete")
    ]
    assert len(secret_deletes) == 3
    assert all(index > stack_delete for index in secret_deletes)
    assert "--no-wait" in commands[stack_delete]


def test_site_down_allows_absent_telemetry_outputs(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    # Direct removal does not need telemetry outputs for a redeployment.
    env, log = fake_az
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_CLUSTER_EXISTS"] = "1"
    for output in (
        "AZ_MISSING_TELEMETRY_DATA_COLLECTION_RULE_ID",
        "AZ_MISSING_TELEMETRY_LOGS_ENDPOINT",
        "AZ_MISSING_TELEMETRY_TRACES_ENDPOINT",
        "AZ_MISSING_TELEMETRY_METRICS_ENDPOINT",
    ):
        env[output] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert "stack group create" not in commands
    assert "stack group delete" in commands


@pytest.mark.parametrize("command", ["site-down", "sweep"])
@pytest.mark.parametrize("stack", ["cp-platform", "cp-cloud"])
@pytest.mark.parametrize("state", ["failed", "absent"])
def test_configured_run_cleanup_does_not_require_persistent_stacks(
    fake_az: tuple[dict[str, str], Path], command: str, stack: str, state: str
) -> None:
    env, log = fake_az
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_CLUSTER_EXISTS"] = "1"
    if state == "absent":
        env["AZ_ABSENT_PERSISTENT_STACK"] = stack
    else:
        env["AZ_PLATFORM_STATE" if stack == "cp-platform" else "AZ_CLOUD_STATE"] = "Failed"
    env["AZ_SITE_STACKS"] = json.dumps(
        [{"name": f"cp-site-{RUN}", "tags": {"run": RUN}, "provisioningState": "succeeded"}]
    )
    result = run_command(DOWN if command == "site-down" else SWEEP, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    cluster_delete = next(
        i for i, line in enumerate(commands) if line.startswith("resource delete --ids")
    )
    stack_delete = next(
        i for i, line in enumerate(commands) if line.startswith("stack group delete")
    )
    assert cluster_delete < stack_delete
    assert not any(line.startswith("stack group create") for line in commands)
    assert not any(
        line.startswith("stack group show") and f"--name {stack} " in line for line in commands
    )


def test_site_down_reads_a_failed_stack_from_its_parameters(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    # Direct removal also handles failed stacks without redeploying their parameters.
    env, log = fake_az
    # A failed deployment leaves the stack without outputs; the parameters of that deployment
    # still hold the identity mode, the issuer and whether the configuration was applied.
    env["AZ_SITE_NO_OUTPUTS"] = "1"
    env["AZ_SITE_STATE"] = "Failed"
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_CLUSTER_EXISTS"] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("stack group create") for line in commands)
    cluster_delete = next(
        index for index, line in enumerate(commands) if line.startswith("resource delete --ids")
    )
    stack_delete = next(
        index for index, line in enumerate(commands) if line.startswith("stack group delete")
    )
    assert cluster_delete < stack_delete


def test_site_down_forces_configuration_removal_for_failed_offline_run(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_SITE_STATE"] = "Failed"
    env["AZ_CONNECTED_STATUS"] = "Offline"
    env["AZ_CLUSTER_EXISTS"] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8").splitlines()
    assert not any(line.startswith("stack group create") for line in commands)
    flux = [
        i for i, line in enumerate(commands) if line.startswith("k8s-configuration flux delete")
    ]
    extensions = [i for i, line in enumerate(commands) if line.startswith("k8s-extension delete")]
    cluster = next(i for i, line in enumerate(commands) if line.startswith("resource delete --ids"))
    stack = next(i for i, line in enumerate(commands) if line.startswith("stack group delete"))
    assert flux and extensions
    assert all("--force" in commands[i] for i in flux + extensions)
    assert max(flux) < min(extensions) < cluster < stack


def test_site_down_continues_when_the_configuration_update_fails(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    # A failing create is irrelevant because direct cleanup no longer redeploys.
    env, log = fake_az
    env["AZ_SITE_CONFIGURED"] = "true"
    env["AZ_CLUSTER_EXISTS"] = "1"
    env["AZ_CREATE_FAIL"] = "1"
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert "stack group create" not in commands
    assert "resource delete --ids" in commands
    assert "stack group delete" in commands


def test_site_down_fails_when_a_tagged_resource_remains(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_REMAINING_RESOURCES"] = json.dumps(
        [
            {
                "id": "/leftover",
                "name": "leftover",
                "type": "Example/resource",
                "tags": {"run": RUN},
            },
            {
                "id": "/other-run",
                "name": "other-run",
                "type": "Example/resource",
                "tags": {"run": "r999999"},
            },
            {"id": "/untagged", "name": "untagged", "type": "Example/resource", "tags": None},
        ]
    )
    result = run_command(DOWN, env, RUN)
    assert result.returncode == 1
    assert result.stdout.count("Remaining resource: leftover Example/resource") == 1
    assert "other-run" not in result.stdout
    assert "untagged" not in result.stdout


@pytest.mark.parametrize("kind", ["peering", "peering-no-remote", "disk"])
def test_site_down_fails_when_an_untagged_resource_remains(
    fake_az: tuple[dict[str, str], Path], kind: str
) -> None:
    env, log = fake_az
    if kind.startswith("peering"):
        env["AZ_REMAINING_RESOURCES"] = json.dumps(
            [
                {
                    "id": "/hub",
                    "name": "hub",
                    "type": "Microsoft.Network/virtualNetworks",
                    "tags": {"layer": "platform"},
                }
            ]
        )
        env["AZ_PEERINGS"] = json.dumps(
            [
                {
                    "id": f"/hub/peer-platform-to-site-{RUN}",
                    "name": f"peer-platform-to-site-{RUN}",
                    "properties": (
                        {"remoteVirtualNetwork": {"id": f"/site-{RUN}"}}
                        if kind == "peering"
                        else {}
                    ),
                }
            ]
        )
        expected = (
            f"/hub/peer-platform-to-site-{RUN} "
            "Microsoft.Network/virtualNetworks/virtualNetworkPeerings"
        )
    else:
        env["AZ_DISKS"] = json.dumps(
            [
                {"id": "/disk", "name": f"osdisk-cp-site-{RUN}-node"},
                {"id": "/other", "name": "osdisk-cp-site-r999999-node"},
            ]
        )
        expected = f"osdisk-cp-site-{RUN}-node Microsoft.Compute/disks"

    result = run_command(DOWN, env, RUN)
    assert result.returncode == 1, result.stdout + result.stderr
    assert f"Remaining resource: {expected}" in result.stdout
    assert "osdisk-cp-site-r999999-node" not in result.stdout
    assert "stack group delete" in log.read_text()


def test_sweep_selects_stale_stacks_and_orphan_clusters(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    old = utc_iso(datetime.now(UTC) - timedelta(days=2))
    deploying = utc_iso(datetime.now(UTC) - timedelta(hours=3))
    fresh = utc_iso(datetime.now(UTC))
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r111111",
                "tags": {"run": "r111111", "createdAt": old},
                "provisioningState": "Succeeded",
            },
            {
                "name": "cp-site-r222222",
                "tags": {"run": "r222222", "createdAt": deploying},
                "provisioningState": "deploying",
            },
            {
                "name": "cp-site-r333333",
                "tags": {"run": "r333333", "createdAt": fresh},
                "provisioningState": "Succeeded",
            },
        ]
    )
    env["AZ_CLUSTER_EXISTS"] = "1"
    env["AZ_RUN"] = "r444444"
    result = run_command(SWEEP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "r111111" in result.stdout
    assert "r222222" in result.stdout
    assert "r333333" not in result.stdout
    assert "r444444" in result.stdout
    assert "deploying over 130 minutes" in result.stdout
    assert "resource delete --ids" in log.read_text(encoding="utf-8")


def test_sweep_selects_abandoned_tier_a_runs_without_removing_other_runs(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    fresh = utc_iso(datetime.now(UTC) - timedelta(minutes=10))
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": f"cp-site-{run}",
                "tags": {"run": run, "createdAt": fresh, "origin": origin},
                "provisioningState": "failed",
            }
            for run, origin in (
                ("r111111", "tier-a-run"),
                ("r222222", "tier-a-run"),
                ("r333333", "site-up"),
            )
        ]
    )
    env["CP_SITE_SWEEP_TIER_A"] = "true"
    env["CP_SITE_SWEEP_EXCLUDE_RUN"] = "r222222"
    result = run_command(SWEEP, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "r111111" in result.stdout
    assert "r222222" not in result.stdout
    assert "r333333" not in result.stdout
    commands = log.read_text()
    assert "stack group delete --name cp-site-r111111" in commands
    assert "stack group delete --name cp-site-r222222" not in commands
    assert "stack group delete --name cp-site-r333333" not in commands


def test_sweep_all_selects_fresh_stacks(fake_az: tuple[dict[str, str], Path]) -> None:
    env, _ = fake_az
    env["AZ_SITE_STACKS"] = json.dumps(
        [
            {
                "name": "cp-site-r333333",
                "tags": {
                    "run": "r333333",
                    "createdAt": utc_iso(datetime.now(UTC)),
                },
                "provisioningState": "Succeeded",
            }
        ]
    )
    result = run_command(SWEEP, env, "--all")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "r333333" in result.stdout


def test_sweep_one_run_waits_and_does_not_remove_other_runs(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    result = subprocess.run(
        [
            "bash",
            "-c",
            """
source scripts/azure-ops.d/_site.sh
cp_init
az() {
  case "$1 $2 $3" in
    "stack group list")
      echo '[{"name":"cp-site-r111111","tags":{"run":"r111111"},
        "provisioningState":"deploying"},
        {"name":"cp-site-r222222","tags":{"run":"r222222"},
        "provisioningState":"failed"}]'
      ;;
    "connectedk8s list "*)
      echo '[{"id":"other","tags":{"run":"r333333","layer":"site"}}]'
      ;;
    "account show "*) echo test-subscription ;;
    "identity list "*|"role assignment list"|"resource list "*) echo '[]' ;;
    *) echo unexpected; return 1 ;;
  esac
}
cp_stack_state() {
  if [ -f "$AZ_STATE_FILE.settled" ]; then echo succeeded
  else echo deploying; fi
}
cp_stack_settle_probe() {
  local polls=0
  [ ! -f "$AZ_STATE_FILE.polls" ] || read -r polls < "$AZ_STATE_FILE.polls"
  polls=$((polls + 1))
  echo "$polls" > "$AZ_STATE_FILE.polls"
  if [ "$polls" -lt 3 ]; then echo "deploying|$polls"; return 1; fi
  touch "$AZ_STATE_FILE.settled"
  echo 'succeeded|0'
}
site_load_stack_settings() { :; }
site_stack_setting() { :; }
cp_stack_output() { echo false; }
site_remove_cluster() { :; }
cp_stack_down() {
  [ "$(cat "$AZ_STATE_FILE.polls")" -ge 3 ] || return 1
  echo "removed:$CP_RUN_ID"
}
site_tagged_resources() { :; }
site_sweep false r111111
""",
        ],
        env=env,
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Waiting for site stack operation in state deploying." in result.stdout
    assert "removed:r111111" in result.stdout
    assert "selected run" in result.stdout
    assert "r222222" not in result.stdout
    assert "r333333" not in result.stdout


def test_site_modules_are_versioned_and_listed_in_bom() -> None:
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    site_entries = {entry["source"] for entry in bom["site"]}
    references = set()
    for path in CLOUD.rglob("*.bicep"):
        references.update(
            re.findall(
                r"""['"](br:[^'"]+)['"]""",
                path.read_text(encoding="utf-8"),
            )
        )
    assert references
    # The section also lists the node image and the first-boot downloads of M6-13b.
    assert references == {source for source in site_entries if source.startswith("br:")}
    image = next(entry for entry in bom["site"] if entry["name"] == "Ubuntu Server 24.04 LTS")
    assert image["version"] == "24.04.202611301"
    sql_image = next(entry for entry in bom["site"] if entry["name"].startswith("SQL Server 2025"))
    assert sql_image["version"] == "17.0.251204"
    assert sql_image["validatedIn"] == ["tier-b"]
    tools = {entry["name"]: entry["version"] for entry in bom["tools"]}
    assert tools["connectedk8s Azure CLI extension"] == "1.11.6"
    assert tools["k8s-configuration Azure CLI extension"] == "2.3.0"
