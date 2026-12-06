"""Offline tests for the Tier A sample committer deployment."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess  # noqa: S404
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
TIER_A = ROOT / "deploy/overlays/cloud/tier-a-tests"
LOCAL_DATA = ROOT / "deploy/overlays/cloud/local-data"
SCRIPT = ROOT / "scripts/tier-a/sample_commit.sh"


def _quoted(name: str) -> str:
    """Return a site value written between two ``SITE_QUOTE`` variables."""
    return "${SITE_QUOTE}${" + name + "}${SITE_QUOTE}"


def _render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    output = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [document for document in yaml.safe_load_all(output) if document]


@pytest.fixture(scope="module")
def rendered() -> dict[str, list[dict[str, Any]]]:
    kustomize = require_tool("kustomize")
    return {
        "tier-a-tests": _render(kustomize, TIER_A),
        "local-data": _render(kustomize, LOCAL_DATA),
        "local-data-external": _render(
            kustomize, ROOT / "deploy/overlays/cloud/local-data-external"
        ),
    }


def _cronjob(resources: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [
        item for item in resources if item["kind"] == "CronJob" and item["metadata"]["name"] == name
    ]
    assert len(matches) == 1
    return matches[0]


def _security(pod: dict[str, Any]) -> None:
    assert pod["automountServiceAccountToken"] is False
    assert pod["enableServiceLinks"] is False
    assert {"name": "registry-pull"} in pod["imagePullSecrets"]
    assert not any("hostPath" in volume for volume in pod["volumes"])
    context = pod["securityContext"]
    assert context["runAsNonRoot"] and context["runAsUser"] == context["runAsGroup"] == 10001
    assert context["seccompProfile"] == {"type": "RuntimeDefault"}
    for container in pod.get("initContainers", []) + pod["containers"]:
        security = container["securityContext"]
        assert security["allowPrivilegeEscalation"] is False
        assert security["readOnlyRootFilesystem"] is True
        assert security["capabilities"]["drop"] == ["ALL"]
        assert not security.get("privileged", False)
        assert set(container["resources"]) == {"requests", "limits"}


def _quantities(value: str) -> float:
    if value.endswith("m"):
        return int(value[:-1]) / 1000
    if value.endswith("Gi"):
        return int(value[:-2]) * 1024
    if value.endswith("Mi"):
        return float(value[:-2])
    return float(value)


def test_tier_a_sample_commit_cronjob_security_environment_and_image(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    resources = rendered["tier-a-tests"]
    job = _cronjob(resources, "sample-commit")
    assert job["spec"]["suspend"] is True
    job_spec = job["spec"]["jobTemplate"]["spec"]
    assert job_spec["backoffLimit"] == 0
    assert job_spec["activeDeadlineSeconds"] == 300
    assert job_spec["ttlSecondsAfterFinished"] == 3600
    pod = job_spec["template"]["spec"]
    _security(pod)
    assert pod["serviceAccountName"] == "tier-a-tests"
    containers = pod["initContainers"] + pod["containers"]
    assert {container["image"] for container in containers} == {"${SITE_REGISTRY}/tier-a-tests"}
    main = pod["containers"][0]
    assert main["command"] == ["python", "-m", "tier_a.sample_commit"]
    environment = {entry["name"]: entry.get("value") for entry in main["env"]}
    assert environment["DEPLOYMENT_ENVIRONMENT"] == "tier-a"
    assert environment["SAMPLE_COMMIT_SERVER"] == "${SITE_SQL_ENDPOINT}"
    assert environment["SAMPLE_COMMIT_LOGIN"] == "tier-a-committer"
    assert environment["SAMPLE_COMMIT_PASSWORD_FILE"] == (
        "/var/run/secrets/sample-committer/password"  # noqa: S105
    )
    assert environment["SAMPLE_COMMIT_TOKEN_FILE"] == (
        "/var/run/secrets/tokens/committer/token"  # noqa: S105
    )
    assert environment["TIER_A_CA_FILE"] == "/var/run/decision-trust/ca.crt"
    assert not any(
        "serviceAccountToken" in str(volume) or "azure" in str(volume).lower()
        for volume in pod["volumes"]
    )
    assert any(
        "emptyDir" in volume and volume["name"] == "committer-token" for volume in pod["volumes"]
    )
    # The SQL Server certificate is issued by the local CA. Its secret exists only in the
    # namespace of the server, so the trust bundle takes the same CA from the certificate of
    # this namespace.
    trust = next(
        container for container in pod["initContainers"] if container["name"] == "trust-bundle"
    )
    assert "/var/run/local-ca/ca.crt" in trust["command"][-1]
    mounts = {mount["name"]: mount for mount in trust["volumeMounts"]}
    assert mounts["local-ca"]["mountPath"] == "/var/run/local-ca"
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["local-ca"]["secret"]["secretName"] == "tier-a-tests-ca"
    certificate = next(
        item
        for item in resources
        if item["kind"] == "Certificate" and item["spec"]["secretName"] == "tier-a-tests-ca"
    )
    assert certificate["spec"]["issuerRef"] == {"name": "local-ca", "kind": "ClusterIssuer"}


def test_tier_a_test_jobs_mount_only_secrets_of_their_namespace(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    # The secrets of the namespace are the certificates of the release and the secrets that the
    # node tools create for a run. A secret volume that names any other secret keeps its pod
    # from starting until the job reaches its deadline.
    assert "replace_secret tier-a-tests" in SCRIPT.read_text(encoding="utf-8")
    keys = (ROOT / "scripts/tier-a/user_token_keys.sh").read_text(encoding="utf-8")
    assert "-n tier-a-tests create secret generic tier-a-user-token-signing" in keys
    available = {"tier-a-sample-committer", "tier-a-user-token-signing"}
    templates: list[tuple[str, dict[str, Any]]] = []
    for item in rendered["tier-a-tests"]:
        if item["kind"] == "Certificate":
            available.add(item["spec"]["secretName"])
        elif item["kind"] == "CronJob":
            template = item["spec"]["jobTemplate"]["spec"]["template"]
            templates.append((item["metadata"]["name"], template))
        elif item["kind"] == "Job":
            templates.append((item["metadata"]["name"], item["spec"]["template"]))
    assert len(templates) >= 5
    for name, template in templates:
        for volume in template["spec"].get("volumes", []):
            if "secret" in volume:
                assert volume["secret"]["secretName"] in available, (name, volume["name"])


def test_committer_provisioning_is_single_unit_and_fits_local_data_quota(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    resources = rendered["local-data"]
    job = _cronjob(resources, "tier-a-committer-provisioning")
    assert job["spec"]["suspend"] is True
    job_spec = job["spec"]["jobTemplate"]["spec"]
    assert job_spec["backoffLimit"] == 0
    assert job_spec["activeDeadlineSeconds"] == 600
    pod = job_spec["template"]["spec"]
    _security(pod)
    assert pod["serviceAccountName"] == "provisioning"
    assert pod["nodeSelector"] == {
        "${SITE_NODE_POOL_LABELS_SYSTEM_KEY}": _quoted("SITE_NODE_POOL_LABELS_SYSTEM_VALUE")
    }
    assert {container["image"] for container in pod["initContainers"] + pod["containers"]} == {
        "${SITE_REGISTRY}/decision-service"
    }

    specification = next(
        item
        for item in resources
        if item["kind"] == "ConfigMap" and "tier-a-committer.json" in item["data"]
    )
    document = json.loads(specification["data"]["tier-a-committer.json"])
    assert document["zone"] == "local"
    assert document["database"] == "critical_path"
    assert document["createDatabase"] is False
    assert "commitInterfaces" not in document
    assert [unit["unit"] for unit in document["units"]] == ["sample-committer"]
    assert document["units"][0]["writesAudit"] is False
    assert document["units"][0]["principal"]["login"] == "tier-a-committer"
    assert document["units"][0]["principal"]["passwordFile"] == (
        "/var/run/secrets/committer/password"
    )
    assert not any(item["kind"] == "Secret" for item in resources)

    quota = next(
        item["spec"]["hard"]
        for item in yaml.safe_load_all(
            (ROOT / "deploy/platform/sites/cloud/infrastructure/quotas.yaml").read_text()
        )
        if item["metadata"]["namespace"] == "local-data"
    )
    sql = next(
        item["spec"]["template"]["spec"]["containers"][0]
        for item in resources
        if item["kind"] == "StatefulSet"
    )
    for resource, quota_key in (
        ("requests", "cpu"),
        ("requests", "memory"),
        ("limits", "memory"),
    ):
        request = max(
            _quantities(container["resources"][resource][quota_key])
            for container in pod["initContainers"] + pod["containers"]
        )
        total = _quantities(sql["resources"][resource][quota_key]) + request
        assert total <= _quantities(quota[f"{resource}.{quota_key}"])


def test_external_local_data_includes_test_committer_provisioning(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    resources = rendered["local-data-external"]
    job = _cronjob(resources, "tier-a-committer-provisioning")
    assert job["metadata"]["namespace"] == "local-data"
    assert job["spec"]["suspend"] is True
    pod = job["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    _security(pod)
    assert {container["image"] for container in pod["initContainers"] + pod["containers"]} == {
        "${SITE_REGISTRY}/decision-service"
    }
    main = next(
        container for container in pod["containers"] if container["name"] == "provision-committer"
    )
    environment = {entry["name"]: entry for entry in main["env"]}
    assert environment["PROVISIONING_ADMIN_CONNECTION_STRING"]["valueFrom"]["secretKeyRef"] == {
        "name": "sql-admin",
        "key": "connection-string",
    }
    assert environment["SSL_CERT_FILE"]["value"] == "/var/run/trust/ca-bundle.pem"
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["sql-tls"]["secret"]["secretName"] == "sql-tls"
    assert volumes["committer-password"]["secret"]["secretName"] == "tier-a-sample-committer"
    specification = next(
        item
        for item in resources
        if item["kind"] == "ConfigMap"
        and item["metadata"]["name"] == "tier-a-committer-provisioning-spec"
    )
    document = json.loads(specification["data"]["tier-a-committer.json"])
    assert document["units"][0]["principal"]["login"] == "tier-a-committer"
    assert document["units"][0]["principal"]["passwordFile"] == (
        "/var/run/secrets/committer/password"
    )


def test_azure_local_test_admits_committer_provisioning() -> None:
    policy_path = ROOT / "deploy/platform/sites/azure-local-test/policies"
    if not policy_path.is_dir():
        pytest.skip("The Azure Local test layout is supplied by its platform change.")
    kustomize = require_tool("kustomize")
    policies = _render(kustomize, policy_path)
    policy = next(
        item
        for item in policies
        if item["kind"] == "NetworkPolicy"
        and item["metadata"]
        == {"name": "allow-committer-provisioning-egress", "namespace": "local-data"}
    )
    cronjob = _cronjob(
        _render(kustomize, ROOT / "deploy/overlays/cloud/local-data-external"),
        "tier-a-committer-provisioning",
    )
    labels = cronjob["spec"]["jobTemplate"]["spec"]["template"]["metadata"]["labels"]
    selector = {"app.kubernetes.io/name": "tier-a-committer-provisioning"}
    assert labels["app.kubernetes.io/name"] == selector["app.kubernetes.io/name"]
    assert policy["spec"]["podSelector"]["matchLabels"] == selector
    assert policy["spec"]["policyTypes"] == ["Egress"]
    assert policy["spec"]["egress"] == [
        {
            "to": [{"ipBlock": {"cidr": "${SITE_SQL_SERVER_PREFIX}"}}],
            "ports": [{"protocol": "TCP", "port": 1433}],
        }
    ]


def test_only_test_overlays_contain_committer_resources(
    rendered: dict[str, list[dict[str, Any]]],
) -> None:
    for resources in rendered.values():
        assert not any(item["kind"] == "Secret" for item in resources)

    contract = (ROOT / "infra/local-zone/contract.bicep").read_text(encoding="utf-8")
    allowed = set(re.findall(r"^\s+(SITE_[A-Z_]+):", contract, re.MULTILINE))
    for overlay in (TIER_A, LOCAL_DATA):
        contents = "\n".join(
            path.read_text(encoding="utf-8")
            for path in overlay.glob("*.yaml")
            if path.name in {"sample-commit.yaml", "committer-provisioning.yaml"}
        )
        assert set(re.findall(r"\$\{([^}]+)}", contents)) <= allowed

    for location in (
        ROOT / "deploy/base",
        ROOT / "deploy/overlays/production",
        ROOT / "deploy/overlays/pre-production",
    ):
        assert not any(
            "sample-commit" in path.read_text(encoding="utf-8")
            or "sample-committer" in path.read_text(encoding="utf-8")
            for path in location.rglob("*")
            if path.is_file()
        )


def _fake_k3s(directory: Path) -> tuple[Path, Path, Path]:
    binary_directory = directory / "bin"
    binary_directory.mkdir()
    log = directory / "k3s.log"
    capture = directory / "created-job.json"
    executable = binary_directory / "k3s"
    executable.write_text(
        """#!/usr/bin/env bash
