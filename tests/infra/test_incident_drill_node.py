# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/tier-a/incident_drill.sh"
RUN = "t1a2b3c"
CASE = "case-0123456789ABCDEFGHJKMNPQRS"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
HOLD = "lh-0123456789ABCDEFGHJKMNPQRS"
TIME = "2026-12-04T11:00:00Z"
SWITCHES = ("true", "false", "true", "false")


@pytest.fixture
def node(tmp_path: Path) -> dict[str, str]:
    binary = tmp_path / "bin"
    binary.mkdir()
    (binary / "k3s").write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
a = sys.argv[1:]
with Path(os.environ["CALLS"]).open("a") as f:
    f.write(json.dumps(a) + "\\n")
# Like the real k3s binary, only the kubectl subcommand accepts kubectl arguments.
if not a or a[0] != "kubectl":
    sys.exit(1)
if "cronjob" in a:
    print(Path(os.environ["CRON"]).read_text())
elif "create" in a:
    Path(os.environ["JOB"]).write_text(sys.stdin.read())
elif "get" in a and "job" in a:
    print(os.environ.get("JOB_STATUS", '{"status":{"active":1}}'))
elif "pods" in a:
    print(os.environ.get("PODS", '{"items":[{"metadata":{"name":"pod-1"}}]}'))
elif "logs" in a:
    print(os.environ.get("LOGS", ""))
""",
        encoding="utf-8",
    )
    (binary / "k3s").chmod(0o755)
    names = (
        "SITE_TEST_RUN",
        "INCIDENT_DRILL_STARTED_AT",
        "INCIDENT_DRILL_DECISION_TYPE",
        "INCIDENT_DRILL_CASE_ID",
        "INCIDENT_DRILL_DECISION_ID",
        "INCIDENT_DRILL_HOLD_ID",
        "INCIDENT_DRILL_SWITCH_AGENTSTEP",
        "INCIDENT_DRILL_SWITCH_R3",
        "INCIDENT_DRILL_SWITCH_INTAKE",
        "INCIDENT_DRILL_SWITCH_SUSPENDED",
        "INCIDENT_DRILL_UNIT",
        "INCIDENT_DRILL_CLEARANCE",
    )
    cron = {
        "spec": {
            "jobTemplate": {
                "spec": {
                    "backoffLimit": 0,
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": "incident-drill",
                                    "env": [{"name": name, "value": ""} for name in names],
                                }
                            ]
                        }
                    },
                }
            }
        }
    }
    (tmp_path / "cron.json").write_text(json.dumps(cron), encoding="utf-8")
    return os.environ | {
        "PATH": f"{binary}:{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"),
        "CRON": str(tmp_path / "cron.json"),
        "JOB": str(tmp_path / "job.json"),
    }


def invoke(node: dict[str, str], *args: str) -> tuple[subprocess.CompletedProcess[str], dict]:
    completed = subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        check=False,
        text=True,
        env=node,
        timeout=30,
    )
    assert len(completed.stdout.splitlines()) == 1
    assert not completed.stderr
    return completed, json.loads(completed.stdout)


def calls(node: dict[str, str]) -> list[list[str]]:
    path = Path(node["CALLS"])
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def settings(phase: str) -> tuple[str, ...]:
    return (
        TIME,
        "hello-decision",
        CASE if phase in {"preserve", "reinstate", "close"} else "",
        DECISION if phase in {"preserve", "reinstate", "close"} else "",
        HOLD if phase in {"reinstate", "close"} else "",
        *(SWITCHES if phase in {"preserve", "reinstate", "close"} else ("", "", "", "")),
        "sample",
        "DC2",
    )


def test_start_clones_phase_job_with_ids_and_switch_settings(node: dict[str, str]) -> None:
    completed, result = invoke(node, "start", RUN, "reinstate", *settings("reinstate"))
    assert completed.returncode == 0
    assert result == {"action": "start", "outcome": "started", "phase": "reinstate", "run": RUN}
    assert calls(node) and all(call[0] == "kubectl" for call in calls(node))
    job = json.loads(Path(node["JOB"]).read_text())
    assert job["metadata"]["name"] == f"tier-a-incident-drill-{RUN}-reinstate"
    assert job["metadata"]["labels"]["critical-path/test-kind"] == "incident-drill"
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["args"] == ["reinstate"]
    assert {item["name"]: item["value"] for item in container["env"]} == {
        "SITE_TEST_RUN": RUN,
        "INCIDENT_DRILL_STARTED_AT": TIME,
        "INCIDENT_DRILL_DECISION_TYPE": "hello-decision",
        "INCIDENT_DRILL_CASE_ID": CASE,
        "INCIDENT_DRILL_DECISION_ID": DECISION,
        "INCIDENT_DRILL_HOLD_ID": HOLD,
        "INCIDENT_DRILL_SWITCH_AGENTSTEP": "true",
        "INCIDENT_DRILL_SWITCH_R3": "false",
        "INCIDENT_DRILL_SWITCH_INTAKE": "true",
        "INCIDENT_DRILL_SWITCH_SUSPENDED": "false",
        "INCIDENT_DRILL_UNIT": "sample",
        "INCIDENT_DRILL_CLEARANCE": "DC2",
    }


@pytest.mark.parametrize(
    "args",
    [
        ("bad", RUN),
        ("remove", "t12345;"),
        ("start", RUN, "record", "", *settings("record")[1:]),
        ("start", RUN, "unknown", *settings("record")),
        ("start", RUN, "preserve", *settings("record")),
        ("start", RUN, "contain", TIME, "wrong", "", "", "", "", "", "", "", "DC2"),
        ("status", RUN, "unknown"),
        ("remove", "invalid"),
    ],
)
def test_invalid_arguments_never_call_k3s(node: dict[str, str], args: tuple[str, ...]) -> None:
    completed, result = invoke(node, *args)
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []


def test_status_drops_unexpected_lines_and_bounds_output(node: dict[str, str]) -> None:
    valid = {
        "run": RUN,
        "phase": "record",
        "step": "phase",
        "outcome": "passed",
    }
    unsafe = {**valid, "step": "record", "outcome": "passed", "proposal": "sensitive"}
    node["LOGS"] = "\n".join([json.dumps(unsafe), "not json", json.dumps(valid), "x" * 4097])
    completed, result = invoke(node, "status", RUN, "record")
    assert completed.returncode == 0
    assert result["state"] == "running"
    assert result["lines"] == [valid]
    assert all(call[0] == "kubectl" for call in calls(node))
    assert "sensitive" not in completed.stdout
    assert len(completed.stdout.encode()) <= 4096


def test_remove_scopes_incident_drill_jobs(node: dict[str, str]) -> None:
    node["PODS"] = '{"items":[]}'
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 0
    assert result["outcome"] == "removed"
    assert calls(node)[0] == [
        "kubectl",
        "-n",
        "tier-a-tests",
        "delete",
        "jobs",
        "-l",
        f"critical-path/test-run={RUN},critical-path/test-kind=incident-drill",
        "--ignore-not-found",
        "--cascade=foreground",
        "--wait=true",
        "--timeout=180s",
    ]
