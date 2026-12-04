"""Tests for the node diagnostics of a failed site deployment."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"
FAKE_K3S = r"""#!/usr/bin/env bash
args="$*"
case "$args" in
  *"get namespaces"*)
    printf '%s' "${FAKE_NAMESPACES:-}" ;;
  *"get ocirepositories.source.toolkit.fluxcd.io -A"*)
    printf 'flux-system OCIRepository/platform ready=False reason=VerificationError\n'
    printf 'decision-service OCIRepository/release-decision-service ready=True '
    printf 'reason=Succeeded\n' ;;
  *"get kustomizations.kustomize.toolkit.fluxcd.io -A"*)
    printf 'decision-service Kustomization/release-decision-service-workload ready=False '
    printf 'reason=HealthCheckFailed\n' ;;
  *"get pods -n decision-service -o go-template"*)
    printf 'decision-service-7c9f8d6b5d-x2k4p decision-service false 2\n' ;;
  *"get pods -n decision-service -o jsonpath"*)
    printf 'decision-service decision-service ready=false restarts=2 '
    printf 'waiting=CrashLoopBackOff last=Error/1\n' ;;
  *"logs -n decision-service decision-service-7c9f8d6b5d-x2k4p"*"--previous"*)
    printf 'info started\nerror: database login failed\n' ;;
  *"get pods -n flux-system -o go-template"*)
    printf 'fluxconfig-agent-6d58ddd4fb-9dkms fluxconfig-agent false 0\n'
    printf 'fluxconfig-agent-6d58ddd4fb-9dkms fluxconfig-controller true 0\n'
    printf 'helm-controller-5bb85cfdbf-svwlt manager false 3\n' ;;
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
  *"get pods -n kube-system -o jsonpath"*)
    printf 'kube-system azure-policy ready=false restarts=7 waiting=CrashLoopBackOff last=Error/2\n'
    ;;
  *"get pods -n"*"-o jsonpath"*) ;;
  *"get events -A"*)
    printf 'flux-system Pod/fluxconfig-agent-6d58ddd4fb-9dkms Unhealthy\n'
    printf 'flux-system Pod/fluxconfig-agent-6d58ddd4fb-9dkms Unhealthy\n'
    printf 'kube-system Pod/azure-policy-8548f64675-4kw4k BackOff\n'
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
    assert output.count("fatal: unable to start") == 3
    assert len(output.encode()) < 4096


def test_node_states_list_flux_objects_and_application_namespaces(tmp_path: Path) -> None:
    env = {
        **_node_environment(tmp_path),
        "FAKE_NAMESPACES": "flux-system decision-service kube-system",
    }
    output = _node_script("_site-node-states.sh", env)
    assert "flux-system OCIRepository/platform ready=False reason=VerificationError" in output
    assert "release-decision-service-workload ready=False reason=HealthCheckFailed" in output
    assert "release-decision-service ready=True" not in output
    assert "decision-service decision-service ready=false restarts=2" in output
    assert len(output.encode()) < 4096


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


def test_failure_report_prints_the_node_diagnostics_of_run_command(tmp_path: Path) -> None:
    message = "Enable succeeded: \n[stdout]\ncontainers not ready or restarted:\nline\n\n[stderr]\n"
    response = {"value": [{"code": "ProvisioningState/succeeded", "message": message}]}
    (tmp_path / "run-command.json").write_text(json.dumps(response), encoding="utf-8")
    az = tmp_path / "az"
    az.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "$*" >> "$AZ_LOG"\n'
        'if [ "$1 $2 $3" = "vm run-command invoke" ]; then cat "$AZ_RUN_COMMAND"; fi\n',
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_RUN_COMMAND": str(tmp_path / "run-command.json"),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_SITE=rg-test; site_node_diagnostics vm-cp-site-r0b1a2c-0',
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
    assert "Node states:\ncontainers not ready or restarted:\nline" in result.stdout
    assert "Node logs:\ncontainers not ready or restarted:\nline" in result.stdout
    calls = (tmp_path / "az.log").read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2
    assert all("--command-id RunShellScript" in call for call in calls)
    assert any("_site-node-states.sh" in call for call in calls)
    assert any("_site-node-logs.sh" in call for call in calls)


def test_failure_report_runs_node_diagnostics_only_for_a_connected_cluster() -> None:
    source = (COMMANDS / "_site.sh").read_text(encoding="utf-8")
    assert '[ "$cluster_state" != Connected ] || site_node_diagnostics "$vm_name"' in source
