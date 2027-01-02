from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # noqa: S404
import textwrap
from pathlib import Path
from urllib.parse import parse_qs, unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/telemetry-canary-check.sh"
NODE_PROBE = ROOT / "scripts/tier-a/telemetry_canary.sh"
BASH = shutil.which("bash") or "/bin/bash"
RUN = "r1a2b3c"
SITE_SCRIPT = ROOT / "scripts/azure-ops.d/_site.sh"
K8S_EXTENSION_VERSION = re.search(
    r"CP_K8S_EXTENSION_VERSION:-([^}]+)", SITE_SCRIPT.read_text(encoding="utf-8")
)
assert K8S_EXTENSION_VERSION is not None
K8S_EXTENSION_VERSION_DEFAULT = K8S_EXTENSION_VERSION.group(1)


def _executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _environment(
    tmp_path: Path,
    *,
    missing_control: bool = False,
    canary: str = "",
    invalid_field: str = "",
    unknown_metric: bool = False,
    unknown_label: bool = False,
    control_metric: str = "cp.count_total",
    scan_metric: str | None = None,
    delayed_controls: bool = False,
) -> dict[str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    bicep = fake_bin / "bicep"
    _executable(
        bicep,
        """#!/usr/bin/env python3
import json, sys
from pathlib import Path
parameters = {"parameters": {"namePrefix": {"value": "cp"}}}
if "--outfile" in sys.argv:
    Path(sys.argv[-1]).write_text(json.dumps(parameters))
else:
    print(json.dumps({"parametersJson": json.dumps(parameters)}))
""",
    )
    state_path = tmp_path / "state.json"
    log_path = tmp_path / "az.jsonl"
    _executable(
        fake_bin / "az",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys
            import base64
            from pathlib import Path
            from urllib.parse import unquote

            args = sys.argv[1:]
            if args[:2] == ["ad", "sp"] or "--assignee" in args:
                raise SystemExit("directory lookup is unavailable")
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
                    "logAnalyticsWorkspaceId": (
                        "/subscriptions/sub/resourceGroups/rg/providers/"
                        "Microsoft.OperationalInsights/workspaces/logs"
                    ),
                    "azureMonitorWorkspaceId": (
                        "/subscriptions/sub/resourceGroups/rg/providers/"
                        "Microsoft.Monitor/accounts/monitor"
                    ),
                    "azureMonitorWorkspaceQueryEndpoint": "https://monitor.example.test",
                }
                return values[name]

            if args[:2] == ["extension", "show"]:
                name = args[args.index("--name") + 1]
                if name == "k8s-extension":
                    emit(os.environ["AZ_K8S_EXTENSION_VERSION"])
                else:
                    emit("1.11.6" if name == "connectedk8s" else "2.3.0")
            elif args[:2] in (["extension", "remove"], ["extension", "add"]):
                if args[args.index("--name") + 1] != "k8s-extension":
                    raise SystemExit("unexpected extension update")
            elif args[:2] == ["account", "get-access-token"]:
                payload = base64.urlsafe_b64encode(
                    json.dumps({"oid": "22222222-3333-4444-5555-666666666666"}).encode()
                ).decode().rstrip("=")
                emit("header." + payload + ".signature")
            elif args[:3] == ["stack", "group", "show"]:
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
            elif args[:2] == ["resource", "list"]:
                emit([])
            elif args[:3] == ["vm", "run-command", "show"]:
                command = state.get("run_command")
                if command is None:
                    print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
                    raise SystemExit(1)
                emit({
                    "tags": {"cp-script-hash": command["hash"]},
                    "properties": {"provisioningState": "Succeeded", "instanceView": {
                        "executionState": "Succeeded", "exitCode": 0,
                        "output": command["output"],
                        "error": command["error"],
                    }},
                })
            elif args[:3] == ["vm", "run-command", "create"]:
                index = args.index("--protected-parameters") + 1
                protected = {}
                while index < len(args) and not args[index].startswith("--"):
                    name, value = args[index].split("=", 1)
                    protected[name] = value
                    index += 1
                result = {
                    "admitted": True, "succeeded": True,
                    "raw": {"traces": 200, "logs": 200, "metrics": 200},
                }
                state.update(
                    token=protected["arg1"],
                    site_library=protected["arg2"],
                    site_raw=protected["arg3"],
                    run_command={
                        "hash": args[args.index("--tags") + 1].split("=", 1)[1],
                        "output": "node warning before result\\n" + json.dumps(result),
                        "error": "private canary token canary."
                        + "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                    },
                )
                state_path.write_text(json.dumps(state))
            elif args[:3] == ["vm", "run-command", "delete"]:
                state.pop("run_command", None)
                state_path.write_text(json.dumps(state))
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
                emit(os.environ.get("EXECUTION_STATUS") or "Succeeded")
            elif args[:2] == ["rest", "--method"] and args[2] == "get":
                url = args[args.index("--url") + 1]
                if url.startswith("https://management.azure.com"):
                    if os.environ.get("QUERY_FAILURE") == "tables":
                        raise SystemExit("ERROR: (Forbidden) private table details")
                    emit({"value": [{"name": name} for name in json.loads(
                        os.environ["WORKSPACE_TABLES"]
                    )]})
                    raise SystemExit(0)
                if not url.startswith("https://monitor.example.test/api/v1/"):
                    raise SystemExit("ERROR: No connection adapters were found")
                if "/label/__name__/values" in url:
                    state["names_queries"] = state.get("names_queries", 0) + 1
                    state_path.write_text(json.dumps(state))
                    if os.environ.get("QUERY_FAILURE") == "names" or (
                        os.environ.get("QUERY_FAILURE") == "scan_names"
                        and state["names_queries"] > 1
                    ):
                        raise SystemExit("ERROR: (Forbidden) private query details")
                    if os.environ.get("QUERY_FAILURE") == "names_http":
                        raise SystemExit("ERROR: Too Many Requests(private query details)")
                    names = json.loads(os.environ["PROM_NAMES"])
                    if os.environ.get("UNKNOWN_METRIC") == "1":
                        names.append("unexpected.metric")
                    emit({"status": "success", "data": names})
                elif "/api/v1/series?" in url:
                    query = unquote(url.split("match%5B%5D=", 1)[1].split("&", 1)[0])
                    metric_name = query.split('__name__="', 1)[1].split('"', 1)[0]
                    label = "cp_run_id" if '"cp_run_id"="' in query else "cp.run_id"
                    is_control = f'"{label}"="' in query
                    if is_control and os.environ.get("QUERY_FAILURE") == "series":
                        raise SystemExit("ERROR: (TooManyRequests) private query details")
                    if not is_control and os.environ.get("QUERY_FAILURE") == "scan_series":
                        raise SystemExit("ERROR: (TooManyRequests) private query details")
                    if (
                        is_control
                        and os.environ.get("PROM_CONTROL_METRIC", metric_name) != metric_name
                    ):
                        emit({"status": "success", "data": []})
                        raise SystemExit(0)
                    run_id = (
                        query.split(f'"{label}"="', 1)[1].split('"', 1)[0]
                        if is_control
                        else ""
                    )
                    if is_control and label != os.environ.get("PROM_LABEL", "cp.run_id"):
                        emit({"status": "success", "data": []})
                        raise SystemExit(0)
                    if is_control and os.environ.get("DELAYED_CONTROLS") == "1":
                        data = (
                            [{"__name__": metric_name, label: run_id}]
                            if state.get("control_polls") == 1
                            else []
                        )
                        emit({"status": "success", "data": data})
                        raise SystemExit(0)
                    labels = {
                        "__name__": metric_name,
                        os.environ.get("PROM_LABEL", "cp.run_id"): (
                            run_id if is_control else state["site_library"]
                        ),
                        "job": "azure-monitor",
                        "Microsoft.resourceid": "/subscriptions/sub/resourceGroups/rg",
                    }
                    if os.environ.get("CANARY_METRIC") == "1":
                        labels["unlisted"] = state["token"]
                    else:
                        labels["instance"] = "collector"
                    if os.environ.get("UNKNOWN_LABEL") == "1":
                        labels["unexpected.label"] = "unexpected"
                    emit({"status": "success", "data": [labels]})
                elif "/api/v1/query?" in url:
                    raise SystemExit("instant Prometheus query must not be used")
            elif args[:2] == ["rest", "--method"] and args[2] == "post":
                body_arg = args[args.index("--body") + 1]
                query = json.loads(Path(body_arg[1:]).read_text())["query"]
                state.setdefault("workspace_queries", []).append(query)
                state_path.write_text(json.dumps(state))
                if not query.startswith("union withsource=SourceTable isfuzzy=true"):
                    raise SystemExit("ERROR: (BadQuery) private query details")
                if (
                    "RunId in (" not in query
                    and os.environ.get("QUERY_FAILURE") == "scan_workspace"
                ):
                    raise SystemExit("ERROR: (BadRequest) private query details")
                if (
                    "RunId in (" not in query
                    and os.environ.get("QUERY_FAILURE") == "scan_partial"
                ):
                    emit({"tables": [], "error": {
                        "code": "PartialError", "message": "private"
                    }})
                    raise SystemExit(0)
                if (
                    "RunId in (" not in query
                    and os.environ.get("QUERY_FAILURE") == "scan_partial_details"
                ):
                    emit({"tables": [], "error": {
                        "code": "PartialError", "message": "private message",
                        "details": [
                            {"code": "outer", "innererror": {"code": "EngineError"}},
                            {"innererror": {"code": "EngineError"}},
                            {"code": "SEM0100", "message": "private detail"},
                            {"code": "invalid code"},
                            {"code": "x" * 41},
                            {"innererror": {"code": "Third-code"}},
                            {"code": "Fourth"},
                        ],
                    }})
                    raise SystemExit(0)
                if (
                    "RunId in (" not in query
                    and os.environ.get("QUERY_FAILURE") == "scan_partial_stderr"
                ):
                    raise SystemExit("ERROR: " + json.dumps({"error": {
                        "code": "PartialError", "message": "private message",
                        "details": [
                            {"innererror": {"code": "EngineError"}},
                            {"code": "SEM0100", "message": "private detail"},
                        ],
                    }}))
                if "RunId in (" in query:
                    if os.environ.get("QUERY_FAILURE") == "workspace":
                        raise SystemExit("ERROR: (BadRequest) private query details")
                    if os.environ.get("QUERY_FAILURE") == "workspace_invalid":
                        emit({"tables": [{"rows": "invalid"}]})
                        raise SystemExit(0)
                    if os.environ.get("QUERY_FAILURE") == "workspace_partial":
                        emit({"tables": [], "error": {
                            "code": "PartialError", "message": "private"
                        }})
                        raise SystemExit(0)
                    state["control_polls"] = state.get("control_polls", 0) + 1
                    state_path.write_text(json.dumps(state))
                    ids = [
                        state["site_library"], state["site_raw"],
                        state["cloud_library"], state["cloud_raw"],
                    ]
                    rows = []
                    if not (
                        os.environ.get("DELAYED_CONTROLS") == "1"
                        and state["control_polls"] == 1
                    ):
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
                    row = {
                        "Name": "cp.operation",
                        "Attributes": {"cp.run_id": state["site_library"]},
                        "ResourceAttributes": {"cp.zone": "local"},
                    }
                    if os.environ.get("INVALID_FIELD") == "attribute":
                        row["Attributes"]["unlisted_key"] = "unexpected"
                    if os.environ.get("INVALID_FIELD") == "status":
                        row["StatusMessage"] = "unexpected status"
                    if os.environ.get("INVALID_FIELD") == "column":
                        row["UndocumentedColumn"] = "unexpected"
                    emit({"tables": [{
                        "columns": [
                            {"name": "SourceTable", "type": "string"},
                            {"name": "Row", "type": "dynamic"},
                        ],
                        "rows": [["OTelSpans", json.dumps(row)]],
                    }]})
            else:
                raise SystemExit("unexpected fake az invocation")
            """
        ),
    )
    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "CP_BICEP_BIN": str(bicep),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "AZ_STATE": str(state_path),
        "AZ_LOG": str(log_path),
        "AZ_K8S_EXTENSION_VERSION": K8S_EXTENSION_VERSION_DEFAULT,
        "CP_K8S_EXTENSION_VERSION": K8S_EXTENSION_VERSION_DEFAULT,
        "TELEMETRY_CONTROL_WAIT_SECONDS": "0",
        "TELEMETRY_SETTLE_SECONDS": "0",
        "TELEMETRY_POLL_INTERVAL": "0",
        "MISSING_CONTROL": "",
        "CANARY_TABLE": "1" if canary in {"table", "console"} else "",
        "CANARY_METRIC": "1" if canary == "metric" else "",
        "INVALID_FIELD": invalid_field,
        "EXECUTION_STATUS": "",
        "UNKNOWN_METRIC": "1" if unknown_metric else "",
        "UNKNOWN_LABEL": "1" if unknown_label else "",
        "DELAYED_CONTROLS": "1" if delayed_controls else "",
        "QUERY_FAILURE": "",
        "WORKSPACE_TABLES": json.dumps(
            [
                "OTelLogs",
                "OTelSpans",
                "OTelEvents",
                "OTelResources",
                "ContainerLogV2",
                "ContainerAppConsoleLogs",
                "ContainerAppConsoleLogs_CL",
                "ContainerAppSystemLogs",
                "ContainerAppSystemLogs_CL",
                "AppTraces",
                "AppRequests",
                "AppDependencies",
                "AppExceptions",
                "AppMetrics",
            ]
        ),
        "PROM_LABEL": "cp.run_id",
        "CP_AZ_RETRY": "false",
        "PROM_NAMES": json.dumps(
            list(
                dict.fromkeys(
                    name for name in (control_metric, scan_metric or control_metric) if name
                )
            )
        ),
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
        timeout=120,
    )


def test_telemetry_check_updates_mismatched_k8s_extension(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    environment["AZ_K8S_EXTENSION_VERSION"] = "0.0.0"
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    updates = [
        args for args in commands if args[:2] in (["extension", "remove"], ["extension", "add"])
    ]
    assert len(updates) == 2
    assert updates[0][:4] == ["extension", "remove", "--name", "k8s-extension"]
    assert updates[1][:4] == ["extension", "add", "--name", "k8s-extension"]
    assert updates[1][updates[1].index("--version") + 1] == K8S_EXTENSION_VERSION_DEFAULT


def test_telemetry_canary_check_succeeds_without_printing_values(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    environment["CP_AZ_RETRY"] = "true"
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
    assert not any(item in result.stdout + result.stderr for item in forbidden)
    commands = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert not any(args[:2] in (["extension", "remove"], ["extension", "add"]) for args in commands)
    urls = [
        args[args.index("--url") + 1]
        for args in commands
        if "--url" in args
        and "/api/v1/series?" in args[args.index("--url") + 1]
        and '"cp.run_id"' in unquote(args[args.index("--url") + 1])
    ]
    assert urls
    assert all("%22cp.run_id%22%3D%22" in url for url in urls)
    assert all("start=" in url and "end=" in url for url in urls)
    prometheus_urls = [
        args[args.index("--url") + 1]
        for args in commands
        if args[:3] == ["rest", "--method", "get"] and "/api/v1/" in args[args.index("--url") + 1]
    ]
    assert prometheus_urls
    assert all(url.startswith("https://monitor.example.test/api/v1/") for url in prometheus_urls)
    assert "site library control | spans=1 logs=1 metrics=1 | Passed" in result.stdout
    flux_index = next(
        i for i, args in enumerate(commands) if args[:3] == ["k8s-configuration", "flux", "list"]
    )
    extension_index = next(
        i
        for i, args in enumerate(commands)
        if args[:2] == ["extension", "show"]
        and args[args.index("--name") + 1] == "k8s-configuration"
    )
    assert extension_index < flux_index
    assert not any(args[:2] == ["ad", "sp"] or "--assignee" in args for args in commands)
    role_lists = [args for args in commands if args[:3] == ["role", "assignment", "list"]]
    assert role_lists
    assert all("--fill-principal-name" in args for args in role_lists)
    assert all(args[args.index("--fill-principal-name") + 1] == "false" for args in role_lists)
    probe_index = next(
        i for i, args in enumerate(commands) if args[:3] == ["vm", "run-command", "create"]
    )
    run_command = commands[probe_index]
    script = run_command[run_command.index("--script") + 1]
    protected = run_command[run_command.index("--protected-parameters") + 1 :]
    state = json.loads(Path(environment["AZ_STATE"]).read_text())
    secrets = (state["token"], state["site_library"], state["site_raw"])
    assert 'set -- "$arg1" "$arg2" "$arg3"' in script
    assert protected == [
        "arg1=" + secrets[0],
        "arg2=" + secrets[1],
        "arg3=" + secrets[2],
    ]
    assert all(value not in script for value in secrets)
    tokens = [
        args[args.index("--resource") + 1]
        for args in commands[:probe_index]
        if args[:2] == ["account", "get-access-token"]
    ]
    assert "https://api.loganalytics.io" in tokens
    assert "https://prometheus.monitor.azure.com" in tokens


@pytest.mark.parametrize("include_controls", [True, False])
def test_scans_use_only_workspace_tables(tmp_path: Path, include_controls: bool) -> None:
    environment = _environment(tmp_path)
    tables = ["otelevents", "APPTRACES", "UnrelatedTable"]
    if include_controls:
        tables += ["otelspans", "OTELLOGS"]
    environment["WORKSPACE_TABLES"] = json.dumps(tables)
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    queries = json.loads(Path(environment["AZ_STATE"]).read_text())["workspace_queries"]
    assert queries[1].splitlines()[0] == (
        "union withsource=SourceTable isfuzzy=true OTelLogs, OTelSpans, OTelEvents, AppTraces"
    )
    assert queries[2].splitlines()[0] == (
        "union withsource=SourceTable isfuzzy=true OTelSpans, OTelLogs, OTelEvents"
    )
    line = next(
        line for line in result.stdout.splitlines() if line.startswith("workspace scan tables:")
    )
    assert "canary=4 fields=3" in line
    assert "OTelResources" in line
    assert "UnrelatedTable" not in result.stdout + result.stderr
    assert "APPTRACES" not in line
    commands = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert any(
        args[:3] == ["rest", "--method", "get"]
        and args[args.index("--url") + 1]
        == (
            "https://management.azure.com/subscriptions/sub/resourceGroups/rg/"
            "providers/Microsoft.OperationalInsights/workspaces/logs/"
            "tables?api-version=2022-10-01"
        )
        for args in commands
        if "--url" in args
    )


def test_workspace_table_list_failure_stops_before_scans(tmp_path: Path) -> None:
    environment = _environment(tmp_path)
    environment["QUERY_FAILURE"] = "tables"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "workspace table list query: failed (Forbidden)" in result.stdout
    assert "private table details" not in result.stdout + result.stderr
    queries = json.loads(Path(environment["AZ_STATE"]).read_text())["workspace_queries"]
    assert len(queries) == 1


def test_missing_control_fails_without_reporting_scans_as_passed(tmp_path: Path) -> None:
    environment = _environment(tmp_path, missing_control=True)
    environment["MISSING_CONTROL"] = "run-"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "site library control | spans=1 logs=0 metrics=1 | Failed" in result.stdout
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


@pytest.mark.parametrize("execution_status", ["Failed", "Stopped"])
def test_failed_cloud_execution_stops_without_reading_logs(
    tmp_path: Path, execution_status: str
) -> None:
    environment = _environment(tmp_path)
    environment["EXECUTION_STATUS"] = execution_status
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "cloud probe | 0 | Failed" in result.stdout
    commands = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert not any(args[:4] == ["containerapp", "job", "logs", "show"] for args in commands)
    assert any(
        args[:3] == ["role", "assignment", "create"]
        and args[args.index("--role") + 1] == "b0d8363b-8ddd-447d-831f-62ca05bff136"
        for args in commands
    )


@pytest.mark.parametrize(
    ("unknown_metric", "unknown_label"),
    [(True, False), (False, True)],
)
def test_undocumented_prometheus_names_fail(
    tmp_path: Path, unknown_metric: bool, unknown_label: bool
) -> None:
    result = _run(
        _environment(tmp_path, unknown_metric=unknown_metric, unknown_label=unknown_label),
        RUN,
    )
    assert result.returncode == 1
    assert "metric names and labels | 1 | Failed" in result.stdout


@pytest.mark.parametrize("invalid_field", ["attribute", "status", "column"])
def test_unlisted_attributes_and_status_messages_fail(tmp_path: Path, invalid_field: str) -> None:
    result = _run(_environment(tmp_path, invalid_field=invalid_field), RUN)
    assert result.returncode == 1
    assert "fields outside allowlist | 1 | Failed" in result.stdout


def _run_scan(scan: str, response: dict, names: list[str] | None = None) -> str:
    environment = os.environ | {
        "SCAN_RESPONSE": json.dumps(response),
        "SCAN_NAMES": json.dumps({"status": "success", "data": names or []}),
    }
    script = """
        source "$1"
        TELEMETRY_TOKEN="canary.exampletoken"
        TELEMETRY_START="2026-01-01"
        TELEMETRY_START_EPOCH=1
        TELEMETRY_NOW_EPOCH=2
        TELEMETRY_FIELD_TABLES=OTelSpans
        telemetry_named_query() {
            if [ "$1" = "metric names" ]; then
                printf '%s' "$SCAN_NAMES"
            else
                printf '%s' "$SCAN_RESPONSE"
            fi
        }
        "$2"
        printf '%s' "$TELEMETRY_ROWS"
    """
    result = subprocess.run(  # noqa: S603
        [BASH, "-c", script, "scan", str(COMMAND), scan],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=environment,
        timeout=30,
        check=True,
    )
    return result.stdout + result.stderr


def _field_response(rows: list) -> dict:
    return {"tables": [{"columns": [{"name": "SourceTable"}, {"name": "Row"}], "rows": rows}]}


@pytest.mark.parametrize("row", ["not json", "null", "[]", '"text"'])
def test_field_scan_rejects_non_object_row_strings(row: str) -> None:
    output = _run_scan("telemetry_field_scan", _field_response([["OTelSpans", row]]))
    assert "row shape | OTelSpans | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output


@pytest.mark.parametrize("key", ["Attributes", "ResourceAttributes"])
def test_field_scan_decodes_attribute_strings(key: str) -> None:
    row = {key: json.dumps({"cp.zone": "local", "unexpected.key": "private"})}
    output = _run_scan("telemetry_field_scan", _field_response([["OTelSpans", json.dumps(row)]]))
    kind = "attribute" if key == "Attributes" else "resource attribute"
    assert f"{kind} unexpected.key | OTelSpans | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output
    assert "private" not in output


@pytest.mark.parametrize("key", ["Attributes", "ResourceAttributes"])
@pytest.mark.parametrize("value", ["not json", "[1]", "1", True])
def test_field_scan_rejects_non_object_attribute_strings(key: str, value: object) -> None:
    output = _run_scan(
        "telemetry_field_scan",
        _field_response([["OTelSpans", json.dumps({key: value})]]),
    )
    assert f"attribute shape {key} | OTelSpans | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output


@pytest.mark.parametrize("value", [None, "", {}, [], "null", "{}", "[]"])
def test_field_scan_ignores_empty_attributes(value: object) -> None:
    rows = [
        ["OTelSpans", {"Attributes": value, "ResourceAttributes": value}],
        ["OTelResources", {"Attributes": value}],
    ]
    output = _run_scan("telemetry_field_scan", _field_response(rows))
    assert "fields outside allowlist\t0\tPassed" in output


@pytest.mark.parametrize("value", [None, "", {}, []])
def test_field_scan_ignores_empty_names_and_attribute_values(value: object) -> None:
    rows = [
        [
            "OTelSpans",
            {
                "Name": value,
                "OperationName": value,
                "EnrichedName": value,
                "Attributes": {"cp.zone": value},
            },
        ],
        ["OTelEvents", {"Name": value}],
        ["OTelLogs", {"Body": value, "EventName": value, "StatusMessage": value}],
    ]
    output = _run_scan("telemetry_field_scan", _field_response(rows))
    assert "fields outside allowlist\t0\tPassed" in output


def test_field_scan_decodes_twice_encoded_attributes() -> None:
    attributes = json.dumps(json.dumps({"cp.zone": "local", "unexpected.key": "private"}))
    output = _run_scan(
        "telemetry_field_scan", _field_response([["OTelResources", {"Attributes": attributes}]])
    )
    assert "attribute unexpected.key | OTelResources | 1" in output
    assert "private" not in output


def test_field_scan_ignores_empty_unexpected_columns_and_source_table() -> None:
    row = {
        "NullColumn": None,
        "EmptyString": "",
        "EmptyObject": {},
        "EmptyArray": [],
        "SourceTable": "OTelSpans",
    }
    output = _run_scan("telemetry_field_scan", _field_response([["OTelSpans", row]]))
    assert "Field outside allowlist" not in output
    assert "fields outside allowlist\t0\tPassed" in output


@pytest.mark.parametrize("value", ["private", 0, False, {"key": "private"}, ["private"]])
def test_field_scan_reports_populated_unexpected_columns(value: object) -> None:
    output = _run_scan(
        "telemetry_field_scan",
        _field_response([["OTelSpans", {"UnexpectedColumn": value}]]),
    )
    assert "column UnexpectedColumn | OTelSpans | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output
    assert "private" not in output


def test_field_findings_name_keys_but_never_values() -> None:
    marker = "distinctive_private_value"
    row = {
        "UnexpectedColumn": marker,
        "Attributes": {
            "unexpected.key": marker,
            "cp.zone": marker,
            "key.canary.exampletoken": marker,
            "invalid key\n": marker,
        },
        "ResourceAttributes": {"unexpected.resource": marker, "cp.zone": marker},
        "Name": marker,
        "OperationName": marker,
        "StatusMessage": marker,
    }
    logs = {"Body": marker, "EventName": marker}
    output = _run_scan(
        "telemetry_field_scan",
        _field_response([["OTelSpans", row], ["OTelSpans", row], ["OTelLogs", logs]]),
    )
    for finding in (
        "column UnexpectedColumn",
        "attribute unexpected.key",
        "resource attribute unexpected.resource",
        "attribute value cp.zone",
        "resource attribute value cp.zone",
        "attribute <canary>",
        "attribute <invalid name>",
        "span name",
        "status message",
    ):
        assert f"{finding} | OTelSpans | 2" in output
    assert "log body | OTelLogs | 1" in output
    assert "event name | OTelLogs | 1" in output
    assert marker not in output
    assert "canary.exampletoken" not in output
    assert "invalid key" not in output
    assert "fields outside allowlist\t20\tFailed" in output


@pytest.mark.parametrize("key", ["OperationName", "EnrichedName"])
def test_field_scan_classifies_derived_names_without_values(key: str) -> None:
    marker = "distinctive_private_value"
    rows = [
        ["OTelSpans", {"Name": "cp.operation", key: "cp.operation"}],
        ["OTelSpans", {"Name": "cp.operation", key: "cp.tool.call"}],
        ["OTelSpans", {"Name": "cp.operation", key: f"cp.operation {marker}"}],
        ["OTelSpans", {"Name": "cp.operation", key: marker}],
        ["OTelSpans", {"Name": marker, key: marker}],
    ]
    output = _run_scan("telemetry_field_scan", _field_response(rows))
    assert f"derived name {key} extends Name | OTelSpans | 1" in output
    assert f"derived name {key} other | OTelSpans | 1" in output
    assert "span name | OTelSpans | 1" in output
    assert "fields outside allowlist\t3\tFailed" in output
    assert marker not in output


@pytest.mark.parametrize("table", ["OTelSpans", "OTelLogs", "OTelEvents", "OTelResources"])
def test_field_scan_checks_operation_name_in_each_table(table: str) -> None:
    rows = [
        [table, {"OperationName": "cp.operation"}],
        [table, {"OperationName": "distinctive_private_value"}],
    ]
    output = _run_scan("telemetry_field_scan", _field_response(rows))
    assert f"derived name OperationName other | {table} | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output
    assert "distinctive_private_value" not in output


@pytest.mark.parametrize("table", ["OTelSpans", "OTelLogs", "OTelEvents"])
def test_field_scan_accepts_ingestion_derived_columns(table: str) -> None:
    row: dict[str, object] = {"ClientType": "PC", "ItemCount": 1, "SDKVersion": "sdk/1.0"}
    if table == "OTelSpans":
        row.update(
            {
                "Name": "cp.operation",
                "EnrichedName": "cp.operation",
                "Kind": "Server",
                "PerformanceBucket": "100ms-250ms",
                "ResultCode": "200",
            }
        )
    if table == "OTelLogs":
        row["DeploymentEnvironmentName"] = "test"
    output = _run_scan("telemetry_field_scan", _field_response([[table, row]]))
    assert "fields outside allowlist\t0\tPassed" in output


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("OTelSpans", "ItemCount", 0),
        ("OTelLogs", "ItemCount", True),
        ("OTelEvents", "ItemCount", 1.5),
        ("OTelSpans", "Kind", "unknown"),
        ("OTelSpans", "Kind", 1),
        ("OTelSpans", "ClientType", "x" * 129),
        ("OTelLogs", "SDKVersion", 123),
        ("OTelSpans", "PerformanceBucket", "x" * 129),
        ("OTelSpans", "ResultCode", False),
        ("OTelLogs", "DeploymentEnvironmentName", "Invalid Environment"),
        ("OTelLogs", "DeploymentEnvironmentName", 1),
    ],
)
def test_field_scan_rejects_invalid_derived_column_values(
    table: str, column: str, value: object
) -> None:
    output = _run_scan("telemetry_field_scan", _field_response([[table, {column: value}]]))
    assert f"column value {column} | {table} | 1" in output
    assert "fields outside allowlist\t1\tFailed" in output
    if isinstance(value, str):
        assert value not in output


@pytest.mark.parametrize(
    "kind", ["Unspecified", "Internal", "Server", "Client", "Producer", "Consumer"]
)
def test_field_scan_accepts_documented_span_kinds(kind: str) -> None:
    output = _run_scan("telemetry_field_scan", _field_response([["OTelSpans", {"Kind": kind}]]))
    assert "fields outside allowlist\t0\tPassed" in output


@pytest.mark.parametrize(
    "column",
    [
        "Data",
        "Target",
        "Source",
        "Links",
        "Measurements",
        "SessionId",
        "ServiceVersion",
        "K8sPodName",
    ],
)
def test_field_scan_rejects_other_populated_columns(column: str) -> None:
    output = _run_scan(
        "telemetry_field_scan", _field_response([["OTelEvents", {column: "private"}]])
    )
    assert f"column {column} | OTelEvents | 1" in output
    assert "private" not in output


def test_field_findings_are_sorted_and_limited() -> None:
    rows = [["OTelLogs", {f"extra{i:02}": "private" for i in range(65)}]]
    rows.append(["OTelLogs", {"extra64": "private"}])
    output = _run_scan("telemetry_field_scan", _field_response(rows))
    lines = output.splitlines()
    start = lines.index("Field outside allowlist | Table | Rows")
    findings = [line for line in lines[start + 1 :] if line.startswith("column ")]
    assert len(findings) == 60
    assert findings[0] == "column extra64 | OTelLogs | 2"
    assert all(line.startswith("column ") for line in findings)
    assert "column extra58 | OTelLogs | 1" in output
    assert "column extra59 | OTelLogs | 1" not in output
    assert "private" not in output


def test_metric_findings_name_metrics_and_labels_without_values() -> None:
    marker = "distinctive_private_value"
    metric = "unexpected.metric"
    series = {
        "__name__": metric,
        "unexpected.label": marker,
        "label.canary.exampletoken": marker,
        "invalid label\n": marker,
    }
    output = _run_scan(
        "telemetry_metric_scan",
        {"status": "success", "data": [series, series]},
        [metric],
    )
    assert "Metric finding | Count" in output
    assert "metric unexpected.metric | 2" in output
    assert "label unexpected.label on unexpected.metric | 2" in output
    assert "label <canary> on unexpected.metric | 2" in output
    assert "label <invalid name> on unexpected.metric | 2" in output
    assert "metric names and labels\t1\tFailed" in output
    assert marker not in output
    assert "canary.exampletoken" not in output
    assert "invalid label" not in output


@pytest.mark.parametrize(
    ("metric", "expected"),
    [("metric.canary.exampletoken", "<canary>"), ("invalid metric", "<invalid name>")],
)
def test_metric_finding_sanitises_metric_names(metric: str, expected: str) -> None:
    output = _run_scan(
        "telemetry_metric_scan",
        {"status": "success", "data": [{"__name__": metric, "extra": "private"}]},
        [metric],
    )
    assert f"metric {expected} | 1" in output
    assert f"label extra on {expected} | 1" in output
    assert metric not in output
    assert "private" not in output


def test_metric_findings_are_limited() -> None:
    series = {"__name__": "cp.count_total", **{f"label{i:02}": "private" for i in range(35)}}
    output = _run_scan(
        "telemetry_metric_scan",
        {"status": "success", "data": [series]},
        ["cp.count_total"],
    )
    lines = output.splitlines()
    start = lines.index("Metric finding | Count")
    assert len([line for line in lines[start + 1 :] if line.startswith("label ")]) == 30
    assert "label label30 on cp.count_total" not in output
    assert "private" not in output


def test_accepted_azure_prometheus_label_passes(tmp_path: Path) -> None:
    result = _run(_environment(tmp_path), RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "metric names and labels | 0 | Passed" in result.stdout


@pytest.mark.parametrize("label", ["microsoft.amwresourceid", "MICROSOFT.APPRESOURCEID"])
@pytest.mark.parametrize("groups", ["resourceGroups", "resourcegroups"])
def test_ingestion_resource_id_labels_pass(label: str, groups: str) -> None:
    resource_id = f"/subscriptions/sub/{groups}/rg/providers/Microsoft.Example/resource"
    output = _run_scan(
        "telemetry_metric_scan",
        {"status": "success", "data": [{"__name__": "cp.count_total", label: resource_id}]},
        ["cp.count_total"],
    )
    assert "metric names and labels\t0\tPassed" in output
    assert "Metric finding" not in output


@pytest.mark.parametrize("label", ["microsoft.amwresourceid", "MICROSOFT.APPRESOURCEID"])
@pytest.mark.parametrize(
    "value", ["distinctive_private_value", "/subscriptions//resourceGroups/rg", 42]
)
def test_ingestion_labels_with_invalid_values_are_findings(label: str, value: str | int) -> None:
    output = _run_scan(
        "telemetry_metric_scan",
        {"status": "success", "data": [{"__name__": "cp.count_total", label: value}]},
        ["cp.count_total"],
    )
    assert f"label {label} on cp.count_total | 1" in output
    assert "metric names and labels\t1\tFailed" in output
    assert str(value) not in output


@pytest.mark.parametrize(
    "control_metric", ["cp.count", "cp.count_total", "cp_count", "cp_count_total"]
)
@pytest.mark.parametrize("label", ["cp.run_id", "cp_run_id"])
def test_control_metric_is_selected_from_returned_names(
    tmp_path: Path, control_metric: str, label: str
) -> None:
    environment = _environment(tmp_path, control_metric=control_metric)
    environment["PROM_LABEL"] = label
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "site library control | spans=1 logs=1 metrics=1 | Passed" in result.stdout
    commands = [json.loads(line) for line in (tmp_path / "az.jsonl").read_text().splitlines()]
    selectors = [
        unquote(args[args.index("--url") + 1].split("match%5B%5D=", 1)[1].split("&", 1)[0])
        for args in commands
        if "--url" in args
        and "/api/v1/series?" in args[args.index("--url") + 1]
        and f'"{label}"' in unquote(args[args.index("--url") + 1])
    ]
    assert selectors
    assert all(f'__name__="{control_metric}"' in selector for selector in selectors)
    assert all(f'"{label}"="' in selector for selector in selectors)


@pytest.mark.parametrize(
    ("failure", "message", "counts"),
    [
        (
            "names",
            "metric names query: failed (last failure: Forbidden)",
            "spans=1 logs=1 metrics=0",
        ),
        (
            "workspace",
            "workspace query: failed (last failure: BadRequest)",
            "spans=0 logs=0 metrics=1",
        ),
        (
            "series",
            "metric series query: failed (last failure: TooManyRequests)",
            "spans=1 logs=1 metrics=0",
        ),
        (
            "workspace_invalid",
            "workspace query: failed (last failure: InvalidResponse)",
            "spans=0 logs=0 metrics=1",
        ),
        (
            "workspace_partial",
            "workspace query: failed (last failure: PartialError)",
            "spans=0 logs=0 metrics=1",
        ),
        (
            "names_http",
            "metric names query: failed (last failure: 429)",
            "spans=1 logs=1 metrics=0",
        ),
    ],
)
def test_query_failure_reports_code_and_preserves_other_counts(
    tmp_path: Path, failure: str, message: str, counts: str
) -> None:
    environment = _environment(tmp_path)
    environment["QUERY_FAILURE"] = failure
    if failure in {"series", "names_http"}:
        environment["CP_AZ_RETRY"] = "true"
        environment["CP_AZ_RETRY_DELAYS"] = "0 0 0"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert message in result.stdout
    assert f"site library control | {counts} | Failed" in result.stdout
    assert "private query details" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("scan_workspace", "workspace scan query: failed (BadRequest)"),
        ("scan_partial", "workspace scan query: failed (PartialError)"),
        (
            "scan_partial_details",
            "workspace scan query: failed (PartialError: EngineError, SEM0100, Third-code)",
        ),
        (
            "scan_partial_stderr",
            "workspace scan query: failed (PartialError: EngineError, SEM0100)",
        ),
        ("scan_names", "metric names query: failed (Forbidden)"),
        ("scan_series", "metric series query: failed (TooManyRequests)"),
    ],
)
def test_scan_query_failure_reports_code_without_message(
    tmp_path: Path, failure: str, message: str
) -> None:
    environment = _environment(tmp_path)
    environment["QUERY_FAILURE"] = failure
    if failure == "scan_series":
        environment["CP_AZ_RETRY"] = "true"
        environment["CP_AZ_RETRY_DELAYS"] = "0 0 0"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert message in result.stdout
    assert "private query details" not in result.stdout + result.stderr
    assert "private message" not in result.stdout + result.stderr
    assert "private detail" not in result.stdout + result.stderr


def test_controls_search_all_returned_metric_names(tmp_path: Path) -> None:
    environment = _environment(tmp_path, control_metric="cp.count", scan_metric="cp_count_total")
    environment["PROM_CONTROL_METRIC"] = "cp_count_total"
    environment["PROM_LABEL"] = "cp_run_id"
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "site library control | spans=1 logs=1 metrics=1 | Passed" in result.stdout


def test_failed_controls_report_only_safe_bounded_metric_names(tmp_path: Path) -> None:
    environment = _environment(tmp_path, missing_control=True)
    environment["PROM_NAMES"] = json.dumps(
        ["cp.count_total", *(f"cp.metric{i:02}" for i in range(25)), "other.metric", "cp\nprivate"]
    )
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "workspace query: succeeded (last failure: none)" in result.stdout
    assert "metric names query: succeeded (last failure: none)" in result.stdout
    assert "metric series query: succeeded (last failure: none)" in result.stdout
    names = next(line for line in result.stdout.splitlines() if line.startswith("cp metric names"))
    assert len(names.split(": ", 1)[1].split(", ")) == 20
    assert "other.metric" not in result.stdout
    assert "private" not in result.stdout


def test_missing_control_metric_name_fails_before_scans(tmp_path: Path) -> None:
    result = _run(_environment(tmp_path, control_metric=""), RUN)
    assert result.returncode == 1
    assert "site library control | spans=1 logs=1 metrics=0 | Failed" in result.stdout
    assert "canary in logs and traces | 0 | Not run" in result.stdout


def test_control_metric_survives_until_logs_arrive(tmp_path: Path) -> None:
    environment = _environment(tmp_path, delayed_controls=True)
    environment["TELEMETRY_CONTROL_WAIT_SECONDS"] = "60"
    environment["TELEMETRY_POLL_INTERVAL"] = "1"
    result = _run(environment, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "site library control | spans=1 logs=1 metrics=1 | Passed" in result.stdout
    commands = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    controls = [
        args[args.index("--url") + 1]
        for args in commands
        if "--url" in args
        and "/api/v1/series?" in args[args.index("--url") + 1]
        and '"cp.run_id"' in unquote(args[args.index("--url") + 1])
    ]
    assert len(controls) >= 8
    assert all("start=" in url and "end=" in url for url in controls)
    windows = [parse_qs(url.split("?", 1)[1]) for url in controls]
    assert len({window["end"][0] for window in windows}) >= 2
    assert len({window["start"][0] for window in windows}) == 1


def test_missing_control_metric_retains_zero_count(tmp_path: Path) -> None:
    environment = _environment(tmp_path, delayed_controls=True)
    environment["TELEMETRY_CONTROL_WAIT_SECONDS"] = "2"
    environment["TELEMETRY_POLL_INTERVAL"] = "1"
    environment["PROM_NAMES"] = "[]"
    result = _run(environment, RUN)
    assert result.returncode == 1
    assert "site library control | spans=1 logs=1 metrics=0 | Failed" in result.stdout


@pytest.mark.parametrize(
    "metric_name",
    [
        "cp.count",
        "cp.count_total",
        "cp.count_sum",
        "cp.count_count",
        "cp.count_bucket",
        "cp_count",
        "cp_count_total",
        "cp_count_sum",
        "cp_count_count",
        "cp_count_bucket",
    ],
)
def test_allowlisted_metric_suffixes_pass(tmp_path: Path, metric_name: str) -> None:
    result = _run(
        _environment(tmp_path, control_metric="cp.count_total", scan_metric=metric_name),
        RUN,
    )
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
            elif args[:2] == ["kubectl", "get"] and args[2] == "job":
                print(json.dumps({"status": {"conditions": [
                    {"type": "Failed", "status": "True"}
                ]}}))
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
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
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
    assert not any(command[:2] == ["kubectl", "logs"] for command in commands)
    assert not any(command[:2] == ["kubectl", "wait"] for command in commands)


def test_node_probe_runs_the_job_and_reads_its_statuses_without_jq(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "k3s.jsonl"
    created = tmp_path / "created.json"
    token = "canary." + "b" * 32
    library = "run-01ARZ3NDEKTSV4RRFFQ69G5FAV"
    raw = "run-01ARZ3NDEKTSV4RRFFQ69G5FAW"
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
                    "backoffLimit": 0,
                    "template": {"spec": {"containers": [{
                        "name": "workflow-host",
                        "image": "registry.example/workflow-host@sha256:" + "a" * 64,
                    }]}}
                }}}}))
            elif args[:2] == ["kubectl", "create"]:
                Path(os.environ["K3S_CREATED"]).write_text(sys.stdin.read())
            elif args[:2] == ["kubectl", "get"] and args[2] == "job":
                print(json.dumps({"status": {"conditions": [
                    {"type": "Complete", "status": "True"}
                ]}}))
            elif args[:2] == ["kubectl", "logs"]:
                print("plain log line")
                print(json.dumps({
                    "token": os.environ["CANARY_TOKEN"],
                    "libraryRunId": os.environ["CANARY_LIBRARY"],
                    "rawRunId": os.environ["CANARY_RAW"],
                    "raw": {"traces": 200, "logs": 200, "metrics": 200},
                }))
            elif args[:2] == ["kubectl", "delete"]:
                sys.exit(0)
            else:
                sys.exit(2)
            """
        ),
    )
    # The site node has no jq; a jq on the path that always fails shows that none is needed.
    _executable(fake_bin / "jq", "#!/usr/bin/env bash\nexit 127\n")
    environment = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "K3S_LOG": str(calls),
        "K3S_CREATED": str(created),
        "CANARY_TOKEN": token,
        "CANARY_LIBRARY": library,
        "CANARY_RAW": raw,
    }
    result = subprocess.run(  # noqa: S603
        [BASH, str(NODE_PROBE), token, library, raw],
        capture_output=True,
        text=True,
        env=environment,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout.splitlines()[-1]) == {
        "admitted": True,
        "succeeded": True,
        "raw": {"traces": 200, "logs": 200, "metrics": 200},
    }
    job = json.loads(created.read_text())
    assert job["metadata"] == {"name": "telemetry-canary-" + "b" * 32, "namespace": "workflow-host"}
    assert job["spec"]["backoffLimit"] == 0
    container = job["spec"]["template"]["spec"]["containers"][0]
    assert container["env"] == [
        {"name": "CANARY_TOKEN", "value": token},
        {"name": "CANARY_LIBRARY_RUN_ID", "value": library},
        {"name": "CANARY_RAW_RUN_ID", "value": raw},
    ]
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any(command[:2] == ["kubectl", "delete"] for command in commands)