set -euo pipefail
printf 'HOME=%s\\n' "$HOME" >>"$K3S_LOG"
printf '%s\\n' "$*" >>"$K3S_LOG"
case "$*" in
  *"get cronjob sample-commit"*)
    cat <<'JSON'
{"spec":{"jobTemplate":{"spec":{"backoffLimit":0,"template":{"metadata":{"labels":{}},"spec":{"containers":[{"name":"sample-commit","command":["python","-m","tier_a.sample_commit"],"env":[{"name":"SAMPLE_COMMIT_RUN","value":""},{"name":"SAMPLE_COMMIT_DECISION_ID","value":""},{"name":"SAMPLE_COMMIT_HANDOFF_ID","value":""}]}]}}}}}}
JSON
    ;;
  *"get cronjob tier-a-committer-provisioning"*)
    printf '%s\\n' '{"spec":{"jobTemplate":{"spec":{"template":{"metadata":{},"spec":{}}}}}}'
    ;;
  *"get pods"*" -o json")
    cat "${K3S_PODS_FILE:-/nonexistent}" 2>/dev/null || printf '%s\\n' '{"items":[]}'
    ;;
  *"get pods"*)
    printf '%s' fake-pod
    ;;
  *"get events"*)
    cat "${K3S_EVENTS_FILE:-/nonexistent}" 2>/dev/null || printf '%s\\n' '{"items":[]}'
    ;;
  *"apply -f -"*)
    cat >/dev/null
    ;;
  *"get job "*)
    if [ "${K3S_FAIL_WAIT:-0}" = 1 ]; then
      printf '%s\\n' '{"status":{"failed":1}}'
    else
      printf '%s\\n' '{"status":{"succeeded":1}}'
    fi
    ;;
  *"logs fake-pod"*)
    printf '%s\\n' '{"run":"t1a2b3c","step":"sample-commit","outcome":"prepared","code":null}'
    ;;
  *"create secret generic"*)
    printf '%s\\n' 'apiVersion: v1' 'kind: Secret' 'metadata:' '  name: tier-a-sample-committer'
    ;;
  *"create -f"*)
    for argument in "$@"; do
      case "$argument" in
        *.json) cp "$argument" "$K3S_CAPTURE" ;;
      esac
    done
    ;;
