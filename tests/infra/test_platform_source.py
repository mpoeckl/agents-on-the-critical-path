from __future__ import annotations

import hashlib
import json
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "deploy/platform"
BASE_UNITS = {
    "decision-service",
    "workflow-host",
    "tool-gateway",
    "connector-host",
    "action-executor",
    "boundary-gateway",
    "evaluation-runner",
}
SERVICE_UNITS = BASE_UNITS - {"evaluation-runner"}
CLOUD_UNITS = {"local-data", "model-serving", "tier-a-tests", "release-check"}
DB_UNITS = BASE_UNITS
EXPECTED_FLOWS = {
    ("workflow-host", "tool-gateway", 8443),
    ("workflow-host", "decision-service", 8443),
    ("workflow-host", "connector-host", 8443),
    ("workflow-host", "model-serving", 8443),
    ("tool-gateway", "connector-host", 8443),
    ("tool-gateway", "decision-service", 8443),
    ("tool-gateway", "model-serving", 8443),
    ("decision-service", "connector-host", 8443),
    ("decision-service", "tool-gateway", 8443),
    ("evaluation-runner", "tool-gateway", 8443),
    ("evaluation-runner", "decision-service", 8443),
    ("evaluation-runner", "model-serving", 8443),
    *((unit, "telemetry-collector", 4318) for unit in SERVICE_UNITS),
    *((unit, "local-data", 1433) for unit in DB_UNITS),
    ("local-data", "local-data", 1433),
    *(("tier-a-tests", unit, 8443) for unit in BASE_UNITS | {"model-serving"}),
    ("tier-a-tests", "local-data", 1433),
}
EXPECTED_VARIABLES = {
    "SITE_REGISTRY",
    "SITE_PRIVATE_ENDPOINT_PREFIX",
    "SITE_API_SERVER_PREFIX",
    "SITE_SQL_SERVER_PREFIX",
    "SITE_MODEL_SERVING_NAMESPACE",
    "SITE_GATEWAY_CLASS",
    "SITE_LOAD_BALANCER_CLASS",
    "SITE_OPERATOR_NETWORK_PREFIX",
    "SITE_EGRESS_PROXY_PREFIX",
    "SITE_EGRESS_PROXY_PORT",
}
EXPECTED_IMAGES = {
    (
        "cert-manager-controller",
        "sha256:9f4f96a33c7774cef24466fcd85031997531a03a8d117f151126baa8d1290dcc",
    ),
    (
        "cert-manager-cainjector",
        "sha256:083d0e906f8eb44e255fe4ff817ae54e49f9ed82e22f1011bb4e9e4f4b8a641f",
    ),
    (
        "cert-manager-webhook",
        "sha256:055ac8e9de6a0ba6763794838fe38944acc650f68ebe1b01dd8be079e580f458",
    ),
    (
        "cert-manager-startupapicheck",
        "sha256:1c519d4afca1413d1e4ccd78bdc756184418ab55a34569a3b3de39d32f9974e1",
    ),
    (
        "cert-manager-acmesolver",
        "sha256:c8c1225bb2fe8ab37a330b77f0d8c2ee6a41210fcb54fc07ca606ab9a022b8b7",
    ),
}
EXPECTED_CLOUD_RENDER_DIGESTS = {
    "infrastructure": (57, "95512ded0e1bdf64f3785c50eff2ca3832cc98da88843b87406da32d6d3770c7"),
    "policies": (79, "feaac9764f268dac924b9bb321734be15750b1cded59550dc401efed81172650"),
    "egress/direct": (0, "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"),
    "egress/proxy": (3, "63d4863e38a45a1eb8cab88f4b10f41bcdeb5cac15ac9530953de7c9771f02fd"),
}
EXPECTED_AZURE_LOCAL_RENDER_DIGESTS = {
    "infrastructure": (44, "0007ba29769a3ab2995fb6da848fb45d81ae15d384129ec245884eeb1daabbe8"),
    "policies": (60, "29c56529df50b214982cb50418ee4ce944b3675b6eac2b375af7bd37af57b115"),
    "egress/direct": (0, "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"),
    "egress/proxy": (2, "81d99e68664e465a2899ca43c40be0970f8203e26e60135a3f78253cd1448bc2"),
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


@pytest.mark.parametrize(
    ("site", "path", "expected"),
    [
        (site, path, expected)
        for site, digests in (
            ("cloud", EXPECTED_CLOUD_RENDER_DIGESTS),
            ("azure-local", EXPECTED_AZURE_LOCAL_RENDER_DIGESTS),
        )
        for path, expected in digests.items()
    ],
)
def test_site_render_preserves_all_resources(
    kustomize: str, site: str, path: str, expected: tuple[int, str]
) -> None:
    resources = render(kustomize, PLATFORM / "sites" / site / path)
    ordered = sorted(
        resources,
        key=lambda resource: (
            resource["apiVersion"],
            resource["kind"],
            resource["metadata"].get("namespace", ""),
            resource["metadata"]["name"],
        ),
    )
    canonical = json.dumps(ordered, sort_keys=True, separators=(",", ":"))
    assert (len(resources), hashlib.sha256(canonical.encode()).hexdigest()) == expected


def resource_key(resource: dict[str, Any]) -> tuple[str, str, str, str]:
    metadata = resource["metadata"]
    return resource["apiVersion"], resource["kind"], metadata.get("namespace", ""), metadata["name"]


@pytest.mark.parametrize(
    ("path", "expected_additions"),
    [
        (
            "infrastructure",
            {
                ("ClusterRoleBinding", "", "model-proxy-auth-delegator"),
                ("Role", "model-serving", "model-caller"),
                ("RoleBinding", "model-serving", "model-caller"),
                ("Namespace", "", "model-serving"),
                ("Namespace", "", "tier-a-tests"),
                ("ResourceQuota", "model-serving", "application"),
                ("ResourceQuota", "tier-a-tests", "application"),
                ("ServiceAccount", "model-serving", "model-proxy"),
                ("ServiceAccount", "tier-a-tests", "tier-a-tests"),
            },
        ),
        (
            "policies",
            {
                *(("NetworkPolicy", unit, "allow-tier-a-ingress") for unit in BASE_UNITS),
                *(
                    ("NetworkPolicy", "model-serving", name)
                    for name in (
                        "allow-api-egress",
                        "allow-dns",
                        "allow-model-fetch-egress",
                        "allow-service-ingress",
                        "allow-tier-a-ingress",
                        "deny-all",
                    )
                ),
                *(
                    ("NetworkPolicy", "tier-a-tests", name)
                    for name in (
                        "allow-dns",
                        "allow-tier-a-egress",
                        "deny-all",
                    )
                ),
                ("NetworkPolicy", "local-data", "allow-committer-provisioning-egress"),
                ("NetworkPolicy", "tier-a-tests", "ingress-probe-egress"),
                ("NetworkPolicy", "istio-ingress", "ingress-probe"),
                ("NetworkPolicy", "boundary-gateway", "ingress-probe"),
            },
        ),
        ("egress/direct", set()),
        ("egress/proxy", {("NetworkPolicy", "model-serving", "allow-proxy-egress")}),
    ],
)
def test_azure_local_test_renders_only_expected_additions(
    kustomize: str, path: str, expected_additions: set[tuple[str, str, str]]
) -> None:
    production = {
        resource_key(item): item
        for item in render(kustomize, PLATFORM / "sites/azure-local" / path)
    }
    test = {
        resource_key(item): item
        for item in render(kustomize, PLATFORM / "sites/azure-local-test" / path)
    }
    cloud = {
        resource_key(item): item for item in render(kustomize, PLATFORM / "sites/cloud" / path)
    }
    assert production.keys() <= test.keys()
    assert all(test[key] == value for key, value in production.items())
    additions = test.keys() - production.keys()
    assert {(kind, namespace, name) for _, kind, namespace, name in additions} == (
        expected_additions
    )
    probe_manifest = PLATFORM / "sites/azure-local-test/policies/ingress-probe.yaml"
    probe_policies = {
        resource_key(item): item for item in yaml.safe_load_all(probe_manifest.read_text())
    }
    for key in additions:
        if key[1:] == ("Namespace", "", "model-serving"):
            assert test[key]["metadata"]["annotations"]["critical-path/images"] == (
                "thirdparty/vllm-openai-cpu,thirdparty/kube-rbac-proxy"
            )
            expected = json.loads(json.dumps(cloud[key]))
            expected["metadata"]["annotations"] = test[key]["metadata"]["annotations"]
            assert test[key] == expected
            continue
        if key[1:] == ("NetworkPolicy", "local-data", "allow-committer-provisioning-egress"):
            continue
        if key in probe_policies:
            assert test[key] == probe_policies[key]
            continue
        assert test[key] == cloud[key]


def test_azure_local_test_sql_and_model_access(kustomize: str) -> None:
    resources = render(kustomize, PLATFORM / "sites/azure-local-test/policies")
    policies = by_kind(resources, "NetworkPolicy")
    sql = next(
        item
        for item in policies
        if item["metadata"] == {"name": "allow-tier-a-egress", "namespace": "tier-a-tests"}
    )
    assert any(
        {"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}} in rule.get("to", [])
        and {"protocol": "TCP", "port": 1433} in rule.get("ports", [])
        for rule in sql["spec"]["egress"]
    )
    for unit in ("workflow-host", "tool-gateway", "evaluation-runner"):
        assert any(
            item["metadata"].get("namespace") == unit
            and any(
                {"namespaceSelector": {"matchLabels": {"critical-path/unit": "model-serving"}}}
                in rule.get("to", [])
                and {"protocol": "TCP", "port": 8443} in rule.get("ports", [])
                for rule in item["spec"].get("egress", [])
            )
            for item in policies
        )
    name = "allow-committer-provisioning-egress"
    committer = next(item for item in policies if item["metadata"]["name"] == name)
    assert committer["metadata"]["namespace"] == "local-data"
    labels = committer["spec"]["podSelector"]["matchLabels"]
    assert labels == {"app.kubernetes.io/name": "tier-a-committer-provisioning"}
    assert committer["spec"]["policyTypes"] == ["Egress"]
    sql_prefix = {"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}}
    sql_port = {"protocol": "TCP", "port": 1433}
    assert committer["spec"]["egress"] == [{"to": [sql_prefix], "ports": [sql_port]}]


@pytest.mark.parametrize("site", ["azure-local", "azure-local-test"])
def test_azure_local_shared_auth_delegator(kustomize: str, site: str) -> None:
    resources = render(kustomize, PLATFORM / "sites" / site / "infrastructure")
    binding = next(
        item
        for item in by_kind(resources, "ClusterRoleBinding")
        if item["metadata"]["name"] == "critical-path-auth-delegator"
    )
    assert binding["roleRef"] == {
        "apiGroup": "rbac.authorization.k8s.io",
        "kind": "ClusterRole",
        "name": "system:auth-delegator",
    }
    assert binding["subjects"] == [
        {"kind": "ServiceAccount", "name": unit, "namespace": unit}
        for unit in ("decision-service", "tool-gateway", "connector-host")
    ]


@pytest.mark.parametrize(
    ("site", "namespaces"),
    [
        ("cloud", {"boundary-gateway", "model-serving", "telemetry-collector"}),
        ("azure-local", {"boundary-gateway", "telemetry-collector"}),
    ],
)
def test_proxy_egress_sources(kustomize: str, site: str, namespaces: set[str]) -> None:
    root = PLATFORM / "sites" / site / "egress"
    assert render(kustomize, root / "direct") == []
    policies = render(kustomize, root / "proxy")
    assert {policy["metadata"]["namespace"] for policy in policies} == namespaces
    for policy in policies:
        assert policy["kind"] == "NetworkPolicy"
        assert policy["spec"]["policyTypes"] == ["Egress"]
        assert policy["spec"]["podSelector"] == (
            {"matchLabels": {"app.kubernetes.io/name": "model-fetch"}}
            if policy["metadata"]["namespace"] == "model-serving"
            else {}
        )
        assert policy["spec"]["egress"] == [
            {
                "to": [{"ipBlock": {"cidr": "${SITE_EGRESS_PROXY_PREFIX}"}}],
                "ports": [{"protocol": "TCP", "port": "${SITE_EGRESS_PROXY_PORT}"}],
            }
        ]


def test_both_site_overlays_render(
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    assert any(resource["kind"] == "Namespace" for resource in cloud)
    assert any(resource["kind"] == "Namespace" for resource in azure_local)
    assert {resource["metadata"]["name"] for resource in by_kind(cloud, "ClusterIssuer")} == {
        "local-ca",
        "local-ca-root",
    }
    assert {resource["metadata"]["name"] for resource in by_kind(azure_local, "ClusterIssuer")} == {
        "local-ca"
    }

    for resources in (cloud, azure_local):
        rendered_namespaces = {
            resource["metadata"]["name"] for resource in by_kind(resources, "Namespace")
        }
        for resource in resources:
            namespace = resource.get("metadata", {}).get("namespace")
            if namespace is not None:
                assert namespace in rendered_namespaces | {"flux-system", "kube-system"}


def test_gpu_device_plugin_is_confined_to_gpu_nodes(
    cloud: list[dict[str, Any]], azure_local: list[dict[str, Any]]
) -> None:
    runtime = next(resource for resource in by_kind(cloud, "RuntimeClass"))
    assert runtime["metadata"]["name"] == runtime["handler"] == "nvidia"
    daemon = next(
        resource
        for resource in by_kind(cloud, "DaemonSet")
        if resource["metadata"]["name"] == "nvidia-device-plugin"
    )
    assert daemon["metadata"]["namespace"] == "kube-system"
    assert not by_kind(azure_local, "DaemonSet")
    spec = daemon["spec"]["template"]["spec"]
    assert spec["runtimeClassName"] == "nvidia"
    assert spec["nodeSelector"] == {"critical-path/gpu": "true"}
    assert spec["tolerations"] == [
        {"key": "nvidia.com/gpu", "operator": "Equal", "value": "present", "effect": "NoSchedule"}
    ]
    assert spec["automountServiceAccountToken"] is False
    container = spec["containers"][0]
    assert container["image"] == (
        "${SITE_REGISTRY}/thirdparty/k8s-device-plugin@"
        "sha256:7673383d44a84bece724d9ca8feeadf4eee69cd46475fdff614cbbca6732d463"
    )
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["resources"]["requests"] and container["resources"]["limits"]
    assert spec["volumes"][0]["hostPath"]["path"] == "/var/lib/kubelet/device-plugins"


def test_application_namespaces_have_security_posture_and_quotas(
    cloud: list[dict[str, Any]],
) -> None:
    namespaces = {
        resource["metadata"]["name"]: resource
        for resource in by_kind(cloud, "Namespace")
        if "critical-path/unit" in resource["metadata"].get("labels", {})
    }
    assert set(namespaces) == BASE_UNITS | CLOUD_UNITS | {"telemetry-collector"}
    for name, namespace in namespaces.items():
        labels = namespace["metadata"]["labels"]
        assert labels["app.kubernetes.io/part-of"] == "critical-path"
        assert labels["critical-path/unit"] == name
        assert {
            labels[f"pod-security.kubernetes.io/{mode}"] for mode in ("enforce", "audit", "warn")
        } == {"restricted"}
        if name == "telemetry-collector":
            assert namespace["metadata"]["annotations"]["critical-path/images"] == (
                "thirdparty/opentelemetry-collector-contrib"
            )

    cert_manager_namespace = next(
        namespace
        for namespace in by_kind(cloud, "Namespace")
        if namespace["metadata"]["name"] == "cert-manager"
    )
    assert "critical-path/unit" not in cert_manager_namespace["metadata"]["labels"]
    assert cert_manager_namespace["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == (
        "baseline"
    )

    policies = by_kind(cloud, "NetworkPolicy")
    quotas = {
        resource["metadata"]["namespace"]: resource for resource in by_kind(cloud, "ResourceQuota")
    }
    for name in namespaces:
        namespace_policies = [
            policy for policy in policies if policy["metadata"]["namespace"] == name
        ]
        assert any(
            policy["metadata"]["name"] == "deny-all"
            and set(policy["spec"]["policyTypes"]) == {"Ingress", "Egress"}
            for policy in namespace_policies
        )
        dns = next(
            policy for policy in namespace_policies if policy["metadata"]["name"] == "allow-dns"
        )
        dns_ports = {
            (port["protocol"], port["port"])
            for rule in dns["spec"]["egress"]
            for port in rule["ports"]
        }
        assert dns_ports == {("UDP", 53), ("TCP", 53)}
        assert name in quotas
        hard = quotas[name]["spec"]["hard"]
        if name == "model-serving":
            assert hard["requests.cpu"] == "6"
            assert hard["requests.memory"] == "16Gi"
            assert hard["limits.memory"] == "18Gi"
            assert hard["pods"] == "10"
        elif name == "local-data":
            assert hard == {
                "requests.cpu": "1",
                "requests.memory": "4Gi",
                "limits.memory": "6Gi",
                "pods": "10",
            }
        elif name == "telemetry-collector":
            assert hard == {
                "requests.cpu": "1",
                "requests.memory": "2Gi",
                "limits.cpu": "2",
                "limits.memory": "4Gi",
                "pods": "1",
            }
        else:
            assert hard == {
                "requests.cpu": "1",
                "requests.memory": "2Gi",
                "limits.memory": "4Gi",
                "pods": "10",
            }


def test_service_accounts_disable_automatic_tokens(cloud: list[dict[str, Any]]) -> None:
    accounts = by_kind(cloud, "ServiceAccount")
    assert accounts
    assert all(account["automountServiceAccountToken"] is False for account in accounts)
    assert {
        (account["metadata"]["namespace"], account["metadata"]["name"]) for account in accounts
    } == {
        *((unit, unit) for unit in BASE_UNITS),
        ("local-data", "provisioning"),
        ("model-serving", "model-proxy"),
        ("tier-a-tests", "tier-a-tests"),
        ("telemetry-collector", "telemetry-collector"),
    }


def test_only_documented_roles_and_bindings_are_rendered(cloud: list[dict[str, Any]]) -> None:
    bindings = by_kind(cloud, "ClusterRoleBinding")
    assert {(binding["metadata"]["name"], binding["roleRef"]["name"]) for binding in bindings} == {
        ("critical-path-auth-delegator", "system:auth-delegator"),
        ("model-proxy-auth-delegator", "system:auth-delegator"),
    }
    subjects = {
        (subject["namespace"], subject["name"])
        for binding in bindings
        for subject in binding["subjects"]
    }
    assert subjects == {
        ("decision-service", "decision-service"),
        ("tool-gateway", "tool-gateway"),
        ("connector-host", "connector-host"),
        ("model-serving", "model-proxy"),
    }

    roles = by_kind(cloud, "Role")
    assert len(roles) == 1
    assert roles[0]["metadata"]["name"] == "model-caller"
    assert roles[0]["metadata"]["namespace"] == "model-serving"
    assert roles[0]["rules"] == [
        {
            "apiGroups": [""],
            "resources": ["services/proxy"],
            "resourceNames": ["model-reasoning", "model-embedding"],
            "verbs": ["get", "create"],
        }
    ]
    role_bindings = by_kind(cloud, "RoleBinding")
    assert len(role_bindings) == 1
    assert role_bindings[0]["metadata"]["name"] == "model-caller"
    assert {
        (subject["namespace"], subject["name"]) for subject in role_bindings[0]["subjects"]
    } == {
        ("workflow-host", "workflow-host"),
        ("tool-gateway", "tool-gateway"),
        ("evaluation-runner", "evaluation-runner"),
        ("tier-a-tests", "tier-a-tests"),
    }


def _namespace_peers(rule: dict[str, Any], key: str) -> set[str]:
    peers = rule.get(key, [])
    return {
        peer["namespaceSelector"]["matchLabels"]["critical-path/unit"]
        for peer in peers
        if "critical-path/unit" in peer.get("namespaceSelector", {}).get("matchLabels", {})
    }


def _network_flows(policies: list[dict[str, Any]], direction: str) -> set[tuple[str, str, int]]:
    field, peer_key = ("egress", "to") if direction == "egress" else ("ingress", "from")
    flows: set[tuple[str, str, int]] = set()
    for policy in policies:
        namespace = str(policy["metadata"]["namespace"])
        source = namespace if direction == "egress" else None
        destination = namespace if direction == "ingress" else None
        for rule in policy["spec"].get(field, []):
            peers = _namespace_peers(rule, peer_key)
            for port in rule.get("ports", []):
                number = port.get("port")
                if port.get("protocol") != "TCP" or not isinstance(number, int):
                    continue
                for peer in peers:
                    target = peer if direction == "egress" else destination
                    if target is not None:
                        flows.add((source or peer, target, number))
    return flows


def test_cross_namespace_flows_match_the_permission_matrix(cloud: list[dict[str, Any]]) -> None:
    policies = by_kind(cloud, "NetworkPolicy")
    assert _network_flows(policies, "egress") == EXPECTED_FLOWS
    telemetry_flows = {(unit, "telemetry-collector", 4318) for unit in SERVICE_UNITS}
    assert _network_flows(policies, "ingress") == EXPECTED_FLOWS - telemetry_flows
    telemetry_ingress = next(
        policy
        for policy in policies
        if policy["metadata"]["namespace"] == "telemetry-collector"
        and policy["metadata"]["name"] == "allow-otlp-ingress"
    )
    assert telemetry_ingress["spec"]["ingress"] == [
        {
            "from": [
                {
                    "namespaceSelector": {
                        "matchLabels": {"app.kubernetes.io/part-of": "critical-path"}
                    }
                }
            ],
            "ports": [{"protocol": "TCP", "port": 4318}],
        }
    ]
    telemetry_egress = next(
        policy
        for policy in policies
        if policy["metadata"]["namespace"] == "telemetry-collector"
        and policy["metadata"]["name"] == "allow-telemetry-egress"
    )
    assert telemetry_egress["spec"]["egress"] == [
        {
            "to": [{"ipBlock": {"cidr": "${SITE_PRIVATE_ENDPOINT_PREFIX}"}}],
            "ports": [{"protocol": "TCP", "port": 443}],
        },
        {
            "to": [
                {
                    "ipBlock": {
                        "cidr": "0.0.0.0/0",
                        "except": ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"],
                    }
                }
            ],
            "ports": [{"protocol": "TCP", "port": 443}],
        },
    ]

    api_namespaces = {
        policy["metadata"]["namespace"]
        for policy in policies
        if policy["metadata"]["name"] == "allow-api-egress"
    }
    assert api_namespaces == {
        "decision-service",
        "tool-gateway",
        "connector-host",
        "model-serving",
    }
    boundary = next(
        policy for policy in policies if policy["metadata"]["name"] == "allow-boundary-egress"
    )
    internet = boundary["spec"]["egress"][1]["to"][0]["ipBlock"]
    assert internet["cidr"] == "0.0.0.0/0"
    assert set(internet["except"]) == {"10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"}
    decision_ingress = next(
        policy
        for policy in policies
        if policy["metadata"]["namespace"] == "decision-service"
        and policy["metadata"]["name"] == "allow-service-ingress"
    )
    assert any(
        peer.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
        == "istio-ingress"
        for rule in decision_ingress["spec"]["ingress"]
        for peer in rule["from"]
    )


def test_model_fetch_has_only_public_https_egress(cloud: list[dict[str, Any]]) -> None:
    policy = next(
        policy
        for policy in by_kind(cloud, "NetworkPolicy")
        if policy["metadata"]["name"] == "allow-model-fetch-egress"
    )
    assert policy["metadata"]["namespace"] == "model-serving"
    assert policy["spec"]["podSelector"]["matchLabels"] == {"app.kubernetes.io/name": "model-fetch"}
    assert policy["spec"]["policyTypes"] == ["Egress"]
    assert policy["spec"]["egress"] == [
        {
            "to": [
                {
                    "ipBlock": {
                        "cidr": "0.0.0.0/0",
                        "except": [
                            "10.0.0.0/8",
                            "172.16.0.0/12",
                            "192.168.0.0/16",
                            "100.64.0.0/10",
                            "169.254.0.0/16",
                            "168.63.129.16/32",
                        ],
                    }
                }
            ],
            "ports": [{"protocol": "TCP", "port": 443}],
        }
    ]


def test_cloud_database_egress_allows_local_data_and_site_sql(
    cloud: list[dict[str, Any]],
) -> None:
    policies = by_kind(cloud, "NetworkPolicy")
    databases = [
        policy
        for policy in policies
        if policy["metadata"]["name"] in {"allow-database-egress", "allow-provisioning-egress"}
    ]
    assert {policy["metadata"]["namespace"] for policy in databases} == BASE_UNITS | {"local-data"}
    tier_a = next(
        policy for policy in policies if policy["metadata"]["name"] == "allow-tier-a-egress"
    )
    rules = [policy["spec"]["egress"][0] for policy in databases]
    rules.extend(
        rule
        for rule in tier_a["spec"]["egress"]
        if rule["ports"] == [{"protocol": "TCP", "port": 1433}]
    )
    assert len(rules) == 9
    for rule in rules:
        assert rule["ports"] == [{"protocol": "TCP", "port": 1433}]
        assert rule["to"] == [
            {"namespaceSelector": {"matchLabels": {"critical-path/unit": "local-data"}}},
            {"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}},
        ]


def test_azure_local_local_data_is_reserved_for_provisioning(
    azure_local: list[dict[str, Any]],
) -> None:
    namespace = next(
        item
        for item in by_kind(azure_local, "Namespace")
        if item["metadata"]["name"] == "local-data"
    )
    assert namespace["metadata"]["labels"] == {
        "app.kubernetes.io/part-of": "critical-path",
        "critical-path/unit": "local-data",
        "pod-security.kubernetes.io/enforce": "restricted",
        "pod-security.kubernetes.io/audit": "restricted",
        "pod-security.kubernetes.io/warn": "restricted",
    }
    assert namespace["metadata"]["annotations"] == {"critical-path/images": "decision-service"}
    account = next(
        item
        for item in by_kind(azure_local, "ServiceAccount")
        if item["metadata"] == {"name": "provisioning", "namespace": "local-data"}
    )
    assert account["automountServiceAccountToken"] is False
    quota = next(
        item
        for item in by_kind(azure_local, "ResourceQuota")
        if item["metadata"] == {"name": "provisioning", "namespace": "local-data"}
    )
    assert quota["spec"]["hard"] == {
        "requests.cpu": "100m",
        "requests.memory": "128Mi",
        "limits.cpu": "500m",
        "limits.memory": "512Mi",
        "pods": "1",
    }


def test_azure_local_policies_allow_only_site_sql_and_model_egress(
    azure_local: list[dict[str, Any]], cloud: list[dict[str, Any]]
) -> None:
    policies = by_kind(azure_local, "NetworkPolicy")
    databases = {
        item["metadata"]["namespace"]: item
        for item in policies
        if item["metadata"]["name"] == "allow-database-egress"
    }
    expected_database_namespaces = {
        "decision-service",
        "workflow-host",
        "tool-gateway",
        "connector-host",
        "action-executor",
        "boundary-gateway",
        "evaluation-runner",
    }
    assert set(databases) == expected_database_namespaces
    for policy in databases.values():
        assert policy["spec"]["podSelector"] == {}
        assert policy["spec"]["policyTypes"] == ["Egress"]
        assert policy["spec"]["egress"] == [
            {
                "to": [{"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}}],
                "ports": [{"protocol": "TCP", "port": 1433}],
            }
        ]

    model_policies = {
        item["metadata"]["namespace"]: item
        for item in policies
        if item["metadata"]["name"] == "allow-model-egress"
    }
    assert set(model_policies) == {"workflow-host", "tool-gateway", "evaluation-runner"}
    for policy in model_policies.values():
        assert policy["spec"]["policyTypes"] == ["Egress"]
        assert policy["spec"]["egress"] == [
            {
                "to": [
                    {
                        "namespaceSelector": {
                            "matchLabels": {
                                "kubernetes.io/metadata.name": "${SITE_MODEL_SERVING_NAMESPACE}"
                            }
                        }
                    }
                ],
                "ports": [{"protocol": "TCP", "port": 443}],
            }
        ]

    local_data = {
        item["metadata"]["name"]: item
        for item in policies
        if item["metadata"].get("namespace") == "local-data"
    }
    cloud_local_data = {
        item["metadata"]["name"]: item
        for item in by_kind(cloud, "NetworkPolicy")
        if item["metadata"].get("namespace") == "local-data"
        and item["metadata"]["name"] in {"allow-dns", "deny-all"}
    }
    assert local_data["allow-dns"] == cloud_local_data["allow-dns"]
    assert local_data["deny-all"] == cloud_local_data["deny-all"]
    assert local_data["allow-provisioning-egress"]["spec"] == {
        "podSelector": {"matchLabels": {"app.kubernetes.io/name": "provision-local"}},
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [{"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}}],
                "ports": [{"protocol": "TCP", "port": 1433}],
            }
        ],
    }

    policy_text = (PLATFORM / "sites/azure-local/policies/network-policies.yaml").read_text(
        encoding="utf-8"
    )
    assert "0.0.0.0/0" not in policy_text
    assert policy_text.count("${SITE_SQL_SERVER_PREFIX}") == 8
    assert policy_text.count("${SITE_MODEL_SERVING_NAMESPACE}") == 3


CHART_LAYER = {
    "mediaType": "application/vnd.cncf.helm.chart.content.v1.tar+gzip",
    "operation": "copy",
}

EXPECTED_POD_RELEASE_PULL_SECRETS = {
    "cert-manager": (("global", "imagePullSecrets"), [{"name": "registry-pull"}]),
    "istio-ingressgateway": (("imagePullSecrets",), [{"name": "registry-pull"}]),
    "istiod": (("global", "imagePullSecrets"), ["registry-pull"]),
    "kyverno": (("global", "imagePullSecrets"), [{"name": "registry-pull"}]),
}
POD_TEMPLATE_PATCH_TARGETS = {
    "cert-manager": {"kind": "Deployment"},
    "istiod": {"kind": "Deployment", "name": "istiod"},
}
# These CRD-only charts do not create pods.
NO_POD_HELM_RELEASES = {"gateway-api-crds", "istio-base"}


@pytest.mark.parametrize("site", ["cloud", "azure_local"])
def test_helm_releases_sit_next_to_their_chart_sources(
    site: str, request: pytest.FixtureRequest
) -> None:
    """The Flux extension refuses references to sources in another namespace."""
    resources: list[dict[str, Any]] = request.getfixturevalue(site)
    sources = {source["metadata"]["name"]: source for source in by_kind(resources, "OCIRepository")}
    releases = by_kind(resources, "HelmRelease")
    assert releases
    for source in sources.values():
        assert source["metadata"]["namespace"] == "flux-system"
        assert source["spec"]["layerSelector"] == CHART_LAYER
    for release in releases:
        spec = release["spec"]
        assert release["metadata"]["namespace"] == "flux-system"
        assert spec["releaseName"] == release["metadata"]["name"]
        assert spec["storageNamespace"] == spec["targetNamespace"] != "flux-system"
        assert spec["chartRef"]["kind"] == "OCIRepository"
        assert spec["chartRef"].get("namespace", "flux-system") == "flux-system"
        assert spec["chartRef"]["name"] in sources
        assert all("namespace" not in dependency for dependency in spec.get("dependsOn", []))
    assert {release["spec"]["targetNamespace"] for release in releases} == {
        "cert-manager",
        "istio-system",
        "istio-ingress",
        "kyverno",
    }


@pytest.mark.parametrize("site", ["cloud", "azure-local"])
def test_every_helm_release_preserves_retry_and_crd_settings(kustomize: str, site: str) -> None:
    """Rendered sites preserve the platform README's timeouts, retries and CRD policies."""
    resources = [
        resource
        for path in ("infrastructure", "policies", "egress/direct", "egress/proxy")
        for resource in render(kustomize, PLATFORM / "sites" / site / path)
    ]
    releases = by_kind(resources, "HelmRelease")
    assert releases
    crd_releases = {"cert-manager", "kyverno", "gateway-api-crds", "istio-base"}
    assert crd_releases <= {release["metadata"]["name"] for release in releases}
    for release in releases:
        name = release["metadata"]["name"]
        spec = release["spec"]
        assert spec["timeout"] == "10m", name
        assert spec["install"]["remediation"]["retries"] == 3, name
        assert spec["upgrade"]["remediation"]["retries"] == 3, name
        if name in crd_releases:
            assert spec["install"]["crds"] == "Create", name
            assert spec["upgrade"]["crds"] == "CreateReplace", name


@pytest.mark.parametrize("site", ["cloud", "azure_local"])
def test_every_helm_release_has_documented_pull_secret_coverage(
    site: str, request: pytest.FixtureRequest
) -> None:
    resources: list[dict[str, Any]] = request.getfixturevalue(site)
    releases = {
        release["metadata"]["name"]: release for release in by_kind(resources, "HelmRelease")
    }
    assert set(releases) == set(EXPECTED_POD_RELEASE_PULL_SECRETS) | NO_POD_HELM_RELEASES

    for name, (path, expected) in EXPECTED_POD_RELEASE_PULL_SECRETS.items():
        values = releases[name]["spec"]["values"]
        for key in path[:-1]:
            values = values[key]
        assert values[path[-1]] == expected

    for name, target in POD_TEMPLATE_PATCH_TARGETS.items():
        renderers = releases[name]["spec"]["postRenderers"]
        assert len(renderers) == 1
        renderer = renderers[0]["kustomize"]
        assert len(renderer["patches"]) == 1
        patch = renderer["patches"][0]
        assert patch["target"] == target
        assert yaml.safe_load(patch["patch"]) == [
            {
                "op": "add",
                "path": "/spec/template/spec/imagePullSecrets",
                "value": [{"name": "registry-pull"}],
            }
        ]
        if name == "istiod":
            assert renderer["images"] == [
                {
                    "name": "docker.io/istio/pilot",
                    "newName": "${SITE_REGISTRY}/thirdparty/istio-pilot",
                    "digest": (
                        "sha256:7ab71cdb23ece0dfb2af6a517e370f1d78499c28325248131e72dbd009cc636f"
                    ),
                }
            ]

    for name in NO_POD_HELM_RELEASES:
        assert releases[name]["spec"].get("values", {}).get("imagePullSecrets") is None
    if site == "azure_local":
        gateway_values = releases["istio-ingressgateway"]["spec"]["values"]
        assert gateway_values["service"]["loadBalancerClass"] == "${SITE_LOAD_BALANCER_CLASS}"


@pytest.mark.parametrize("site", ["cloud", "azure_local"])
def test_ingress_gateway_preserves_client_address(
    site: str, request: pytest.FixtureRequest
) -> None:
    resources = request.getfixturevalue(site)
    gateway = next(
        release
        for release in by_kind(resources, "HelmRelease")
        if release["metadata"]["name"] == "istio-ingressgateway"
    )
    service = gateway["spec"]["values"]["service"]
    assert service["externalTrafficPolicy"] == "Local"
    assert service["loadBalancerSourceRanges"] == ["${SITE_OPERATOR_NETWORK_PREFIX}"]


def test_cert_manager_images_and_bom_are_pinned(cloud: list[dict[str, Any]]) -> None:
    release = next(resource for resource in by_kind(cloud, "HelmRelease"))
    values = release["spec"]["values"]
    assert values["crds"]["enabled"] is True
    assert values["prometheus"]["enabled"] is False
    images = {
        (image["repository"].rsplit("/", 1)[-1], image["digest"])
        for image in (
            values["image"],
            values["cainjector"]["image"],
            values["webhook"]["image"],
            values["startupapicheck"]["image"],
            values["acmesolver"]["image"],
        )
    }
    assert images == EXPECTED_IMAGES
    for component in ("", "cainjector", "webhook", "startupapicheck"):
        settings = values if not component else values[component]
        assert settings["securityContext"]["runAsNonRoot"] is True
        assert settings["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"
        assert settings["containerSecurityContext"]["allowPrivilegeEscalation"] is False
        assert settings["containerSecurityContext"]["readOnlyRootFilesystem"] is True
        assert settings["containerSecurityContext"]["capabilities"]["drop"] == ["ALL"]
    for name, digest in images:
        reference = f"${{SITE_REGISTRY}}/thirdparty/{name}@{digest}"
        assert re.fullmatch(r"\$\{SITE_REGISTRY\}/thirdparty/[^@]+@sha256:[0-9a-f]{64}", reference)

    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    recorded = {entry["digest"] for entry in bom["thirdParty"]}
    assert {digest for _, digest in images} <= recorded
    assert "sha256:e482675aec32862d323a9218293ff7de81192337998615e4378c56498473f240" in recorded
    cert_manager_entries = [
        entry for entry in bom["thirdParty"] if entry["name"].startswith("cert-manager")
    ]
    assert cert_manager_entries
    assert all(entry["validatedIn"] == ["tier-a", "tier-b"] for entry in cert_manager_entries)


def test_platform_source_uses_only_site_contract_variables() -> None:
    variables: set[str] = set()
    for path in PLATFORM.rglob("*"):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        variables.update(re.findall(r"\$\{([^}]+)\}", text))
        assert text.count("${") == len(re.findall(r"\$\{[^}]+\}", text)), path
    assert variables == EXPECTED_VARIABLES
