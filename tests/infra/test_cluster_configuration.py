from __future__ import annotations

import json
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any, cast

import pytest

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
LOCAL_ZONE = ROOT / "infra/local-zone"
EXPECTED_PARAMETERS = {
    "site",
    "platformRepository",
    "releaseRepository",
    "platformArtefact",
    "releaseArtefact",
    "platformPublicKey",
    "releasePublicKey",
    "platformPath",
    "releasesSuspended",
    "applicationNamespaces",
    "extraNamespaceVariables",
    "releaseArtefactOverrides",
    "modelServingReleasePath",
    "localDataReleasePath",
    "containerLogNamespaces",
    "logAnalyticsWorkspaceId",
    "dataCollectionEndpointId",
    "fluxExtensionVersion",
    "policyExtensionVersion",
    "monitorExtensionVersion",
    "tags",
    "policyExcludedNamespaces",
}
EXPECTED_NAMESPACES = {
    "decision-service",
    "workflow-host",
    "tool-gateway",
    "connector-host",
    "action-executor",
    "boundary-gateway",
    "evaluation-runner",
    "model-serving",
    "local-data",
    "release-check",
}
EXPECTED_VARIABLES = {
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
EXPECTED_POLICY_EXCLUSIONS = [
    "kube-system",
    "gatekeeper-system",
    "azure-arc",
    "azure-extensions-usage-system",
    "flux-system",
]


def _build_json(bicep: str, path: Path, *, params: bool = False) -> dict[str, Any]:
    command = (
        [bicep, "build-params", str(path), "--stdout"]
        if params
        else [
            bicep,
            "build",
            "--stdout",
            str(path),
        ]
    )
    result = subprocess.run(  # noqa: S603
        command,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "BCP081" not in result.stderr
    return cast(dict[str, Any], json.loads(result.stdout))


def _load_example_parameters(bicep: str) -> dict[str, Any]:
    result = _build_json(bicep, LOCAL_ZONE / "example.bicepparam", params=True)
    parameter_file = json.loads(result["parametersJson"])
    return {name: value["value"] for name, value in parameter_file["parameters"].items()}


def _resources(template: dict[str, Any]) -> list[dict[str, Any]]:
    resources = template.get("resources", {})
    entries = resources.values() if isinstance(resources, dict) else resources
    result: list[dict[str, Any]] = []
    for resource in entries:
        result.append(resource)
        nested = resource.get("properties", {}).get("template")
        if isinstance(nested, dict):
            result.extend(_resources(nested))
    return result


def _one_resource(resources: list[dict[str, Any]], resource_type: str, name: str) -> dict[str, Any]:
    matches = [
        resource
        for resource in resources
        if resource["type"].lower() == resource_type.lower() and resource["name"] == name
    ]
    assert len(matches) == 1
    return matches[0]


def _resolve_site_expression(expression: str, site: dict[str, Any]) -> Any:
    if not expression.startswith("["):
        return expression
    if "last(split(parameters('site').egress.proxy, ':'))" in expression:
        return (
            site["egress"]["proxy"].rsplit(":", 1)[-1] if site["egress"]["mode"] == "proxy" else ""
        )
    direct = re.fullmatch(r"\[parameters\('site'\)((?:\.[A-Za-z0-9_]+)+)\]", expression)
    if direct:
        value: Any = site
        for part in direct.group(1).lstrip(".").split("."):
            value = value[part]
        return value

    joined = re.fullmatch(
        r"\[join\(parameters\('site'\)((?:\.[A-Za-z0-9_]+)+), ','\)\]",
        expression,
    )
    if joined:
        value = site
        for part in joined.group(1).lstrip(".").split("."):
            value = value[part]
        return ",".join(value)

    raise AssertionError(f"Unexpected compiled site variable expression: {expression}")


@pytest.fixture(scope="module")
def bicep() -> str:
    return require_tool("bicep")


@pytest.fixture(scope="module")
def template(bicep: str) -> dict[str, Any]:
    return _build_json(bicep, LOCAL_ZONE / "main.bicep")


@pytest.fixture(scope="module")
def resources(template: dict[str, Any]) -> list[dict[str, Any]]:
    return _resources(template)


@pytest.fixture(scope="module")
def example_parameters(bicep: str) -> dict[str, Any]:
    return _load_example_parameters(bicep)


def test_module_parameters_and_defaults(bicep: str, template: dict[str, Any]) -> None:
    parameters = template["parameters"]
    assert set(parameters) == EXPECTED_PARAMETERS
    assert {name for name, definition in parameters.items() if "defaultValue" in definition} == {
        "policyExcludedNamespaces",
        "extraNamespaceVariables",
        "releaseArtefactOverrides",
        "modelServingReleasePath",
        "localDataReleasePath",
        "dataCollectionEndpointId",
        "releasesSuspended",
        "platformPath",
    }
    assert parameters["releasesSuspended"]["defaultValue"] is False
    assert parameters["platformPath"]["defaultValue"] == "."
    assert parameters["policyExcludedNamespaces"]["defaultValue"] == EXPECTED_POLICY_EXCLUSIONS
    assert parameters["extraNamespaceVariables"]["defaultValue"] == {}
    assert parameters["releaseArtefactOverrides"]["defaultValue"] == {}
    assert parameters["modelServingReleasePath"]["defaultValue"] == "./model-serving"
    assert parameters["localDataReleasePath"]["defaultValue"] == "./local-data"
    assert parameters["dataCollectionEndpointId"]["defaultValue"] == ""

    missing = template["variables"]["checkedApplicationNamespaces"]
    assert "decision-service" in str(template["variables"]["requiredApplicationNamespaces"])
    assert "fail(" in missing


def test_configurations_wait_for_extensions(bicep: str, template: dict[str, Any]) -> None:
    assert "extensions" in template["resources"]["fluxConfigurations"]["dependsOn"]
    assert "extensions" in template["resources"]["monitoring"]["dependsOn"]

    extension_template = _build_json(bicep, LOCAL_ZONE / "modules/extensions.bicep")
    monitor = next(
        resource
        for resource in extension_template["resources"]
        if resource["name"] == "azuremonitor-containers"
    )
    assert any("'flux'" in dependency for dependency in monitor["dependsOn"])


def test_extensions_are_pinned_and_minor_auto_upgrade_is_disabled(
    resources: list[dict[str, Any]],
) -> None:
    extensions = [
        resource
        for resource in resources
        if resource["type"] == "Microsoft.KubernetesConfiguration/extensions"
    ]
    assert {resource["properties"]["extensionType"] for resource in extensions} == {
        "microsoft.flux",
        "microsoft.policyinsights",
        "microsoft.azuremonitor.containers",
    }
    expected_versions = {
        "microsoft.flux": "[parameters('fluxExtensionVersion')]",
        "microsoft.policyinsights": "[parameters('policyExtensionVersion')]",
        "microsoft.azuremonitor.containers": "[parameters('monitorExtensionVersion')]",
    }
    for resource in extensions:
        properties = resource["properties"]
        # Arc extension agents reach Azure only with the extension's own identity.
        assert resource["identity"] == {"type": "SystemAssigned"}
        expected_version = expected_versions[properties["extensionType"]]
        if properties["extensionType"] == "microsoft.azuremonitor.containers":
            # An empty pin follows the stable train until a site reports the version to pin.
            assert properties["releaseTrain"] == "stable"
            pin = "empty(parameters('monitorExtensionVersion'))"
            assert pin in str(properties["autoUpgradeMinorVersion"])
            assert pin in str(properties["version"])
            assert expected_version.strip("[]") in str(properties["version"])
        else:
            assert properties["autoUpgradeMinorVersion"] is False
            assert properties["version"] == expected_version

    flux = next(
        resource
        for resource in extensions
        if resource["properties"]["extensionType"] == "microsoft.flux"
    )
    assert flux["properties"]["configurationSettings"]["multiTenancy.enforce"] == "true"
    monitor = next(
        resource
        for resource in extensions
        if resource["properties"]["extensionType"] == "microsoft.azuremonitor.containers"
    )
    settings = monitor["properties"]["configurationSettings"]
    assert settings["amalogs.useAADAuth"] == "true"
    assert settings["logAnalyticsWorkspaceResourceID"] == "[parameters('logAnalyticsWorkspaceId')]"
    # The chart renders its agents only when the workspace ID and a key value are set. With
    # managed identity authentication the key is the Azure CLI's placeholder, never a workspace
    # key, and both travel as protected settings.
    protected = monitor["properties"]["configurationProtectedSettings"]
    assert set(protected) == {"amalogs.secret.wsid", "amalogs.secret.key"}
    assert "customerId" in protected["amalogs.secret.wsid"]
    assert protected["amalogs.secret.key"] == "<not_used>"
    assert "listKeys" not in json.dumps(monitor)
    assert not any("secret" in key for key in settings)


def test_every_flux_kustomization_retries_after_one_minute(
    resources: list[dict[str, Any]],
) -> None:
    configurations = [
        resource
        for resource in resources
        if resource["type"].lower() == "microsoft.kubernetesconfiguration/fluxconfigurations"
    ]
    assert len(configurations) == 2
    for configuration in configurations:
        for kustomization in configuration["properties"]["kustomizations"].values():
            assert kustomization["retryIntervalInSeconds"] == 60
            assert "syncIntervalInSeconds" not in kustomization
            assert "timeoutInSeconds" not in kustomization


def test_flux_configurations_verify_separate_keys_and_substitute_site_values(
    template: dict[str, Any],
    resources: list[dict[str, Any]],
    example_parameters: dict[str, Any],
) -> None:
    platform = _one_resource(
        resources, "Microsoft.KubernetesConfiguration/fluxConfigurations", "platform"
    )
    platform_properties = platform["properties"]
    assert platform_properties["scope"] == "cluster"
    assert platform_properties["namespace"] == "flux-system"
    assert "suspend" not in platform_properties
    assert platform_properties["sourceKind"] == "OCIRepository"
    assert platform_properties["ociRepository"]["localAuthRef"] == "registry-pull"
    assert platform_properties["ociRepository"]["verify"] == {
        "provider": "cosign",
        "verificationConfig": {"cosign.pub": "[base64(parameters('platformPublicKey'))]"},
    }
    assert platform_properties["ociRepository"]["repositoryRef"] == (
        "[if(empty(variables('platformDigest')), createObject('tag', "
        "parameters('platformArtefact').tag), createObject('digest', variables('platformDigest')))]"
    )

    kustomizations = platform_properties["kustomizations"]
    assert set(kustomizations) == {"infrastructure", "policies", "egress"}
    assert kustomizations["policies"]["dependsOn"] == ["infrastructure"]
    assert kustomizations["egress"]["dependsOn"] == ["policies"]
    assert "/egress/proxy" in kustomizations["egress"]["path"]
    assert "/egress/direct" in kustomizations["egress"]["path"]
    assert "parameters('site').egress.mode" in kustomizations["egress"]["path"]

    release = _one_resource(
        resources,
        "Microsoft.KubernetesConfiguration/fluxConfigurations",
        "[format('release-{0}', variables('releaseNamespaces')[copyIndex()])]",
    )
    assert release["copy"]["count"] == "[length(variables('releaseNamespaces'))]"
    assert release["properties"]["scope"] == "namespace"
    assert release["properties"]["suspend"] == "[parameters('releasesSuspended')]"
    assert release["properties"]["namespace"] == ("[variables('releaseNamespaces')[copyIndex()]]")
    assert release["properties"]["ociRepository"]["localAuthRef"] == "registry-pull"
    assert release["properties"]["ociRepository"]["verify"] == {
        "provider": "cosign",
        "verificationConfig": {"cosign.pub": "[base64(parameters('releasePublicKey'))]"},
    }
    assert release["properties"]["ociRepository"]["repositoryRef"] == (
        "[if(contains(parameters('releaseArtefactOverrides'), "
        "variables('releaseNamespaces')[copyIndex()]), createObject('tag', "
        "parameters('releaseArtefactOverrides')[variables('releaseNamespaces')[copyIndex()]].tag), "
        "if(empty(variables('releaseDigest')), createObject('tag', "
        "parameters('releaseArtefact').tag), createObject('digest', variables('releaseDigest'))))]"
    )
    assert "parameters('releaseArtefactOverrides')" in str(template["variables"])
    assert "application namespaces" in str(template["variables"]["checkedReleaseArtefactOverrides"])
    assert release["dependsOn"] == ["platform"]
    path = release["properties"]["kustomizations"]["workload"]["path"]
    assert "model-serving" in path and "modelServingReleasePath" in path
    assert "local-data" in path and "localDataReleasePath" in path

    release_workload = release["properties"]["kustomizations"]["workload"]
    assert release_workload["prune"] is True
    assert release_workload["wait"] is True
    assert "parameters('extraNamespaceVariables')" in release_workload["postBuild"]["substitute"]
    assert "variables('postBuildSubstitution')" in release_workload["postBuild"]["substitute"]
    for kustomization in kustomizations.values():
        assert kustomization["prune"] is True
        assert kustomization["wait"] is True
        assert kustomization["postBuild"]["substitute"] == ("[variables('postBuildSubstitution')]")

    assert set(example_parameters["applicationNamespaces"]) == EXPECTED_NAMESPACES
    assert example_parameters["platformArtefact"]["digest"].startswith("sha256:")
    assert example_parameters["releaseArtefact"]["digest"] is None


@pytest.mark.parametrize(
    ("platform_path", "expected_paths"),
    [
        (".", ("./infrastructure", "./policies", "./egress/proxy", "./egress/direct")),
        (
            "./azure-local",
            (
                "./azure-local/infrastructure",
                "./azure-local/policies",
                "./azure-local/egress/proxy",
                "./azure-local/egress/direct",
            ),
        ),
        (
            "./azure-local-test",
            (
                "./azure-local-test/infrastructure",
                "./azure-local-test/policies",
                "./azure-local-test/egress/proxy",
                "./azure-local-test/egress/direct",
            ),
        ),
    ],
)
def test_platform_paths_use_validated_prefix(
    template: dict[str, Any], platform_path: str, expected_paths: tuple[str, ...]
) -> None:
    module = template["resources"]["fluxConfigurations"]["properties"]
    flux = module["template"]
    assert module["parameters"]["platformPath"]["value"] == "[variables('checkedPlatformPath')]"
    assert flux["parameters"]["platformPath"]["defaultValue"] == "."
    paths = flux["resources"]["platform"]["properties"]["kustomizations"]
    formats = []
    for name in ("infrastructure", "policies"):
        assert paths[name]["path"] == (
            f"[format('{{0}}/{name}', variables('checkedPlatformPath'))]"
        )
        formats.extend(re.findall(r"format\('([^']+)'", paths[name]["path"]))
    assert paths["egress"]["path"] == (
        "[if(equals(parameters('site').egress.mode, 'proxy'), "
        "format('{0}/egress/proxy', variables('checkedPlatformPath')), "
        "format('{0}/egress/direct', variables('checkedPlatformPath')))]"
    )
    formats.extend(re.findall(r"format\('([^']+)'", paths["egress"]["path"]))
    assert tuple(path.format(platform_path) for path in formats) == expected_paths


def test_platform_path_rejects_other_values(template: dict[str, Any]) -> None:
    flux = template["resources"]["fluxConfigurations"]["properties"]["template"]
    expected = (
        "[if(contains(createArray('.', './azure-local', './azure-local-test'), "
        "parameters('platformPath')), parameters('platformPath'), "
        "fail('platformPath must be ., ./azure-local or ./azure-local-test'))]"
    )
    assert template["variables"]["checkedPlatformPath"] == expected
    assert flux["variables"]["checkedPlatformPath"] == expected


def test_policy_assignment_and_container_insights_collection(
    resources: list[dict[str, Any]],
) -> None:
    assignment = _one_resource(
        resources, "Microsoft.Authorization/policyAssignments", "approved-registries"
    )
    assignment_properties = assignment["properties"]
    assert assignment_properties["policyDefinitionId"] == (
        "/providers/Microsoft.Authorization/policyDefinitions/febd0533-8e55-448f-b837-bd0e06f16469"
    )
    policy_parameters = assignment_properties["parameters"]
    assert policy_parameters["effect"]["value"].lower() == "deny"
    registry_pattern = policy_parameters["allowedContainerImagesRegex"]["value"]
    assert "replace(parameters('registry'), '.', '\\.')" in registry_pattern
    registry = "example.azurecr.io"
    escaped_pattern = "^" + re.sub(r"\.", r"\\.", registry) + r"/.+$"
    assert re.fullmatch(escaped_pattern, f"{registry}/sample:v1")
    assert not re.fullmatch(escaped_pattern, "exampleXazurecrXio/sample:v1")
    assert policy_parameters["excludedNamespaces"]["value"] == (
        "[parameters('excludedNamespaces')]"
    )

    rule = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Insights/dataCollectionRules"
    )
    rule_name_expression = (
        "[format('container-insights-{0}', last(split(parameters('clusterResourceId'), '/')))]"
    )
    assert rule["name"] == rule_name_expression
    cluster_ids = [
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Kubernetes/"
        "connectedClusters/cluster-a",
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Kubernetes/"
        "connectedClusters/cluster-b",
    ]
    rule_names = [
        f"container-insights-{cluster_id.rsplit('/', 1)[-1]}" for cluster_id in cluster_ids
    ]
    assert all(name.startswith("container-insights-") for name in rule_names)
    assert len(set(rule_names)) == 2
    extension_settings = rule["properties"]["dataSources"]["extensions"][0]
    assert extension_settings["extensionName"] == "ContainerInsights"
    settings = extension_settings["extensionSettings"]["dataCollectionSettings"]
    assert settings["namespaceFilteringMode"] == "Off"
    assert "namespaces" not in settings
    assert settings["enableContainerLogV2"] == (
        "[not(empty(parameters('containerLogNamespaces')))]"
    )

    data_flows = str(rule["properties"]["dataFlows"])
    streams = str(rule["properties"]["dataSources"]["extensions"][0]["streams"])
    assert "if(empty(parameters('containerLogNamespaces')), createArray(), createArray(" in (
        data_flows
    )
    assert "variables('containerLogStreams')" in data_flows
    assert "variables('inventoryStreams')" in data_flows
    assert "variables('containerLogStreams')" in streams
    assert "variables('inventoryStreams')" in streams

    association = _one_resource(
        resources,
        "Microsoft.Insights/dataCollectionRuleAssociations",
        "ContainerInsightsExtension",
    )
    assert association["properties"]["dataCollectionRuleId"] == (
        f"[resourceId('Microsoft.Insights/dataCollectionRules', {rule_name_expression[1:-1]})]"
    )
    configuration_endpoint = _one_resource(
        resources,
        "Microsoft.Insights/dataCollectionRuleAssociations",
        "configurationAccessEndpoint",
    )
    assert configuration_endpoint["condition"] == (
        "[not(empty(parameters('dataCollectionEndpointId')))]"
    )
    assert configuration_endpoint["properties"]["dataCollectionEndpointId"] == (
        "[parameters('dataCollectionEndpointId')]"
    )
    endpoint_properties = rule["properties"]["dataCollectionEndpointId"]
    assert endpoint_properties == (
        "[if(empty(parameters('dataCollectionEndpointId')), null(), "
        "parameters('dataCollectionEndpointId'))]"
    )


def test_name_outputs_are_built_from_the_inputs(template: dict[str, Any]) -> None:
    # A deployment could not evaluate names read from a resource collection.
    templates = [template] + [
        resource["properties"]["template"]
        for resource in _resources(template)
        if isinstance(resource.get("properties", {}).get("template"), dict)
    ]
    outputs = [
        json.dumps(nested["outputs"]["names"])
        for nested in templates
        if "names" in nested.get("outputs", {})
    ]
    assert len(outputs) == 2
    assert all("reference" not in output for output in outputs)
    assert any("lambdaVariables('namespace')" in output for output in outputs)


def test_outputs_contain_names_only_and_site_variables_match_example(
    bicep: str, template: dict[str, Any], example_parameters: dict[str, Any]
) -> None:
    assert set(template["outputs"]) == {"extensionNames", "fluxConfigurationNames"}
    assert all(
        "secret" not in output and "secure" not in str(output).lower()
        for output in template["outputs"].values()
    )

    contract = _build_json(bicep, LOCAL_ZONE / "contract.bicep")
    function = next(
        item["members"]["siteVariables"]
        for item in contract["functions"]
        if "siteVariables" in item["members"]
    )
    expressions = function["output"]["value"]
    assert set(expressions) == EXPECTED_VARIABLES
    site = example_parameters["site"]
    actual = {
        name: _resolve_site_expression(expression, site) for name, expression in expressions.items()
    }
    expected = {
        "SITE_QUOTE": '"',
        "SITE_NODE_POOL_LABELS_SYSTEM_KEY": "critical-path/pool",
        "SITE_NODE_POOL_LABELS_SYSTEM_VALUE": "system",
        "SITE_NODE_POOL_LABELS_APP_KEY": "critical-path/pool",
        "SITE_NODE_POOL_LABELS_APP_VALUE": "app",
        "SITE_NODE_POOL_LABELS_GPU_KEY": "critical-path/pool",
        "SITE_NODE_POOL_LABELS_GPU_VALUE": "gpu",
        "SITE_STORAGE_CLASS": "local-path",
        "SITE_GATEWAY_CLASS": "istio",
        "SITE_LOAD_BALANCER_CLASS": "",
        "SITE_SQL_ENDPOINT": "sql.example.invalid,1433",
        "SITE_SQL_SERVER_PREFIX": "10.50.0.0/24",
        "SITE_SQL_AUTHENTICATION": "sql-login",
        "SITE_MODEL_SERVING_NAMESPACE": "foundry-local",
        "SITE_MODEL_ENDPOINTS_REASONING": "https://reasoning.example.invalid/v1",
        "SITE_MODEL_ENDPOINTS_EMBEDDING": "https://embedding.example.invalid/v1",
        "SITE_REGISTRY": "example.azurecr.io",
        "SITE_EGRESS_MODE": "direct",
        "SITE_EGRESS_PROXY": "",
        "SITE_EGRESS_PROXY_PREFIX": "",
        "SITE_EGRESS_PROXY_PORT": "",
        "SITE_EGRESS_NO_PROXY": ",".join(site["egress"]["noProxy"]),
        "SITE_DNS_SERVERS": "10.0.0.4",
        "SITE_PRIVATE_ENDPOINT_PREFIX": "10.30.0.0/16",
        "SITE_API_SERVER_PREFIX": "10.20.0.0/24",
        "SITE_OPERATOR_NETWORK_PREFIX": "10.40.0.0/16",
        "SITE_EXCHANGE_NAMESPACE": "servicebus.example.invalid",
        "SITE_IDENTITY_MODE": "workload-identity",
        "SITE_GATEWAY_TENANT_ID": "00000000-0000-0000-0000-000000000001",
        "SITE_GATEWAY_CLIENT_ID": "00000000-0000-0000-0000-000000000002",
    }
    assert actual == expected
    proxy_site = {
        **site,
        "egress": {
            **site["egress"],
            "mode": "proxy",
            "proxy": "http://proxy.example.invalid:3128",
            "proxyAddressPrefix": "192.0.2.0/24",
        },
    }
    assert (
        _resolve_site_expression(expressions["SITE_EGRESS_PROXY_PREFIX"], proxy_site)
        == "192.0.2.0/24"
    )
    assert _resolve_site_expression(expressions["SITE_EGRESS_PROXY_PORT"], proxy_site) == "3128"
    assert "proxyAddressPrefix" in str(template["variables"]["validEgress"])
    assert "fail(" in template["variables"]["checkedSite"]

    monitoring_template = _build_json(bicep, LOCAL_ZONE / "modules/monitoring.bicep")
    monitoring = next(
        resource
        for resource in _resources(monitoring_template)
        if resource["type"] == "Microsoft.Insights/dataCollectionRules"
    )
    assert monitoring["name"] == (
        "[format('container-insights-{0}', last(split(parameters('clusterResourceId'), '/')))]"
    )
    filter_expression = _build_json(bicep, LOCAL_ZONE / "main.bicep")["resources"]["monitoring"][
        "properties"
    ]["template"]["variables"]["containerLogFilter"]
    assert "PodNamespace in (" in filter_expression
    assert "join(map(parameters('containerLogNamespaces')" in filter_expression
    assert "dynamic(" not in filter_expression
    container_log_streams = monitoring_template["variables"]["containerLogStreams"]
    assert (
        "if(empty(parameters('containerLogNamespaces')), createArray(), "
        "createArray('Microsoft-ContainerLogV2'))"
    ) in container_log_streams
    assert set(monitoring_template["variables"]["inventoryStreams"]) == {
        "Microsoft-KubeEvents",
        "Microsoft-KubePodInventory",
        "Microsoft-KubeNodeInventory",
        "Microsoft-KubePVInventory",
        "Microsoft-InsightsMetrics",
    }
    assert "if(empty(parameters('containerLogNamespaces')), createArray(), createArray(" in str(
        monitoring["properties"]["dataFlows"]
    )
