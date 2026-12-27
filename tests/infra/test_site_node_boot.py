"""Content-free node evidence when a cloud site has no Arc connection."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"
SCRIPT = COMMANDS / "_site-node-boot.sh"
ENDPOINTS = (
    "registry",
    "arc-resource-manager",
    "arc-dataplane",
    "arc-login",
    "arc-identity",
    "arc-notification",
    "entra-login",
    "entra-legacy",
    "entra-sts",
    "arc-images",
)


def _report(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    dns: str = '["10.20.30.40"]',
    https: int = 0,
    missing: bool = False,
    boot: str = "first-boot: arc failed\n",
    log: str = "",
    role: str = "server",
    proxy: bool = False,
) -> tuple[dict[str, str], list[list[str]]]:
    source = SCRIPT.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    calls = []

    def read(path: Path, **_kwargs: Any) -> str:
        if missing:
            raise FileNotFoundError
        if str(path).endswith("/settings"):
            return (
                "SITE_REGISTRY='secret-canary.azurecr.io'\n"
                "SITE_LOCATION='swedencentral'\n"
                f"SITE_NODE_ROLE='{role}'\n"
                + (
                    "SITE_EGRESS_PROXY='http://proxy.internal:3128'\n"
                    "SITE_EGRESS_NO_PROXY='localhost,127.0.0.1'\n"
                    if proxy
                    else ""
                )
                + "SITE_REGISTRY_TOKEN='secret-canary'\n"
                "SITE_LOCATION=$(touch /tmp/must-not-execute)\n"
            )
        return boot if str(path).endswith("cloud-init-output.log") else log

    def run(arguments: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        assert kwargs["capture_output"] and kwargs["timeout"] <= 11
        if missing:
            raise FileNotFoundError
        code = 0
        if arguments[0] == "cloud-init":
            output = '{"status":"error","errors":["secret-canary"]}'
            code = 2
        elif arguments[0] == "hostname":
            output = "node-0"
        elif arguments[0] == "systemctl":
            output = "failed"
            code = 3
        elif "node" in arguments:
            output = json.dumps(
                {
                    "metadata": {"name": "node-0"},
                    "status": {"conditions": [{"type": "Ready", "status": "False"}]},
                }
            )
        elif "namespaces" in arguments:
            output = '{"items":[{"metadata":{"name":"azure-arc"}}]}'
        elif "deployments" in arguments:
            output = json.dumps(
                {
                    "items": [
                        {"spec": {"replicas": 1}, "status": {"readyReplicas": 1}},
                        {"spec": {"replicas": 2}, "status": {"readyReplicas": 1}},
                    ]
                }
            )
        elif arguments[0] == "curl":
            if proxy:
                assert kwargs["env"]["HTTPS_PROXY"] == "http://proxy.internal:3128"
                assert kwargs["env"]["no_proxy"] == "localhost,127.0.0.1"
            if https == -1:
                raise subprocess.TimeoutExpired(arguments, 11)
            output, code = "secret-canary", https
        else:
            if dns == "timeout":
                raise subprocess.TimeoutExpired(arguments, 10)
            output = dns
        return subprocess.CompletedProcess(arguments, code, output, "secret-canary")

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(shutil, "which", lambda _name: None if missing else "/bin/k3s")
    exec(compile(source, str(SCRIPT), "exec"), {})  # noqa: S102
    captured = capsys.readouterr()
    assert captured.err == ""
    assert "secret-canary" not in captured.out
    assert "10.20.30.40" not in captured.out
    assert len(captured.out.encode()) < 4096
    rows = [line.split("\t") for line in captured.out.splitlines()]
    assert all(len(row) == 3 and row[0] == "boot" for row in rows)
    states = {row[1]: row[2] for row in rows}
    assert len(states) == len(rows) == 28
    return states, calls


def test_fixed_node_script_uses_bash_without_jq_or_writes() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert source.splitlines()[0] == "#!/usr/bin/env bash"
    assert not re.search(r"\bjq\b", source)
    assert "source " not in source
    assert not re.search(r"\b(write_text|write_bytes|touch|mkdir|unlink)\b", source)


@pytest.mark.parametrize(
    ("dns", "https", "resolution", "answer"),
    [
        ('["10.20.30.40"]', 0, "private", "yes"),
        ('["8.8.8.8"]', 7, "public", "no"),
        ('["fd00::1"]', 28, "private", "timeout"),
        ("not-json secret-canary", 6, "none", "no"),
        ("timeout", -1, "none", "timeout"),
    ],
)
def test_probe_results_are_fixed_and_masked(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    dns: str,
    https: int,
    resolution: str,
    answer: str,
) -> None:
    states, calls = _report(monkeypatch, capsys, dns=dns, https=https)
    assert states["cloud-init"] == "error"
    assert states["first-failed-stage"] == "arc"
    assert states["k3s-installed"] == "yes"
    assert states["k3s-service"] == "failed"
    assert states["node-ready"] == "False"
    assert states["arc-namespace"] == "yes"
    assert states["arc-deployments-ready"] == "1/2"
    assert states["first-boot-exit"] == "unknown"
    for endpoint in ENDPOINTS:
        assert states[f"{endpoint}-dns"] == resolution
        assert states[f"{endpoint}-https"] == answer
    curls = [call for call in calls if call[0] == "curl"]
    assert len(curls) == len(ENDPOINTS)
    assert all(call[call.index("--max-time") + 1] == "10" for call in curls)
    assert any("https://swedencentral.dp.kubernetesconfiguration.azure.com/" in c for c in curls)
    assert any("https://login.microsoftonline.com/" in c for c in curls)


@pytest.mark.parametrize(
    ("boot", "log", "failed", "code"),
    [
        ("first-boot: done\n", "", "none", "0"),
        ("first-boot: secret-canary failed\n", "", "unknown", "unknown"),
        (
            "first-boot: tools failed\nfirst-boot: arc failed\n",
            "Command: ['/var/lib/cloud/instance/scripts/runcmd']\nExit code: 17\n",
            "tools",
            "17",
        ),
    ],
)
def test_only_allowlisted_stages_and_recorded_exit_status_leave_the_node(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    boot: str,
    log: str,
    failed: str,
    code: str,
) -> None:
    states, _ = _report(monkeypatch, capsys, boot=boot, log=log)
    assert states["first-failed-stage"] == failed
    assert states["first-boot-exit"] == code


def test_early_boot_without_tools_or_files_still_prints_each_result(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    states, _ = _report(monkeypatch, capsys, missing=True)
    assert states["cloud-init"] == "unknown"
    assert states["k3s-installed"] == "no"
    assert states["arc-namespace"] == "unknown"
    assert states["first-boot-exit"] == "unknown"


def test_agent_reads_its_own_ready_condition_with_the_kubelet_identity(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    states, calls = _report(monkeypatch, capsys, role="agent")
    assert states["node-ready"] == "False"
    assert ["systemctl", "is-active", "k3s-agent"] in calls
    ready = next(call for call in calls if "node" in call)
    assert ready[ready.index("--kubeconfig") + 1] == (
        "/var/lib/rancher/k3s/agent/kubelet.kubeconfig"
    )
    assert ready[ready.index("node") + 1] == "node-0"


def test_https_probes_use_the_same_egress_proxy_as_first_boot(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    states, _ = _report(monkeypatch, capsys, proxy=True)
    assert states["entra-login-https"] == "yes"


@pytest.mark.parametrize("remaining", [0, 7, 400])
def test_run_command_obeys_remaining_deadline_and_filters_output(remaining: int) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            r"""
set -euo pipefail
source "$1"
RG_SITE=rg CP_RUN_ID=r123abc
cp_remaining() { echo "$2"; }
""".replace('echo "$2"', f"echo {remaining}")
            + r"""
