"""Offline checks for the unit configuration under sections 13.2 and 13.4."""

import json
import os
import re
import subprocess  # noqa: S404
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml  # type: ignore[import-untyped]
from critical_path.core.provisioning import load_provisioning_spec
from critical_path.telemetry.collector import check_zone_file

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
COMPONENTS = {
    "agents": "agents",
    "agents-prompts": "agents/prompts",
    "decision-types": "decision-types",
    "exchange": "exchange",
    "models": "models",
    "models-profiles": "models/profiles",
    "release-contracts": "release-contracts",
    "rule-sets": "rule-sets",
    "tools": "tools",
    "workflows": "workflows",
}


@pytest.mark.parametrize(("name", "folder"), COMPONENTS.items())
def test_configuration_component(name: str, folder: str, tmp_path: Path) -> None:
    kustomize = require_tool("kustomize")
    component = ROOT / "deploy/base/config" / name
    (tmp_path / "kustomization.yaml").write_text(
        yaml.safe_dump(
            {
                "apiVersion": "kustomize.config.k8s.io/v1beta1",
                "kind": "Kustomization",
                "components": [os.path.relpath(component, tmp_path)],
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
    )
    config_map = yaml.safe_load(result.stdout)
    assert config_map["metadata"]["name"].startswith(f"config-{name}-")
    assert config_map["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == (
        "disabled"
    )
    files = (ROOT / "config" / folder).iterdir()
    assert config_map["data"] == {
        file.name: file.read_text(encoding="utf-8") for file in files if file.is_file()
    }


UNITS = (
    "decision-service",
    "workflow-host",
    "tool-gateway",
    "connector-host",
    "action-executor",
    "boundary-gateway",
    "evaluation-runner",
)
CALLERS = {
    "decision-service": {"workflow-host", "tool-gateway", "evaluation-runner", "tier-a-tests"},
    "tool-gateway": {"workflow-host", "decision-service", "evaluation-runner", "tier-a-tests"},
    "connector-host": {"workflow-host", "tool-gateway", "decision-service", "tier-a-tests"},
}
CALLS = {
    "decision-service": {"tool-gateway", "connector-host"},
    "workflow-host": {"decision-service", "tool-gateway", "connector-host", "model-serving"},
    "tool-gateway": {"decision-service", "connector-host", "model-serving"},
}
CONFIGS = {
    "decision-service": {
        "agents",
        "agents-prompts",
        "decision-types",
        "exchange",
        "release-contracts",
        "rule-sets",
        "tools",
        "workflows",
    },
    "workflow-host": {
        "agents",
        "agents-prompts",
        "decision-types",
        "exchange",
        "models",
        "models-profiles",
        "rule-sets",
        "tools",
        "workflows",
    },
    "tool-gateway": {
        "agents",
        "agents-prompts",
        "decision-types",
        "models",
        "models-profiles",
        "rule-sets",
        "tools",
        "workflows",
    },
    "connector-host": set(),
    "action-executor": {"decision-types"},
    "boundary-gateway": {"exchange", "release-contracts"},
    "evaluation-runner": {
        "agents",
        "agents-prompts",
        "decision-types",
        "exchange",
        "models",
        "models-profiles",
        "rule-sets",
        "tools",
        "workflows",
    },
}


def _quoted(name: str) -> str:
    """Return a site value written between two ``SITE_QUOTE`` variables."""
    return "${SITE_QUOTE}${" + name + "}${SITE_QUOTE}"


@pytest.fixture(scope="module")
def rendered() -> dict[str, list[dict[str, Any]]]:
    kustomize = require_tool("kustomize")
    result = {}
    for namespace in (*UNITS, "local-data"):
        output = subprocess.run(  # noqa: S603
            [
                kustomize,
                "build",
                "--load-restrictor",
                "LoadRestrictionsNone",
                str(ROOT / "deploy/overlays/cloud" / namespace),
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        assert "$(" not in output
        result[namespace] = list(yaml.safe_load_all(output))
    return result


def _object(resources: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    matches = [item for item in resources if item["kind"] == kind]
    assert len(matches) == 1
    return matches[0]


def _env(container: dict[str, Any]) -> dict[str, Any]:
    return {entry["name"]: entry.get("value", entry.get("valueFrom")) for entry in container["env"]}


@pytest.mark.parametrize("environment", ["cloud", "pre-production", "production"])
def test_decision_notifications_configuration(environment: str) -> None:
    output = subprocess.run(  # noqa: S603
        [
            require_tool("kustomize"),
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(ROOT / "deploy/overlays" / environment / "decision-service"),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = list(yaml.safe_load_all(output))
    pod = _object(resources, "Deployment")["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert _env(container)["NOTIFICATIONS_ENABLED"] == "true"
    maps = {item["metadata"]["name"] for item in resources if item["kind"] == "ConfigMap"}
    for folder in ("exchange", "release-contracts"):
        volume = next(item for item in pod["volumes"] if item["name"] == f"config-{folder}")
        assert volume["configMap"]["name"] in maps
        assert {
            "name": f"config-{folder}",
            "mountPath": f"/app/config/{folder}",
            "readOnly": True,
        } in container["volumeMounts"]


def _quantity(value: str) -> float:
    if value.endswith("m"):
        return int(value[:-1]) / 1000
    if value.endswith("Gi"):
        return int(value[:-2]) * 1024
    if value.endswith("Mi"):
        return float(value[:-2])
    return float(value)


def _security(pod: dict[str, Any]) -> None:
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert {"name": "registry-pull"} in pod["imagePullSecrets"]
    assert not any(pod.get(key) for key in ("hostNetwork", "hostPID", "hostIPC"))
    assert not any("hostPath" in volume for volume in pod["volumes"])
    context = pod["securityContext"]
    assert context["runAsNonRoot"] and context["runAsUser"] == context["runAsGroup"] == 10001
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in pod.get("initContainers", []) + pod["containers"]:
        context = container["securityContext"]
        assert context["allowPrivilegeEscalation"] is False
        assert context["readOnlyRootFilesystem"] is True
        assert context["capabilities"]["drop"] == ["ALL"]
        assert set(context["capabilities"].get("add", [])) <= {"NET_BIND_SERVICE"}
        assert not context.get("privileged", False)
        assert set(container["resources"]) == {"requests", "limits"}


@pytest.mark.parametrize(
    "overlay",
    sorted((ROOT / "deploy/overlays").glob("*/*/kustomization.yaml")),
    ids=lambda path: str(path.parent.relative_to(ROOT / "deploy/overlays")),
)
def test_release_claims_and_jobs(overlay: Path) -> None:
    output = subprocess.run(  # noqa: S603
        [
            require_tool("kustomize"),
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(overlay.parent),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = [item for item in yaml.safe_load_all(output) if item]
    consumers: set[tuple[str | None, str]] = set()
    for item in resources:
        if item["kind"] not in {"Deployment", "StatefulSet", "Job"}:
            continue
        metadata = item["metadata"]
        if item["kind"] == "Job":
            on_demand_test = (
                overlay.parent == ROOT / "deploy/overlays/cloud/tier-a-tests"
                and metadata["name"] == "tier-a-tests-${SITE_TEST_RUN}"
            )
            if not on_demand_test:
                assert metadata.get("annotations", {}).get("kustomize.toolkit.fluxcd.io/force") == (
                    "enabled"
                ), (overlay, metadata["name"])
                assert "ttlSecondsAfterFinished" not in item["spec"], (overlay, metadata["name"])
        pod = item["spec"]["template"]["spec"]
        mounted = {
            mount["name"]
            for container in pod.get("initContainers", []) + pod["containers"]
            for mount in container.get("volumeMounts", [])
        }
        consumers.update(
            (metadata.get("namespace"), volume["persistentVolumeClaim"]["claimName"])
            for volume in pod.get("volumes", [])
            if "persistentVolumeClaim" in volume and volume["name"] in mounted
        )
    for item in resources:
        if item["kind"] == "PersistentVolumeClaim":
            metadata = item["metadata"]
            assert (metadata.get("namespace"), metadata["name"]) in consumers, (
                overlay,
                metadata["name"],
            )


def test_ledger_verification_job(rendered: dict[str, list[dict[str, Any]]]) -> None:
    resources = rendered["decision-service"]
    claim = _object(resources, "PersistentVolumeClaim")
    assert claim["metadata"]["name"] == "ledger-digests"
    assert claim["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert claim["spec"]["storageClassName"] == "${SITE_STORAGE_CLASS}"
    assert claim["spec"]["resources"]["requests"]["storage"] == "1Gi"
    cron = _object(resources, "CronJob")["spec"]
    assert cron["schedule"] == "0 * * * *"
    assert cron["concurrencyPolicy"] == "Forbid"
    assert cron["startingDeadlineSeconds"] == 600
    assert (cron["successfulJobsHistoryLimit"], cron["failedJobsHistoryLimit"]) == (1, 3)
    job = cron["jobTemplate"]["spec"]
    assert (job["backoffLimit"], job["activeDeadlineSeconds"], job["ttlSecondsAfterFinished"]) == (
        0,
        900,
        3600,
    )
    template = job["template"]
    assert template["metadata"]["labels"]["critical-path/unit"] == "decision-service"
    pod = template["spec"]
    deployment = _object(resources, "Deployment")["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "decision-service"
    assert pod["nodeSelector"] == deployment["nodeSelector"]
    _security(pod)
    container = pod["containers"][0]
    assert container["command"] == ["python", "-m", "critical_path.decision_log.verification_job"]
    assert _env(container)["DIGEST_STORE_DIRECTORY"] == "/var/lib/ledger-digests"
    assert _env(container)["DATABASE_CONNECTION_STRING"] == {
        "secretKeyRef": {"name": "ledger-verification-database", "key": "connection-string"}
    }
    assert all(
        item["image"] == "${SITE_REGISTRY}/decision-service"
        for item in pod["initContainers"] + pod["containers"]
    )
    binding = _object(resources, "Job")
    assert binding["metadata"]["name"] == "ledger-digests-binding"
    assert binding["metadata"]["labels"] == _object(resources, "CronJob")["metadata"]["labels"]
    assert binding["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/force"] == "enabled"
    binding_job = binding["spec"]
    assert (binding_job["backoffLimit"], binding_job["activeDeadlineSeconds"]) == (1, 300)
    assert "ttlSecondsAfterFinished" not in binding_job
    assert binding_job["template"]["metadata"]["labels"] == template["metadata"]["labels"]
    binding_pod = binding_job["template"]["spec"]
    assert binding_pod["serviceAccountName"] == pod["serviceAccountName"]
    assert binding_pod["nodeSelector"] == pod["nodeSelector"]
    assert binding_pod["securityContext"] == pod["securityContext"]
    assert binding_pod["imagePullSecrets"] == pod["imagePullSecrets"]
    assert binding_pod["restartPolicy"] == "Never"
    _security(binding_pod)
    assert "initContainers" not in binding_pod
    binding_container = binding_pod["containers"][0]
    assert len(binding_pod["containers"]) == 1
    assert binding_container["image"] == container["image"]
    assert binding_container["command"] == ["/bin/sh", "-c", "test -d /var/lib/ledger-digests"]
    assert "env" not in binding_container
    assert binding_container["resources"] == container["resources"]
    assert binding_container["securityContext"] == container["securityContext"]
    assert binding_container["volumeMounts"] == [
        {"name": "digests", "mountPath": "/var/lib/ledger-digests"}
    ]
    assert binding_pod["volumes"] == [
        {"name": "digests", "persistentVolumeClaim": {"claimName": "ledger-digests"}}
    ]
    quota = next(
        item["spec"]["hard"]
        for item in yaml.safe_load_all(
            (ROOT / "deploy/platform/infrastructure/quotas.yaml").read_text()
        )
        if item["metadata"]["namespace"] == "decision-service"
    )

    def maximum(spec: dict[str, Any], kind: str, field: str) -> float:
        return max(
            _quantity(item["resources"][kind][field])
            for item in spec.get("initContainers", []) + spec["containers"]
        )

    for kind, field in (("requests", "cpu"), ("requests", "memory"), ("limits", "memory")):
        total = (
            2 * maximum(deployment, kind, field)
            + maximum(pod, kind, field)
            + maximum(binding_pod, kind, field)
        )
        assert total <= _quantity(quota[f"{kind}.{field}"])


def test_units_security_and_quotas(rendered: dict[str, list[dict[str, Any]]]) -> None:
    quotas = {
        obj["metadata"]["namespace"]: obj["spec"]["hard"]
        for obj in yaml.safe_load_all(
            (ROOT / "deploy/platform/infrastructure/quotas.yaml").read_text()
        )
    }
    framework = "\n".join(
        file.read_text() for file in (ROOT / "src/framework/critical_path").rglob("*.py")
    )
    sdk_settings = {
        "OTEL_SDK_DISABLED",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_CERTIFICATE",
        "SSL_CERT_FILE",
        "HTTPS_PROXY",
        "NO_PROXY",
        "MODEL_ENDPOINT_REASONING",
        "MODEL_ENDPOINT_EMBEDDING",
    }
    for unit in UNITS[:-1]:
        resources = rendered[unit]
        assert all(obj["metadata"]["namespace"] == unit for obj in resources)
        deployment = _object(resources, "Deployment")
        pod = deployment["spec"]["template"]["spec"]
        assert deployment["spec"]["replicas"] == 1 and pod["serviceAccountName"] == unit
        assert pod["nodeSelector"] == {
            "${SITE_NODE_POOL_LABELS_APP_KEY}": _quoted("SITE_NODE_POOL_LABELS_APP_VALUE")
        }
        _security(pod)
        container = pod["containers"][0]
        unit_code = "\n".join(
            file.read_text() for file in (ROOT / "src/services" / unit).rglob("*.py")
        )
        for name in _env(container):
            assert name in sdk_settings or f'"{name}"' in unit_code + framework
        for item in [*pod["initContainers"], container]:
            assert item["image"] == f"${{SITE_REGISTRY}}/{unit}"
            for kind, field in (("requests", "cpu"), ("requests", "memory"), ("limits", "memory")):
                assert 2 * _quantity(item["resources"][kind][field]) <= _quantity(
                    quotas[unit][f"{kind}.{field}"]
                )
        for key, path in (
            ("startupProbe", "/healthz"),
            ("livenessProbe", "/healthz"),
            ("readinessProbe", "/readyz"),
        ):
            assert container[key]["httpGet"] == {"scheme": "HTTPS", "port": "https", "path": path}
        assert (
            container["startupProbe"]["periodSeconds"]
            * container["startupProbe"]["failureThreshold"]
            == 300
        )
        env = _env(container)
        assert env["DATABASE_CONNECTION_STRING"] == {
            "secretKeyRef": {"name": "database", "key": "connection-string"}
        }
        assert env["PORT"] == "8443"
        assert "OTEL_SDK_DISABLED" not in env
        assert env["OTEL_EXPORTER_OTLP_ENDPOINT"] == (
            "https://telemetry-collector.telemetry-collector.svc.cluster.local:4318"
        )
        assert env["OTEL_EXPORTER_OTLP_CERTIFICATE"] == "/var/run/tls/ca.crt"
        assert not {
            "ENABLE_SENSITIVE_DATA",
            "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT",
        } & set(env)
        assert env["DEPLOYMENT_ZONE"] == "local" and env["DEPLOYMENT_ENVIRONMENT"] == "tier-a"
        assert env["SSL_CERT_FILE"] == "/var/run/trust/ca-bundle.pem"
        cert = _object(resources, "Certificate")["spec"]
        assert cert["issuerRef"] == {"name": "local-ca", "kind": "ClusterIssuer"}
        assert cert["dnsNames"] == [f"{unit}.{unit}.svc", f"{unit}.{unit}.svc.cluster.local"]
        assert cert["privateKey"] == {"algorithm": "ECDSA", "size": 256}
        assert cert["duration"] == "2160h" and cert["renewBefore"] == "720h"
        assert _object(resources, "Service")["spec"]["ports"][0]["port"] == 8443


def test_telemetry_collector_configuration_and_workload() -> None:
    kustomize = require_tool("kustomize")
    component_root = ROOT / "deploy/base/config/telemetry-collector"
    wrapper = ROOT / "deploy/overlays/cloud/telemetry-collector"
    rendered = subprocess.run(  # noqa: S404, S603
        [
            kustomize,
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(wrapper),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    resources = [item for item in yaml.safe_load_all(rendered.stdout) if item]
    config = _object(resources, "ConfigMap")
    assert config["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == (
        "disabled"
    )
    assert config["data"] == {
        "collector.yaml": (ROOT / "config/telemetry/collector.yaml").read_text(),
        "collector-local.yaml": (
            ROOT / "deploy/base/telemetry-collector/collector-local.yaml"
        ).read_text(),
    }
    zone = yaml.safe_load(config["data"]["collector-local.yaml"])
    assert check_zone_file(zone) == []

    deployment = _object(resources, "Deployment")
    pod = deployment["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = _env(container)
    assert deployment["spec"]["replicas"] == 1
    assert deployment["spec"]["strategy"] == {"type": "Recreate"}
    assert pod["serviceAccountName"] == "telemetry-collector"
    _security(pod)
    assert container["image"] == (
        "${SITE_REGISTRY}/thirdparty/opentelemetry-collector-contrib@"
        "sha256:3e18fe04181de50bdd72e23ad4a4d6214b54351e63d496f1c58127cc4541ad7f"
    )
    assert container["args"] == [
        "--config=/etc/otelcol/collector.yaml",
        "--config=/etc/otelcol/collector-local.yaml",
    ]
    assert env["DEPLOYMENT_ENVIRONMENT"] == "tier-a"
    assert env["DEPLOYMENT_ZONE"] == "local"
    assert env["TELEMETRY_CLIENT_ID"] == _quoted("SITE_TELEMETRY_CLIENT_ID")
    assert env["TELEMETRY_TENANT_ID"] == "${SITE_TELEMETRY_TENANT_ID}"
    assert env["TELEMETRY_LOGS_ENDPOINT"] == "${SITE_TELEMETRY_LOGS_ENDPOINT}"
    assert env["TELEMETRY_TRACES_ENDPOINT"] == "${SITE_TELEMETRY_TRACES_ENDPOINT}"
    assert env["TELEMETRY_METRICS_ENDPOINT"] == "${SITE_TELEMETRY_METRICS_ENDPOINT}"
    assert env["HTTPS_PROXY"] == _quoted("SITE_EGRESS_PROXY")
    assert env["NO_PROXY"] == _quoted("SITE_EGRESS_NO_PROXY")
    assert not {
        "ENABLE_SENSITIVE_DATA",
        "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT",
    } & set(env)
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert pod["securityContext"] == {
        "runAsNonRoot": True,
        "runAsUser": 10001,
        "runAsGroup": 10001,
        "fsGroup": 10001,
        "seccompProfile": {"type": "RuntimeDefault"},
    }
    assert container["livenessProbe"]["httpGet"] == {"path": "/", "port": "health"}
    assert container["readinessProbe"]["httpGet"] == {"path": "/", "port": "health"}
    assert {
        source["serviceAccountToken"]["audience"]
        for source in next(volume for volume in pod["volumes"] if volume["name"] == "token-azure")[
            "projected"
        ]["sources"]
    } == {"api://AzureADTokenExchange"}
    assert not any(
        "storageClassName" in resource["spec"]
        for resource in resources
        if resource["kind"] == "PersistentVolumeClaim"
    )
    assert _object(resources, "Service")["spec"]["ports"] == [
        {
            "name": "otlp-http",
            "port": 4318,
            "targetPort": "otlp-http",
            "protocol": "TCP",
        }
    ]
    certificate = _object(resources, "Certificate")["spec"]
    assert certificate["dnsNames"] == [
        "telemetry-collector.telemetry-collector.svc",
        "telemetry-collector.telemetry-collector.svc.cluster.local",
    ]
    assert component_root.is_dir()


def test_telemetry_canary_is_suspended_and_cloud_only(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    probe = _object(rendered["workflow-host"], "CronJob")
    assert probe["metadata"]["name"] == "telemetry-canary"
    assert probe["spec"]["suspend"] is True
    job = probe["spec"]["jobTemplate"]["spec"]
    assert job["backoffLimit"] == 0
    assert job["ttlSecondsAfterFinished"] == 300
    pod = job["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["nodeSelector"] == {
        "${SITE_NODE_POOL_LABELS_APP_KEY}": (
            "${SITE_QUOTE}${SITE_NODE_POOL_LABELS_APP_VALUE}${SITE_QUOTE}"
        )
    }
    assert pod["securityContext"]["runAsNonRoot"] is True
    container = pod["containers"][0]
    assert container["image"] == "${SITE_REGISTRY}/workflow-host"
    assert container["command"] == ["python", "-m", "critical_path.telemetry.canary"]
    assert container["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert {"name": "scratch", "mountPath": "/tmp"} in container["volumeMounts"]  # noqa: S108
    assert {"name": "scratch", "emptyDir": {}} in pod["volumes"]
    assert {item["name"]: item.get("value") for item in container["env"]} == {
        "DEPLOYMENT_ENVIRONMENT": "tier-a",
        "DEPLOYMENT_ZONE": "local",
        "OTEL_EXPORTER_OTLP_ENDPOINT": (
            "https://telemetry-collector.telemetry-collector.svc.cluster.local:4318"
        ),
        "OTEL_EXPORTER_OTLP_CERTIFICATE": "/var/run/tls/ca.crt",
    }
    assert not list((ROOT / "deploy/base").rglob("telemetry-canary.yaml"))
    assert not list((ROOT / "deploy/overlays/production").rglob("telemetry-canary.yaml"))
    assert not list((ROOT / "deploy/overlays/pre-production").rglob("telemetry-canary.yaml"))


@pytest.mark.parametrize(
    ("environment", "expected"),
    [("pre-production", "pre-production"), ("production", "production")],
)
def test_telemetry_collector_environment_overlays(environment: str, expected: str) -> None:
    kustomize = require_tool("kustomize")
    output = subprocess.run(  # noqa: S404, S603
        [
            kustomize,
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(ROOT / "deploy/overlays" / environment / "telemetry-collector"),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    resources = [item for item in yaml.safe_load_all(output) if item]
    deployment = _object(resources, "Deployment")
    assert (
        _env(deployment["spec"]["template"]["spec"]["containers"][0])["DEPLOYMENT_ENVIRONMENT"]
        == expected
    )


def test_callers_and_projected_tokens(rendered: dict[str, list[dict[str, Any]]]) -> None:
    output = subprocess.run(  # noqa: S603
        [
            require_tool("kustomize"),
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(ROOT / "deploy/platform/sites/cloud/policies"),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    policies = [
        item for item in yaml.safe_load_all(output) if item and item["kind"] == "NetworkPolicy"
    ]
    for unit, callers in CALLERS.items():
        ingress_callers = {
            peer["namespaceSelector"]["matchLabels"]["critical-path/unit"]
            for policy in policies
            if policy["metadata"].get("namespace") == unit
            for rule in policy["spec"].get("ingress", [])
            if any(port.get("port") == 8443 for port in rule.get("ports", []))
            for peer in rule.get("from", [])
            if "critical-path/unit" in peer.get("namespaceSelector", {}).get("matchLabels", {})
        }
        assert callers == ingress_callers
    for unit in UNITS[:-1]:
        pod = _object(rendered[unit], "Deployment")["spec"]["template"]["spec"]
        container = pod["containers"][0]
        env = _env(container)
        volumes = {item["name"]: item for item in pod["volumes"]}
        targets = {name.removeprefix("token-") for name in volumes if name.startswith("token-")}
        expected_targets = CALLS.get(unit, set()) | (
            {"azure"} if unit == "boundary-gateway" else set()
        )
        assert targets == expected_targets
        for target in targets:
            sources = volumes[f"token-{target}"]["projected"]["sources"]
            token = sources[0]["serviceAccountToken"]
            expected_audience = "foundry-local" if target == "model-serving" else target
            assert token == {
                "audience": (
                    "api://AzureADTokenExchange" if target == "azure" else expected_audience
                ),
                "expirationSeconds": 3600,
                "path": "token",
            }
            if target == "azure":
                assert env["AZURE_FEDERATED_TOKEN_FILE"].endswith("/azure/token")
            elif target == "model-serving":
                assert env["MODEL_TOKEN_FILE"].endswith("/model-serving/token")
            else:
                prefix = target.upper().replace("-", "_")
                assert env[f"{prefix}_TOKEN_FILE"].endswith(f"/{target}/token")
                assert env[f"{prefix}_URL"] == f"https://{target}.{target}.svc.cluster.local:8443"
                assert env[f"{prefix}_CA_FILE"] == "/var/run/tls/ca.crt"
                callee = _object(rendered[target], "Deployment")["spec"]["template"]["spec"]
                callee_env = _env(callee["containers"][0])
                audience = (
                    "CONNECTOR_AUDIENCE"
                    if target == "connector-host"
                    else ("SERVICE_TOKEN_AUDIENCE")
                )
                assert token["audience"] == callee_env[audience]
        if unit in CALLERS:
            mapping_name = (
                "CONNECTOR_SERVICE_ACCOUNTS"
                if unit == "connector-host"
                else ("SERVICE_ACCOUNT_UNITS")
            )
            audience_name = (
                "CONNECTOR_AUDIENCE" if unit == "connector-host" else ("SERVICE_TOKEN_AUDIENCE")
            )
            assert env[audience_name] == unit
            assert json.loads(env[mapping_name]) == {
                f"system:serviceaccount:{caller}:{caller}": caller for caller in CALLERS[unit]
            }
            sources = volumes["api-token"]["projected"]["sources"]
            assert sources[0]["serviceAccountToken"] == {"expirationSeconds": 3600, "path": "token"}
            assert sources[1]["configMap"]["name"] == "kube-root-ca.crt"
            assert any(
                item["name"] == "api-token"
                and item["mountPath"] == "/var/run/secrets/kubernetes.io/serviceaccount"
                and item["readOnly"]
                for item in container["volumeMounts"]
            )


def test_config_maps_match_sources(rendered: dict[str, list[dict[str, Any]]]) -> None:
    for unit in UNITS:
        objects = rendered[unit]
        maps = {obj["metadata"]["name"]: obj for obj in objects if obj["kind"] == "ConfigMap"}
        assert len(maps) == len(CONFIGS[unit])
        for component in CONFIGS[unit]:
            source = ROOT / "deploy/base/config" / component
            generator = yaml.safe_load((source / "kustomization.yaml").read_text())
            entry = generator["configMapGenerator"][0]
            pattern = re.escape(entry["name"]) + r"-[a-z0-9]{10}"
            found = [name for name in maps if re.fullmatch(pattern, name)]
            assert len(found) == 1
            cm = maps[found[0]]
            assert cm["metadata"]["namespace"] == unit
            assert cm["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == (
                "disabled"
            )
            assert cm["data"] == {
                Path(file).name: (source / file).read_text() for file in entry["files"]
            }
            if unit != "evaluation-runner":
                pod = _object(objects, "Deployment")["spec"]["template"]["spec"]
                volume = next(v for v in pod["volumes"] if v["name"] == f"config-{component}")
                assert volume["configMap"]["name"] == found[0]
                suffix = {"agents-prompts": "agents/prompts", "models-profiles": "models/profiles"}
                assert {
                    "name": f"config-{component}",
                    "mountPath": f"/app/config/{suffix.get(component, component)}",
                    "readOnly": True,
                } in pod["containers"][0]["volumeMounts"]
    assert {obj["kind"] for obj in rendered["evaluation-runner"]} == {"ConfigMap"}


def test_model_settings_are_substituted_from_the_site_contract(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    workflow = _object(rendered["workflow-host"], "Deployment")
    gateway = _object(rendered["tool-gateway"], "Deployment")
    workflow_env = _env(workflow["spec"]["template"]["spec"]["containers"][0])
    gateway_env = _env(gateway["spec"]["template"]["spec"]["containers"][0])
    for env in (workflow_env, gateway_env):
        assert env["MODEL_ENDPOINT_REASONING"] == "${SITE_MODEL_ENDPOINTS_REASONING}"
        assert env["MODEL_ENDPOINT_EMBEDDING"] == "${SITE_MODEL_ENDPOINTS_EMBEDDING}"
    # Both units load every role of the environment's role file, which fails when the endpoint
    # setting of any role is missing, not only that of the role the unit calls.
    for environment in ("tier-a", "pre-production", "production"):
        roles = (ROOT / f"config/models/local-{environment}.yaml").read_text(encoding="utf-8")
        settings = set(re.findall(r"\$\{(MODEL_ENDPOINT_[A-Z]+)\}", roles))
        assert settings
        assert settings <= set(workflow_env) and settings <= set(gateway_env)
    assert (
        workflow_env["MODEL_CA_FILE"]
        == gateway_env["MODEL_CA_FILE"]
        == ("/var/run/trust/ca-bundle.pem")
    )
    assert workflow_env["MODEL_ENVIRONMENT"] == gateway_env["MODEL_ENVIRONMENT"] == "tier-a"


def test_cloud_database_and_provisioning(rendered: dict[str, list[dict[str, Any]]]) -> None:
    objects = rendered["local-data"]
    assert all(obj["metadata"]["namespace"] == "local-data" for obj in objects)
    sql = _object(objects, "StatefulSet")
    job = _object(objects, "Job")
    sql_pod = sql["spec"]["template"]["spec"]
    job_pod = job["spec"]["template"]["spec"]
    _security(sql_pod)
    _security(job_pod)
    assert job_pod["serviceAccountName"] == "provisioning"
    for pod in (sql_pod, job_pod):
        assert pod["nodeSelector"] == {
            "${SITE_NODE_POOL_LABELS_SYSTEM_KEY}": _quoted("SITE_NODE_POOL_LABELS_SYSTEM_VALUE")
        }
    for container in job_pod["initContainers"] + job_pod["containers"]:
        assert container["image"] == "${SITE_REGISTRY}/decision-service"
    assert job["spec"]["backoffLimit"] == 6 and job["spec"]["activeDeadlineSeconds"] == 1800
    assert job["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/force"] == "enabled"
    sql_container = sql_pod["containers"][0]
    assert sql_container["securityContext"]["capabilities"] == {
        "drop": ["ALL"],
        "add": ["NET_BIND_SERVICE"],
    }
    for container in job_pod["initContainers"] + job_pod["containers"]:
        assert "add" not in container["securityContext"]["capabilities"]
    assert sql_container["image"] == (
        "${SITE_REGISTRY}/thirdparty/mssql-server@sha256:"
        "a0940e0af6193bb62879290dc0f0546368e22389f34c4df1ddf9c6698068a228"
    )
    assert _object(objects, "Service")["spec"]["ports"][0]["port"] == 1433
    sql_cert = _object(objects, "Certificate")["spec"]
    assert sql_cert["dnsNames"] == ["sql.local-data.svc", "sql.local-data.svc.cluster.local"]
    assert sql_cert["issuerRef"] == {"name": "local-ca", "kind": "ClusterIssuer"}
    claim = sql["spec"]["volumeClaimTemplates"][0]["spec"]
    assert claim["storageClassName"] == "${SITE_STORAGE_CLASS}"
    assert claim["resources"]["requests"]["storage"] == "16Gi"
    sql_config = next(
        obj for obj in objects if obj["kind"] == "ConfigMap" and "mssql.conf" in obj["data"]
    )
    assert "forceencryption = 1" in sql_config["data"]["mssql.conf"]
    assert "tlsprotocols = 1.2" in sql_config["data"]["mssql.conf"]
    assert sql_config["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == (
        "disabled"
    )
    assert _env(sql_container)["MSSQL_SA_PASSWORD"] == {
        "secretKeyRef": {"name": "sql-admin", "key": "password"}
    }
    assert _env(job_pod["containers"][0])["PROVISIONING_ADMIN_CONNECTION_STRING"] == {
        "secretKeyRef": {"name": "sql-admin", "key": "connection-string"}
    }
    quota = next(
        obj["spec"]["hard"]
        for obj in yaml.safe_load_all(
            (ROOT / "deploy/platform/sites/cloud/infrastructure/quotas.yaml").read_text()
        )
        if obj["metadata"]["namespace"] == "local-data"
    )
    for kind, field in (("requests", "cpu"), ("requests", "memory"), ("limits", "memory")):
        for init in job_pod["initContainers"] + job_pod["containers"]:
            total = _quantity(sql_container["resources"][kind][field]) + _quantity(
                init["resources"][kind][field]
            )
            assert total <= _quantity(quota[f"{kind}.{field}"])
    cm = next(obj for obj in objects if obj["kind"] == "ConfigMap" and "local.json" in obj["data"])
    assert cm["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == "disabled"
    with patch.object(Path, "read_text", return_value=cm["data"]["local.json"]):
        spec = load_provisioning_spec(Path("local.json"))
    assert spec.zone == "local" and spec.database == "critical_path" and spec.create_database
    assert {unit.unit for unit in spec.units} == set(UNITS) | {"log-verifier"}
    login_volume = next(v for v in job_pod["volumes"] if v["name"] == "unit-logins")
    assert login_volume["secret"]["secretName"] == "unit-logins"
    assert any(
        item["name"] == "unit-logins"
        and item["mountPath"] == "/var/run/secrets/unit-logins"
        and item["readOnly"]
        for item in job_pod["containers"][0]["volumeMounts"]
    )
    migrations = "\n".join(file.read_text() for file in (ROOT / "db/local").glob("*.sql"))
    # A database user cannot share its name with a role, and every role holds a unit name.
    roles = set(re.findall(r"CREATE ROLE \[([^\]]+)\]", migrations))
    assert {unit.unit for unit in spec.units} <= roles
    for unit in spec.units:
        assert unit.principal.name == f"{unit.unit}-login"
        assert unit.principal.name not in roles
        assert unit.principal.password_file == Path("/var/run/secrets/unit-logins") / unit.unit
        assert unit.writes_audit == bool(
            re.search(
                rf"GRANT EXECUTE ON OBJECT::log\.append_audit_record TO \[{unit.unit}\]",
                migrations,
            )
        )


def test_site_variables_and_no_secret_objects(rendered: dict[str, list[dict[str, Any]]]) -> None:
    contract = (ROOT / "infra/local-zone/contract.bicep").read_text()
    allowed = set(re.findall(r"^\s+(SITE_[A-Z_]+):", contract, re.MULTILINE))
    allowed.update(
        {"MODEL_ENDPOINT_REASONING", "MODEL_ENDPOINT_EMBEDDING", "MODEL_ENDPOINT_EXTRACTION"}
    )
    for objects in rendered.values():
        assert all(obj["kind"] != "Secret" for obj in objects)
        assert set(re.findall(r"\$\{([^}]+)}", yaml.safe_dump(objects))) <= allowed
