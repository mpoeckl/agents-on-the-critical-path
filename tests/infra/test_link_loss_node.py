# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/tier-a/link_loss.sh"
RUN = "t1a2b3c"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
CASE = "case-0123456789ABCDEFGHJKMNPQRS"
MESSAGE = "msg-0123456789ABCDEFGHJKMNPQRS"
CORRELATION = "cor-0123456789ABCDEFGHJKMNPQRS"
TIME = "2026-12-04T11:00:00Z"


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
if os.environ.get("FAIL_COMMAND") and os.environ["FAIL_COMMAND"] in " ".join(a):
    print("sensitive kubernetes error", file=sys.stderr)
    raise SystemExit(1)
if "cronjob" in a:
    print(Path(os.environ["CRON"]).read_text())
elif "create" in a:
    Path(os.environ["JOB"]).write_text(sys.stdin.read())
elif "job" in a:
    print(os.environ.get("JOB_STATUS", '{"status":{"active":1}}'))
elif "pods" in a and "boundary-gateway" in a:
    count_file = Path(os.environ["POLL"])
    n = int(count_file.read_text()) + 1 if count_file.exists() else 0
    count_file.write_text(str(n))
    count = 0 if n == 0 or os.environ.get("NO_RESTART") else 1
    uid = "different" if n and os.environ.get("REPLACED") else "same"
    container = os.environ.get("CONTAINER", "containerd://" + "a" * 64)
    print(json.dumps({"items":[{"metadata":{"uid":uid},"status":{"containerStatuses":[{
        "name":"boundary-gateway","restartCount":count,"containerID":container,
        "state":{"running":{}}
    }]}}]}))
elif "pods" in a:
    sequence = os.environ.get("PODS_SEQUENCE")
    if sequence:
        count_file = Path(os.environ["PODS_POLL"])
        n = int(count_file.read_text()) + 1 if count_file.exists() else 0
        count_file.write_text(str(n))
        outputs = json.loads(sequence)
        print(outputs[min(n, len(outputs) - 1)])
    else:
        print(os.environ.get("PODS", '{"items":[{"metadata":{"name":"pod-1"}}]}'))
elif "logs" in a:
    logs = os.environ.get("LOGS", "").encode()
    limit = next((int(arg.split("=")[1]) for arg in a if arg.startswith("--limit-bytes=")), 0)
    print(logs[-limit:].decode() if limit else logs.decode())
""",
        encoding="utf-8",
    )
    (binary / "k3s").chmod(0o755)
    names = (
        "SITE_TEST_RUN",
        "LINK_LOSS_STARTED_AT",
        "LINK_LOSS_CLOSED_AT",
        "LINK_LOSS_DECISION_TYPE",
        "LINK_LOSS_DECISION_ID",
        "LINK_LOSS_HOLD_SECONDS",
        "LINK_LOSS_UNIT",
        "LINK_LOSS_CLEARANCE",
        "LINK_LOSS_ENDED_AT",
        "LINK_LOSS_RECEIVED",
        "LINK_LOSS_RESTORE_SECONDS",
        "LINK_LOSS_RESTORE_BUDGET",
        "LINK_LOSS_CORRELATION_ID",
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
                                    "name": "link-loss",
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
    (tmp_path / "sitecustomize.py").write_text(
        """import os, socket, time
if os.environ.get("FAKE_CLOCK"):
    import subprocess, types
    # Child processes are awaited with the real clock: a fake sleep inside subprocess would
    # advance the fake clock while a child exits and end the wait before the child has exited.
    subprocess.time = types.SimpleNamespace(
        **{name: getattr(time, name) for name in dir(time) if not name.startswith("__")}
    )
    ticks = [0]
    time.monotonic = lambda: ticks[0]
    def sleep(seconds):
        ticks[0] += seconds
    time.sleep = sleep
