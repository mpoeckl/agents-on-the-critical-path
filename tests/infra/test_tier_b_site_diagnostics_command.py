"""Tests for the Azure Local Tier B site diagnostics command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/tier-b-site-diagnostics.sh"
RUN = "r1a2b3c"
RESOURCE_TYPES = (
    "ocirepositories.source.toolkit.fluxcd.io,"
    "helmcharts.source.toolkit.fluxcd.io,"
    "kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io"
)
STAGED_DATA = "c3ludGhldGljLXN0YWdlZC1zZWNyZXQtbWFya2VyLTAxMjM0NTY3ODlhYmNkZWY="
READABLE_MESSAGE = f"Controller could not mount the staged credential: {STAGED_DATA}"
EXTENSION_TYPES = (
    "microsoft.flux",
    "microsoft.policyinsights",
    "microsoft.azuremonitor.containers",
    "microsoft.arcnetworking",
)
APIS = ("2024-11-01-preview", "2023-05-01-preview")


def _environment(
    tmp_path: Path,
    *,
    connectivity: str = "Connected",
    missing_site: bool = False,
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import signal
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["extension", "show"]:
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[args[args.index("--name") + 1]])
elif args[:3] == ["stack", "group", "show"]:
    if os.environ["MISSING_SITE"] == "true":
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
    if "outputs.logAnalyticsCustomerId.value" in args:
        print(json.dumps("123e4567-e89b-12d3-a456-426614174000"))
    else:
        print("Succeeded")
elif args[:2] == ["connectedk8s", "show"]:
    if "-o" in args and args[args.index("-o") + 1] == "json":
        print(os.environ["CLUSTER_FACTS"])
    elif "--query" in args and args[args.index("--query") + 1] == "id":
        print("/subscriptions/test/resourceGroups/site/providers/cluster")
    else:
        print(os.environ["CONNECTIVITY"])
elif args[:2] == ["k8s-extension", "list"]:
    print(os.environ["INSTALLED_EXTENSIONS"])
elif args[:1] == ["rest"]:
    url = args[args.index("--url") + 1]
    if args[args.index("--method") + 1] == "post":
        print(os.environ["WORKSPACE_RESPONSE"])
    else:
        extension = url.split("/extensionTypes/")[1].split("/")[0]
        api = url.split("api-version=")[1].split("&")[0]
        response = json.loads(os.environ["VERSION_RESPONSES"]).get(extension, {}).get(api)
        if response is None:
            raise SystemExit(1)
        print(response)
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(os.environ["FLUX_CONFIGURATIONS"])
elif args[:2] == ["connectedk8s", "proxy"]:
    target = Path(args[args.index("--file") + 1])
    target.write_text("apiVersion: v1\\n", encoding="utf-8")
    Path(os.environ["PROXY_PID"]).write_text(str(os.getpid()), encoding="utf-8")
    signal.pause()
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["KUBECTL_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["get", "--raw=/readyz"]:
    raise SystemExit(0)
if args[:4] == ["-n", "model-serving", "get", "pods"]:
    pods = json.loads(os.environ["MODEL_PODS"])
    print(json.dumps({{"items": [
        pod for pod in pods if pod["metadata"]["namespace"] == "model-serving"
    ]}}))
elif args[:3] == ["-n", "model-serving", "logs"]:
    pod = args[3]
    logs = json.loads(os.environ["MODEL_LOGS"])
    value = logs.get(pod, {{}}).get("previous" if "--previous" in args else "current")
    if value is None:
        raise SystemExit(1)
    print(value)
elif args[:2] == ["get", "pods"]:
    print(json.dumps({{"items": [{{
        "kind": "Pod",
        "metadata": {{"namespace": "flux-system", "name": "controller"}},
        "status": {{
            "phase": "Pending",
            "conditions": [{{"status": "False", "message": {READABLE_MESSAGE!r}}}],
        }},
    }}]}}))
elif args[:2] == ["get", "{RESOURCE_TYPES}"]:
    print(json.dumps({{"items": [{{
        "kind": "Kustomization",
        "metadata": {{"namespace": "flux-system", "name": "platform"}},
        "status": {{"conditions": [{{
            "type": "Ready",
            "status": "False",
            "reason": "NotReady",
            "message": {READABLE_MESSAGE!r},
        }}]}},
    }}]}}))
elif args[:2] == ["get", "events"]:
    print(json.dumps({{"items": [{{
        "type": "Warning",
        "reason": "FailedScheduling",
        "message": {READABLE_MESSAGE!r},
        "involvedObject": {{
            "kind": "Pod",
            "namespace": "flux-system",
            "name": "controller",
        }},
    }}]}}))
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)

    configurations = [
        {
            "name": "platform",
            "complianceState": "Noncompliant",
            "statuses": [
                {
                    "kind": "Kustomization",
                    "complianceState": "Noncompliant",
                    "statusConditions": [
                        {
                            "type": "Ready",
                            "status": "False",
                            "reason": "NotReady",
                            "message": READABLE_MESSAGE,
                        }
                    ],
                }
            ],
        }
    ]
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "PROXY_PID": str(tmp_path / "proxy.pid"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "CONNECTIVITY": connectivity,
        "MISSING_SITE": str(missing_site).lower(),
        "FLUX_CONFIGURATIONS": json.dumps(configurations),
        "CLUSTER_FACTS": "{}",
        "INSTALLED_EXTENSIONS": "[]",
        "VERSION_RESPONSES": "{}",
        "MODEL_PODS": "[]",
        "MODEL_LOGS": "{}",
        "WORKSPACE_RESPONSE": json.dumps(
            {"tables": [{"rows": [["Table, this cluster", "KubeEvents", "3 records"]]}]}
        ),
    }


def _run(arguments: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["bash", str(COMMAND), *arguments],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )
    log = Path(env["AZ_LOG"])
    if log.exists():
        for line in log.read_text(encoding="utf-8").splitlines():
            args = json.loads(line)
            assert args[:2] in (
                ["extension", "show"],
                ["stack", "group"],
                ["connectedk8s", "show"],
                ["connectedk8s", "proxy"],
                ["k8s-extension", "list"],
                ["k8s-configuration", "flux"],
                ["rest", "--method"],
            ), args
            if args[:2] == ["stack", "group"]:
                assert args[2] == "show", args
            if args[:2] == ["k8s-configuration", "flux"]:
                assert args[2] == "list", args
            if args[0] == "rest":
                assert args[2] in ("get", "post"), args
                if args[2] == "post":
                    assert args[args.index("--url") + 1].startswith(
                        "https://api.loganalytics.io/v1/workspaces/"
                    )
    return result


def _rows(output: str, header: str) -> list[list[str]]:
    lines = output.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(f"| {header} |"))
    rows = []
    for index in range(start + 2, len(lines)):
        line = lines[index]
        if not line.startswith("| ") or (
            index + 1 < len(lines) and lines[index + 1].startswith("| --- |")
        ):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows


def _version_responses(value: str) -> dict[str, dict[str, str]]:
    return {extension: {APIS[0]: value} for extension in EXTENSION_TYPES}


def _calls(env: dict[str, str]) -> list[list[str]]:
    return [
        json.loads(line) for line in Path(env["AZ_LOG"]).read_text(encoding="utf-8").splitlines()
    ]


def _kubectl_calls(env: dict[str, str]) -> list[list[str]]:
    return [
        json.loads(line)
        for line in Path(env["KUBECTL_LOG"]).read_text(encoding="utf-8").splitlines()
    ]


def _model_pod(
    name: str, *, namespace: str = "model-serving", ready: bool = True, restarts: int = 0
) -> dict[str, object]:
    return {
        "metadata": {"namespace": namespace, "name": name},
        "status": {
            "containerStatuses": [
                {"name": "vllm", "ready": ready, "restartCount": restarts},
                {"name": "proxy", "ready": False, "restartCount": 2},
            ]
        },
    }


def _report_model_log(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; "
            'TIER_B_SITE_TEMP_DIR="$TMPDIR"; tier_b_site_report_model_server_log',
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )


def test_model_log_report_limits_reads_and_falls_back_only_on_failure(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["MODEL_PODS"] = json.dumps(
        [
            _model_pod("restarted", restarts=1),
            _model_pod("not-ready", ready=False),
            _model_pod("healthy"),
            _model_pod("other-namespace", namespace="other", ready=False),
            _model_pod("-invalid", ready=False),
            {
                "metadata": {"namespace": "model-serving", "name": "proxy-only"},
                "status": {"containerStatuses": [{"name": "proxy", "ready": False}]},
            },
        ]
    )
    env["MODEL_LOGS"] = json.dumps(
        {
            "restarted": {"previous": "error previous", "current": "must not read"},
            "not-ready": {"current": "error current"},
        }
    )

    result = _report_model_log(env)

    assert result.returncode == 0, result.stderr
    assert "| Model server log of model-serving/restarted (masked) |" in result.stdout
    assert "| Model server log of model-serving/not-ready (masked) |" in result.stdout
    assert "| error previous |" in result.stdout
    assert "| error current |" in result.stdout
    assert "must not read" not in result.stdout
    assert _kubectl_calls(env) == [
        ["-n", "model-serving", "get", "pods", "-o", "json", "--request-timeout=60s"],
        [
            "-n",
            "model-serving",
            "logs",
            "restarted",
            "-c",
            "vllm",
            "--previous",
            "--tail=2000",
            "--request-timeout=60s",
        ],
        [
            "-n",
            "model-serving",
            "logs",
            "not-ready",
            "-c",
            "vllm",
            "--previous",
            "--tail=2000",
            "--request-timeout=60s",
        ],
        [
            "-n",
            "model-serving",
            "logs",
            "not-ready",
            "-c",
            "vllm",
            "--tail=2000",
            "--request-timeout=60s",
        ],
    ]


def test_model_log_report_prints_nothing_when_no_pod_qualifies(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["MODEL_PODS"] = json.dumps([_model_pod("healthy")])

    result = _report_model_log(env)

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert _kubectl_calls(env) == [
        ["-n", "model-serving", "get", "pods", "-o", "json", "--request-timeout=60s"]
    ]


def test_diagnostics_reports_model_log_after_cluster_state(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["MODEL_PODS"] = json.dumps([_model_pod("reasoning", restarts=1)])
    env["MODEL_LOGS"] = json.dumps({"reasoning": {"previous": "error worker stopped"}})

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.index("| Warning event (UTC) |") < result.stdout.index(
        "| Model server log of model-serving/reasoning (masked) |"
    )
    calls = _kubectl_calls(env)
    events = next(index for index, call in enumerate(calls) if call[:2] == ["get", "events"])
    assert calls[events + 1 :] == [
        ["-n", "model-serving", "get", "pods", "-o", "json", "--request-timeout=60s"],
        [
            "-n",
            "model-serving",
            "logs",
            "reasoning",
            "-c",
            "vllm",
            "--previous",
            "--tail=2000",
            "--request-timeout=60s",
        ],
    ]


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "Usage: /azure tier-b-site-diagnostics <run>"),
        ([RUN, "extra"], "Usage: /azure tier-b-site-diagnostics <run>"),
        (["R1A2B3C"], "Invalid run ID"),
        (["r1a2b3"], "Invalid run ID"),
    ],
)
def test_rejects_invalid_arguments_before_azure(
    tmp_path: Path, arguments: list[str], message: str
) -> None:
    env = _environment(tmp_path)
    result = _run(arguments, env)

    assert result.returncode != 0
    assert message in result.stdout
    assert not Path(env["AZ_LOG"]).exists()


def test_reports_a_missing_site(tmp_path: Path) -> None:
    env = _environment(tmp_path, missing_site=True)

    result = _run([RUN], env)

    assert result.returncode != 0
    assert "The Tier B site does not exist." in result.stdout
    assert not Path(env["PROXY_PID"]).exists()
    assert not Path(env["KUBECTL_LOG"]).exists()


def test_disconnected_cluster_skips_workload_diagnostics(tmp_path: Path) -> None:
    env = _environment(tmp_path, connectivity="Offline")

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "Stack state: succeeded" in result.stdout
    assert "| Flux configuration |" in result.stdout
    assert _rows(result.stdout, "Workspace, last two hours") == [
        ["Table, this cluster", "KubeEvents", "3 records"]
    ]
    assert result.stdout.index("| Flux configuration |") < result.stdout.index(
        "| Workspace, last two hours |"
    )
    assert "/subscriptions/test/resourceGroups/site/providers/cluster" not in result.stdout
    assert "The connected cluster is not Connected; its workloads cannot be read." in result.stdout
    assert not Path(env["PROXY_PID"]).exists()
    assert not Path(env["KUBECTL_LOG"]).exists()


def test_connected_cluster_reports_tables_and_cleans_up_proxy(tmp_path: Path) -> None:
    env = _environment(tmp_path)

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "| Flux configuration |" in result.stdout
    assert "| Pod not ready |" in result.stdout
    assert "| Flux object not ready |" in result.stdout
    assert "| Warning event (UTC) |" in result.stdout
    assert "Kustomization flux-system/platform" in result.stdout
    assert "flux-system/controller" in result.stdout
    assert STAGED_DATA not in result.stdout + result.stderr
    assert "<data>" in result.stdout
    assert "Controller could not mount the staged credential:" in result.stdout
    assert "NotReady" in result.stdout
    assert "FailedScheduling" in result.stdout

    pid = int(Path(env["PROXY_PID"]).read_text(encoding="utf-8"))
    process = subprocess.run(
        ["ps", "-p", str(pid), "-o", "stat="],
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )
    assert not process.stdout.strip()
    assert not list(tmp_path.glob("tmp.*"))


def test_cluster_facts_and_installed_extensions_are_sanitised(tmp_path: Path) -> None:
    env = _environment(tmp_path, connectivity="Offline")
    cluster_fields = (
        "kind",
        "distribution",
        "distributionVersion",
        "infrastructure",
        "kubernetesVersion",
        "agentVersion",
    )
    extension_fields = ("name", "extensionType", "version", "provisioningState")

    def raw(field: str) -> str:
        return f"{field}\tline\rnext\npipe|tick`" + "x" * 70

    def expected(field: str) -> str:
        return re.sub(r"[\t\r\n|`]", " ", raw(field))[:60]

    env["CLUSTER_FACTS"] = json.dumps({field: raw(field) for field in cluster_fields})
    env["INSTALLED_EXTENSIONS"] = json.dumps(
        [
            {field: raw(field) for field in extension_fields},
            {"name": "minimal"},
        ]
    )

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert _rows(result.stdout, "Cluster kind") == [[expected(field) for field in cluster_fields]]
    assert _rows(result.stdout, "Extension") == [
        [expected(field) for field in extension_fields],
        ["minimal", "-", "-", "-"],
    ]
    calls = _calls(env)
    facts = next(args for args in calls if args[:2] == ["connectedk8s", "show"])
    installed = next(args for args in calls if args[:2] == ["k8s-extension", "list"])
    assert facts[facts.index("--name") + 1] == "aks-tb1a2b3c"
    assert installed[installed.index("--cluster-name") + 1] == "aks-tb1a2b3c"
    assert installed[installed.index("--cluster-type") + 1] == "connectedClusters"
    for args in (facts, installed):
        assert args[args.index("--resource-group") + 1] == "rg-test"


@pytest.mark.parametrize("wrapped", [False, True])
def test_offered_versions_are_numeric_newest_six_with_compact_capped_json(
    tmp_path: Path, wrapped: bool
) -> None:
    env = _environment(tmp_path, connectivity="Offline")
    unsupported = ["1.2", {"reason": "pipe|tick`", "detail": "x" * 230}]
    versions = [
        {"name": version, "properties": {"unsupportedKubernetesVersions": unsupported}}
        for version in ("2.9", "1.2", "2.10", "1.10", "10.0", "2.1", "1.9", "2.0")
    ]
    versions[3]["name"] = "ignored"
    versions[3]["properties"]["version"] = "1.10"
    versions.extend(
        [
            {"name": "100.0-preview"},
            {"name": "ignored", "properties": {"version": "2.10"}},
        ]
    )
    response = {"value": versions} if wrapped else versions
    env["VERSION_RESPONSES"] = json.dumps(_version_responses(json.dumps(response)))

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    expected_json = re.sub(r"[\t\r\n|`]", " ", json.dumps(unsupported, separators=(",", ":")))[:200]
    assert len(expected_json) == 200
    expected_versions = ["1.10", "2.0", "2.1", "2.9", "2.10", "10.0"]
    assert _rows(result.stdout, "Extension type") == [
        [extension, version, expected_json]
        for extension in EXTENSION_TYPES
        for version in expected_versions
    ]
    rest_calls = [args for args in _calls(env) if args[:3] == ["rest", "--method", "get"]]
    assert len(rest_calls) == len(EXTENSION_TYPES)
    for extension, args in zip(EXTENSION_TYPES, rest_calls, strict=True):
        url = args[args.index("--url") + 1]
        assert url == (
            "/subscriptions/{subscriptionId}/resourceGroups/rg-test/providers/"
            "Microsoft.Kubernetes/connectedClusters/aks-tb1a2b3c/providers/"
            f"Microsoft.KubernetesConfiguration/extensionTypes/{extension}/versions"
            "?api-version=2024-11-01-preview&releaseTrain=stable"
        )


def test_old_version_shape_uses_stable_train_only(tmp_path: Path) -> None:
    env = _environment(tmp_path, connectivity="Offline")
    response = {
        "versions": [
            {"releaseTrain": "STABLE", "versions": ["1.9", "1.10", "bad"]},
            {"releaseTrain": "preview", "versions": ["99.0"]},
        ]
    }
    responses = _version_responses('{"value":[{"properties":{"version":"2.0"}}]}')
    responses[EXTENSION_TYPES[1]] = {APIS[0]: json.dumps(response)}
    env["VERSION_RESPONSES"] = json.dumps(responses)

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert _rows(result.stdout, "Extension type") == [
        [extension, version, "-"]
        for extension in EXTENSION_TYPES
        for version in (("1.9", "1.10") if extension == EXTENSION_TYPES[1] else ("2.0",))
    ]


@pytest.mark.parametrize(
    ("bad_responses", "expected", "expected_apis"),
    [
        ({APIS[0]: '{"value":[]}'}, "none listed", [APIS[0]]),
        ({}, "not listed", list(APIS)),
        ({APIS[0]: "not json"}, "unreadable", [APIS[0]]),
        ({APIS[1]: '{"value":[]}'}, "none listed", list(APIS)),
        ({APIS[1]: '[{"name":"1.8"}]'}, "1.8", list(APIS)),
    ],
)
def test_failed_or_empty_listing_is_isolated(
    tmp_path: Path, bad_responses: dict[str, str], expected: str, expected_apis: list[str]
) -> None:
    env = _environment(tmp_path, connectivity="Offline")
    responses = _version_responses('[{"name":"1.10"}]')
    responses[EXTENSION_TYPES[1]] = bad_responses
    env["VERSION_RESPONSES"] = json.dumps(responses)

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert _rows(result.stdout, "Extension type") == [
        [extension, expected if extension == EXTENSION_TYPES[1] else "1.10", "-"]
        for extension in EXTENSION_TYPES
    ]
    bad_calls = [
        args[args.index("--url") + 1]
        for args in _calls(env)
        if args[0] == "rest" and f"/extensionTypes/{EXTENSION_TYPES[1]}/" in args[-1]
    ]
    assert [url.split("api-version=")[1].split("&")[0] for url in bad_calls] == expected_apis
