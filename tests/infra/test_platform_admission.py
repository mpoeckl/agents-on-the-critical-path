from __future__ import annotations

import re
import shutil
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
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    for resources in (cloud, azure_local):
        namespaces = [
            resource
            for resource in by_kind(resources, "Namespace")
            if "critical-path/unit" in resource["metadata"].get("labels", {})
        ]
        policies = {
            policy["metadata"]["name"]: policy
            for policy in resources
            if policy["apiVersion"] == "policies.kyverno.io/v1"
        }
        assert {name: policy["kind"] for name, policy in policies.items()} == {
            "verify-release-images": "ImageValidatingPolicy",
            "restrict-unit-images": "ValidatingPolicy",
            "restrict-pod-privileges": "ValidatingPolicy",
            "protect-platform-objects": "ValidatingPolicy",
        }
        assert not any(
            resource["apiVersion"].split("/", 1)[0] == "kyverno.io" for resource in resources
        )
        for policy in policies.values():
            spec = policy["spec"]
            assert spec["validationActions"] == ["Deny"]
            assert spec["failurePolicy"] == "Fail"
            assert spec["evaluation"]["background"]["enabled"] is False
            selector = spec["matchConstraints"]["namespaceSelector"]
            assert selector == {
                "matchLabels": {"app.kubernetes.io/part-of": "critical-path"},
                "matchExpressions": [{"key": "critical-path/unit", "operator": "Exists"}],
            }
            for namespace in namespaces:
                assert namespace["metadata"]["labels"]["app.kubernetes.io/part-of"] == (
                    "critical-path"
                )
            if policy["metadata"]["name"] != "protect-platform-objects":
                assert spec["autogen"]["podControllers"]["controllers"] == [
                    "deployments",
                    "daemonsets",
                    "replicasets",
                    "statefulsets",
                    "jobs",
                    "cronjobs",
                ]
                assert spec["matchConstraints"]["resourceRules"] == [
                    {
                        "apiGroups": [""],
                        "apiVersions": ["v1"],
                        "operations": ["CREATE", "UPDATE"],
                        "resources": ["pods", "pods/ephemeralcontainers"],
                    }
                ]


