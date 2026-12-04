# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODE_SCRIPT = ROOT / "scripts/tier-a/tier_a_e2e.sh"
AZURE_SCRIPT = ROOT / "scripts/azure-ops.d/tier-a-e2e.sh"
RUN = "t1a2b3c"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
HANDOFF = "ho-0123456789ABCDEFGHJKMNPQRS"


def _fake_node(tmp_path: Path, logs: str = "") -> tuple[dict[str, str], Path]:
    binary = tmp_path / "bin"
    binary.mkdir()
    calls = tmp_path / "calls.jsonl"
    fake_k3s = binary / "k3s"
    fake_k3s.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
Path(os.environ["K3S_LOG"]).open("a").write(json.dumps(args) + "\\n")
if "get cronjob" in " ".join(args):
    print(json.dumps({
        "spec": {"jobTemplate": {"spec": {
            "template": {"spec": {"containers": [{
                "name": "e2e", "env": [
                    {"name":"SITE_TEST_RUN","value":""},
                    {"name":"TIER_A_E2E_STARTED_AT","value":""},
                    {"name":"TIER_A_E2E_RECORD_ID","value":""}
                ]
            }]}}
        }}}
    }))
elif "get pods" in " ".join(args):
    print("e2e-pod")
elif "logs" in " ".join(args):
    print(os.environ.get("K3S_LOGS", ""))
elif "create -f -" in " ".join(args):
    print(sys.stdin.read(), file=Path(os.environ["K3S_JOB"]).open("w"))
elif "get job" in " ".join(args):
    if os.environ.get("K3S_JOB_EXISTS") == "true":
        raise SystemExit(0)
    raise SystemExit(1)
"""
    )
    fake_k3s.chmod(0o755)
    return (
        os.environ
        | {
            "PATH": f"{binary}:{os.environ['PATH']}",
            "K3S_LOG": str(calls),
            "K3S_JOB": str(tmp_path / "job.json"),
            "K3S_LOGS": logs,
        },
        calls,
    )


def _run(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(NODE_SCRIPT), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


def test_node_runner_creates_job_with_run_settings_and_removes_it(tmp_path: Path) -> None:
    environment, calls = _fake_node(tmp_path)
    result = _run(
        environment,
        "start",
        RUN,
        "2026-12-04T11:00:00Z",
        "sample-record:R-17",
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["outcome"] == "started"
    job = json.loads(Path(environment["K3S_JOB"]).read_text())
    container = job["spec"]["template"]["spec"]["containers"][0]
    settings = {item["name"]: item["value"] for item in container["env"]}
    assert settings == {
        "SITE_TEST_RUN": RUN,
        "TIER_A_E2E_STARTED_AT": "2026-12-04T11:00:00Z",
        "TIER_A_E2E_RECORD_ID": "sample-record:R-17",
    }

    removed = _run(environment, "remove", RUN)
    assert removed.returncode == 0
    assert json.loads(removed.stdout)["outcome"] == "removed"
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any("create" in command for command in commands)
    assert any("delete" in command for command in commands)


def test_node_runner_filters_status_logs_and_caps_content(
    tmp_path: Path,
) -> None:
    environment, _ = _fake_node(
        tmp_path,
        "\n".join(
            [
                json.dumps(
                    {
                        "run": RUN,
                        "step": "handed-off",
                        "outcome": "passed",
                        "decisionId": DECISION,
                        "handoffId": HANDOFF,
                    }
                ),
                '{"run":"wrong","step":"ledger","outcome":"passed"}',
                json.dumps({"run": RUN, "step": "ledger", "outcome": "passed", "token": "secret"}),
                "not json",
            ]
        ),
    )
    result = _run(environment, "status", RUN)
    assert result.returncode == 0
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["handoffId"] == HANDOFF
    assert "secret" not in result.stdout


def test_node_runner_refuses_bad_arguments_before_kubectl(tmp_path: Path) -> None:
    environment, calls = _fake_node(tmp_path)
    result = _run(environment, "start", RUN, "not-a-time", "record")
    assert result.returncode == 2
    assert json.loads(result.stdout)["outcome"] == "arguments"
    assert not calls.exists()


def test_azure_runner_rejects_bad_arguments_before_azure_calls(tmp_path: Path) -> None:
    environment = os.environ | {"PATH": os.environ["PATH"]}
    result = subprocess.run(
        ["bash", str(AZURE_SCRIPT), "bad"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Invalid site run ID" in result.stdout


def test_azure_runner_requires_a_successful_site_stack(tmp_path: Path) -> None:
    binary = tmp_path / "bin"
    binary.mkdir()
    calls = tmp_path / "az.log"
    az = binary / "az"
    az.write_text(
        """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
Path(os.environ["AZ_LOG"]).open("a").write(" ".join(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    print("Failed")
else:
    raise SystemExit(2)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    environment = os.environ | {
        "AZ_LOG": str(calls),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{binary}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(AZURE_SCRIPT), "r123abc"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 1
    assert "site stack must have succeeded" in result.stdout
    assert calls.read_text(encoding="utf-8").count("stack group show") == 1


def test_azure_runner_scopes_partner_access_and_bounds_protocol_waits() -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    assert 'partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls' in source
    assert '--scope "${key_vault_id}/secrets/${secret}"' in source
    assert "SECONDS - proposal_started >= 1800" in source
    assert "SECONDS - handoff_started >= 300" in source
    assert "SECONDS - closure_started >= 1200" in source
    assert "SECONDS - ledger_started_at >= 900" in source
    assert "remove_role_assignments" in source
    assert "2>&1 | cp_sanitise" in source
