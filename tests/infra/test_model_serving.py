from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess  # noqa: S404
import sys
import threading
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / "deploy/overlays/cloud/model-serving"
PLATFORM = ROOT / "deploy/platform"
EXPECTED_MODELS = {
    "reasoning": {
        "repository": "Qwen/Qwen2.5-1.5B-Instruct",
        "revision": "989aa7980e4cf806f80c7fef2b1adb7bc71aa306",
        "servedName": "qwen2.5-1.5b-instruct",
        "directory": "qwen2.5-1.5b-instruct",
        "license": "Apache-2.0",
        "files": {
            "config.json",
            "generation_config.json",
            "merges.txt",
            "model.safetensors",
            "tokenizer.json",
            "tokenizer_config.json",
            "vocab.json",
        },
        "sha256": "dd924a11b4c220f385b51ffa522daea7c9f3d850e31b162bb5661df483c6d3ee",
    },
    "embedding": {
        "repository": "sentence-transformers/all-MiniLM-L6-v2",
        "revision": "c9745ed1d9f207416be6d2e6f8de32d1f16199bf",
        "servedName": "all-minilm-l6-v2",
        "directory": "all-minilm-l6-v2",
        "license": "Apache-2.0",
        "files": {
            "config.json",
            "config_sentence_transformers.json",
            "modules.json",
            "sentence_bert_config.json",
            "special_tokens_map.json",
            "tokenizer.json",
            "tokenizer_config.json",
            "vocab.txt",
            "1_Pooling/config.json",
            "model.safetensors",
        },
        "sha256": "53aa51172d142c89d9012cce15ae4d6cc0ca6895895114379cacb4fab128d9db",
    },
}
EXPECTED_ENDPOINTS = {
    "model-reasoning": "https://model-reasoning.model-serving.svc.cluster.local:8443/v1",
    "model-embedding": "https://model-embedding.model-serving.svc.cluster.local:8443/v1",
}
PRIVATE_CIDRS = {
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "168.63.129.16/32",
}


def _quoted(name: str) -> str:
    """Return a site value written between two ``SITE_QUOTE`` variables."""
    return "${SITE_QUOTE}${" + name + "}${SITE_QUOTE}"


def _render(kustomize: str) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(OVERLAY)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


@pytest.fixture(scope="module")
def rendered() -> list[dict[str, Any]]:
    return _render(require_tool("kustomize"))


