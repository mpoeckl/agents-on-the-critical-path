from __future__ import annotations

import base64
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "deploy/platform"
EXPECTED_VARIABLES = {
    "SITE_REGISTRY",
    "SITE_GATEWAY_CLASS",
    "SITE_LOAD_BALANCER_CLASS",
    "SITE_OPERATOR_NETWORK_PREFIX",
    "SITE_PRIVATE_ENDPOINT_PREFIX",
    "SITE_API_SERVER_PREFIX",
    "SITE_SQL_SERVER_PREFIX",
    "SITE_MODEL_SERVING_NAMESPACE",
    "SITE_EGRESS_PROXY_PREFIX",
    "SITE_EGRESS_PROXY_PORT",
}
SYSTEM_NAMESPACES = {
    "kube-system",
    "kube-public",
    "kube-node-lease",
    "kyverno",
    "flux-system",
    "cert-manager",
    "istio-system",
    "istio-ingress",
    "gatekeeper-system",
    "azure-arc",
    "azure-policy",
    "azure-policy-webhook",
    "azuremonitor",
    "arc-system",
    "local-path-storage",
}


def render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


@pytest.fixture(scope="module")
def kustomize() -> str:
    return require_tool("kustomize")


@pytest.fixture(scope="module")
def cloud(kustomize: str) -> list[dict[str, Any]]:
    return [
        *render(kustomize, PLATFORM / "sites/cloud/infrastructure"),
        *render(kustomize, PLATFORM / "sites/cloud/policies"),
    ]


@pytest.fixture(scope="module")
def azure_local(kustomize: str) -> list[dict[str, Any]]:
    return [
        *render(kustomize, PLATFORM / "sites/azure-local/infrastructure"),
        *render(kustomize, PLATFORM / "sites/azure-local/policies"),
    ]


