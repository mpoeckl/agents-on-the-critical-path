"""Tests for the node diagnostics of a failed site deployment."""

# ruff: noqa: S603, S607

from __future__ import annotations

import base64
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"


def test_node_diagnostic_response_is_masked() -> None:
    script = r"""
source "$1"
site_nodes_running() { :; }
cp_vm_run_command() {
  jq -cn '{value:[{message:"[stdout]\nerror from 10.42.0.9 user@example.test\n[stderr]"}]}'
}
site_node_diagnostics vm-test
"""
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "error from <ip> <email>" in result.stdout
    assert "10.42.0.9" not in result.stdout
    assert "user@example.test" not in result.stdout


def test_failure_report_accepts_only_fixed_first_boot_markers() -> None:
    script = r"""
source "$1"
cp_stack_state() { echo succeeded; }
site_cluster_name() { echo cluster; }
site_node_name() { echo node; }
site_node_power_states() { :; }
site_monitoring_state() { :; }
az() {
  case "$1 $2" in
    "connectedk8s show") echo Offline ;;
    "k8s-configuration flux") echo '[]' ;;
    "vm boot-diagnostics")
      printf 'first-boot: arc started\nfirst-boot: arc retry 12\n'
      printf 'first-boot: gpu-driver gpus=2\nfirst-boot: resolve-registry private\n'
      printf 'first-boot: token user@example.test\n' ;;
  esac
}
SITE_BOOT_REPORTED=true
SITE_STACK=stack
RG_SITE=group
site_report_state
"""
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "first-boot: arc started" in result.stdout
    assert "first-boot: arc retry 12" in result.stdout
    assert "first-boot: gpu-driver gpus=2" in result.stdout
    assert "first-boot: resolve-registry private" in result.stdout
    assert "user@example.test" not in result.stdout


