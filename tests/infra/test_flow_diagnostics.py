# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
NAMESPACE_ID = (
    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ServiceBus/namespaces/sb-cp-test"
)
CUSTOMER_ID = "11111111-2222-3333-4444-555555555555"


def _environment(tmp_path: Path) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import shlex
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")


def option(name):
    return args[args.index(name) + 1] if name in args else ""


if args[:2] == ["account", "get-access-token"]:
    pass
elif args[:3] == ["stack", "group", "show"]:
    query = option("--query")
    outputs = {
        "outputs.serviceBusNamespaceId.value": os.environ["NAMESPACE_ID"],
        "outputs.logAnalyticsCustomerId.value": os.environ["CUSTOMER_ID"],
    }
    print(json.dumps(outputs[query]))
elif args[:1] == ["rest"] and option("--method") == "get":
    queue = option("--url").split("/queues/", 1)[1].split("?", 1)[0]
    active = 1 if queue == "c2l-candidate-event" else 0
    print(json.dumps({"properties": {
        "countDetails": {
            "activeMessageCount": active,
            "deadLetterMessageCount": 0,
            "scheduledMessageCount": 0,
        },
        "accessedAt": "2026-12-06T08:10:00.123Z",
        "updatedAt": "2026-12-05T22:26:00Z",
    }}))
elif args[:1] == ["rest"] and option("--method") == "post":
    body = json.loads(Path(option("--body")[1:]).read_text(encoding="utf-8"))
    Path(os.environ["QUERY_LOG"]).open("a", encoding="utf-8").write(body["timespan"] + "\\n")
    if body["query"].startswith("union"):
        rows = [
            ["OTelSpans", "cp.operation", "cp.run_id", "run ID", 3],
            ["OTelLogs", "cp.event", "canary token", "", 1],
            ["OTelLogs", "cp.event", "secret-canary=payload!", "", 1],
        ]
    elif body["query"].startswith("OTelSpans"):
        rows = [
            ["workflow-host", "cloud", "cp.http.request", "POST /partner/v1/messages", "",
             3, 0, "07:30:01", "07:31:00"],
            ["boundary-gateway", "local", "cp.operation", "", "secret-canary=payload!", 1, 1,
             "07:31:05", "07:31:05"],
        ]
    else:
        rows = [["exchange-relay", "cloud", "INFO", "cp.event", "signal.received", "", 2,
                 "07:30:02", "07:30:40"]]
    print(json.dumps({"tables": [{"rows": rows}]}))
else:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return os.environ | {
        "AZ_LOG": str(tmp_path / "az.log"),
        "QUERY_LOG": str(tmp_path / "queries.log"),
        "NAMESPACE_ID": NAMESPACE_ID,
        "CUSTOMER_ID": CUSTOMER_ID,
        "AZURE_RESOURCE_GROUP": "rg",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(COMMAND_DIRECTORY / f"{shlex.split(command)[0]}.sh"),
            *shlex.split(command)[1:],
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=60,
    )


def test_flow_diagnostics_prints_queue_counts_spans_and_log_events(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("flow-diagnostics 90", env)
    assert result.returncode == 0, result.stdout + result.stderr
    queue_row = "| c2l-candidate-event | 1 | 0 | 0 | 2026-12-06T08:10:00 | 2026-12-05T22:26:00 |"
    assert queue_row in result.stdout
    assert "| l2c-partner-request | 0 | 0 | 0 |" in result.stdout
    assert (
        "| workflow-host | cloud | cp.http.request | POST /partner/v1/messages |  | 3 | 0 |"
        in result.stdout
    )
    assert "| boundary-gateway | local | cp.operation |  | (withheld) | 1 | 1 |" in result.stdout
    assert "| exchange-relay | cloud | INFO | cp.event | signal.received |  | 2 |" in result.stdout
    assert "| OTelSpans | cp.operation | cp.run_id | run ID | 3 |" in result.stdout
    assert "| OTelLogs | cp.event | canary token |  | 1 |" in result.stdout
    assert "| OTelLogs | cp.event | (withheld) |  | 1 |" in result.stdout
    assert "secret-canary" not in result.stdout
    timespans = (tmp_path / "queries.log").read_text(encoding="utf-8").splitlines()
    assert timespans == ["PT90M", "PT90M", "PT90M"]
    calls = [json.loads(line) for line in (tmp_path / "az.log").read_text().splitlines()]
    assert calls[0][:2] == ["account", "get-access-token"]
    assert not any(
        call[:1] == ["rest"] and call[call.index("--method") + 1] not in ("get", "post")
        for call in calls
    )


def test_flow_diagnostics_refuses_invalid_minutes_before_any_azure_call(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    for argument in ("", "4", "1441", "abc", "10 20"):
        result = _run(f"flow-diagnostics {argument}".rstrip(), env)
        assert result.returncode != 0
        assert "Usage: ./deploy.sh flow-diagnostics <minutes>" in result.stdout
    assert not (tmp_path / "az.log").exists()