def _by_kind(resources: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [resource for resource in resources if resource["kind"] == kind]


def test_gpu_overlay_keeps_cpu_workloads_and_uses_a_node_local_gpu_claim(
    rendered: list[dict[str, Any]],
) -> None:
    kustomize = require_tool("kustomize")
    result = subprocess.run(  # noqa: S603
        [
            kustomize,
            "build",
            "--load-restrictor",
            "LoadRestrictionsNone",
            str(OVERLAY.parent / "model-serving-gpu"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    gpu = [item for item in yaml.safe_load_all(result.stdout) if item]

    def keyed(items: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
        return {(item["kind"], item["metadata"]["name"]): item for item in items}

    cpu_resources = keyed(rendered)
    gpu_resources = keyed(gpu)
    for key, resource in cpu_resources.items():
        if key != ("Deployment", "model-reasoning"):
            assert gpu_resources[key] == resource

    pod = gpu_resources[("Deployment", "model-reasoning")]["spec"]["template"]["spec"]
    cpu_pod = cpu_resources[("Deployment", "model-reasoning")]["spec"]["template"]["spec"]
    assert pod["runtimeClassName"] == "nvidia"
    selector = {"${SITE_NODE_POOL_LABELS_GPU_KEY}": _quoted("SITE_NODE_POOL_LABELS_GPU_VALUE")}
    toleration = {
        "key": "nvidia.com/gpu",
        "operator": "Equal",
        "value": "present",
        "effect": "NoSchedule",
    }
    assert pod["nodeSelector"] == selector
    assert pod["tolerations"] == [toleration]
    vllm = next(item for item in pod["containers"] if item["name"] == "vllm")
    cpu_vllm = next(item for item in cpu_pod["containers"] if item["name"] == "vllm")
    assert vllm["image"] == (
        "${SITE_REGISTRY}/thirdparty/vllm-openai@"
        "sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1"
    )
    assert vllm["resources"]["limits"]["nvidia.com/gpu"] == 1
    assert vllm["command"] == cpu_vllm["command"]
    # Kustomize retains the empty list from the GPU patch.
    assert vllm["args"] == []
    assert not any(
        env["name"].startswith("VLLM_CPU_") or env["name"] == "OMP_NUM_THREADS"
        for env in vllm["env"]
    )
    assert pod["initContainers"] == cpu_pod["initContainers"]
    assert pod["containers"][1] == cpu_pod["containers"][1]
    claim = next(item for item in pod["volumes"] if item["name"] == "model-weights")
    assert claim["persistentVolumeClaim"]["claimName"] == "model-weights-gpu"
    fetch = gpu_resources[("Job", "model-fetch-gpu")]["spec"]["template"]
    assert fetch["metadata"]["labels"]["app.kubernetes.io/name"] == "model-fetch"
    assert fetch["spec"]["nodeSelector"] == selector
    assert fetch["spec"]["tolerations"] == [toleration]
    assert (
        next(item for item in fetch["spec"]["volumes"] if item["name"] == "model-weights")[
            "persistentVolumeClaim"
        ]["claimName"]
        == "model-weights-gpu"
    )
    assert (
        fetch["spec"]["containers"]
        == cpu_resources[("Job", "model-fetch")]["spec"]["template"]["spec"]["containers"]
    )
    assert (
        gpu_resources[("PersistentVolumeClaim", "model-weights-gpu")]["spec"]
        == cpu_resources[("PersistentVolumeClaim", "model-weights")]["spec"]
    )
    namespace = yaml.safe_load(
        (PLATFORM / "sites/cloud/infrastructure/namespace-model-serving.yaml").read_text()
    )
    assert "thirdparty/vllm-openai" in namespace["metadata"]["annotations"][
        "critical-path/images"
    ].split(",")


def _quantity(value: str | int) -> Decimal:
    quantity = str(value)
    units = {
        "Ki": Decimal(1024),
        "Mi": Decimal(1024**2),
        "Gi": Decimal(1024**3),
        "Ti": Decimal(1024**4),
    }
    for suffix, multiplier in units.items():
        if quantity.endswith(suffix):
            return Decimal(quantity[: -len(suffix)]) * multiplier
    if quantity.endswith("m"):
        return Decimal(quantity[:-1]) / 1000
    return Decimal(quantity)


def _pod_resources(pod: dict[str, Any], category: str, resource: str) -> Decimal:
    containers = pod["containers"]
    regular_total = sum(
        (
            _quantity(container.get("resources", {}).get(category, {}).get(resource, 0))
            for container in containers
        ),
        Decimal(0),
    )
    init_max = max(
        (
            _quantity(container.get("resources", {}).get(category, {}).get(resource, 0))
            for container in pod.get("initContainers", [])
        ),
        default=Decimal(0),
    )
    return max(regular_total, init_max)


@pytest.fixture(scope="module")
def workloads(rendered: list[dict[str, Any]]) -> list[dict[str, Any]]:
    workloads = [*(_by_kind(rendered, "Job")), *(_by_kind(rendered, "Deployment"))]
    assert {resource["metadata"]["name"] for resource in workloads} == {
        "model-fetch",
        "model-reasoning",
        "model-embedding",
    }
    return workloads


def test_pods_use_restricted_security_and_only_pinned_approved_images(
    rendered: list[dict[str, Any]], workloads: list[dict[str, Any]]
) -> None:
    namespace = yaml.safe_load(
        (PLATFORM / "sites/cloud/infrastructure/namespace-model-serving.yaml").read_text(
            encoding="utf-8"
        )
    )
    allowed_repositories = set(
        namespace["metadata"]["annotations"]["critical-path/images"].split(",")
    )
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    bom_digests = {
        "thirdparty/vllm-openai-cpu": next(
            item["digest"] for item in bom["thirdParty"] if item["name"] == "vLLM CPU"
        ),
        "thirdparty/kube-rbac-proxy": next(
            item["digest"] for item in bom["thirdParty"] if item["name"] == "kube-rbac-proxy"
        ),
    }
    for workload in workloads:
        pod = workload["spec"]["template"]["spec"]
        assert pod["automountServiceAccountToken"] is False
        assert pod["enableServiceLinks"] is False
        assert pod["imagePullSecrets"] == [{"name": "registry-pull"}]
        assert pod["securityContext"] == {
            "runAsNonRoot": True,
            "runAsUser": 10001,
            "runAsGroup": 10001,
            "fsGroup": 10001,
            "seccompProfile": {"type": "RuntimeDefault"},
        }
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            security = container["securityContext"]
            assert security["allowPrivilegeEscalation"] is False
            assert security["readOnlyRootFilesystem"] is True
            assert security["capabilities"]["drop"] == ["ALL"]
            repository, digest = container["image"].rsplit("@", maxsplit=1)
            prefixed_repository = repository.removeprefix("${SITE_REGISTRY}/")
            assert prefixed_repository in allowed_repositories
            assert digest == bom_digests[prefixed_repository]
    assert _by_kind(rendered, "Secret") == []
    fetch = next(workload for workload in workloads if workload["kind"] == "Job")
    fetch_spec = fetch["spec"]
    fetch_pod = fetch_spec["template"]["spec"]
    assert fetch["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/force"] == "enabled"
    assert fetch_spec["backoffLimit"] == 6
    assert fetch_spec["activeDeadlineSeconds"] == 1800
    assert fetch_pod["serviceAccountName"] == "default"
    assert fetch_pod["automountServiceAccountToken"] is False
    assert fetch_pod["containers"][0]["env"] == [
        {"name": "HTTPS_PROXY", "value": _quoted("SITE_EGRESS_PROXY")},
        {"name": "HTTP_PROXY", "value": _quoted("SITE_EGRESS_PROXY")},
        {"name": "NO_PROXY", "value": _quoted("SITE_EGRESS_NO_PROXY")},
    ]


@pytest.mark.parametrize(
    "quota_file",
    [
        "sites/cloud/infrastructure/quotas.yaml",
        "sites/azure-local-test/infrastructure/model-serving.yaml",
    ],
)
def test_all_pod_resources_fit_model_serving_quota(
    workloads: list[dict[str, Any]], quota_file: str
) -> None:
    quota = list(yaml.safe_load_all((PLATFORM / quota_file).read_text(encoding="utf-8")))
    hard = next(
        resource["spec"]["hard"]
        for resource in quota
        if resource.get("kind") == "ResourceQuota"
        and resource.get("metadata", {}).get("namespace") == "model-serving"
    )
    pods = [workload["spec"]["template"]["spec"] for workload in workloads]
    assert sum((_pod_resources(pod, "requests", "cpu") for pod in pods), Decimal(0)) <= _quantity(
        hard["requests.cpu"]
    )
    assert sum(
        (_pod_resources(pod, "requests", "memory") for pod in pods), Decimal(0)
    ) <= _quantity(hard["requests.memory"])
    assert sum((_pod_resources(pod, "limits", "memory") for pod in pods), Decimal(0)) <= _quantity(
        hard["limits.memory"]
    )
    assert len(pods) <= int(hard["pods"])


def test_servers_are_offline_and_proxies_authorize_their_service(
    rendered: list[dict[str, Any]],
) -> None:
    configs = {
        key: value
        for config in _by_kind(rendered, "ConfigMap")
        for key, value in config["data"].items()
    }
    for deployment in _by_kind(rendered, "Deployment"):
        name = deployment["metadata"]["name"]
        pod = deployment["spec"]["template"]["spec"]
        server = next(container for container in pod["containers"] if container["name"] == "vllm")
        command = server["command"]
        model = EXPECTED_MODELS["reasoning" if name == "model-reasoning" else "embedding"]
        assert command[2] == f"/models/{model['directory']}"
        assert command[command.index("--host") + 1] == "127.0.0.1"
        assert command[command.index("--port") + 1] == "8000"
        assert command[command.index("--served-model-name") + 1] == model["servedName"]
        assert command[command.index("--generation-config") + 1] == "vllm"
        assert not any(argument.endswith("log-requests") for argument in command)
        assert "--dtype" not in command
        if name == "model-reasoning":
            assert server["resources"]["requests"]["memory"] == "12Gi"
            assert server["resources"]["limits"]["memory"] == "12Gi"
            assert server["args"] == ["--enforce-eager", "--dtype", "float32"]
            assert command[command.index("--max-model-len") + 1] == "8192"
            assert "--enable-auto-tool-choice" in command
            assert command[command.index("--tool-call-parser") + 1] == "hermes"
        else:
            assert "args" not in server
            assert command[command.index("--runner") + 1] == "pooling"
        environment = {entry["name"]: entry["value"] for entry in server["env"]}
        assert environment["HF_HUB_OFFLINE"] == "1"
        assert environment["TRANSFORMERS_OFFLINE"] == "1"
        assert environment["VLLM_NO_USAGE_STATS"] == "1"
        assert environment["DO_NOT_TRACK"] == "1"
        assert environment["VLLM_CPU_OMP_THREADS_BIND"] == "nobind"
        if name == "model-reasoning":
            assert environment["VLLM_CPU_KVCACHE_SPACE"] == "1"
            assert environment["OMP_NUM_THREADS"] == "3"
        else:
            assert environment["VLLM_CPU_KVCACHE_SPACE"] == "1"
            assert environment["OMP_NUM_THREADS"] == "1"
        assert Decimal(environment["OMP_NUM_THREADS"]) <= max(
            _quantity(server["resources"]["limits"]["cpu"]) - 1, Decimal(1)
        )
        startup_probe = server["startupProbe"]
        assert startup_probe["exec"]["command"][-1].endswith(
            "http://127.0.0.1:8000/health', timeout=5)"
        )
        for probe in ("startupProbe", "readinessProbe", "livenessProbe"):
            assert server[probe]["timeoutSeconds"] == 10
        assert startup_probe["failureThreshold"] * startup_probe["periodSeconds"] == 900
        proxy = next(container for container in pod["containers"] if container["name"] == "proxy")
        args = proxy["args"]
        assert [arg for arg in args if arg.startswith("--auth-token-audiences=")] == [
            "--auth-token-audiences=foundry-local"
        ]
        assert "--tls-reload-interval=1m" in args
        assert "--secure-listen-address=0.0.0.0:8443" in args
        assert "--upstream=http://127.0.0.1:8000/" in args
        assert "--proxy-endpoints-port=9090" in args
        for probe_name in ("startupProbe", "readinessProbe", "livenessProbe"):
            assert proxy[probe_name]["httpGet"] == {
                "path": "/healthz",
                "port": "proxy-health",
                "scheme": "HTTPS",
            }
        config_path = next(arg.split("=", 1)[1] for arg in args if arg.startswith("--config-file="))
        config_key = Path(config_path).name
        proxy_config = next(
            yaml.safe_load(value) for key, value in configs.items() if key == config_key
        )
        assert proxy_config["authorization"]["resourceAttributes"] == {
            "namespace": "model-serving",
            "apiVersion": "v1",
            "resource": "services",
            "subresource": "proxy",
            "name": name,
        }
        api_volume = next(volume for volume in pod["volumes"] if volume["name"] == "api-token")
        token_source = next(
            source["serviceAccountToken"]
            for source in api_volume["projected"]["sources"]
            if "serviceAccountToken" in source
        )
        assert token_source == {"expirationSeconds": 3600, "path": "token"}
        assert any(
            source.get("configMap", {}).get("name") == "kube-root-ca.crt"
            for source in api_volume["projected"]["sources"]
        )
        assert any(
            mount["mountPath"] == "/var/run/secrets/kubernetes.io/serviceaccount"
            and mount["name"] == "api-token"
            for mount in proxy["volumeMounts"]
        )
        assert pod["volumes"][
            next(i for i, volume in enumerate(pod["volumes"]) if volume["name"] == "shm")
        ]["emptyDir"] == {
            "medium": "Memory",
            "sizeLimit": "1Gi",
        }


def test_services_match_permission_matrix_and_model_endpoint_contract(
    rendered: list[dict[str, Any]],
) -> None:
    role = next(
        resource
        for resource in yaml.safe_load_all(
            (PLATFORM / "sites/cloud/infrastructure/model-caller.yaml").read_text(encoding="utf-8")
        )
        if resource["kind"] == "Role"
    )
    resource_names = set(role["rules"][0]["resourceNames"])
    services = {service["metadata"]["name"] for service in _by_kind(rendered, "Service")}
    assert services == resource_names == set(EXPECTED_ENDPOINTS)
    for service_name, endpoint in EXPECTED_ENDPOINTS.items():
        assert endpoint == f"https://{service_name}.model-serving.svc.cluster.local:8443/v1"
        service = next(
            service
            for service in _by_kind(rendered, "Service")
            if service["metadata"]["name"] == service_name
        )
        assert service["spec"]["ports"] == [
            {"name": "https", "port": 8443, "targetPort": "https", "protocol": "TCP"}
        ]


def test_services_have_local_ca_ecdsa_certificates(rendered: list[dict[str, Any]]) -> None:
    certificates = {
        certificate["metadata"]["name"]: certificate
        for certificate in _by_kind(rendered, "Certificate")
    }
    assert set(certificates) == {"model-reasoning-tls", "model-embedding-tls"}
    for service_name in EXPECTED_ENDPOINTS:
        certificate = certificates[f"{service_name}-tls"]
        spec = certificate["spec"]
        assert spec["duration"] == "2160h"
        assert spec["renewBefore"] == "720h"
        assert spec["privateKey"] == {"algorithm": "ECDSA", "size": 256}
        assert spec["dnsNames"] == [
            f"{service_name}.model-serving.svc",
            f"{service_name}.model-serving.svc.cluster.local",
        ]
        assert spec["issuerRef"] == {"name": "local-ca", "kind": "ClusterIssuer"}


def test_pinned_model_manifest_and_disabled_substitution(rendered: list[dict[str, Any]]) -> None:
    config = next(
        config
        for config in _by_kind(rendered, "ConfigMap")
        if config["metadata"]["name"].startswith("model-manifest-")
    )
    assert config["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"] == "disabled"
    manifest = json.loads(config["data"]["models.json"])
    assert {model["role"] for model in manifest["models"]} == set(EXPECTED_MODELS)
    for model in manifest["models"]:
        expected = EXPECTED_MODELS[model["role"]]
        assert {key: model[key] for key in expected if key not in {"sha256", "files"}} == {
            key: value for key, value in expected.items() if key not in {"sha256", "files"}
        }
        assert model["license"] == expected["license"]
        assert {file["path"] for file in model["files"]} == expected["files"]
        assert "/" not in model["servedName"]
        weights = [file for file in model["files"] if file["path"].endswith(".safetensors")]
        assert len(weights) == 1
        assert weights[0]["sha256"] == expected["sha256"]
        assert re.fullmatch(r"[0-9a-f]{64}", weights[0]["sha256"])
    assert any(model.get("dimensions") == 384 for model in manifest["models"])
    bom = yaml.safe_load((ROOT / "infra/bom.yaml").read_text(encoding="utf-8"))
    bom_models = {model["version"]: model for model in bom["models"]}
    for model in manifest["models"]:
        entry = bom_models[model["revision"]]
        weight = next(file for file in model["files"] if file["path"].endswith(".safetensors"))
        assert entry["source"] == f"https://huggingface.co/{model['repository']}"
        assert entry["digest"] == f"sha256:{weight['sha256']}"
        assert entry["validatedIn"] == ["tier-a", "tier-b"]

    text = "\n".join(json.dumps(resource, sort_keys=True) for resource in rendered)
    assert "$(" not in text
    variables = set(re.findall(r"\$\{([^}]+)\}", text))
    assert variables <= {
        "SITE_REGISTRY",
        "SITE_STORAGE_CLASS",
        "SITE_EGRESS_PROXY",
        "SITE_EGRESS_NO_PROXY",
        "SITE_NODE_POOL_LABELS_APP_KEY",
        "SITE_NODE_POOL_LABELS_APP_VALUE",
        "SITE_QUOTE",
    }


def test_fetch_downloads_verifies_skips_and_rejects_changed_weights(
    rendered: list[dict[str, Any]], tmp_path: Path
) -> None:
    script_config = next(
        config
        for config in _by_kind(rendered, "ConfigMap")
        if config["metadata"]["name"].startswith("model-fetch-script-")
    )
    assert (
        script_config["metadata"]["annotations"]["kustomize.toolkit.fluxcd.io/substitute"]
        == "disabled"
    )
    script = tmp_path / "fetch.py"
    script.write_text(script_config["data"]["fetch.py"], encoding="utf-8")
    payload = b"pinned-model-weights"
    state: dict[str, Any] = {"payload": payload, "requests": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state["requests"] += 1
            self.send_response(200)
            self.end_headers()
            self.wfile.write(state["payload"])

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        entry = {
            "role": "reasoning",
            "repository": "org/model",
            "revision": "0123456789abcdef",
            "servedName": "small-model",
            "directory": "small-model",
            "files": [
                {
                    "path": "model.safetensors",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            ],
        }
        manifest_path = tmp_path / "models.json"
        manifest_path.write_text(json.dumps({"models": [entry]}), encoding="utf-8")
        model_directory = tmp_path / "models"
        complete_marker = model_directory / ".fetch-complete"
        environment = {
            **os.environ,
            "MODEL_MANIFEST_FILE": str(manifest_path),
            "MODEL_WEIGHTS_DIRECTORY": str(model_directory),
            "MODEL_FETCH_BASE_URL": f"http://127.0.0.1:{server.server_port}",
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }

        def fetch() -> subprocess.CompletedProcess[str]:
            return subprocess.run(  # noqa: S603
                [sys.executable, str(script)],
                capture_output=True,
                check=False,
                text=True,
                env=environment,
            )

        result = fetch()
        destination = model_directory / "small-model/model.safetensors"
        assert result.returncode == 0
        assert "model-fetch: small-model model.safetensors downloaded" in result.stdout
        assert destination.read_bytes() == payload
        assert complete_marker.is_file()
        entry_marker = destination.parent / ".manifest"
        canonical_entry = json.dumps(entry, sort_keys=True, separators=(",", ":")).encode()
        assert (
            entry_marker.read_text(encoding="utf-8").strip()
            == hashlib.sha256(canonical_entry).hexdigest()
        )
        assert state["requests"] == 1

        result = fetch()
        assert result.returncode == 0
        assert "model-fetch: small-model model.safetensors ok" in result.stdout
        assert state["requests"] == 1

        destination.unlink()
        state["payload"] = b"changed-model-weights"
        result = fetch()
        assert result.returncode == 1
        assert "model-fetch: small-model model.safetensors failed digest" in result.stdout
        assert not destination.exists()
        assert list(destination.parent.iterdir()) == []
        assert not complete_marker.exists()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