FAKE_K3S = r"""#!/usr/bin/env bash
args="$*"
if [ -n "${FAKE_WORKLOADS_DIR:-}" ] && [[ "$args" == *" -A -o json" ]]; then
  set -- $args
  cat "$FAKE_WORKLOADS_DIR/$3.json" 2>/dev/null || exit 1
  exit
fi
case "$args" in
  *"get namespaces"*)
    printf '%s' "${FAKE_NAMESPACES:-}" ;;
  *"get ocirepositories.source.toolkit.fluxcd.io -A -o json"*)
    cat "${FAKE_FLUX_DIR:-/nonexistent}/ocirepositories.json" 2>/dev/null || exit 1 ;;
  *"get helmreleases.helm.toolkit.fluxcd.io -A -o json"*)
    cat "${FAKE_FLUX_DIR:-/nonexistent}/helmreleases.json" 2>/dev/null || exit 1 ;;
  *"get kustomizations.kustomize.toolkit.fluxcd.io -A -o json"*)
    cat "${FAKE_FLUX_DIR:-/nonexistent}/kustomizations.json" 2>/dev/null || exit 1 ;;
  *"get events -A -o json"*)
    cat "${FAKE_FLUX_DIR:-/nonexistent}/events.json" 2>/dev/null || exit 1 ;;
  *"get deployment source-controller -n flux-system -o json"*)
    cat "${FAKE_FLUX_DIR:-/nonexistent}/source-controller.json" 2>/dev/null || exit 1 ;;
  *"get secret "*" -o json"*)
    set -- $args
    cat "${FAKE_FLUX_DIR:-/nonexistent}/secret-$6-$4.json" 2>/dev/null || exit 1 ;;
  *"get pods -n decision-service -o go-template"*)
    printf 'decision-service-7c9f8d6b5d-x2k4p decision-service false 2\n'
    printf 'ledger-verification-29412345-q7k2m ledger-verification false 0 Job\n' ;;
  *"get pods -n model-serving -l job-name=model-fetch "*)
    printf 'model-fetch-a1b2c Failed\nmodel-fetch-x2k4p Running\n' ;;
  *"get pods -n local-data -l job-name=provision-local "*)
    printf 'provision-local-d4e5f Failed\n' ;;
  *"get pods -n tier-a-tests -l job-name="*) ;;
  *"logs -n model-serving model-fetch-x2k4p"*)
    printf 'model-fetch: qwen2.5-1.5b-instruct config.json downloaded\n\n'
    printf 'model-fetch: qwen2.5-1.5b-instruct model.safetensors 512 MiB\n' ;;
  *"logs -n local-data provision-local-d4e5f"*)
    printf 'failed:provisioning step=migrations error=ProgrammingError sql=102 from 10.42.0.9\n' ;;
  *"logs -n decision-service ledger-verification-29412345-q7k2m"*)
    printf 'error: ledger verification output that the job section shows instead\n' ;;
  *"get pods -n decision-service -o jsonpath"*)
    printf 'decision-service init:migrate ready=false restarts=4 '
    printf 'waiting=CrashLoopBackOff last=Error/1 now=\n'
    printf 'decision-service decision-service ready=false restarts=2 '
    printf 'waiting=CrashLoopBackOff last=Error/1 now=\n'
    printf 'decision-service verifier ready=false restarts=0 waiting= last=/ now=Completed\n' ;;
  *"logs -n decision-service decision-service-7c9f8d6b5d-x2k4p"*"--previous"*)
    printf 'info started\nerror: database login failed\n' ;;
  *"get pods -n flux-system -o go-template"*)
    printf 'fluxconfig-agent-6d58ddd4fb-9dkms fluxconfig-agent false 0\n'
    printf 'fluxconfig-agent-6d58ddd4fb-9dkms fluxconfig-controller true 0\n'
    printf 'helm-controller-5bb85cfdbf-svwlt manager false 3\n' ;;
  *"get daemonsets -A"*)
    printf 'kube-system DaemonSet/ama-logs 1 0\n'
    printf 'kube-system DaemonSet/calico-node 1 1\n' ;;
  *"get deployments -A"*)
    printf 'kube-system Deployment/ama-logs-rs 1 \n'
    printf 'flux-system Deployment/source-controller 1 1\n' ;;
  *"get pods -A --no-headers"*)
    printf 'kube-system ama-logs-x7k2p 2/3 Running 1 5m\n'
    printf 'kube-system ama-logs-rs-7c9f8d6b5d-x2k4p 0/1 CrashLoopBackOff 4 5m\n'
    printf 'kube-system coredns-1 1/1 Running 0 1d\n' ;;
  *"get secrets -A -l owner=helm"*"creationTimestamp"*)
    printf 'kube-system azuremonitor-containers 65 superseded 2026-12-05T15:20:00Z\n'
    printf 'kube-system azuremonitor-containers 66 pending-upgrade 2026-12-05T15:25:00Z\n'
    printf 'flux-system flux 3 deployed 2026-12-05T10:40:00Z\n' ;;
  *"get secrets -A -l owner=helm"*)
    printf 'azuremonitor-containers azuremonitor-containers superseded 1\n'
    printf 'azuremonitor-containers azuremonitor-containers deployed 2\n'
    printf 'flux-system flux deployed 1\n' ;;
  *"get pods -n kube-system -o jsonpath"*"limits.memory"*)
    printf 'mcr.microsoft.com/azuremonitor/containerinsights/ciprod:3.1.30 ama-logs 750Mi\n'
    printf 'registry.k8s.io/coredns:1.11 coredns 170Mi\n' ;;
  *"get pods -n kube-system --no-headers -o custom-columns"*)
    printf 'ama-logs-xcn7n\nama-logs-rs-7c9f8d6b5d-x2k4p\ncoredns-1\n' ;;
  *"exec -n kube-system ama-logs-xcn7n -c ama-logs"*)
    printf 'fluent-bit.log: [error] [output:oms] token request to 10.42.0.9 failed\n'
    printf 'fluent-bit.log: [engine] caught signal (SIGSEGV)\n' ;;
  *"exec -n kube-system ama-logs-rs-"*)
    printf 'mdsd.err: Failed to upload, token ******\n' ;;
  *"get pods -n kube-system -o jsonpath"*"terminated.message"*)
    printf 'mcr.microsoft.com/azuremonitor/containerinsights/ciprod:3.1.30\tama-logs\t'
    printf 'Telegraf is not running\n'
    printf 'mcr.microsoft.com/azuremonitor/containerinsights/ciprod:3.1.30\tama-logs-prometheus\t\n'
    printf 'registry.k8s.io/coredns:1.11\tcoredns\tnot an agent\n' ;;
  *"top node --no-headers"*)
    printf 'node-0 7900m 98%% 21000Mi 66%%\n' ;;
  *"top pods -A --no-headers --sort-by=cpu"*)
    printf 'model-serving model-reasoning-7c9f8d6b5d-x2k4p 3990m 9000Mi\n'
    printf 'kube-system ama-logs-xcn7n 120m 300Mi\n' ;;
  *"get pods -n kube-system -o jsonpath"*".image"*)
    printf 'mcr.microsoft.com/azuremonitor/containerinsights/ciprod:3.1.30 ama-logs Error 143 '
    printf '2026-12-05T15:23:41Z\n'
    printf 'mcr.microsoft.com/azuremonitor/containerinsights/ciprod:3.1.30 ama-logs-prometheus   \n'
    printf 'registry.k8s.io/coredns:1.11 coredns Completed 0 2026-12-05T10:00:00Z\n' ;;
  *"get events -n kube-system --field-selector type=Warning,reason=Unhealthy"*)
    for count in 1 2; do
      printf 'ama-logs-xcn7n Liveness probe failed: '
      printf 'inotifyoutput.txt has been updated - config changed\n'
    done
    printf 'ama-logs-rs-7c9f8d6b5d-x2k4p Liveness probe failed: token '
    printf 'eyJhbGciOiJSUzI1NiIsImtpZCI6ImFiYyJ9eyJzdWIiOiJ4In0 from 10.42.0.9\n'
    printf 'coredns-1 Readiness probe failed: HTTP probe failed\n' ;;
  *"get configmap container-azm-ms-agentconfig"*)
    if [ -n "${FAKE_AGENT_CONFIG:-}" ]; then
      printf 'configmap/container-azm-ms-agentconfig\n'
    fi ;;
  *"get nodes -o jsonpath"*)
    printf 'linux amd64 \n' ;;
  *"get pods -n azure-arc --no-headers"*)
    printf 'extension-manager-7c9f8d6b5d-x2k4p 3/3 Running 0 1d\n'
    printf 'clusteridentityoperator-79bdfd945f-pt2rv 2/2 Running 0 1d\n'
    printf 'kube-aad-proxy-84d668c44b-j457m 2/2 Running 0 1d\n' ;;
  *"get pods -n kube-system -o go-template"*)
    printf 'azure-policy-8548f64675-4kw4k azure-policy false 7\ncoredns-1 coredns true 0\n' ;;
  *"get pods -n"*"-o go-template"*) ;;
  *"logs -n flux-system fluxconfig-agent"*)
    printf 'info started\n'
    printf 'error: token from https://login.example/'
    printf '72f988bf-86f1-41af-91ab-2d7cd011db47 for 10.42.1.5 '
    printf 'eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJl\n'
    ;;
  *"logs -n flux-system helm-controller"*"--previous"*)
    printf 'error: dial tcp 10.43.0.1:443: i/o timeout\n' ;;
  *"logs -n kube-system azure-policy"*"--previous"*)
    for line in $(seq 1 20); do printf 'fatal: unable to start %s\n' "$line"; done ;;
  *"get pods -n flux-system -o jsonpath"*)
    printf 'flux-system fluxconfig-agent ready=false restarts=0 waiting= last=/\n'
    printf 'flux-system helm-controller ready=false restarts=3 '
    printf 'waiting=CrashLoopBackOff last=Error/1\n'
    printf 'flux-system source-controller ready=true restarts=0 waiting= last=/\n' ;;
  *"get pods -n local-data -o jsonpath"*)
    for attempt in 1 2 3; do
      printf 'local-data provision-local ready=false restarts=0 waiting= last=/ now=Error\n'
    done
    printf 'local-data sql ready=true restarts=1 waiting= last=Error/126 now=\n' ;;
  *"get pods -n kube-system -o jsonpath"*)
    printf 'kube-system azure-policy ready=false restarts=7 waiting=CrashLoopBackOff last=Error/2\n'
    ;;
  *"get pods -n"*"-o jsonpath"*) ;;
  *"get pods -A --field-selector=status.phase=Pending"*)
    printf 'model-serving model-fetch-x2k4p Unschedulable\n'
    printf 'model-serving model-reasoning-7c9f8d6b5d-x2k4p \n' ;;
  *"describe nodes"*)
    printf 'Allocated resources:\n'
    printf '  (Total limits may be over 100 percent, i.e., overcommitted.)\n'
    printf '  Resource           Requests      Limits\n'
    printf '  --------           --------      ------\n'
    printf '  cpu                7350m (91%%)   12 (150%%)\n'
    printf '  memory             20Gi (65%%)    24Gi (78%%)\n'
    printf 'Events:              <none>\n' ;;
  *"get jobs -A"*)
    printf 'model-serving model-fetch active=1 succeeded= failed=2 reason=\n'
    printf 'local-data provision-local active= succeeded= failed=7 reason=BackoffLimitExceeded\n'
    printf 'decision-service ledger-verification-29412345 active= succeeded=1 failed= reason=\n'
    printf 'tier-a-tests tier-a-e2e-29412346 active= succeeded= '
    printf 'failed=1 reason=DeadlineExceeded\n' ;;
  *"get events -A --field-selector type=Warning,reason=FailedScheduling"*)
    printf 'model-serving model-fetch-x2k4p 0/1 nodes are available: 1 Insufficient cpu.\n'
    printf 'model-serving model-fetch-x2k4p 0/1 nodes are available: 1 Insufficient cpu.\n' ;;
  *"get events -A"*)
    printf 'flux-system Pod/fluxconfig-agent-6d58ddd4fb-9dkms Unhealthy\n'
    printf 'flux-system Pod/fluxconfig-agent-6d58ddd4fb-9dkms Unhealthy\n'
    printf 'kube-system Pod/azure-policy-8548f64675-4kw4k BackOff\n'
    printf 'decision-service Kustomization/release-decision-service-workload HealthCheckFailed\n'
    printf 'istio-ingress HorizontalPodAutoscaler/istio-ingressgateway FailedGetResourceMetric\n'
    printf 'model-serving Job/model-fetch FailedCreate\n'
    printf 'kube-system DaemonSet/ama-logs FailedCreate\n'
    printf 'kube-system DaemonSet/ama-logs FailedCreate\n'
    printf 'default Pod/other-pod Unhealthy\n' ;;
esac
"""


def _node_environment(tmp_path: Path) -> dict[str, str]:
    k3s = tmp_path / "k3s"
    k3s.write_text(FAKE_K3S, encoding="utf-8")
    k3s.chmod(0o755)
    return {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}


