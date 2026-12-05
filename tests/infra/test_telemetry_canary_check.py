from __future__ import annotations

import json
import os
import shutil
import subprocess  # noqa: S404
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/telemetry-canary-check.sh"
NODE_PROBE = ROOT / "scripts/tier-a/telemetry_canary.sh"
BASH = shutil.which("bash") or "/bin/bash"
RUN = "r1a2b3c"


def _executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _environment(
    tmp_path: Path,
    *,
    missing_control: bool = False,
    canary: str = "",
    invalid_field: str = "",
) -> dict[str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    state_path = tmp_path / "state.json"
    log_path = tmp_path / "az.jsonl"
    _executable(
        fake_bin / "az",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import shlex
            import sys
            from pathlib import Path
            from urllib.parse import unquote

            args = sys.argv[1:]
            state_path = Path(os.environ["AZ_STATE"])
            state = json.loads(state_path.read_text()) if state_path.exists() else {}
            with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
                log.write(json.dumps(args) + "\\n")

            def emit(value):
                if "-o" in args and args[args.index("-o") + 1] == "tsv":
                    print(value)
                else:
                    print(json.dumps(value, separators=(",", ":")))

            def output(name):
                values = {
                    "clusterConfigurationApplied": True,
                    "identityMode": "workload-identity",
                    "oidcIssuerUrl": "https://issuer.example",
                    "clusterName": "arc-cp-site-r1a2b3c",
                    "nodeName": "vm-cp-site-r1a2b3c-0",
                    "logAnalyticsCustomerId": "11111111-2222-3333-4444-555555555555",
                    "azureMonitorWorkspaceId": (
                        "/subscriptions/sub/resourceGroups/rg/providers/"
                        "Microsoft.Monitor/accounts/monitor"
                    ),
                    "azureMonitorWorkspaceQueryEndpoint": "https://monitor.example.test",
                }
                return values[name]

            if args[:3] == ["stack", "group", "show"]:
                query = args[args.index("--query") + 1]
                if query == "provisioningState":
                    emit("Succeeded")
                elif query.startswith("outputs."):
                    key = query.removeprefix("outputs.").removesuffix(".value")
                    emit(output(key))
                elif query == "tags.createdAt":
                    emit("2026-12-01T00:00:00Z")
            elif args[:3] == ["k8s-configuration", "flux", "list"]:
                emit([
                    {"name": "release-telemetry-collector", "complianceState": "Compliant"},
                    {"name": "release-workflow-host", "complianceState": "Compliant"},
                ])
            elif args[:2] == ["containerapp", "show"]:
                emit({})
            elif args[:3] == ["containerapp", "job", "show"]:
                if "--query" not in args:
                    emit({})
                else:
                    emit({
                        "id": "/subscriptions/sub/resourceGroups/rg/providers/"
                              "Microsoft.App/jobs/cp-telemetry-canary",
                        "container": {
                            "name": "telemetry-canary",
                            "image": "registry.example/workflow-host@sha256:" + "a" * 64,
                            "command": ["python", "-m", "critical_path.telemetry.canary"],
                            "args": [],
                            "resources": {"cpu": 0.25, "memory": "0.5Gi"},
                            "env": [],
                        },
                    })
            elif args[:2] == ["account", "show"]:
                emit("test-application")
            elif args[:3] == ["ad", "sp", "show"]:
                emit("22222222-3333-4444-5555-666666666666")
            elif args[:3] == ["role", "assignment", "list"]:
                emit([])
            elif args[:3] == ["role", "assignment", "create"]:
                emit({
                    "id": (
                        "/subscriptions/sub/providers/Microsoft.Authorization/"
                        "roleAssignments/temp"
                    )
                })
            elif args[:3] == ["role", "assignment", "delete"]:
                emit("")
            elif args[:3] == ["vm", "run-command", "invoke"]:
                source = Path(args[args.index("--scripts") + 1][1:]).read_text()
                command_line = next(
                    line for line in source.splitlines() if line.startswith("set -- ")
                )
                _, *probe_args = shlex.split(command_line)
                if probe_args[0] == "--":
                    probe_args = probe_args[1:]
                state.update(
                    token=probe_args[0],
                    site_library=probe_args[1],
                    site_raw=probe_args[2],
                )
                state_path.write_text(json.dumps(state))
                result = {
                    "admitted": True, "succeeded": True,
                    "raw": {"traces": 200, "logs": 200, "metrics": 200},
                }
                message = (
                    "Enable succeeded: \\n[stdout]\\n"
                    + json.dumps(result)
                    + "\\n\\n[stderr]\\n"
                )
                emit({"value": [{"code": "ProvisioningState/succeeded", "message": message}]})
            elif (
                args[:2] == ["rest", "--method"]
                and args[2] == "post"
                and "/start?" in args[args.index("--url") + 1]
            ):
                body_arg = args[args.index("--body") + 1]
                body = json.loads(Path(body_arg[1:]).read_text())
                variables = {
                    entry["name"]: entry["value"]
                    for entry in body["containers"][0]["env"]
                }
                state.update(
                    token=variables["CANARY_TOKEN"],
                    cloud_library=variables["CANARY_LIBRARY_RUN_ID"],
                    cloud_raw=variables["CANARY_RAW_RUN_ID"],
                )
                state_path.write_text(json.dumps(state))
                emit({"name": "execution-1"})
            elif args[:4] == ["containerapp", "job", "execution", "show"]:
                emit("Succeeded")
            elif args[:4] == ["containerapp", "job", "logs", "show"]:
                print(json.dumps({
                    "token": state["token"],
                    "libraryRunId": state["cloud_library"],
                    "rawRunId": state["cloud_raw"],
                    "raw": {"traces": 200, "logs": 200, "metrics": 200},
                }))
            elif args[:2] == ["rest", "--method"] and args[2] == "get":
                url = args[args.index("--url") + 1]
                if "/api/v1/query?" in url:
                    emit({
                        "status": "success",
                        "data": {"result": [
                            {"metric": {"__name__": "cp_count", "cp_run_id": run}}
                            for run in (
                                state["site_library"], state["site_raw"],
                                state["cloud_library"], state["cloud_raw"],
                            )
                        ]},
                    })
                elif "/label/__name__/values" in url:
                    emit({"status": "success", "data": ["cp_count"]})
                elif "/api/v1/series?" in url:
                    labels = {
                        "__name__": "cp_count",
                        "cp_run_id": state["site_library"],
                        "job": "azure-monitor",
                    }
                    if os.environ.get("CANARY_METRIC") == "1":
                        labels["unlisted"] = state["token"]
                    else:
                        labels["instance"] = "collector"
                    emit({"status": "success", "data": [labels]})
            elif args[:2] == ["rest", "--method"] and args[2] == "post":
                body_arg = args[args.index("--body") + 1]
                query = json.loads(Path(body_arg[1:]).read_text())["query"]
                if "RunId in (" in query:
                    ids = [
                        state["site_library"], state["site_raw"],
                        state["cloud_library"], state["cloud_raw"],
                    ]
                    rows = []
                    for table in ("OTelSpans", "OTelLogs"):
                        for run in ids:
                            if (
                                os.environ.get("MISSING_CONTROL")
                                and run == ids[0]
                                and table == "OTelLogs"
                            ):
                                continue
                            rows.append([table, run, 1])
                    emit({"tables": [{"columns": [], "rows": rows}]})
                elif "summarize Matches" in query:
                    match = 1 if os.environ.get("CANARY_TABLE") == "1" else 0
                    emit({"tables": [{"columns": [], "rows": [[match]]}]})
                else:
                    row = {"Attributes": {"cp.run_id": state["site_library"]}}
                    if os.environ.get("INVALID_FIELD") == "attribute":
                        row["Attributes"]["unlisted_key"] = "unexpected"
                    if os.environ.get("INVALID_FIELD") == "status":
                        row["StatusMessage"] = "unexpected status"
                    emit({"tables": [{"columns": [], "rows": [["OTelSpans", row]]}]})
            else:
                raise SystemExit("unexpected fake az invocation")
            """
        ),
    )
    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZ_STATE": str(state_path),
        "AZ_LOG": str(log_path),
        "TELEMETRY_CONTROL_WAIT_SECONDS": "0",
        "TELEMETRY_SETTLE_SECONDS": "0",
        "TELEMETRY_POLL_INTERVAL": "0",
        "MISSING_CONTROL": "",
        "CANARY_TABLE": "1" if canary in {"table", "console"} else "",
        "CANARY_METRIC": "1" if canary == "metric" else "",
        "INVALID_FIELD": invalid_field,
    }
    if missing_control:
        env["MISSING_CONTROL"] = "run-will-not-match"
    env["AZ_LOG"] = str(log_path)
    return env


def _run(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), *arguments],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=environment,
        timeout=30,
    )


def test_telemetry_canary_check_succeeds_without_printing_values(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    for label in (
        "site probe",
        "cloud probe",
        "site library control",
        "site raw control",
        "cloud library control",
        "cloud raw control",
        "canary in logs and traces",
        "canary in metrics",
        "fields outside allowlist",
        "metric names and labels",
    ):
        assert label in result.stdout
    forbidden = ("canary.", "run-", "unlisted_key", "unexpected status", "workflow-host")
    assert not any(item in result.stdout for item in forbidden)


def test_missing_control_fails_without_reporting_scans_as_passed(tmp_path: Path) -> None:
    environment = _environment(tmp_path, missing_control=True)
    environment["MISSING_CONTROL"] = "run-"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "canary in logs and traces | 0 | Not run" in result.stdout
    assert "canary in metrics | 0 | Not run" in result.stdout
    assert "canary in logs and traces | 0 | Passed" not in result.stdout


@pytest.mark.parametrize("location", ["table", "metric", "console"])
def test_canary_in_exported_data_fails(tmp_path: Path, location: str) -> None:
    result = _run(_environment(tmp_path, canary=location), RUN)
    assert result.returncode == 1
    if location == "metric":
        assert "canary in metrics | 1 | Failed" in result.stdout
    else:
        assert "canary in logs and traces | 1 | Failed" in result.stdout


@pytest.mark.parametrize("invalid_field", ["attribute", "status"])
def test_unlisted_attributes_and_status_messages_fail(tmp_path: Path, invalid_field: str) -> None:
    result = _run(_environment(tmp_path, invalid_field=invalid_field), RUN)
    assert result.returncode == 1
    assert "fields outside allowlist | 1 | Failed" in result.stdout


def test_accepted_azure_prometheus_label_passes(tmp_path: Path) -> None:
    result = _run(_environment(tmp_path), RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "metric names and labels | 0 | Passed" in result.stdout


def test_wrong_arguments_are_rejected_before_azure(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    result = _run(environment, "invalid")
    assert result.returncode == 1
    assert not Path(environment["AZ_LOG"]).exists()


def test_node_probe_deletes_job_after_failed_execution(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "k3s.jsonl"
    _executable(
        fake_bin / "k3s",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            with Path(os.environ["K3S_LOG"]).open("a") as log:
                log.write(json.dumps(args) + "\\n")
            if args[:4] == ["kubectl", "get", "cronjob", "telemetry-canary"]:
                print(json.dumps({"spec": {"jobTemplate": {"spec": {
                    "template": {"spec": {"containers": [{
                        "name": "workflow-host",
                        "image": "registry.example/workflow-host@sha256:" + "a" * 64,
                        "env": [],
                    }]}}
                }}}}))
            elif args[:2] == ["kubectl", "create"]:
                sys.exit(0)
            elif args[:2] == ["kubectl", "wait"]:
                sys.exit(1)
            elif args[:2] == ["kubectl", "logs"]:
                print("Kubernetes private message")
            elif args[:2] == ["kubectl", "delete"]:
                sys.exit(0)
            else:
                sys.exit(2)
            """
        ),
    )
    environment = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "K3S_LOG": str(calls),
    }
    result = subprocess.run(  # noqa: S603
        [
            BASH,
            str(NODE_PROBE),
            "canary." + "a" * 32,
            "run-01ARZ3NDEKTSV4RRFFQ69G5FAV",
            "run-01ARZ3NDEKTSV4RRFFQ69G5FAV",
        ],
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )
    assert result.returncode == 1
    assert '"admitted":true' in result.stdout
    assert '"succeeded":false' in result.stdout
    assert "Kubernetes private message" not in result.stdout + result.stderr
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any(command[:2] == ["kubectl", "delete"] for command in commands)
