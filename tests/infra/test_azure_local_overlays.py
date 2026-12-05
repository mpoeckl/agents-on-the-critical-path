"""Offline checks for Azure Local environment overlays under section 13.2."""

from __future__ import annotations

import copy
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
OVERLAYS = ROOT / "deploy/overlays"
NAMESPACES = (
    "decision-service",
    "workflow-host",
    "tool-gateway",
    "connector-host",
    "action-executor",
    "boundary-gateway",
    "evaluation-runner",
    "local-data",
)
DEPLOYMENT_UNITS = NAMESPACES[:-1]
ENVIRONMENT_VARIABLES = {
    "decision-service": {"DEPLOYMENT_ENVIRONMENT", "RUN_TOKEN_ENVIRONMENT"},
    "workflow-host": {"DEPLOYMENT_ENVIRONMENT", "MODEL_ENVIRONMENT"},
    "tool-gateway": {
        "DEPLOYMENT_ENVIRONMENT",
        "MODEL_ENVIRONMENT",
        "RUN_TOKEN_ENVIRONMENT",
    },
    "connector-host": {"DEPLOYMENT_ENVIRONMENT"},
    "action-executor": {"DEPLOYMENT_ENVIRONMENT"},
    "boundary-gateway": {"DEPLOYMENT_ENVIRONMENT"},
}


def _render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def _environment(container: dict[str, Any]) -> dict[str, str]:
    return {entry["name"]: entry["value"] for entry in container.get("env", []) if "value" in entry}


def _normalise_images(resource: dict[str, Any]) -> dict[str, Any]:
    normalised = copy.deepcopy(resource)
    spec = normalised.get("spec", {}).get("template", {}).get("spec", {})
    for container in [*spec.get("initContainers", []), *spec.get("containers", [])]:
        if container.get("image", "").startswith("${SITE_REGISTRY}/"):
            container["image"] = container["image"].removeprefix("${SITE_REGISTRY}/")
    return normalised


@pytest.fixture(scope="module")
def kustomize() -> str:
    return require_tool("kustomize")


@pytest.fixture(scope="module")
def rendered(kustomize: str) -> dict[str, dict[str, list[dict[str, Any]]]]:
    return {
        environment: {
            namespace: _render(kustomize, OVERLAYS / environment / namespace)
            for namespace in NAMESPACES
        }
        for environment in ("pre-production", "production")
    }


def test_both_environments_build_each_namespace_and_select_registry_images(
    rendered: dict[str, dict[str, list[dict[str, Any]]]],
) -> None:
    for environment, namespaces in rendered.items():
        for namespace in NAMESPACES:
            path = OVERLAYS / environment / namespace / "kustomization.yaml"
            assert path.is_file()
            kustomization = yaml.safe_load(path.read_text(encoding="utf-8"))
            if namespace == "action-executor" and environment == "pre-production":
                assert "resources" not in kustomization
                assert namespaces[namespace] == []
                continue
            images = kustomization["images"]
            expected_image = "decision-service" if namespace == "local-data" else namespace
            assert images == [
                {"name": expected_image, "newName": f"${{SITE_REGISTRY}}/{expected_image}"}
            ]
            assert all(
                item.get("metadata", {}).get("namespace") == namespace
                for item in namespaces[namespace]
            )
        assert not (OVERLAYS / environment / "model-serving").exists()
        assert not any(
            item.get("metadata", {}).get("namespace") == "model-serving"
            for resources in namespaces.values()
            for item in resources
        )