def _node_script(name: str, env: dict[str, str]) -> str:
    result = subprocess.run(
        ["bash", str(COMMANDS / name)],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_node_states_list_failing_containers_and_count_event_reasons(tmp_path: Path) -> None:
    output = _node_script("_site-node-states.sh", _node_environment(tmp_path))
    assert "flux-system helm-controller ready=false restarts=3 waiting=CrashLoopBackOff" in output
    assert "kube-system azure-policy ready=false restarts=7" in output
    assert "source-controller" not in output
    assert "2 flux-system Pod/fluxconfig-agent-<pod> Unhealthy" in output
    assert "1 kube-system Pod/azure-policy-<pod> BackOff" in output
    assert "1 default Pod/other-pod Unhealthy" in output
    assert len(output.encode()) < 4096


def _section(output: str, header: str) -> str:
    return output.split(header + "\n", 1)[1].split(":\n", 1)[0].rsplit("\n", 1)[0]


def test_node_monitoring_lists_the_agent_in_every_namespace(tmp_path: Path) -> None:
    output = _node_script("_site-node-monitoring.sh", _node_environment(tmp_path))
    header = "monitoring agent workloads (namespace, kind/name, desired, ready):"
    workloads = _section(output, header)
    assert "kube-system DaemonSet/ama-logs 1 0" in workloads
    assert "kube-system Deployment/ama-logs-rs 1" in workloads
    assert "calico-node" not in workloads
    assert "source-controller" not in workloads
    pods = _section(output, "monitoring agent pods (namespace, pod, ready, status, restarts):")
    assert "kube-system ama-logs-x7k2p 2/3 Running 1" in pods
    assert "kube-system ama-logs-rs-<pod> 0/1 CrashLoopBackOff 4" in pods
    assert "coredns" not in pods
    releases = _section(
        output, "monitoring extension releases (namespace, release, status, revision):"
    )
    latest = "azuremonitor-containers azuremonitor-containers deployed 2"
    assert releases.splitlines()[-1] == latest
    assert "flux" not in releases
    assert "monitoring agent configuration map:\nabsent\n" in output
    assert "2 kube-system DaemonSet/ama-logs FailedCreate" in output
    nodes = _section(output, "nodes (os, architecture, type label):")
    assert nodes.split() == ["1", "linux", "amd64"]
    terminations = _section(
        output, "monitoring agent last terminations (container, reason, exit code, finished):"
    )
    assert terminations.splitlines() == ["ama-logs Error 143 2026-12-05T15:23:41Z"]
    header = "monitoring agent termination messages (count, container, message):"
    messages = _section(output, header)
    assert messages.split() == ["1", "ama-logs", "Telegraf", "is", "not", "running"]
    usage = _section(output, "node usage (cpu, cpu percent, memory, memory percent):")
    assert usage.split() == ["7900m", "98%", "21000Mi", "66%"]
    busiest = _section(output, "pods with the highest CPU use (namespace, pod, cpu, memory):")
    assert busiest.splitlines()[0] == "model-serving model-reasoning-<pod> 3990m 9000Mi"
    probes = _section(output, "monitoring agent probe messages (count, message):")
    assert "2 Liveness probe failed: inotifyoutput.txt has been updated - config changed" in probes
    assert "<value>" in probes and "<ip>" in probes
    assert "eyJhbGci" not in probes and "10.42.0.9" not in probes
    assert "coredns" not in probes and "Readiness" not in probes
    releases_all = _section(
        output, "Helm releases (namespace, release, newest revision, status, minutes since):"
    )
    rows = [line.split() for line in releases_all.splitlines()]
    assert [row[:4] for row in rows] == [
        ["flux-system", "flux", "3", "deployed"],
        ["kube-system", "azuremonitor-containers", "66", "pending-upgrade"],
    ]
    assert all(row[4].isdigit() for row in rows)
    assert "model-fetch" not in output
    arc = output.split("Arc extension agents (pod, ready, status, restarts):\n", 1)[1]
    assert "extension-manager-<pod> 3/3 Running 0" in arc
    assert "clusteridentityoperator-<pod> 2/2 Running 0" in arc
    assert "kube-aad-proxy" not in arc
    assert len(output.encode()) < 4096


def test_node_monitoring_reports_the_agent_configuration_map(tmp_path: Path) -> None:
    env = {**_node_environment(tmp_path), "FAKE_AGENT_CONFIG": "yes"}
    output = _node_script("_site-node-monitoring.sh", env)
    assert "monitoring agent configuration map:\npresent\n" in output


def test_node_agent_prints_out_of_memory_kills_limits_and_agent_log_errors(
    tmp_path: Path,
) -> None:
    env = _node_environment(tmp_path)
    dmesg = tmp_path / "dmesg"
    dmesg.write_text(
        "#!/usr/bin/env bash\n"
        "printf '[ 12.5] Memory cgroup out of memory: Killed process 4242 (fluent-bit)\\n'\n"
        "printf '[ 13.0] eth0: link up\\n'\n",
        encoding="utf-8",
    )
    dmesg.chmod(0o755)
    output = _node_script("_site-node-agent.sh", env)
    oom = _section(output, "kernel out-of-memory messages (newest):")
    assert oom.splitlines() == ["Memory cgroup out of memory: Killed process 4242 (fluent-bit)"]
    limits = _section(output, "agent container memory limits (pod, container, limit):")
    assert limits.splitlines() == ["ama-logs 750Mi"]
    assert "agent log lines of ama-logs-<pod>:" in output
    assert "agent log lines of ama-logs-rs-<pod>:" in output
    assert "fluent-bit.log: [error] [output:oms] token request to <ip> failed" in output
    assert "fluent-bit.log: [engine] caught signal (SIGSEGV)" in output
    assert "mdsd.err: Failed to upload, token" in output
    assert "10.42.0.9" not in output
    assert "coredns" not in output
    assert len(output.encode()) < 4096


def test_node_states_leave_the_monitoring_agent_to_its_own_part(tmp_path: Path) -> None:
    output = _node_script("_site-node-states.sh", _node_environment(tmp_path))
    assert "monitoring agent" not in output


def test_node_logs_print_masked_error_lines_of_failing_containers(tmp_path: Path) -> None:
    output = _node_script("_site-node-logs.sh", _node_environment(tmp_path))
    assert "flux-system fluxconfig-agent:" in output
    assert "<id>" in output and "<ip>" in output and "<token>" in output
    assert "72f988bf" not in output
    assert "10.42.1.5" not in output
    assert "eyJhbGciOiJSUzI1NiJ9" not in output
    assert "info started" not in output
    assert "flux-system manager:" in output
    assert "dial tcp <ip>:443: i/o timeout" in output
    assert "fluxconfig-controller" not in output
    assert "coredns" not in output
    assert output.count("fatal: unable to start") == 2
    assert len(output.encode()) < 4096


def test_node_states_list_application_namespaces_without_completed_jobs(tmp_path: Path) -> None:
    env = {
        **_node_environment(tmp_path),
        "FAKE_NAMESPACES": "flux-system decision-service kube-system",
    }
    output = _node_script("_site-node-states.sh", env)
    assert "decision-service decision-service ready=false restarts=2" in output
    assert "verifier" not in output
    assert "flux-system helm-controller ready=false restarts=3" in output
    assert len(output.encode()) < 4096


def test_node_states_list_init_containers_unfinished_jobs_and_new_events(tmp_path: Path) -> None:
    env = {**_node_environment(tmp_path), "FAKE_NAMESPACES": "decision-service"}
    output = _node_script("_site-node-states.sh", env)
    assert "decision-service init:migrate ready=false restarts=4 waiting=CrashLoopBackOff" in output
    assert "model-serving model-fetch active=1 failed=2 reason=" in output
    assert "local-data provision-local active= failed=7 reason=BackoffLimitExceeded" in output
    assert "ledger-verification" not in output
    assert "1 model-serving Job/model-fetch FailedCreate" in output
    assert "model-serving model-fetch-x2k4p Unschedulable" in output
    assert "model-reasoning" not in output
    assert " cpu 7350m (91%) 12 (150%)" in output
    assert " memory 20Gi (65%) 24Gi (78%)" in output
    assert "HealthCheckFailed" not in output
    assert "FailedGetResourceMetric" not in output
    assert len(output.encode()) < 4096


def _flux_object(kind: str, namespace: str, name: str, ready: dict[str, str]) -> dict[str, object]:
    return {
        "kind": kind,
        "metadata": {"namespace": namespace, "name": name},
        "status": {"conditions": [{"type": "Ready", **ready}]},
    }


def test_node_flux_lists_objects_that_are_not_ready_with_masked_messages(tmp_path: Path) -> None:
    flux = tmp_path / "flux"
    flux.mkdir()
    sources = [
        _flux_object("OCIRepository", "flux-system", "platform", {"status": "True"}),
        _flux_object(
            "OCIRepository",
            "flux-system",
            "kyverno",
            {"status": "False", "reason": "OCIArtifactPullFailed", "message": "pull from 10.1.2.3"},
        ),
    ]
    releases = [
        _flux_object(
            "HelmRelease",
            "kyverno",
            "kyverno",
            {
                "status": "False",
                "reason": "InstallFailed",
                "message": "install failed\n\nfor 72f988bf-86f1-41af-91ab-2d7cd011db47",
            },
        )
    ]
    kustomizations = [
        _flux_object(
            "Kustomization",
            "flux-system",
            "platform-policies",
            {"status": "False", "reason": "DependencyNotReady", "message": "waiting"},
        )
    ]
    for name, items in {
        "ocirepositories": sources,
        "helmreleases": releases,
        "kustomizations": kustomizations,
    }.items():
        (flux / f"{name}.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    env = {**_node_environment(tmp_path), "FAKE_FLUX_DIR": str(flux)}
    output = _node_script("_site-node-flux.sh", env)
    lines = output.splitlines()
    assert lines == [
        "flux-system OCIRepository/kyverno ready=False reason=OCIArtifactPullFailed "
        "message=pull from <ip>",
        "kyverno HelmRelease/kyverno ready=False reason=InstallFailed "
        "message=install failed for <id>",
        "flux-system Kustomization/platform-policies ready=False reason=DependencyNotReady "
        "message=waiting",
    ]
    assert len(output.encode()) < 4096


def test_node_flux_shows_own_failures_first_with_longer_messages(tmp_path: Path) -> None:
    flux = tmp_path / "flux"
    flux.mkdir()
    waiting = [
        _flux_object(
            "Kustomization",
            f"unit-{index}",
            f"release-unit-{index}-workload",
            {
                "status": "False",
                "reason": "HealthCheckFailed",
                "message": "health check failed " + "stalled resources " * 40,
            },
        )
        for index in range(10)
    ]
    failed = _flux_object(
        "Kustomization",
        "flux-system",
        "platform-policies",
        {
            "status": "False",
            "reason": "ReconciliationFailed",
            "message": "dry-run failed: " + "denied by the policy webhook " * 12 + "end of message",
        },
    )
    for name, items in {
        "ocirepositories": [],
        "helmreleases": [],
        "kustomizations": [*waiting, failed],
    }.items():
        (flux / f"{name}.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    env = {**_node_environment(tmp_path), "FAKE_FLUX_DIR": str(flux)}
    output = _node_script("_site-node-flux.sh", env)
    lines = output.splitlines()
    assert lines[0].startswith(
        "flux-system Kustomization/platform-policies ready=False reason=ReconciliationFailed"
    )
    assert lines[0].endswith("end of message")
    assert len(lines[0]) > 260
    assert all("reason=HealthCheckFailed" in line for line in lines[1:])
    assert all(len(line) <= 600 for line in lines)
    assert len(output.encode()) < 4096


def test_node_flux_reports_when_every_object_is_ready(tmp_path: Path) -> None:
    output = _node_script("_site-node-flux.sh", _node_environment(tmp_path))
    assert output.strip() == "every Flux object is ready"


def test_node_flux_shows_newest_warning_after_the_waiting_kustomization(tmp_path: Path) -> None:
    flux = tmp_path / "flux"
    flux.mkdir()
    reference = "PersistentVolumeClaim/decision-service/ledger-digests"
    item = _flux_object(
        "Kustomization",
        "decision-service",
        "release-decision-service",
        {"status": "Unknown", "reason": "Progressing", "message": "Reconciliation in progress"},
    )
    item["metadata"]["uid"] = "current"
    ready = _flux_object("Kustomization", "decision-service", "healthy", {"status": "True"})
    events = []
    for timestamp, event_type, namespace, kind, name, uid, message in [
        (
            "01",
            "Warning",
            "decision-service",
            "Kustomization",
            "release-decision-service",
            "current",
            "older failure",
        ),
        (
            "02",
            "Warning",
            "decision-service",
            "Kustomization",
            "release-decision-service",
            "current",
            f"health check failed after 10m0s: timeout waiting for: [{reference} "
            "status: InProgress] 10.1.2.3 72f988bf-86f1-41af-91ab-2d7cd011db47 "
            + "eyJ"
            + "a" * 50
            + " "
            + "b" * 60,
        ),
        (
            "03",
            "Normal",
            "decision-service",
            "Kustomization",
            "release-decision-service",
            "current",
            "normal event",
        ),
        (
            "03",
            "Warning",
            "other",
            "Kustomization",
            "release-decision-service",
            "current",
            "other namespace",
        ),
        (
            "03",
            "Warning",
            "decision-service",
            "HelmRelease",
            "release-decision-service",
            "current",
            "other kind",
        ),
        (
            "03",
            "Warning",
            "decision-service",
            "Kustomization",
            "healthy",
            "current",
            "healthy event",
        ),
        (
            "03",
            "Warning",
            "decision-service",
            "Kustomization",
            "release-decision-service",
            "previous",
            "previous object",
        ),
    ]:
        events.append(
            {
                "kind": "Event",
                "metadata": {"namespace": namespace},
                "type": event_type,
                "reason": "HealthCheckFailed",
                "lastTimestamp": f"2026-12-08T05:00:{timestamp}Z",
                "involvedObject": {"kind": kind, "name": name, "uid": uid},
                "message": message,
            }
        )
    for name, items in {"kustomizations": [item, ready], "events": events}.items():
        (flux / f"{name}.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    output = _node_script(
        "_site-node-flux.sh", {**_node_environment(tmp_path), "FAKE_FLUX_DIR": str(flux)}
    )
    lines = output.splitlines()
    assert len(lines) == 2
    assert lines[0].endswith("message=Reconciliation in progress")
    assert lines[1].startswith("  event HealthCheckFailed: health check failed after 10m0s:")
    assert f"[{reference} status: InProgress]" in lines[1]
    assert all(marker in lines[1] for marker in ("<token>", "<id>", "<ip>", "<data>"))
    assert all(value not in output for value in ("10.1.2.3", "72f988bf", "eyJ", "b" * 60))


@pytest.mark.parametrize("timestamp", ["eventTime", "lastTimestamp", "creationTimestamp", "series"])
def test_node_flux_limits_output_with_many_warning_events(tmp_path: Path, timestamp: str) -> None:
    flux = tmp_path / "flux"
    flux.mkdir()
    items = [
        _flux_object(
            "Kustomization",
            "decision-service",
            f"release-{index}",
            {"status": "False", "reason": "Progressing", "message": "😀" * 2000},
        )
        for index in range(30)
    ]
    events = []
    for item in items:
        for second, message in [("00Z", "older event"), ("00.500000Z", "😀" * 2000)]:
            event = {
                "kind": "Event",
                "metadata": {"namespace": "decision-service"},
                "type": "Warning",
                "reason": "HealthCheckFailed",
                "message": message,
                "involvedObject": {"kind": "Kustomization", "name": item["metadata"]["name"]},
            }
            value = f"2026-12-08T05:00:{second}"
            if timestamp == "series":
                event["series"] = {"lastObservedTime": value}
                event["eventTime"] = "2026-12-08T04:00:00Z"
            elif timestamp == "creationTimestamp":
                event["metadata"]["creationTimestamp"] = value
            else:
                event[timestamp] = value
            events.insert(0, event)
    for name, entries in {"kustomizations": items, "events": events}.items():
        (flux / f"{name}.json").write_text(json.dumps({"items": entries}), encoding="utf-8")
    output = _node_script(
        "_site-node-flux.sh", {**_node_environment(tmp_path), "FAKE_FLUX_DIR": str(flux)}
    )
    lines = output.splitlines()
    assert 2 <= len(lines) < 60
    assert len(lines) % 2 == 0
    assert all(line.startswith("  event HealthCheckFailed: 😀") for line in lines[1::2])
    assert all(len(line.encode()) <= 600 for line in lines)
    assert "older event" not in output
    assert len(output.encode()) <= 3900


def _workloads_output(tmp_path: Path, resources: dict[str, list[dict[str, object]]]) -> str:
    directory = tmp_path / "workloads"
    directory.mkdir()
    fixtures = {
        "kustomizations.kustomize.toolkit.fluxcd.io": [
            {"kind": "Kustomization", "metadata": {"namespace": "decision-service"}}
        ],
        **resources,
    }
    for resource, items in fixtures.items():
        (directory / f"{resource}.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    return _node_script(
        "_site-node-workloads.sh",
        {**_node_environment(tmp_path), "FAKE_WORKLOADS_DIR": str(directory)},
    )


def test_node_workloads_discovers_namespaces_from_flux_kustomizations(tmp_path: Path) -> None:
    certificates = [
        _flux_object("Certificate", namespace, "blocked", {"status": "False"})
        for namespace in (
            "telemetry-collector",
            "tier-a-tests",
            "no-kustomization",
            "flux-system",
            "cert-manager",
        )
    ]
    output = _workloads_output(
        tmp_path,
        {
            "certificates.cert-manager.io": certificates,
            "kustomizations.kustomize.toolkit.fluxcd.io": [
                {"kind": "Kustomization", "metadata": {"namespace": namespace}}
                for namespace in ("telemetry-collector", "tier-a-tests", "flux-system")
            ],
            "clusterissuers.cert-manager.io": [
                _flux_object("ClusterIssuer", "", "root", {"status": "False"})
            ],
            "deployments.apps": [
                {
                    "kind": "Deployment",
                    "metadata": {"namespace": "telemetry-collector", "name": "collector"},
                    "spec": {"replicas": 1},
                }
            ],
            "pods": [
                {
                    "kind": "Pod",
                    "metadata": {"namespace": "tier-a-tests", "name": "test-pod"},
                    "spec": {"containers": [{"name": "test"}]},
                }
            ],
            "events": [
                {
                    "kind": "Event",
                    "metadata": {"namespace": "telemetry-collector"},
                    "type": "Warning",
                    "reason": "FailedMount",
                    "involvedObject": {"kind": "Pod", "name": "collector"},
                }
            ],
        },
    )
    assert "Certificate/telemetry-collector/blocked" in output
    assert "Certificate/tier-a-tests/blocked" in output
    assert "Certificate/cert-manager/blocked" in output
    assert "ClusterIssuer/root" in output
    assert "Deployment/telemetry-collector/collector" in output
    assert "Pod/tier-a-tests/test-pod container=test" in output
    assert "object Pod/telemetry-collector/collector reason=FailedMount" in output
    assert "no-kustomization" not in output
    assert "flux-system" not in output


def test_node_workloads_with_no_kustomizations_keeps_cert_manager(tmp_path: Path) -> None:
    output = _workloads_output(
        tmp_path,
        {
            "kustomizations.kustomize.toolkit.fluxcd.io": [],
            "certificates.cert-manager.io": [
                _flux_object("Certificate", "decision-service", "excluded", {"status": "False"}),
                _flux_object("Certificate", "cert-manager", "root", {"status": "False"}),
            ],
        },
    )
    assert "Certificate/cert-manager/root" in output
    assert "decision-service" not in output


@pytest.mark.parametrize(
    ("kind", "resource", "namespace"),
    [
        ("Certificate", "certificates", "decision-service"),
        ("CertificateRequest", "certificaterequests", "decision-service"),
        ("Issuer", "issuers", "cert-manager"),
        ("ClusterIssuer", "clusterissuers", ""),
    ],
)
def test_node_workloads_reports_certificate_failures(
    tmp_path: Path, kind: str, resource: str, namespace: str
) -> None:
    item = _flux_object(
        kind,
        namespace,
        "local-ca",
        {
            "status": "False",
            "reason": "Pending",
            "message": "issuer unavailable 10.1.2.3 72f988bf-86f1-41af-91ab-2d7cd011db47 "
            + "eyJ"
            + "a" * 50
            + " "
            + "b" * 60
            + " more" * 100,
        },
    )
    item["status"] = {
        **item["status"],
        "conditions": [
            *item["status"]["conditions"],
            {"type": "Issuing", "status": "True", "reason": "DoesNotExist"},
        ],
        "failedIssuanceAttempts": 2,
        "lastFailureTime": "2026-12-08T05:00:00Z",
    }
    ready = _flux_object(kind, namespace, "healthy", {"status": "True"})
    output = _workloads_output(tmp_path, {f"{resource}.cert-manager.io": [ready, item]})
    assert f"{kind}/" in output and "local-ca ready=False reason=Pending" in output
    assert all(marker in output for marker in ("<ip>", "<id>", "<token>", "<data>"))
    assert "10.1.2.3" not in output and "72f988bf" not in output
    assert "healthy" not in output
    assert len(output.splitlines()) == 1
    assert len(output.encode()) < 650
    if kind == "Certificate":
        assert "issuing=DoesNotExist failedIssuanceAttempts=2" in output
        assert "lastFailureTime=2026-12-08T05:00:00Z" in output


@pytest.mark.parametrize(
    ("kind", "resource"), [("Deployment", "deployments"), ("StatefulSet", "statefulsets")]
)
def test_node_workloads_reports_lagging_rollouts(tmp_path: Path, kind: str, resource: str) -> None:
    def workload(name: str, updated: int, ready: int, available: int) -> dict[str, object]:
        return {
            "kind": kind,
            "metadata": {"namespace": "decision-service", "name": name, "generation": 4},
            "spec": {"replicas": 2},
            "status": {
                "updatedReplicas": updated,
                "readyReplicas": ready,
                "availableReplicas": available,
                "observedGeneration": 4 if name == "healthy" else 3,
                "conditions": [{"type": "Progressing", "reason": "ReplicaSetUpdated"}],
            },
        }

    output = _workloads_output(
        tmp_path,
        {
            f"{resource}.apps": [
                workload("healthy", 2, 2, 2),
                workload("update-lags", 1, 2, 2),
                workload("ready-lags", 2, 1, 2),
                workload("available-lags", 2, 2, 1),
                workload("generation-lags", 2, 2, 2),
            ]
        },
    )
    assert "healthy" not in output
    assert "update-lags desired=2 updated=1 ready=2 available=2" in output
    assert "ready-lags desired=2 updated=2 ready=1 available=2" in output
    assert "available-lags desired=2 updated=2 ready=2 available=1" in output
    assert "generation-lags desired=2 updated=2 ready=2 available=2" in output
    assert output.count("observedGeneration=3 generation=4 progressing=ReplicaSetUpdated") == 4


def test_node_workloads_reports_waiting_containers_and_selected_events(tmp_path: Path) -> None:
    pod = {
        "kind": "Pod",
        "metadata": {"namespace": "decision-service", "name": "waiting-pod"},
        "status": {
            "initContainerStatuses": [
                {
                    "name": "trust-bundle",
                    "ready": False,
                    "state": {"waiting": {"reason": "PodInitializing"}},
                },
                {"name": "completed", "ready": False, "state": {"terminated": {"exitCode": 0}}},
            ],
            "containerStatuses": [
                {"name": "main", "ready": False, "state": {}},
                {"name": "healthy", "ready": True, "state": {"running": {}}},
            ],
        },
    }
    events = [
        {
            "kind": "Event",
            "metadata": {"namespace": namespace},
            "type": event_type,
            "reason": reason,
            "count": 3,
            "involvedObject": {"kind": "Pod", "name": "waiting-pod"},
            "message": "message content is not printed",
        }
        for namespace, event_type, reason in [
            ("decision-service", "Warning", "FailedMount"),
            ("cert-manager", "Warning", "FailedCreate"),
            ("decision-service", "Warning", "FailedScheduling"),
            ("decision-service", "Warning", "FailedAttachVolume"),
            ("decision-service", "Warning", "BackOff"),
            ("decision-service", "Warning", "Unhealthy"),
            ("decision-service", "Normal", "FailedMount"),
            ("kube-system", "Warning", "FailedMount"),
        ]
    ]
    output = _workloads_output(tmp_path, {"pods": [pod], "events": events})
    assert (
        "Pod/decision-service/waiting-pod container=trust-bundle "
        "kind=init ready=False waiting=PodInitializing" in output
    )
    assert "container=main kind=main ready=False waiting=" in output
    assert "completed" not in output and "healthy" not in output
    assert "Warning count=3 object Pod/decision-service/waiting-pod reason=FailedMount" in output
    assert output.count("Warning count=3") == 5
    assert "kube-system" not in output and "message content" not in output
    assert output.index("container=main") < output.index("Warning")


def test_node_workloads_limits_bytes_and_puts_certificates_first(tmp_path: Path) -> None:
    certificates = [
        _flux_object(
            "Certificate",
            "decision-service",
            f"stuck-{index}",
            {"status": "False", "reason": "Pending", "message": "échec " * 200},
        )
        for index in range(100)
    ]
    output = _workloads_output(
        tmp_path,
        {
            "certificates.cert-manager.io": certificates,
            "events": [
                {
                    "kind": "Event",
                    "metadata": {"namespace": "decision-service"},
                    "type": "Warning",
                    "reason": "FailedMount",
                }
            ],
        },
    )
    assert output.startswith("Certificate/decision-service/stuck-0")
    assert 1 < len(output.splitlines()) < 100
    assert len(output.encode()) <= 3900
    assert "Warning" not in output


def test_node_workloads_skips_ready_objects_and_other_namespaces(tmp_path: Path) -> None:
    certificate = _flux_object(
        "Certificate", "decision-service", "decision-service-tls", {"status": "True"}
    )
    output = _workloads_output(
        tmp_path,
        {
            "certificates.cert-manager.io": [
                certificate,
                _flux_object("Certificate", "kube-system", "excluded", {"status": "False"}),
            ],
            "pods": [
                {
                    "kind": "Pod",
                    "metadata": {"namespace": "decision-service", "name": "healthy"},
                    "status": {
                        "initContainerStatuses": [
                            {
                                "name": "init",
                                "ready": False,
                                "state": {"terminated": {"exitCode": 0}},
                            }
                        ],
                        "containerStatuses": [{"name": "main", "ready": True}],
                    },
                },
            ],
            "deployments.apps": [
                {
                    "kind": "Deployment",
                    "metadata": {"namespace": "decision-service", "name": "scaled-down"},
                    "spec": {"replicas": 0},
                },
            ],
        },
    )
    assert output == ""


def test_node_workloads_keeps_certificate_reference_and_unknown_state(tmp_path: Path) -> None:
    output = _workloads_output(
        tmp_path,
        {
            "certificates.cert-manager.io": [
                _flux_object("Certificate", "decision-service", "decision-service-tls", {})
            ],
            "pods": [
                {
                    "kind": "Pod",
                    "metadata": {"namespace": "decision-service", "name": "no-status"},
                    "spec": {"initContainers": [{"name": "trust-bundle"}]},
                }
            ],
        },
    )
    assert "Certificate/decision-service/decision-service-tls ready=Unknown" in output
    assert "Pod/decision-service/no-status container=trust-bundle kind=init" in output
    assert "waiting=Unknown" in output


def test_node_workloads_reports_unbound_claims_with_binding_mode_and_consumers(
    tmp_path: Path,
) -> None:
    claim = {
        "kind": "PersistentVolumeClaim",
        "metadata": {"namespace": "decision-service", "name": "ledger-digests"},
        "spec": {"storageClassName": "local-path"},
        "status": {"phase": "Pending"},
    }
    volume = {"name": "digests", "persistentVolumeClaim": {"claimName": "ledger-digests"}}
    output = _workloads_output(
        tmp_path,
        {
            "persistentvolumeclaims": [
                claim,
                {
                    **claim,
                    "metadata": {"namespace": "decision-service", "name": "bound"},
                    "status": {"phase": "Bound"},
                },
                {**claim, "metadata": {"namespace": "excluded", "name": "ledger-digests"}},
            ],
            "storageclasses.storage.k8s.io": [
                {
                    "kind": "StorageClass",
                    "metadata": {"name": "local-path"},
                    "volumeBindingMode": "WaitForFirstConsumer",
                },
                {
                    "kind": "StorageClass",
                    "metadata": {"name": "other"},
                    "volumeBindingMode": "Immediate",
                },
            ],
            "pods": [
                {
                    "kind": "Pod",
                    "metadata": {"namespace": ns, "name": name},
                    "spec": {"volumes": [volume, volume]},
                }
                for ns, name in [
                    ("decision-service", "verifier"),
                    ("other", "wrong-namespace"),
                ]
            ],
            "cronjobs.batch": [
                {
                    "kind": "CronJob",
                    "metadata": {"namespace": ns, "name": name},
                    "spec": {
                        "jobTemplate": {
                            "spec": {
                                "template": {
                                    "spec": {
                                        "volumes": [volume],
                                    }
                                }
                            }
                        }
                    },
                }
                for ns, name in [
                    ("decision-service", "ledger-verification"),
                    ("other", "wrong-cronjob"),
                ]
            ],
            "events": [
                {
                    "kind": "Event",
                    "metadata": {"namespace": "decision-service"},
                    "type": "Warning",
                    "reason": "FailedMount",
                }
            ],
        },
    )
    assert (
        "PersistentVolumeClaim/decision-service/ledger-digests phase=Pending "
        "storageClass=local-path volumeBindingMode=WaitForFirstConsumer "
        "consumers CronJob/decision-service/ledger-verification,"
        "Pod/decision-service/verifier" in output
    )
    assert output.count("Pod/decision-service/verifier") == 1
    assert "Immediate" not in output and "wrong-" not in output
    assert "PersistentVolumeClaim/decision-service/bound" not in output
    assert "excluded" not in output
    assert output.index("PersistentVolumeClaim") < output.index("Warning")


def test_node_workloads_handles_claim_without_class_or_consumers(tmp_path: Path) -> None:
    output = _workloads_output(
        tmp_path,
        {
            "persistentvolumeclaims": [
                {
                    "kind": "PersistentVolumeClaim",
                    "metadata": {"namespace": "decision-service", "name": "unassigned"},
                }
            ]
        },
    )
    assert "phase=Unknown storageClass=<none> volumeBindingMode=Unknown consumers <none>" in output


def test_node_workloads_bound_claim_prints_nothing(tmp_path: Path) -> None:
    assert (
        _workloads_output(
            tmp_path,
            {
                "persistentvolumeclaims": [
                    {
                        "kind": "PersistentVolumeClaim",
                        "metadata": {"namespace": "decision-service", "name": "bound"},
                        "status": {"phase": "Bound"},
                    }
                ]
            },
        )
        == ""
    )


@pytest.mark.parametrize(
    ("resource", "kind"),
    [("persistentvolumeclaims", "PersistentVolumeClaim"), ("jobs.batch", "Job")],
)
def test_node_workloads_limits_many_claims_and_jobs(
    tmp_path: Path, resource: str, kind: str
) -> None:
    output = _workloads_output(
        tmp_path,
        {
            resource: [
                {
                    "kind": kind,
                    "metadata": {"namespace": "decision-service", "name": f"pending-{i}"},
                }
                for i in range(100)
            ],
            "events": [
                {
                    "kind": "Event",
                    "metadata": {"namespace": "decision-service"},
                    "type": "Warning",
                    "reason": "FailedCreate",
                }
            ],
        },
    )
    assert output.startswith(f"{kind}/decision-service/pending-0")
    assert 1 < len(output.splitlines()) < 100
    assert "Warning" not in output
    assert len(output.encode()) <= 3900


def test_node_workloads_event_objects_remain_readable_and_masked(tmp_path: Path) -> None:
    reference = "PersistentVolumeClaim/decision-service/ledger-digests"
    unsafe = ["eyJ" + "a" * 50, "72f988bf-86f1-41af-91ab-2d7cd011db47", "10.1.2.3", "b" * 60]
    output = _workloads_output(
        tmp_path,
        {
            "events": [
                {
                    "kind": "Event",
                    "metadata": {"namespace": "decision-service"},
                    "type": "Warning",
                    "reason": "FailedMount",
                    "involvedObject": {"kind": "PersistentVolumeClaim", "name": name},
                }
                for name in ["ledger-digests", *unsafe]
            ]
        },
    )
    assert f"Warning count=1 object {reference} reason=FailedMount" in output
    assert all(value not in output for value in unsafe)
    assert all(marker in output for marker in ("<token>", "<id>", "<ip>", "<data>"))


def test_node_workloads_reports_running_and_failed_jobs_but_not_completed_jobs(
    tmp_path: Path,
) -> None:
    output = _workloads_output(
        tmp_path,
        {
            "jobs.batch": [
                {
                    "kind": "Job",
                    "metadata": {"namespace": namespace, "name": name},
                    "status": status,
                }
                for namespace, name, status in [
                    ("decision-service", "running", {"active": 1}),
                    (
                        "cert-manager",
                        "failed",
                        {
                            "failed": 3,
                            "conditions": [
                                {
                                    "type": "Failed",
                                    "status": "True",
                                    "reason": "BackoffLimitExceeded",
                                }
                            ],
                        },
                    ),
                    (
                        "decision-service",
                        "complete",
                        {
                            "conditions": [{"type": "Complete", "status": "True"}],
                        },
                    ),
                    (
                        "decision-service",
                        "not-complete",
                        {
                            "conditions": [{"type": "Complete", "status": "False"}],
                        },
                    ),
                    ("excluded", "other-job", {"active": 1}),
                ]
            ]
        },
    )
    assert "Job/decision-service/running active=1 failed=0 reason=" in output
    assert "Job/cert-manager/failed active=0 failed=3 reason=BackoffLimitExceeded" in output
    assert "Job/decision-service/not-complete active=0 failed=0 reason=" in output
    assert "Job/decision-service/complete " not in output
    assert "other-job" not in output


def test_node_flux_preserves_only_safe_object_references(tmp_path: Path) -> None:
    reference = "Certificate/decision-service/decision-service-tls"
    unsafe = [
        "Certificate/decision-service/eyJ" + "a" * 50,
        "Certificate/decision-service/72f988bf-86f1-41af-91ab-2d7cd011db47",
        "Certificate/decision-service/10.42.0.9",
        "Certificate/decision-service/" + "a" * 60,
    ]
    flux = tmp_path / "flux"
    flux.mkdir()
    item = _flux_object(
        "Kustomization",
        "flux-system",
        "release-decision-service",
        {
            "status": "False",
            "reason": "HealthCheckFailed",
            "message": f"timeout waiting for: [{reference} status: InProgress] " + " ".join(unsafe),
        },
    )
    (flux / "kustomizations.json").write_text(json.dumps({"items": [item]}), encoding="utf-8")
    output = _node_script(
        "_site-node-flux.sh", {**_node_environment(tmp_path), "FAKE_FLUX_DIR": str(flux)}
    )
    assert f"[{reference} status: InProgress]" in output
    assert all(value not in output for value in unsafe)
    assert all(marker in output for marker in ("<token>", "<id>", "<ip>", "<data>"))


def test_node_logs_show_application_namespaces_before_extension_namespaces(
    tmp_path: Path,
) -> None:
    env = {
        **_node_environment(tmp_path),
        "FAKE_NAMESPACES": "calico-system decision-service flux-system kube-system",
    }
    output = _node_script("_site-node-logs.sh", env)
    assert output.index("decision-service decision-service:") < output.index(
        "flux-system fluxconfig-agent:"
    )
    assert "  error: database login failed" in output
    assert "info started" not in output
    assert len(output.encode()) < 4096


FAKE_CURL = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$CURL_LOG"
cat >> "$CURL_CONFIG_LOG"
url="${!#}"
case "$url" in
  *"/oauth2/token?"*)
    printf '{"access_token": "eyJregistrytoken.payload.signature"}\n200 10.1.2.3' ;;
  *"/releases/platform/manifests/sha256-"*".sig")
    printf '{"layers": [{"digest": "sha256:%064d"}]}\n200' 0 ;;
  *"/manifests/sha256-"*".sig")
    printf '{"errors": []}\n404' ;;
  *"/releases/platform/blobs/sha256:"*)
    printf '200' ;;
  *"/releases/platform/referrers/sha256:"*)
    printf '{"manifests": [{"artifactType": "application/vnd.dev.sigstore.bundle.v0.3+json"}]}'
    printf '\n200' ;;
  *"/referrers/sha256:"*)
    printf '{"manifests": []}\n200' ;;
  *)
    exit 7 ;;