if os.environ.get("FAKE_DNS"):
    def resolve(*args):
        if os.environ["FAKE_DNS"] == "unresolved":
            raise socket.gaierror()
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 0))
                for address in os.environ["FAKE_DNS"].split(",")]
    socket.getaddrinfo = resolve
    def connect(*args, **kwargs):
        if os.environ.get("FAKE_PORT") == "blocked":
            raise OSError("sensitive connection error")
        class Connection:
            def __enter__(self): return self
            def __exit__(self, *args): pass
        return Connection()
    socket.create_connection = connect
""",
        encoding="utf-8",
    )
    return os.environ | {
        "PATH": f"{binary}:{os.environ['PATH']}",
        "PYTHONPATH": str(tmp_path),
        "CALLS": str(tmp_path / "calls"),
        "POLL": str(tmp_path / "poll"),
        "PODS_POLL": str(tmp_path / "pods-poll"),
        "CRON": str(tmp_path / "cron.json"),
        "JOB": str(tmp_path / "job.json"),
    }


def invoke(node: dict[str, str], *args: str) -> tuple[subprocess.CompletedProcess[str], dict]:
    if args and args[0] == "start" and len(args) == 10:
        args += (TIME, "may", "600", "600")
    if args and args[0] == "start" and len(args) == 14:
        args += (CORRELATION,)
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


def test_start_clones_template_with_phase_settings_and_run_labels(node: dict[str, str]) -> None:
    completed, result = invoke(
        node, "start", RUN, "resume", TIME, TIME, "hello-decision", "", "300", "sample", "DC2"
    )
    assert completed.returncode == 0
    assert result["outcome"] == "started"
    job = json.loads(Path(node["JOB"]).read_text())
    assert job["metadata"]["name"] == f"tier-a-link-loss-{RUN}-resume"
    assert job["metadata"]["labels"]["critical-path/test-kind"] == "link-loss"
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["args"] == ["resume"]
    assert {item["name"]: item["value"] for item in container["env"]} == {
        "SITE_TEST_RUN": RUN,
        "LINK_LOSS_STARTED_AT": TIME,
        "LINK_LOSS_CLOSED_AT": TIME,
        "LINK_LOSS_DECISION_TYPE": "hello-decision",
        "LINK_LOSS_DECISION_ID": "",
        "LINK_LOSS_HOLD_SECONDS": "300",
        "LINK_LOSS_UNIT": "sample",
        "LINK_LOSS_CLEARANCE": "DC2",
        "LINK_LOSS_ENDED_AT": TIME,
        "LINK_LOSS_RECEIVED": "may",
        "LINK_LOSS_RESTORE_SECONDS": "600",
        "LINK_LOSS_RESTORE_BUDGET": "600",
        "LINK_LOSS_CORRELATION_ID": CORRELATION,
    }


@pytest.mark.parametrize(
    "args",
    [
        ("bad", RUN),
        ("remove", "t12345;"),
        ("start", RUN, "resume", "", TIME, "hello-decision", "", "300", "sample", "DC2"),
        ("start", RUN, "resume", TIME, "", "hello-decision", "", "300", "sample", "DC2"),
        ("start", RUN, "delivery", TIME, "", "hello-decision", "", "300", "sample", "DC2"),
        ("start", RUN, "pause", "", "", "wrong", "", "300", "sample", "DC2"),
        ("start", RUN, "pause", "", "", "hello-decision", "", "-1", "sample", "DC2"),
        ("start", RUN, "pause", "", "", "hello-decision", "", "3601", "sample", "DC2"),
        ("start", RUN, "pause", "", "", "hello-decision", "", "300", "bad unit", "DC2"),
        ("start", RUN, "pause", "", "", "hello-decision", "", "300", "sample", "bad"),
        ("start", RUN, "pause", "secret", "", "hello-decision", "", "300", "sample", "DC2"),
        ("probe", RUN, "bad;secret", "10.0.0.1"),
        ("probe", RUN, "example.org", "::1"),
    ],
)
def test_invalid_arguments_never_call_k3s(node: dict[str, str], args: tuple[str, ...]) -> None:
    completed, result = invoke(node, *args)
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []
    assert "secret" not in completed.stdout


def test_remove_scopes_only_link_loss_jobs(node: dict[str, str]) -> None:
    node["PODS"] = '{"items":[]}'
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 0
    assert result["outcome"] == "removed"
    commands = calls(node)
    assert commands[0] == [
        "kubectl",
        "-n",
        "tier-a-tests",
        "delete",
        "jobs",
        "-l",
        f"critical-path/test-run={RUN},critical-path/test-kind=link-loss",
        "--ignore-not-found",
        "--cascade=foreground",
        "--wait=true",
        "--timeout=180s",
    ]
    assert commands[1:] == [
        [
            "kubectl",
            "-n",
            "tier-a-tests",
            "get",
            "pods",
            "-l",
            f"job-name=tier-a-link-loss-{RUN}-{phase}",
            "-o",
            "json",
        ]
        for phase in ("delivery", "idle", "pause", "received", "restore", "resume")
    ]


def test_remove_waits_until_pods_are_gone(node: dict[str, str]) -> None:
    node["FAKE_CLOCK"] = "1"
    node["PODS_SEQUENCE"] = json.dumps(['{"items":[{}]}', '{"items":[]}'])
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 0
    assert result["outcome"] == "removed"
    assert len(calls(node)) == 8
    assert calls(node)[1] == calls(node)[2]


def test_remove_fails_closed_when_pods_remain(node: dict[str, str]) -> None:
    node["FAKE_CLOCK"] = "1"
    node["PODS"] = '{"items":[{}]}'
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 1
    assert result == {"action": "remove", "run": RUN, "outcome": "failed"}
    assert 2 <= len(calls(node)) <= 91


@pytest.mark.parametrize("response", ["not-json", "{}", '{"items":null}', '{"items":{}}'])
def test_remove_fails_closed_for_invalid_pod_list(node: dict[str, str], response: str) -> None:
    node["PODS"] = response
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 1
    assert result == {"action": "remove", "run": RUN, "outcome": "failed"}


def test_remove_fails_closed_when_pod_list_fails(node: dict[str, str]) -> None:
    node["FAIL_COMMAND"] = "get pods"
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 1
    assert result == {"action": "remove", "run": RUN, "outcome": "failed"}
    assert "sensitive" not in completed.stdout


def test_maximum_hold_is_accepted(node: dict[str, str]) -> None:
    completed, result = invoke(
        node, "start", RUN, "pause", "", "", "hello-decision", "", "3600", "sample", "DC2"
    )
    assert completed.returncode == 0
    assert result["outcome"] == "started"


def test_idle_requires_started_at_and_accepts_empty_correlation(node: dict[str, str]) -> None:
    args = (
        "start",
        RUN,
        "idle",
        "",
        "",
        "hello-decision",
        "",
        "300",
        "sample",
        "DC2",
        "",
        "none",
        "600",
        "",
        "",
    )
    completed, result = invoke(node, *args)
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []

    completed, result = invoke(node, *args[:3], TIME, *args[4:])
    assert completed.returncode == 0
    assert result["outcome"] == "started"
    container = json.loads(Path(node["JOB"]).read_text())["spec"]["template"]["spec"]["containers"][
        0
    ]
    assert container["args"] == ["idle"]
    assert {item["name"]: item["value"] for item in container["env"]}[
        "LINK_LOSS_CORRELATION_ID"
    ] == ""


@pytest.mark.parametrize("correlation", ["", "msg-0123456789ABCDEFGHJKMNPQRS", "cor-secret"])
def test_resume_requires_valid_correlation(node: dict[str, str], correlation: str) -> None:
    completed, result = invoke(
        node,
        "start",
        RUN,
        "resume",
        TIME,
        TIME,
        "hello-decision",
        "",
        "300",
        "sample",
        "DC2",
        "",
        "may",
        "600",
        TIME,
        correlation,
    )
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []
    assert "secret" not in completed.stdout


def test_restore_accepts_unknown_correlation(node: dict[str, str]) -> None:
    completed, result = invoke(
        node,
        "start",
        RUN,
        "restore",
        TIME,
        "",
        "hello-decision",
        "",
        "300",
        "sample",
        "DC2",
        "",
        "may",
        "600",
        "600",
        "",
    )
    assert completed.returncode == 0
    assert result["outcome"] == "started"
    job = json.loads(Path(node["JOB"]).read_text())
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["args"] == ["restore", "--budget", "600"]
    assert (
        next(
            item["value"] for item in container["env"] if item["name"] == "LINK_LOSS_RESTORE_BUDGET"
        )
        == "600"
    )


def test_status_preserves_received_correlation_and_filters_invalid_fields(
    node: dict[str, str],
) -> None:
    base = {"run": RUN, "phase": "received", "step": "received", "outcome": "passed"}
    line = base | {"count": 1, "messageId": MESSAGE, "correlationId": CORRELATION}
    node["LOGS"] = "\n".join(
        json.dumps(item)
        for item in (
            line,
            base | {"count": 1, "messageId": MESSAGE},
            line | {"correlationId": MESSAGE},
            line | {"correlationId": "cor-secret"},
            line | {"unexpected": "secret"},
        )
    )
    completed, result = invoke(node, "status", RUN, "received")
    assert completed.returncode == 0
    assert result["lines"] == [line]
    assert "secret" not in completed.stdout


def test_status_preserves_received_correlation_in_bounded_output(node: dict[str, str]) -> None:
    base = {"run": RUN, "phase": "received", "outcome": "passed"}
    phase = base | {"step": "phase"}
    received = base | {
        "step": "received",
        "count": 1,
        "messageId": MESSAGE,
        "correlationId": CORRELATION,
    }
    node["LOGS"] = "\n".join([json.dumps(phase)] * 100 + [json.dumps(received), json.dumps(phase)])
    completed, result = invoke(node, "status", RUN, "received")
    assert completed.returncode == 0
    assert len(completed.stdout.encode()) <= 4096
    assert received in result["lines"]
    assert result["lines"][-1] == phase


def test_status_preserves_idle_success(node: dict[str, str]) -> None:
    base = {"run": RUN, "phase": "idle", "outcome": "passed"}
    lines = [base | {"step": "idle"}, base | {"step": "phase"}]
    node["LOGS"] = "\n".join(map(json.dumps, lines))
    completed, result = invoke(node, "status", RUN, "idle")
    assert completed.returncode == 0
    assert result["lines"] == lines


@pytest.mark.parametrize(
    ("phase", "step", "code", "extra"),
    [
        ("idle", "idle", "site-not-idle", {}),
        ("received", "received", "unexpected-traffic", {}),
        ("resume", "decision", "correlation-mismatch", {}),
        ("restore", "decision", "ambiguous", {"result": "ambiguous"}),
        ("restore", "phase", "ambiguous", {}),
    ],
)
def test_status_preserves_new_safe_failures(
    node: dict[str, str], phase: str, step: str, code: str, extra: dict[str, str]
) -> None:
    line = {"run": RUN, "phase": phase, "step": step, "outcome": "failed", "code": code} | extra
    node["LOGS"] = json.dumps(line)
    completed, result = invoke(node, "status", RUN, phase)
    assert completed.returncode == 0
    assert result["lines"] == [line]


def test_status_filters_misleading_ambiguous_results(node: dict[str, str]) -> None:
    base = {"run": RUN, "phase": "restore", "step": "decision"}
    node["LOGS"] = "\n".join(
        json.dumps(item)
        for item in (
            base | {"outcome": "passed", "result": "ambiguous"},
            base | {"outcome": "failed", "code": "timeout", "result": "ambiguous"},
        )
    )
    completed, result = invoke(node, "status", RUN, "restore")
    assert completed.returncode == 0
    assert result["lines"] == []


@pytest.mark.parametrize(
    ("phase", "closed", "ended", "received", "restore"),
    [
        ("delivery", "", TIME, "may", "600"),
        ("delivery", TIME, "", "may", "600"),
        ("restore", "", "", "unknown", "600"),
        ("restore", "", "", "may", "7201"),
        ("restore", "", "", "may", "-1"),
    ],
)
def test_new_phase_settings_are_validated(
    node: dict[str, str], phase: str, closed: str, ended: str, received: str, restore: str
) -> None:
    completed, result = invoke(
        node,
        "start",
        RUN,
        phase,
        TIME,
        closed,
        "hello-decision",
        DECISION,
        "300",
        "sample",
        "DC2",
        ended,
        received,
        restore,
        "600",
    )
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []


@pytest.mark.parametrize("budget", ["", "-1", "7201", "1.5", TIME, "secret"])
def test_restore_rejects_invalid_budget(node: dict[str, str], budget: str) -> None:
    completed, result = invoke(
        node,
        "start",
        RUN,
        "restore",
        TIME,
        "",
        "hello-decision",
        "",
        "300",
        "sample",
        "DC2",
        "",
        "may",
        "600",
        budget,
    )
    assert completed.returncode == 2
    assert result["outcome"] == "arguments"
    assert calls(node) == []


@pytest.mark.parametrize("outcome", ["rejected", "terminal", "none", "timed-out"])
def test_status_preserves_restore_result(node: dict[str, str], outcome: str) -> None:
    line = {
        "run": RUN,
        "phase": "restore",
        "step": "decision",
        "outcome": "passed",
        "result": outcome,
    }
    node["LOGS"] = json.dumps(line)
    completed, result = invoke(node, "status", RUN, "restore")
    assert completed.returncode == 0
    assert result["lines"] == [line]


def test_status_preserves_restore_timeout(node: dict[str, str]) -> None:
    line = {
        "run": RUN,
        "phase": "restore",
        "step": "decision",
        "outcome": "failed",
        "code": "timeout",
        "result": "timed-out",
    }
    node["LOGS"] = json.dumps(line)
    completed, result = invoke(node, "status", RUN, "restore")
    assert completed.returncode == 0
    assert result["lines"] == [line]


def test_status_filters_content_and_retains_early_decision(node: dict[str, str]) -> None:
    base = {"run": RUN, "phase": "resume", "outcome": "passed"}
    decision = base | {"step": "decision", "caseId": CASE, "decisionId": DECISION}
    hold = base | {"step": "hold", "seconds": 300, "count": 0}
    phase = base | {"step": "phase"}
    node["LOGS"] = "\n".join(
        [json.dumps(decision)]
        + [json.dumps(hold)] * 100
        + [
            json.dumps(base | {"step": "hold", "token": "sensitive"}),
            json.dumps(base | {"step": "hold", "count": True}),
            json.dumps(base | {"step": "hold", "code": "sensitive"}),
            json.dumps(base | {"step": "hold", "result": "rejected"}),
            json.dumps(base | {"run": "t000000", "step": "hold"}),
            "sensitive not json",
            json.dumps(phase),
        ]
    )
    completed, result = invoke(node, "status", RUN, "resume")
    assert completed.returncode == 0
    assert len(completed.stdout.encode()) <= 4096
    assert result["state"] == "running"
    assert result["lines"][0] == decision
    assert result["lines"][-1] == phase
    assert "sensitive" not in completed.stdout
    assert all(line in (decision, hold, phase) for line in result["lines"])
    assert "--limit-bytes=65536" in calls(node)[-1]


def test_status_reads_bounded_logs_beyond_output_limit(node: dict[str, str]) -> None:
    base = {"run": RUN, "phase": "resume", "outcome": "passed"}
    decision = base | {"step": "decision", "caseId": CASE, "decisionId": DECISION}
    phase = base | {"step": "phase"}
    filler = "invalid content " * 7000
    node["LOGS"] = "\n".join(
        [
            filler,
            json.dumps(decision),
            *([json.dumps(base | {"step": "intake", "intake": True})] * 100),
            json.dumps(phase),
        ]
    )
    completed, result = invoke(node, "status", RUN, "resume")
    assert completed.returncode == 0
    assert len(completed.stdout.encode()) <= 4096
    assert result["lines"][0] == decision
    assert result["lines"][-1] == phase
    assert "invalid content" not in completed.stdout
    assert "--limit-bytes=65536" in calls(node)[-1]


@pytest.mark.parametrize(
    ("raw", "state"),
    [
        ("", "missing"),
        ('{"status":{}}', "pending"),
        ('{"status":{"active":1}}', "running"),
        ('{"status":{"succeeded":1}}', "succeeded"),
        ('{"status":{"conditions":[{"type":"Failed","status":"True"}]}}', "failed"),
    ],
)
def test_status_job_states(node: dict[str, str], raw: str, state: str) -> None:
    node["JOB_STATUS"] = raw
    node["PODS"] = '{"items":[]}'
    completed, result = invoke(node, "status", RUN, "pause")
    assert completed.returncode == 0
    assert result["state"] == state
    assert result["lines"] == []


def test_command_failure_is_single_content_free_line(node: dict[str, str]) -> None:
    node["FAIL_COMMAND"] = "delete jobs"
    completed, result = invoke(node, "remove", RUN)
    assert completed.returncode == 1
    assert result["outcome"] == "failed"
    assert "sensitive" not in completed.stdout


def test_close_stops_only_current_container_and_waits_in_same_pod(node: dict[str, str]) -> None:
    completed, result = invoke(node, "close-connections", RUN)
    assert completed.returncode == 0
    assert result["outcome"] == "closed"
    assert result["before"] == 0 and result["after"] == 1
    assert result["state"] == "running" and result["closedAt"].endswith("Z")
    commands = calls(node)
    assert ["crictl", "stop", "--timeout", "30", "a" * 64] in commands
    assert not any("delete" in command or "rollout" in command for command in commands)


@pytest.mark.parametrize("failure", ["NO_RESTART", "REPLACED", "BAD_CONTAINER", "STOP"])
def test_close_failures_do_not_report_success(node: dict[str, str], failure: str) -> None:
    node["FAKE_CLOCK"] = "1"
    if failure == "BAD_CONTAINER":
        node["CONTAINER"] = "containerd://bad;secret"
    elif failure == "STOP":
        node["FAIL_COMMAND"] = "crictl stop"
    else:
        node[failure] = "1"
    completed, result = invoke(node, "close-connections", RUN)
    assert completed.returncode == 1
    assert result["outcome"] == "failed"
    assert "secret" not in completed.stdout
    if failure == "NO_RESTART":
        assert result["state"] == "timeout"
        assert result["closedAt"].endswith("Z")


@pytest.mark.parametrize(
    ("dns", "port", "expected_dns"),
    [
        ("10.0.0.1", "open", "match"),
        ("10.0.0.2", "blocked", "mismatch"),
        ("10.0.0.1,10.0.0.2", "open", "mismatch"),
        ("unresolved", "blocked", "unresolved"),
    ],
)
def test_probe_dns_and_amqp_only(
    node: dict[str, str], dns: str, port: str, expected_dns: str
) -> None:
    node["FAKE_DNS"] = dns
    node["FAKE_PORT"] = port
    completed, result = invoke(node, "probe", RUN, "exchange.example.org", "10.0.0.1")
    assert completed.returncode == 0
    assert result["dns"] == expected_dns
    assert result["ports"] == {"5671": port}
    assert result["time"].endswith("Z")
    assert calls(node) == []