esac
"""
    )
    executable.chmod(0o755)
    kubectl = binary_directory / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\nexec k3s kubectl "$@"\n', encoding="utf-8")
    kubectl.chmod(0o755)
    return binary_directory, log, capture


def _run_script(
    directory: Path,
    binary_directory: Path,
    log: Path,
    capture: Path,
    *arguments: str,
    fail_wait: bool = False,
    pod_files: tuple[Path, Path] | None = None,
) -> subprocess.CompletedProcess[str]:
    kubeconfig = directory / "runner.kubeconfig"
    kubeconfig.write_text("test\n", encoding="utf-8")
    environment = {
        **os.environ,
        "PATH": f"{binary_directory}:{os.environ['PATH']}",
        "K3S_LOG": str(log),
        "K3S_CAPTURE": str(capture),
        "K3S_FAIL_WAIT": "1" if fail_wait else "0",
        "TMPDIR": str(directory),
        "HOME": str(directory / "runner-home"),
        "CP_KUBECONFIG": str(kubeconfig),
        "CP_WORK_DIR": str(directory / "work"),
    }
    if pod_files is not None:
        environment["K3S_PODS_FILE"] = str(pod_files[0])
        environment["K3S_EVENTS_FILE"] = str(pod_files[1])
    return subprocess.run(  # noqa: S603, S607
        ["bash", str(SCRIPT), *arguments],  # noqa: S607
        check=False,
        capture_output=True,
        text=True,
        env=environment,
        cwd=directory,
    )


@pytest.mark.parametrize(
    "arguments",
    [
        ("commit", "wrong"),
        ("prepare", "bad-run"),
        ("commit", "t1a2b3c", "bad-decision", "ho-0123456789ABCDEFGHJKMNPQRS"),
    ],
)
def test_sample_commit_script_rejects_bad_arguments_before_k3s(
    arguments: tuple[str, ...],
) -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        result = _run_script(directory, binary_directory, log, capture, *arguments)
        assert result.returncode != 0
        assert len(result.stdout.splitlines()) == 1
        assert json.loads(result.stdout)["job"] == "failed"
        assert not log.exists()
        assert not any(path.is_dir() for path in directory.iterdir() if path.name != "bin")


@pytest.mark.parametrize(
    ("action", "decision_id", "handoff_id"),
    [
        ("prepare", "", ""),
        ("commit", "dec-0123456789ABCDEFGHJKMNPQRS", "ho-0123456789ABCDEFGHJKMNPQRS"),
    ],
)
def test_sample_commit_script_renders_job_arguments_and_collects_result(
    action: str, decision_id: str, handoff_id: str
) -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        arguments = [action, "t1a2b3c"]
        if action == "commit":
            arguments.extend((decision_id, handoff_id))
        result = _run_script(directory, binary_directory, log, capture, *arguments)
        assert result.returncode == 0
        output = json.loads(result.stdout)
        assert output["job"] == "complete"
        assert output["result"]["step"] == "sample-commit"
        assert len(result.stdout.splitlines()) == 1

        job = json.loads(capture.read_text(encoding="utf-8"))
        assert job["metadata"]["name"] == f"sample-commit-t1a2b3c-{action}"
        assert job["spec"]["template"]["spec"]["containers"][0]["args"] == [action]
        environment = {
            entry["name"]: entry["value"]
            for entry in job["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        assert environment["SAMPLE_COMMIT_RUN"] == "t1a2b3c"
        assert environment["SAMPLE_COMMIT_DECISION_ID"] == decision_id
        assert environment["SAMPLE_COMMIT_HANDOFF_ID"] == handoff_id
        assert "create -f" in log.read_text(encoding="utf-8")
        assert f"HOME={directory / 'runner-home'}" in log.read_text(encoding="utf-8")


def test_sample_commit_script_login_replaces_and_cleans_secrets() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        result = _run_script(directory, binary_directory, log, capture, "login", "t1a2b3c")
        assert result.returncode == 0
        assert json.loads(result.stdout)["job"] == "complete"
        calls = log.read_text(encoding="utf-8")
        assert calls.count("create secret generic tier-a-sample-committer") == 2
        assert calls.count("critical-path/test-only=true") == 2
        assert "get job tier-a-committer-provisioning-t1a2b3c -o json" in calls
        assert "delete secret tier-a-sample-committer" in calls
        assert "password" not in result.stdout.lower()


def test_sample_commit_script_remove_deletes_run_resources() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        result = _run_script(directory, binary_directory, log, capture, "remove", "t1a2b3c")
        assert result.returncode == 0
        assert json.loads(result.stdout)["job"] == "removed"
        calls = log.read_text(encoding="utf-8")
        assert "delete secret tier-a-sample-committer" in calls
        assert "tier-a-committer-provisioning-t1a2b3c" in calls
        assert "sample-commit-t1a2b3c-prepare" in calls
        assert "sample-commit-t1a2b3c-commit" in calls


def test_sample_commit_script_cleans_a_failed_job() -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        result = _run_script(
            directory,
            binary_directory,
            log,
            capture,
            "prepare",
            "t1a2b3c",
            fail_wait=True,
        )
        assert result.returncode != 0
        output = json.loads(result.stdout)
        assert output["job"] == "failed"
        assert output["result"]["outcome"] == "prepared"
        calls = log.read_text(encoding="utf-8")
        assert "get job sample-commit-t1a2b3c-prepare -o json" in calls
        assert "delete job sample-commit-t1a2b3c-prepare" in calls
        assert (directory / "work").is_dir()
        assert (directory / "work").stat().st_mode & 0o777 == 0o700
        assert not list((directory / "work").iterdir())


def test_sample_commit_script_reports_the_pod_state_of_a_failed_job() -> None:
    pod_name = "sample-commit-t1a2b3c-prepare-x1"
    completed = {"terminated": {"reason": "Completed", "exitCode": 0}}
    initializing = {"waiting": {"reason": "PodInitializing", "message": "secret-canary"}}
    pod = {
        "metadata": {"name": pod_name, "creationTimestamp": "2026-12-06T10:00:00Z"},
        "status": {
            "phase": "Pending",
            "initContainerStatuses": [
                {"name": "committer-token", "state": completed},
                {"name": "trust-bundle", "state": initializing},
            ],
            "containerStatuses": [{"name": "sample-commit", "state": initializing}],
        },
    }
    events = [
        {"type": "Warning", "reason": "FailedMount", "involvedObject": {"name": pod_name}},
        {"type": "Warning", "reason": "BackOff", "involvedObject": {"name": "other-pod"}},
        {"type": "Normal", "reason": "Scheduled", "involvedObject": {"name": pod_name}},
        {
            "type": "Warning",
            "reason": "DeadlineExceeded",
            "message": "secret-canary",
            "involvedObject": {"name": "sample-commit-t1a2b3c-prepare"},
        },
    ]
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        binary_directory, log, capture = _fake_k3s(directory)
        pods_file = directory / "pods.json"
        pods_file.write_text(json.dumps({"items": [pod]}), encoding="utf-8")
        events_file = directory / "events.json"
        events_file.write_text(json.dumps({"items": events}), encoding="utf-8")
        result = _run_script(
            directory,
            binary_directory,
            log,
            capture,
            "prepare",
            "t1a2b3c",
            fail_wait=True,
            pod_files=(pods_file, events_file),
        )
        assert result.returncode != 0
        output = json.loads(result.stdout)
        assert output["job"] == "failed"
        assert output["pod"] == (
            "Pending committer-token:terminated:Completed:0 trust-bundle:waiting:PodInitializing "
            "sample-commit:waiting:PodInitializing events:DeadlineExceeded:FailedMount"
        )
        assert "secret-canary" not in result.stdout
        assert not list((directory / "work").iterdir())

        no_pod = _run_script(
            directory, binary_directory, log, capture, "prepare", "t1a2b3c", fail_wait=True
        )
        assert json.loads(no_pod.stdout)["pod"] == "no-pod"


def test_failed_login_reports_the_provisioning_diagnostic_only() -> None:
    source = (ROOT / "scripts/tier-a/sample_commit.sh").read_text(encoding="utf-8")
    function = source.split("provisioning_result() {", 1)[1].split("\n}\n", 1)[0]
    script = f"""
cp_kubectl() {{
  printf '%s\\n' 'connection secret-canary text'
  printf '%s\\n' 'refused:principal-role step=role error=ProgrammingError sql=15151'
}}
provisioning_result() {{
{function}
}}
provisioning_result local-data tier-a-committer-provisioning-t1a2b3c
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=30
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "outcome": "failed",
        "code": "refused:principal-role",
        "step": "role",
        "error": "ProgrammingError",
        "sql": "15151",
    }
    assert "secret-canary" not in result.stdout
    assert 'runner_line="$(provisioning_result local-data "$job_name")"' in source
    assert 'pod_state="$(job_pod_state local-data "$job_name")"' in source