esac
"""
PEM = (
    b"-----BEGIN PUBLIC KEY-----\nMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEexample\n"
    b"-----END PUBLIC KEY-----\n"
)


def _encoded(value: bytes) -> str:
    return base64.b64encode(value).decode()


def _failed_source(namespace: str, name: str, repository: str, digit: str) -> dict[str, object]:
    return {
        "kind": "OCIRepository",
        "metadata": {"namespace": namespace, "name": name},
        "spec": {
            "url": f"oci://registry.example/releases/{repository}",
            "ref": {"digest": "sha256:" + digit * 64},
            "secretRef": {"name": "registry-pull"},
            "verify": {"provider": "cosign", "secretRef": {"name": f"{name}-cosign"}},
        },
        "status": {
            "conditions": [{"type": "Ready", "status": "False", "reason": "VerificationError"}]
        },
    }


def test_node_verify_reports_key_formats_and_registry_signatures(tmp_path: Path) -> None:
    flux = tmp_path / "flux"
    flux.mkdir()
    sources = [
        _failed_source("flux-system", "platform", "platform", "a"),
        _failed_source("decision-service", "release-decision-service", "local-zone", "b"),
        _failed_source("workflow-host", "release-workflow-host", "local-zone", "b"),
        _flux_object("OCIRepository", "kyverno", "kyverno", {"status": "True"}),
    ]
    (flux / "ocirepositories.json").write_text(json.dumps({"items": sources}), encoding="utf-8")
    controller = {
        "spec": {
            "template": {
                "spec": {"containers": [{"image": "registry.example/source-controller:v1.7.3"}]}
            }
        }
    }
    (flux / "source-controller.json").write_text(json.dumps(controller), encoding="utf-8")
    pull = {"auths": {"registry.example": {"auth": _encoded(b"site-pull:pull-password")}}}
    keys = {
        "flux-system-platform-cosign": _encoded(PEM),
        "decision-service-release-decision-service-cosign": _encoded(_encoded(PEM).encode()),
        "workflow-host-release-workflow-host-cosign": _encoded(PEM),
    }
    for name, value in keys.items():
        secret = {"data": {"cosign.pub": value}}
        (flux / f"secret-{name}.json").write_text(json.dumps(secret), encoding="utf-8")
    for namespace in ("flux-system", "decision-service", "workflow-host"):
        secret = {"data": {".dockerconfigjson": _encoded(json.dumps(pull).encode())}}
        (flux / f"secret-{namespace}-registry-pull.json").write_text(
            json.dumps(secret), encoding="utf-8"
        )
    curl = tmp_path / "curl"
    curl.write_text(FAKE_CURL, encoding="utf-8")
    curl.chmod(0o755)
    env = {
        **_node_environment(tmp_path),
        "FAKE_FLUX_DIR": str(flux),
        "CURL_LOG": str(tmp_path / "curl.log"),
        "CURL_CONFIG_LOG": str(tmp_path / "curl-config.log"),
    }
    output = _node_script("_site-node-verify.sh", env)
    assert output.splitlines() == [
        "source-controller v1.7.3",
        "verification key cosign.pub base64-encoded-pem in 1 source(s)",
        "verification key cosign.pub pem in 2 source(s)",
        "releases/local-zone@sha256:bbbbbbbbbbbb registry address private token=200 "
        "classic signature=404 payload=none referrers=0 types=",
        "releases/platform@sha256:aaaaaaaaaaaa registry address private token=200 "
        "classic signature=200 payload=200 referrers=1 "
        "types=application/vnd.dev.sigstore.bundle.v0.3+json",
    ]
    arguments = (tmp_path / "curl.log").read_text(encoding="utf-8")
    assert arguments.count("/oauth2/token?") == 2
    assert "pull-password" not in arguments and "eyJregistrytoken" not in arguments
    assert "pull-password" in (tmp_path / "curl-config.log").read_text(encoding="utf-8")
    assert "--location" in arguments
    for value in ("pull-password", "eyJregistrytoken", "MFkwEwYH", "10.1.2.3"):
        assert value not in output
    assert len(output.encode()) < 4096


def test_node_verify_reports_when_no_source_failed_verification(tmp_path: Path) -> None:
    output = _node_script("_site-node-verify.sh", _node_environment(tmp_path))
    assert output.strip() == "no source failed signature verification"


def test_failure_report_prints_the_node_diagnostics_of_run_command(tmp_path: Path) -> None:
    parts = ("states", "flux", "workloads", "verify", "logs", "monitoring", "agent")
    sections = "".join(
        f"Node {part}:\ncontainers not ready or restarted:\nline\n" for part in parts
    )
    message = f"Enable succeeded: \n[stdout]\n{sections}\n[stderr]\n"
    response = {"value": [{"code": "ProvisioningState/succeeded", "message": message}]}
    (tmp_path / "run-command.json").write_text(json.dumps(response), encoding="utf-8")
    az = tmp_path / "az"
    az.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "with Path(os.environ['AZ_LOG']).open('a', encoding='utf-8') as log:\n"
        "    log.write(json.dumps(args) + '\\n')\n"
        "if args[:3] == ['vm', 'run-command', 'show']:\n"
        "    name = args[args.index('--run-command-name') + 1]\n"
        "    resource = Path(os.environ['AZ_LOG'] + '.' + name)\n"
        "    if resource.exists():\n"
        "        print(resource.read_text())\n"
        "    else:\n"
        "        print('ERROR: (ResourceNotFound) no prior command', file=sys.stderr)\n"
        "        raise SystemExit(1)\n"
        "if args[:3] == ['vm', 'run-command', 'create']:\n"
        "    message = json.loads(Path(os.environ['AZ_RUN_COMMAND']).read_text())"
        "['value'][0]['message']\n"
        "    output = message.split('[stdout]\\n', 1)[1].split('\\n\\n[stderr]', 1)[0]\n"
        "    resource = {'properties': {'provisioningState': 'Succeeded',"
        " 'instanceView': {'executionState': 'Succeeded', 'exitCode': 0,"
        " 'output': output, 'error': ''}}}\n"
        "    Path(os.environ['AZ_LOG'] + '.' + args[args.index('--run-command-name') + 1])"
        ".write_text(json.dumps(resource))\n"
        "",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_RUN_COMMAND": str(tmp_path / "run-command.json"),
        "AZURE_LOCATION": "eastus",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_SITE=rg-test; site_nodes_running() { :; }; '
            "site_node_diagnostics vm-cp-site-r0b1a2c-0",
            "bash",
            str(COMMANDS / "_site.sh"),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    for part in parts:
        assert f"Node {part}:\ncontainers not ready or restarted:\nline" in result.stdout
    calls = [
        json.loads(line) for line in (tmp_path / "az.log").read_text(encoding="utf-8").splitlines()
    ]
    creates = [call for call in calls if call[:3] == ["vm", "run-command", "create"]]
    assert len(creates) == 1
    assert creates[0][creates[0].index("--run-command-name") + 1] == "cp-site-node-diagnostics"
    script = creates[0][creates[0].index("--script") + 1]
    for part in parts:
        assert f"printf 'Node {part}:" in script
    assert all(call[call.index("--async-execution") + 1] == "true" for call in creates)
    assert all(call[call.index("--timeout-in-seconds") + 1] == "300" for call in creates)


@pytest.mark.parametrize(
    ("cluster", "power", "operation"),
    [
        ("Connected", "PowerState/running", "site-node-diagnostics"),
        ("Connected", "PowerState/deallocated", None),
        ("Offline", "PowerState/running", "site-node-boot"),
        ("Offline", "PowerState/deallocated", None),
    ],
)
def test_failure_report_bounds_run_commands_and_skips_stopped_nodes(
    tmp_path: Path, cluster: str, power: str, operation: str | None
) -> None:
    script = r"""
