# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NODE_SCRIPT = ROOT / "scripts/tier-a/site_flow_state.sh"
DISPATCHER = ROOT / "scripts/azure-ops.sh"


def _fake_k3s(tmp_path: Path, *, pod: str = "sql-0") -> dict[str, str]:
    binary = tmp_path / "bin"
    binary.mkdir()
    fake = binary / "k3s"
    fake.write_text(
        """#!/usr/bin/env bash
if [[ " $* " == *" get pods "* ]]; then
  printf '%s' "$FAKE_POD"
  exit 0
fi
if [[ " $* " == *" get replicasets "* ]]; then
  printf '%s' "${FAKE_REPLICASETS:-}"
  exit 0
fi
if [[ " $* " == *" get events "* ]]; then
  printf '%b' "${FAKE_EVENTS:-}"
  exit 0
fi
if [[ " $* " == *" logs "* ]]; then
  printf '%b' "${FAKE_LOGS:-}"
  exit 0
fi
sql="$(cat)"
printf '%s\\n' "$*" >>"$FAKE_LOG"
case "$sql" in
  *ops.inbox_entry*) printf '%s\\n' '2026-12-06T07:46:54|hello.candidate|rejected|1|DC1' ;;
  *log.audit_record*)
    printf '%s\\n' '2026-12-06T07:46:55|candidate.rejected|not-found'
    printf '%s\\n' '2026-12-06T07:46:55|case.opened|{"text":"secret-canary payload"}'
    ;;
  *ops.workflow_case*) ;;
esac
""",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return os.environ | {
        "PATH": f"{os.environ['PATH']}:{binary}",
        "FAKE_POD": pod,
        "FAKE_LOG": str(tmp_path / "k3s.log"),
    }


def test_node_script_prints_codes_and_withholds_other_values(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(NODE_SCRIPT)],
        capture_output=True,
        check=False,
        text=True,
        env=_fake_k3s(tmp_path),
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "inbox\t2026-12-06T07:46:54\thello.candidate\trejected\t1\tDC1" in lines
    assert "audit\t2026-12-06T07:46:55\tcandidate.rejected\tnot-found" in lines
    assert "audit\t2026-12-06T07:46:55\tcase.opened\t(withheld)" in lines
    assert not any(line.startswith("cases\t") for line in lines)
    assert "secret-canary" not in result.stdout
    calls = (tmp_path / "k3s.log").read_text(encoding="utf-8")
    assert "exec -i sql-0 -c sql" in calls
    assert "MSSQL_SA_PASSWORD" in calls
    assert "SQLCMDPASSWORD=" not in calls.replace('SQLCMDPASSWORD="$MSSQL_SA_PASSWORD"', "")


def test_node_script_reports_a_missing_sql_pod(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(NODE_SCRIPT)],
        capture_output=True,
        check=False,
        text=True,
        env=_fake_k3s(tmp_path, pod=""),
        timeout=30,
    )
    assert result.returncode == 0
    assert result.stdout == "error\tsql-pod-missing\n"


def test_command_refuses_invalid_run_before_any_azure_call(tmp_path: Path) -> None:
    result = subprocess.run(
        ["bash", str(DISPATCHER), "/azure site-flow-state R1A2B3C"],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"AZURE_RESOURCE_GROUP": "rg", "AZURE_LOCATION": "swedencentral"},
        timeout=30,
    )
    assert result.returncode != 0
    assert "Usage: /azure site-flow-state <run>" in result.stdout


def test_node_script_prints_event_kinds_and_failure_line_counts(tmp_path: Path) -> None:
    environment = _fake_k3s(tmp_path) | {
        "FAKE_EVENTS": (
            "2026-12-06T20:31:30Z\\tPod\\tUnhealthy\\t4\\tReadiness probe failed: Get "
            '\\"https://10.42.0.7:8443/readyz\\": context deadline exceeded'
            "\\tdecision-service-5d8f9c7b6-abcde\\n"
            "2026-12-06T20:31:50Z\\tPod\\tUnhealthy\\t2\\tReadiness probe failed: HTTP probe "
            "failed with statuscode: 503\\tdecision-service-5d8f9c7b6-abcde\\n"
            "2026-12-06T20:32:00Z\\tPod\\tKilling\\t1\\tStopping container secret-canary"
            "\\tdecision-service-5d8f9c7b6-abcde\\n"
            "2026-12-06T20:33:00Z\\tPod\\tStarted\\t1\\tStarted container\\tledger-29999-xyz12\\n"
        ),
        "FAKE_LOGS": (
            "Readiness failed: database\\n"
            '{"message": "Readiness failed: database"}\\n'
            "Background operation failed: KeyError secret-canary/value\\n"
        ),
    }
    result = subprocess.run(
        ["bash", str(NODE_SCRIPT)],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "events\t2026-12-06T20:31:30\tPod\tUnhealthy\t4\treadiness\ttimeout" in lines
    assert "events\t2026-12-06T20:31:50\tPod\tUnhealthy\t2\treadiness\tstatus-503" in lines
    assert "events\t2026-12-06T20:32:00\tPod\tKilling\t1\t-\t-" in lines
    assert not any(line.startswith("events\t2026-12-06T20:33:00") for line in lines)
    assert "service\t2\tReadiness failed: database" in lines
    assert "service\t1\tBackground operation failed: KeyError secret-canary" in lines
    assert "10.42.0.7" not in result.stdout
    assert "/value" not in result.stdout


def test_node_script_names_the_template_fields_of_the_newest_revision(tmp_path: Path) -> None:
    def replica_set(revision: str, created: str, value: str) -> dict[str, object]:
        return {
            "metadata": {
                "creationTimestamp": created,
                "annotations": {"deployment.kubernetes.io/revision": revision},
            },
            "status": {"replicas": 1 if revision == "8" else 0},
            "spec": {
                "template": {
                    "metadata": {
                        "labels": {"pod-template-hash": revision},
                        "annotations": {"example.test/applied-at": value},
                    },
                    "spec": {
                        "containers": [
                            {"name": "decision-service", "env": [{"name": "A", "value": "1"}]}
                        ]
                    },
                }
            },
        }

    environment = _fake_k3s(tmp_path) | {
        "FAKE_REPLICASETS": json.dumps(
            {
                "items": [
                    replica_set("8", "2026-12-06T20:39:52Z", "secret-canary-2"),
                    replica_set("7", "2026-12-06T20:31:40Z", "secret-canary-1"),
                ]
            }
        )
    }
    result = subprocess.run(
        ["bash", str(NODE_SCRIPT)],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert "replicasets\t2026-12-06T20:31:40\t7\t0" in lines
    assert "replicasets\t2026-12-06T20:39:52\t8\t1" in lines
    assert "template\tmetadata.annotations.example.test/applied-at" in lines
    assert not any("pod-template-hash" in line for line in lines)
    assert "secret-canary" not in result.stdout