@pytest.mark.parametrize("site", ["cloud", "azure-local"])
def test_telemetry_collector_has_proxy_egress_for_each_site(
    kustomize: str, site: str
) -> None:
    policy_path = ROOT / "deploy/platform/sites" / site / "egress/proxy"
    policies = _render(kustomize, policy_path)
    collector = next(
        item
        for item in policies
        if item["metadata"]["namespace"] == "telemetry-collector"
    )
    assert collector["metadata"]["name"] == "allow-proxy-egress"
    assert collector["spec"] == {
        "podSelector": {},
        "policyTypes": ["Egress"],
        "egress": [
            {
                "to": [{"ipBlock": {"cidr": "${SITE_EGRESS_PROXY_PREFIX}"}}],
                "ports": [{"protocol": "TCP", "port": "${SITE_EGRESS_PROXY_PORT}"}],
            }
        ],
    }


@pytest.mark.parametrize(("environment", "replicas"), [("production", 2), ("pre-production", 1)])
def test_environment_values_and_replica_counts(
    rendered: dict[str, dict[str, list[dict[str, Any]]]],
    environment: str,
    replicas: int,
) -> None:
    for namespace in DEPLOYMENT_UNITS:
        resources = rendered[environment][namespace]
        deployments = [item for item in resources if item["kind"] == "Deployment"]
        if environment == "pre-production" and namespace == "action-executor":
            assert deployments == []
            continue
        for deployment in deployments:
            assert deployment["spec"]["replicas"] == replicas
            env = _environment(deployment["spec"]["template"]["spec"]["containers"][0])
            expected_environment = "production" if environment == "production" else "pre-production"
            for variable in ENVIRONMENT_VARIABLES.get(namespace, set()):
                assert env[variable] == expected_environment
        if namespace in ENVIRONMENT_VARIABLES and namespace != "action-executor":
            assert deployments


def test_production_deployments_spread_and_have_disruption_budgets(
    rendered: dict[str, dict[str, list[dict[str, Any]]]],
) -> None:
    for namespace in DEPLOYMENT_UNITS:
        resources = rendered["production"][namespace]
        deployments = [item for item in resources if item["kind"] == "Deployment"]
        budgets = [item for item in resources if item["kind"] == "PodDisruptionBudget"]
        assert len(budgets) == len(deployments)
        for deployment, budget in zip(deployments, budgets, strict=True):
            name = deployment["metadata"]["name"]
            assert deployment["spec"]["template"]["spec"]["topologySpreadConstraints"] == [
                {
                    "maxSkew": 1,
                    "topologyKey": "kubernetes.io/hostname",
                    "whenUnsatisfiable": "ScheduleAnyway",
                    "labelSelector": {"matchLabels": {"app.kubernetes.io/name": name}},
                }
            ]
            assert budget["spec"]["minAvailable"] == 1
            assert budget["spec"]["selector"] == {"matchLabels": {"app.kubernetes.io/name": name}}


def test_local_data_contains_only_the_cloud_provisioning_resources(
    rendered: dict[str, dict[str, list[dict[str, Any]]]], kustomize: str
) -> None:
    cloud = _render(kustomize, OVERLAYS / "cloud/local-data")
    provisioning = [
        _normalise_images(item)
        for item in cloud
        if item["kind"] == "Job"
        or (item["kind"] == "ConfigMap" and item["metadata"]["name"] == "provisioning-spec")
    ]
    assert {item["kind"] for item in provisioning} == {"ConfigMap", "Job"}
    for environment in ("pre-production", "production"):
        local_data = rendered[environment]["local-data"]
        assert all(item["kind"] in {"ConfigMap", "Job"} for item in local_data)
        assert [_normalise_images(item) for item in local_data] == provisioning
        job = next(item for item in local_data if item["kind"] == "Job")
        container = job["spec"]["template"]["spec"]["containers"][0]
        assert container["env"][0]["valueFrom"]["secretKeyRef"] == {
            "name": "sql-admin",
            "key": "connection-string",
        }


def test_pre_production_action_executor_is_empty_and_production_is_active(
    rendered: dict[str, dict[str, list[dict[str, Any]]]],
) -> None:
    assert rendered["pre-production"]["action-executor"] == []
    assert any(item["kind"] == "Deployment" for item in rendered["production"]["action-executor"])