source "$1"
CP_RUN_ID=r1a2b3c
CP_NAME_PREFIX=cp
RG_SITE=rg-site
SITE_STACK=cp-site-r1a2b3c
CP_DEADLINE=$((SECONDS + 60))
cp_stack_state() { echo succeeded; }
site_node_power_states() { printf 'vm-cp-site-r1a2b3c-0\t%s\n' "$POWER"; }
site_monitoring_state() { :; }
cp_bounded() { "$@"; }
cp_vm_run_command() {
  printf '%s %s\n' "$3" "$CP_VM_RUN_COMMAND_TIMEOUT_SECONDS" >> "$CALLS"
  jq -cn '{value:[{message:"[stdout]\nboot\tcloud-init\tdone\n[stderr]"}]}'
}
az() {
  case "$1 $2" in
    "connectedk8s show") echo "$CLUSTER" ;;
    "k8s-configuration flux") echo '[]' ;;
    "vm list")
      echo '[{"name":"vm-cp-site-r1a2b3c-0","tags":{"run":"r1a2b3c","layer":"site"}}]' ;;
    "vm boot-diagnostics") : ;;
    *) return 1 ;;
  esac
}
site_report_state
"""
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(COMMANDS / "_site.sh")],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {"CALLS": str(calls), "CLUSTER": cluster, "POWER": power, "CP_MAX_MINUTES": ""},
        timeout=10,
    )
    if operation is None:
        assert not calls.exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        recorded = calls.read_text(encoding="utf-8").splitlines()
        assert len(recorded) == 1
        name, limit = recorded[0].split()
        assert name == operation
        assert 0 < int(limit) <= 60


def test_node_logs_show_the_newest_pod_of_each_unfinished_job_first(tmp_path: Path) -> None:
    env = _node_environment(tmp_path)
    env["FAKE_NAMESPACES"] = "decision-service flux-system"
    output = _node_script("_site-node-logs.sh", env)
    assert output.index("jobs not succeeded") < output.index("containers (namespace")
    assert "model-serving model-fetch (Running):" in output
    assert "  model-fetch: qwen2.5-1.5b-instruct model.safetensors 512 MiB" in output
    assert "local-data provision-local (Failed):" in output
    assert (
        "  failed:provisioning step=migrations error=ProgrammingError sql=102 from <ip>" in output
    )
    assert "10.42.0.9" not in output
    assert "tier-a-tests tier-a-e2e-29412346 (no pod)" in output
    assert "ledger-verification" not in output
    assert "decision-service decision-service:" in output
    assert len(output.encode()) < 4096


def test_node_states_show_scheduling_messages_and_count_repeated_containers(
    tmp_path: Path,
) -> None:
    env = _node_environment(tmp_path)
    env["FAKE_NAMESPACES"] = "local-data model-serving"
    output = _node_script("_site-node-states.sh", env)
    assert (
        "3x local-data provision-local ready=false restarts=0 waiting= last=/ now=Error" in output
    )
    assert output.count("local-data provision-local ready=false") == 1
    assert "local-data sql ready=true restarts=1" in output
    assert "scheduling failures (namespace, pod, message):" in output
    assert "model-serving model-fetch-x2k4p 0/1 nodes are available: 1 Insufficient cpu." in output
    assert output.count("Insufficient cpu") == 1
    assert len(output.encode()) < 4096