def by_kind(resources: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [resource for resource in resources if resource["kind"] == kind]


def test_four_admission_policies_match_every_application_namespace(
    cloud: list[dict[str, Any]],
) -> None:
    namespaces = [
        resource
        for resource in by_kind(cloud, "Namespace")
        if "critical-path/unit" in resource["metadata"].get("labels", {})
    ]
    policies = {policy["metadata"]["name"]: policy for policy in by_kind(cloud, "ClusterPolicy")}
    assert set(policies) == {
        "verify-release-images",
        "restrict-unit-images",
        "restrict-pod-privileges",
        "protect-platform-objects",
    }

    for policy in policies.values():
        assert policy["spec"]["validationFailureAction"] == "Enforce"
        assert policy["spec"]["webhookConfiguration"]["failurePolicy"] == "Fail"
        selectors = [
            entry["resources"]["namespaceSelector"]
            for rule in policy["spec"]["rules"]
            for entry in rule["match"]["any"]
        ]
        assert selectors
        for namespace in namespaces:
            labels = namespace["metadata"]["labels"]
            assert any(
                selector["matchLabels"]["app.kubernetes.io/part-of"] == "critical-path"
                and "critical-path/unit" in labels
                and all(
                    labels.get(expression["key"]) is not None
                    for expression in selector.get("matchExpressions", [])
                    if expression["operator"] == "Exists"
                )
                for selector in selectors
            )


def test_release_trust_root_is_generated_and_used(cloud: list[dict[str, Any]]) -> None:
    secret = next(
        secret
        for secret in by_kind(cloud, "Secret")
        if secret["metadata"]["name"] == "release-trust-root"
    )
    assert secret["metadata"]["namespace"] == "kyverno"
    public_key = base64.b64decode(secret["data"]["cosign.pub"])
    assert public_key == (PLATFORM / "policies/admission/release-public-key.pem").read_bytes()

    policy = next(
        policy
        for policy in by_kind(cloud, "ClusterPolicy")
        if policy["metadata"]["name"] == "verify-release-images"
    )
    verification = policy["spec"]["rules"][0]["verifyImages"][0]
    assert verification["imageReferences"] == ["${SITE_REGISTRY}/*"]
    assert verification["required"] is True
    assert verification["verifyDigest"] is True
    assert verification["imageRegistryCredentials"] == {"secrets": ["registry-pull"]}
    assert (
        verification["attestors"][0]["entries"][0]["keys"]["publicKeys"]
        == "k8s://kyverno/release-trust-root"
    )
    entry = verification["attestors"][0]["entries"][0]
    assert entry["keys"]["rekor"] == {"ignoreTlog": True}
    assert entry["keys"]["ctlog"] == {"ignoreSCT": True}


def test_third_party_charts_and_images_are_digest_pinned_in_bom(
    cloud: list[dict[str, Any]],
) -> None:
    bill = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    bom_digests = {item["digest"] for item in bill["thirdParty"]}
    repositories = by_kind(cloud, "OCIRepository")
    assert repositories
    for repository in repositories:
        spec = repository["spec"]
        assert spec["url"].startswith("oci://${SITE_REGISTRY}/thirdparty/charts/")
        assert re.fullmatch(r"sha256:[0-9a-f]{64}", spec["ref"]["digest"])
        assert spec["ref"]["digest"] in bom_digests
        assert spec["secretRef"]["name"] == "registry-pull"

    image_count = 0
    for release in by_kind(cloud, "HelmRelease"):
        for renderer in release["spec"].get("postRenderers", []):
            for image in renderer["kustomize"]["images"]:
                image_count += 1
                assert image["newName"].startswith("${SITE_REGISTRY}/thirdparty/")
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"])
                assert image["digest"] in bom_digests
    assert image_count > 0

    gateway_api = next(item for item in bill["thirdParty"] if item["name"] == "Gateway API")
    assert gateway_api["version"] == "1.7.0"
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", gateway_api["digest"])


def test_kyverno_excludes_cluster_system_namespaces(
    cloud: list[dict[str, Any]],
) -> None:
    release = next(
        release
        for release in by_kind(cloud, "HelmRelease")
        if release["metadata"]["name"] == "kyverno"
    )
    expressions = release["spec"]["values"]["config"]["webhooks"]["namespaceSelector"][
        "matchExpressions"
    ]
    excluded = {
        namespace
        for expression in expressions
        if expression["key"] == "kubernetes.io/metadata.name" and expression["operator"] == "NotIn"
        for namespace in expression["values"]
    }
    assert excluded >= SYSTEM_NAMESPACES


def test_decision_gateway_has_one_listener_and_one_backend_route(
    cloud: list[dict[str, Any]],
) -> None:
    gateways = by_kind(cloud, "Gateway")
    assert len(gateways) == 1
    assert gateways[0]["spec"]["addresses"] == [
        {
            "type": "Hostname",
            "value": "istio-ingressgateway.istio-ingress.svc.cluster.local",
        }
    ]
    assert not [
        deployment
        for deployment in by_kind(cloud, "Deployment")
        if deployment["metadata"].get("namespace") == "istio-ingress"
    ]
    listener = gateways[0]["spec"]["listeners"]
    assert len(listener) == 1
    assert listener[0]["port"] == 8443
    assert listener[0]["protocol"] == "HTTPS"
    assert listener[0]["tls"]["certificateRefs"] == [{"kind": "Secret", "name": "decision-api-tls"}]
    certificate = next(
        resource
        for resource in by_kind(cloud, "Certificate")
        if resource["metadata"]["name"] == "decision-api"
    )
    assert certificate["spec"]["issuerRef"]["name"] == "local-ca"

    routes = by_kind(cloud, "HTTPRoute")
    assert len(routes) == 1
    backend = routes[0]["spec"]["rules"][0]["backendRefs"]
    assert backend == [
        {
            "name": "decision-service",
            "namespace": "decision-service",
            "port": 8443,
        }
    ]
    grants = by_kind(cloud, "ReferenceGrant")
    assert len(grants) == 1
    assert grants[0]["metadata"]["namespace"] == "decision-service"


def test_ingress_network_policy_allows_only_required_flows(
    cloud: list[dict[str, Any]],
) -> None:
    policy = next(
        policy
        for policy in by_kind(cloud, "NetworkPolicy")
        if policy["metadata"]["name"] == "istio-ingress-traffic"
    )
    ingress_ports = {
        port["port"] for rule in policy["spec"]["ingress"] for port in rule.get("ports", [])
    }
    assert ingress_ports == {8443}

    egress = policy["spec"]["egress"]
    assert len(egress) == 3
    service_rule = next(
        rule
        for rule in egress
        if rule.get("to", [{}])[0]
        .get("namespaceSelector", {})
        .get("matchLabels", {})
        .get("kubernetes.io/metadata.name")
        == "decision-service"
    )
    assert service_rule["ports"] == [{"protocol": "TCP", "port": 8443}]
    control_plane = next(
        rule
        for rule in egress
        if rule.get("to", [{}])[0]
        .get("namespaceSelector", {})
        .get("matchLabels", {})
        .get("kubernetes.io/metadata.name")
        == "istio-system"
    )
    assert control_plane["ports"] == [{"protocol": "TCP", "port": 15012}]
    dns = next(rule for rule in egress if rule.get("to", [{}])[0].get("podSelector"))
    assert {(port["protocol"], port["port"]) for port in dns["ports"]} == {
        ("UDP", 53),
        ("TCP", 53),
    }

    source = next(
        peer["ipBlock"]["cidr"] for rule in policy["spec"]["ingress"] for peer in rule["from"]
    )
    assert source == "${SITE_OPERATOR_NETWORK_PREFIX}"


def test_platform_object_policy_allows_cluster_flux_applier(
    cloud: list[dict[str, Any]],
) -> None:
    policy = next(
        policy
        for policy in by_kind(cloud, "ClusterPolicy")
        if policy["metadata"]["name"] == "protect-platform-objects"
    )
    conditions = policy["spec"]["rules"][0]["validate"]["deny"]["conditions"]["all"]
    assert conditions[0] == {
        "key": "{{ request.userInfo.username }}",
        "operator": "NotEquals",
        "value": "system:serviceaccount:flux-system:flux-applier",
    }


def test_only_site_contract_variables_are_used() -> None:
    variables: set[str] = set()
    for path in PLATFORM.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        variables.update(re.findall(r"\$\{([^}]+)\}", text))
        assert text.count("${") == len(re.findall(r"\$\{[^}]+\}", text)), path
    assert variables == EXPECTED_VARIABLES


def test_both_site_infrastructure_roots_render(
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    for resources in (cloud, azure_local):
        assert by_kind(resources, "Gateway")
        assert by_kind(resources, "ClusterPolicy")
        assert any(
            resource["kind"] == "Namespace" and resource["metadata"]["name"] == "istio-ingress"
            for resource in resources
        )

    cloud_local_data = next(
        resource
        for resource in by_kind(cloud, "Namespace")
        if resource["metadata"]["name"] == "local-data"
    )
    cloud_model_serving = next(
        resource
        for resource in by_kind(cloud, "Namespace")
        if resource["metadata"]["name"] == "model-serving"
    )
    assert cloud_local_data["metadata"]["annotations"]["critical-path/images"] == (
        "thirdparty/mssql-server,decision-service"
    )
    assert cloud_model_serving["metadata"]["annotations"]["critical-path/images"] == (
        "thirdparty/vllm-openai-cpu,thirdparty/vllm-openai,thirdparty/kube-rbac-proxy"
    )
    cloud_tier_a_tests = next(
        resource
        for resource in by_kind(cloud, "Namespace")
        if resource["metadata"]["name"] == "tier-a-tests"
    )
    assert cloud_tier_a_tests["metadata"]["annotations"]["critical-path/images"] == ("tier-a-tests")