cp_bounded() {
  echo '[{"name":"vm-cp-site-r123abc-0","tags":{"run":"r123abc","layer":"site"}},
         {"name":"vm-cp-site-r123abc-app-0","tags":{"run":"r123abc","layer":"site"}},
         {"name":"vm-cp-site-r123abc-1","tags":{"run":"other","layer":"site"}},
         {"name":"vm-cp-site-r123abc-2","tags":{"run":"r123abc","layer":"other"}}]'
}
az() {
  case "$1 $2" in
    "vm list") echo '[{"name":"vm-cp-site-r123abc-0"},{"name":"vm-cp-site-r123abc-app-0"}]' ;;
    "vm get-instance-view") echo PowerState/running ;;
    *) return 1 ;;
  esac
}
site_node_script() {
  printf 'CALL %s %s %s\n' "$1" "$2" "$3" >&2
  printf 'boot\tregistry-https\ttimeout\nboot\tregistry-dns\t10.20.30.40\n'
  printf 'boot\tsecret-canary\tprivate\nsecret-canary\n'
}
site_node_boot_diagnostics
""",
            "bash",
            str(COMMANDS / "_site.sh"),
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "secret-canary" not in result.stdout
    assert "10.20.30.40" not in result.stdout
    if remaining:
        assert "| 1 | registry-https | timeout |" in result.stdout
        assert "| 2 | registry-https | timeout |" in result.stdout
        assert result.stderr.splitlines() == [
            f"CALL vm-cp-site-r123abc-{suffix} {SCRIPT} {min(remaining, 300)}"
            for suffix in ("0", "app-0")
        ]
    else:
        assert "| 1 | Run Command | unavailable |" in result.stdout
        assert "| 2 | Run Command | unavailable |" in result.stdout
        assert result.stderr == ""