def test_release_trust_root_is_generated_and_used(
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    public_key = (PLATFORM / "policies/admission/release-public-key.pem").read_text()
    for resources in (cloud, azure_local):
        configmap = next(
            item
            for item in by_kind(resources, "ConfigMap")
            if item["metadata"]["name"] == "release-trust-root"
        )
        assert configmap["metadata"]["namespace"] == "kyverno"
        assert configmap["data"]["cosign.pub"] == public_key
        spec = by_kind(resources, "ImageValidatingPolicy")[0]["spec"]
        assert spec["matchImageReferences"] == [{"glob": "${SITE_REGISTRY}/*"}]
        assert spec["validationConfigurations"] == {
            "required": True,
            "verifyDigest": True,
            "mutateDigest": False,
        }
        assert spec["credentials"] == {"secrets": ["registry-pull"]}
        assert spec["webhookConfiguration"] == {"timeoutSeconds": 30}
        assert spec["attestors"] == [
            {
                "name": "release",
                "cosign": {
                    "key": {"data": public_key},
                    "ctlog": {"insecureIgnoreTlog": True, "insecureIgnoreSCT": True},
                },
            }
        ]
        assert spec["variables"] == [
            {
                "name": "allImages",
                "expression": (
                    "images.?containers.orValue([]) + images.?initContainers.orValue([]) + "
                    "images.?ephemeralContainers.orValue([])"
                ),
            }
        ]
        assert spec["validations"][0]["expression"] == (
            "variables.allImages.map(image, "
            "verifyImageSignatures(image, [attestors.release])).all(e, e > 0)"
        )


@pytest.mark.parametrize("group", ["containers", "initContainers", "ephemeralContainers"])
@pytest.mark.parametrize("verified", [True, False])
def test_image_policy_evaluates_each_container_group(
    cloud: list[dict[str, Any]], tmp_path: Path, group: str, verified: bool
) -> None:
    kyverno = shutil.which("kyverno")
    if not kyverno:
        pytest.skip("Kyverno CLI is required to evaluate CEL")
    policy = yaml.safe_load(yaml.safe_dump(by_kind(cloud, "ImageValidatingPolicy")[0]))
    spec = policy["spec"]
    spec["matchConstraints"].pop("namespaceSelector")
    spec["matchImageReferences"] = [{"glob": "example.com/*"}]
    spec["validationConfigurations"] = {
        "required": False,
        "verifyDigest": False,
        "mutateDigest": False,
    }
    spec.pop("credentials")
    spec["validations"][0]["expression"] = spec["validations"][0]["expression"].replace(
        "verifyImageSignatures(image, [attestors.release])",
        '(image.endsWith("/signed") ? 1 : 0)',
    )
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "sample", "namespace": "test"},
        "spec": {"containers": [{"name": "app", "image": "example.com/signed"}]},
    }
    image = {"name": "test", "image": f"example.com/{'signed' if verified else 'unverified'}"}
    if group == "containers":
        pod["spec"]["containers"] = [image]
    else:
        pod["spec"][group] = [image]
    policy_path, pod_path = tmp_path / "policy.yaml", tmp_path / "pod.yaml"
    policy_path.write_text(yaml.safe_dump(policy), encoding="utf-8")
    pod_path.write_text(yaml.safe_dump(pod), encoding="utf-8")
    result = subprocess.run(  # noqa: S603
        [kyverno, "apply", str(policy_path), "--resource", str(pod_path)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert f"pass: {int(verified)}, fail: {int(not verified)}, warn: 0, error: 0, skip: 0" in (
        result.stdout
    ), result.stdout + result.stderr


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
            for image in renderer["kustomize"].get("images", []):
                image_count += 1
                assert image["newName"].startswith("${SITE_REGISTRY}/thirdparty/")
                assert re.fullmatch(r"sha256:[0-9a-f]{64}", image["digest"])
                assert image["digest"] in bom_digests
    assert image_count > 0

    gateway_api = next(item for item in bill["thirdParty"] if item["name"] == "Gateway API")
    assert gateway_api["version"] == "1.7.0"
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", gateway_api["digest"])


def test_telemetry_collector_pod_matches_existing_admission_policies(
    cloud: list[dict[str, Any]], kustomize: str
) -> None:
    namespace = next(
        item
        for item in by_kind(cloud, "Namespace")
        if item["metadata"]["name"] == "telemetry-collector"
    )
    annotations = namespace["metadata"]["annotations"]
    approved_images = {image.strip() for image in annotations["critical-path/images"].split(",")}
    deployment = next(
        item
        for item in render(kustomize, ROOT / "deploy/overlays/cloud/telemetry-collector")
        if item["kind"] == "Deployment"
    )
    pod = deployment["spec"]["template"]
    pod_spec = pod["spec"]
    image_policy = next(
        item
        for item in by_kind(cloud, "ValidatingPolicy")
        if item["metadata"]["name"] == "restrict-unit-images"
    )
    privilege_policy = next(
        item
        for item in by_kind(cloud, "ValidatingPolicy")
        if item["metadata"]["name"] == "restrict-pod-privileges"
    )
    image_expression = image_policy["spec"]["validations"][0]["expression"]
    privilege_expression = privilege_policy["spec"]["validations"][0]["expression"]
    assert "critical-path/images" in image_expression
    assert "automountServiceAccountToken == false" in privilege_expression
    assert pod_spec["automountServiceAccountToken"] is False
    assert not any(volume.get("hostPath") for volume in pod_spec.get("volumes", []))
    for container in pod_spec["containers"]:
        assert not container.get("securityContext", {}).get("privileged", False)
        image = container["image"]
        assert image.startswith("${SITE_REGISTRY}/")
        repository, digest = image.removeprefix("${SITE_REGISTRY}/").split("@", 1)
        assert digest.startswith("sha256:") and len(digest) == 71
        assert repository in approved_images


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


def test_platform_object_policy_allows_platform_flux_identities(
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    for resources in (cloud, azure_local):
        policy = next(
            policy
            for policy in by_kind(resources, "ValidatingPolicy")
            if policy["metadata"]["name"] == "protect-platform-objects"
        )
        rules = policy["spec"]["matchConstraints"]["resourceRules"]
        assert {rule["apiGroups"][0]: set(rule["resources"]) for rule in rules} == {
            "rbac.authorization.k8s.io": {"roles", "rolebindings"},
            "networking.k8s.io": {"networkpolicies"},
            "": {"resourcequotas", "limitranges"},
        }
        assert all(rule["apiVersions"] == ["v1"] for rule in rules)
        assert all(rule["operations"] == ["CREATE", "UPDATE", "DELETE"] for rule in rules)
        assert policy["spec"]["validations"][0]["expression"] == (
            "request.userInfo.username == 'system:serviceaccount:flux-system:flux-applier' || "
            "'system:serviceaccounts:flux-system' in request.userInfo.groups || "
            "'system:serviceaccounts:kube-system' in request.userInfo.groups"
        )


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
        assert by_kind(resources, "ValidatingPolicy")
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


def test_azure_local_test_namespaces_match_admission_and_cpu_release(kustomize: str) -> None:
    resources = [
        *render(kustomize, PLATFORM / "sites/azure-local-test/infrastructure"),
        *render(kustomize, PLATFORM / "sites/azure-local-test/policies"),
    ]
    namespaces = {item["metadata"]["name"]: item for item in by_kind(resources, "Namespace")}
    policies = [item for item in resources if item["apiVersion"] == "policies.kyverno.io/v1"]
    assert len(policies) == 4
    for name in ("tier-a-tests", "model-serving"):
        namespace = namespaces[name]
        labels = namespace["metadata"]["labels"]
        assert labels["app.kubernetes.io/part-of"] == "critical-path"
        assert labels["critical-path/unit"] == name
        for mode in ("enforce", "audit", "warn"):
            assert labels[f"pod-security.kubernetes.io/{mode}"] == "restricted"
        for policy in policies:
            assert policy["spec"]["matchConstraints"]["namespaceSelector"] == {
                "matchLabels": {"app.kubernetes.io/part-of": "critical-path"},
                "matchExpressions": [{"key": "critical-path/unit", "operator": "Exists"}],
            }

    approved = set(
        namespaces["model-serving"]["metadata"]["annotations"]["critical-path/images"].split(",")
    )
    assert approved == {"thirdparty/vllm-openai-cpu", "thirdparty/kube-rbac-proxy"}
    release = render(kustomize, ROOT / "deploy/overlays/cloud/model-serving")
    workloads = [item for item in release if item["kind"] in {"Deployment", "Job"}]
    assert {item["metadata"]["name"] for item in workloads} == {
        "model-embedding",
        "model-reasoning",
        "model-fetch",
    }
    used = set()
    for workload in workloads:
        pod_spec = workload["spec"]["template"]["spec"]
        assert pod_spec["automountServiceAccountToken"] is False
        assert not any(
            pod_spec.get(field, False) for field in ("hostNetwork", "hostPID", "hostIPC")
        )
        assert not any("hostPath" in volume for volume in pod_spec.get("volumes", []))
        for container in pod_spec.get("containers", []) + pod_spec.get("initContainers", []):
            assert container.get("securityContext", {}).get("privileged", False) is False
            image = container["image"]
            assert image.startswith("${SITE_REGISTRY}/")
            repository, digest = image.removeprefix("${SITE_REGISTRY}/").split("@", 1)
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
            assert repository in approved
            used.add(repository)
    assert used == approved


@pytest.mark.parametrize(
    "unit",
    [
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "telemetry-collector",
        "local-data-external",
        "tier-a-tests",
    ],
)
def test_azure_local_admission_allows_shared_workload_configuration(
    kustomize: str, unit: str
) -> None:
    site = "azure-local-test" if unit == "tier-a-tests" else "azure-local"
    resources = [
        *render(kustomize, PLATFORM / "sites" / site / "infrastructure"),
        *render(kustomize, PLATFORM / "sites" / site / "policies"),
    ]
    namespace_name = "local-data" if unit == "local-data-external" else unit
    namespace = next(
        item
        for item in by_kind(resources, "Namespace")
        if item["metadata"]["name"] == namespace_name
    )
    labels = namespace["metadata"]["labels"]
    approved = {
        namespace_name,
        *namespace["metadata"].get("annotations", {}).get("critical-path/images", "").split(","),
    }
    policies = {item["metadata"]["name"]: item for item in by_kind(resources, "ValidatingPolicy")}
    assert (
        "critical-path/images"
        in policies["restrict-unit-images"]["spec"]["validations"][0]["expression"]
    )
    assert (
        "automountServiceAccountToken == false"
        in (policies["restrict-pod-privileges"]["spec"]["validations"][0]["expression"])
    )
    assert labels["app.kubernetes.io/part-of"] == "critical-path"
    assert labels["critical-path/unit"] == namespace_name
    workloads = [
        item
        for item in render(kustomize, ROOT / "deploy/overlays/cloud" / unit)
        if item["kind"] in {"Deployment", "Job"}
    ]
    assert workloads
    for workload in workloads:
        pod_spec = workload["spec"]["template"]["spec"]
        assert pod_spec["automountServiceAccountToken"] is False
        assert not any(
            pod_spec.get(field, False) for field in ("hostNetwork", "hostPID", "hostIPC")
        )
        assert not any("hostPath" in volume for volume in pod_spec.get("volumes", []))
        for group in ("containers", "initContainers", "ephemeralContainers"):
            for container in pod_spec.get(group, []):
                assert container.get("securityContext", {}).get("privileged", False) is False
                image = container["image"]
                assert image.startswith("${SITE_REGISTRY}/")
                repository, _, digest = image.removeprefix("${SITE_REGISTRY}/").partition("@")
                assert repository in approved
                if digest:
                    assert re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
