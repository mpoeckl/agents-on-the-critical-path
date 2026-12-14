"""Tests for the Azure Local Tier B audit diagnostics command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "scripts/azure-ops.sh"
RUN = "r1a2b3c"
CLUSTER_ID = (
    "/subscriptions/test/resourceGroups/rg-(test)/providers/"
    "Microsoft.Kubernetes/connectedClusters/aks-tb1a2b3c"
)
WORKSPACE_ID = (
    "/subscriptions/test/resourceGroups/rg-test/providers/"
    "Microsoft.OperationalInsights/workspaces/platform"
)
CUSTOMER_ID = "123e4567-e89b-12d3-a456-426614174000"
CANARY = "c3ludGhldGljLXN0YWdlZC1zZWNyZXQtbWFya2VyLTAxMjM0NTY3ODlhYmNkZWY="


def _environment(
    tmp_path: Path,
    *,
    refuse_instance_settings: bool = False,
    invalid_customer_id: bool = False,
    flat_cli: bool = False,
    mixed_cli: bool = False,
    category_group: bool = False,
    missing_destination: bool = False,
    no_logs: bool = False,
    missing_logs: bool = False,
    enabled_missing_category: bool = False,
    disabled_logs: bool = False,
    audit_table: str = "ArcK8sAuditAdmin",
    control_table: str = "ArcK8sControlPlane",
    diagnostics_table: str = "AzureDiagnostics",
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import signal
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["extension", "show"]:
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[args[args.index("--name") + 1]])
elif args[:3] == ["stack", "group", "show"]:
    query = args[args.index("--query") + 1]
    if query == "provisioningState":
        print("Succeeded")
    elif query == "outputs.logAnalyticsWorkspaceId.value":
        print(json.dumps(os.environ["WORKSPACE_ID"]))
    elif query == "outputs.logAnalyticsCustomerId.value":
        print(json.dumps(os.environ["CUSTOMER_ID"]))
    else:
        raise SystemExit(90)
elif args[:2] == ["connectedk8s", "show"]:
    query = args[args.index("--query") + 1]
    print({
        "id": os.environ["CLUSTER_ID"],
        "connectivityStatus": "Connected",
    }[query])
elif args[:2] == ["k8s-extension", "show"]:
    if "--query" in args and args[args.index("--query") + 1] == "properties.namespace":
        print("azure-monitor")
    else:
        print(os.environ.get("EXTENSION_JSON", json.dumps({
            "extensionType": "Microsoft.AKSArc.AzureMonitor",
            "version": None,
            "releaseTrain": "stable",
            "autoUpgradeMinorVersion": True,
            "provisioningState": "Succeeded",
            "properties": {
                "namespace": "azure-monitor",
                "scope": {"cluster": {"releaseNamespace": "azure-monitor"}},
            },
            "statuses": [{"code": "Installed"}],
        })))
elif args[:4] == ["monitor", "diagnostic-settings", "list", "--resource"]:
    properties = {
            "workspaceId": os.environ["WORKSPACE_ID"],
            "logAnalyticsDestinationType": "Dedicated",
            "logs": (
                [{"categoryGroup": "kube-audit-admin", "enabled": True}]
                if os.environ.get("CATEGORY_GROUP") == "true"
                else [{"category": os.environ.get("SETTING_CATEGORY", "kube-audit-admin"),
                       "enabled": True}]
            ),
        }
    if os.environ.get("MISSING_DESTINATION") == "true":
        properties.pop("logAnalyticsDestinationType")
    if os.environ.get("NO_LOGS") == "true":
        properties["logs"] = []
    if os.environ.get("MISSING_LOGS") == "true":
        properties.pop("logs")
    if os.environ.get("ENABLED_MISSING_CATEGORY") == "true":
        properties["logs"] = [{"enabled": True}]
    if os.environ.get("DISABLED_LOGS") == "true":
        properties["logs"] = [{"category": "kube-audit-admin", "enabled": False}]
    setting = {
        "name": os.environ.get("SETTING_NAME", "kubernetes-audit"),
    }
    if os.environ.get("FLAT_CLI") == "true":
        setting.update(properties)
    elif os.environ.get("MIXED_CLI") == "true":
        setting["properties"] = {"unrelated": "nested"}
        setting.update(properties)
    else:
        setting["properties"] = properties
    settings = [setting]
    print(json.dumps({"value": settings} if os.environ.get("CLI_OBJECT") else settings))
elif args[:5] == ["monitor", "diagnostic-settings", "categories", "list", "--resource"]:
    categories = [
        {"category": "kube-audit-admin", "categoryType": "Logs"},
        {"category": "kube-audit", "categoryType": "Logs"},
        {"category": os.environ.get("OFFERED_CATEGORY", "-"), "categoryType": "-"},
    ]
    if os.environ.get("OFFERED_CATEGORY_GROUP"):
        categories.append({
            "categoryGroup": os.environ["OFFERED_CATEGORY_GROUP"], "categoryType": "Logs",
        })
    print(json.dumps({"value": categories}))
elif args[:1] == ["rest"]:
    method = args[args.index("--method") + 1]
    url = args[args.index("--url") + 1]
    if method == "get" and "HybridContainerService" in url:
        if os.environ["REFUSE_INSTANCE_SETTINGS"] == "true":
            print("ERROR: (NoRegisteredProviderFound) " + os.environ["CANARY"], file=sys.stderr)
            raise SystemExit(1)
        settings = [{
            "name": "instance-audit",
            "properties": {
                "workspaceId": os.environ["WORKSPACE_ID"],
                "logAnalyticsDestinationType": "AzureDiagnostics",
                "logs": (
                    [{"categoryGroup": "kube-audit", "enabled": True}]
                    if os.environ.get("CATEGORY_GROUP") == "true"
                    else [{"category": "kube-audit", "enabled": True}]
                ),
            },
        }]
        if os.environ.get("MISSING_DESTINATION") == "true":
            settings[0]["properties"].pop("logAnalyticsDestinationType")
        print(json.dumps(settings if os.environ.get("REST_ARRAY") else {"value": settings}))
    elif method == "get" and url.endswith("/tables?api-version=2022-10-01"):
        print(json.dumps({"value": [
            {"name": os.environ["AUDIT_TABLE"]},
            {"name": os.environ["CONTROL_TABLE"]},
            {"name": os.environ["DIAGNOSTICS_TABLE"]},
        ]}))
    elif method == "post":
        body_path = args[args.index("--body") + 1][1:]
        query = json.loads(Path(body_path).read_text(encoding="utf-8"))["query"]
        with Path(os.environ["QUERY_LOG"]).open("a", encoding="utf-8") as log:
            log.write(json.dumps(query) + "\\n")
        if query.startswith("_LogOperation") and "| summarize Count" in query:
            rows = [["4", "Extension", "Microsoft.Insights/diagnosticSettings/write", "Warning"]]
        elif query.startswith("_LogOperation"):
            rows = [[
                "2026-12-11 17:00:00",
                "Extension",
                "Microsoft.Insights/diagnosticSettings/write",
                "Warning",
                "Details contain " + os.environ["CANARY"],
            ]]
        elif query.startswith("Usage"):
            rows = [["12.5"]]
        elif query.splitlines()[0] == os.environ["AUDIT_TABLE"]:
            rows = [["4", "2026-12-11 16:59:00"]]
        elif query.splitlines()[0] == os.environ["CONTROL_TABLE"]:
            rows = [["1", "2026-12-11 16:58:00"]]
        elif query.splitlines()[0] == os.environ["DIAGNOSTICS_TABLE"]:
            rows = [["2", "2026-12-11 16:57:00"]]
        else:
            raise SystemExit(90)
        print(json.dumps({"tables": [{"rows": rows}]}))
    else:
        raise SystemExit(90)
elif args[:2] == ["resource", "show"]:
    print(json.dumps({
        "dailyQuotaGb": 1,
        "dataIngestionStatus": "OverQuota",
        "quotaNextResetTime": "2026-12-12T00:00:00Z",
    }))
elif args[:2] == ["connectedk8s", "proxy"]:
    target = Path(args[args.index("--file") + 1])
    target.write_text("apiVersion: v1\\n", encoding="utf-8")
    signal.pause()
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["KUBECTL_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["get", "--raw=/readyz"]:
    raise SystemExit(0)
if args[:3] == ["get", "pods", "--all-namespaces"]:
    print(json.dumps({"items": [
        {
            "metadata": {
                "namespace": "kube-system",
                "name": "audit-agent-123",
                "labels": {"component": "audit-collector"},
            },
            "status": {
                "phase": "Running",
                "containerStatuses": [{"ready": True, "restartCount": 0}],
            },
        },
        {
            "metadata": {
                "namespace": "azure-monitor",
                "name": "ama-logs-abc",
                "labels": {"app.kubernetes.io/name": "ama-logs"},
            },
            "status": {
                "phase": "Running",
                "containerStatuses": [{"ready": False, "restartCount": 2}],
            },
        },
        {
            "metadata": {
                "namespace": "other",
                "name": "audit-unrelated",
                "labels": {},
            },
            "status": {"phase": "Running", "containerStatuses": []},
        },
    ]}))
elif args[0] == "-n" and args[2] == "logs":
    print("error collection failed for " + os.environ["CANARY"])
    print("denied: 403")
elif args[:3] == ["-n", "tier-a-tests", "create"]:
    raise SystemExit(0)
elif args[:3] == ["-n", "tier-a-tests", "delete"]:
    raise SystemExit(0)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    return os.environ | {
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "QUERY_LOG": str(tmp_path / "queries.jsonl"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "CLUSTER_ID": CLUSTER_ID,
        "WORKSPACE_ID": WORKSPACE_ID,
        "CUSTOMER_ID": "-" * 36 if invalid_customer_id else CUSTOMER_ID,
        "CANARY": CANARY,
        "AUDIT_TABLE": audit_table,
        "CONTROL_TABLE": control_table,
        "DIAGNOSTICS_TABLE": diagnostics_table,
        "REFUSE_INSTANCE_SETTINGS": str(refuse_instance_settings).lower(),
        "FLAT_CLI": str(flat_cli).lower(),
        "MIXED_CLI": str(mixed_cli).lower(),
        "CATEGORY_GROUP": str(category_group).lower(),
        "MISSING_DESTINATION": str(missing_destination).lower(),
        "NO_LOGS": str(no_logs).lower(),
        "MISSING_LOGS": str(missing_logs).lower(),
        "ENABLED_MISSING_CATEGORY": str(enabled_missing_category).lower(),
        "DISABLED_LOGS": str(disabled_logs).lower(),
    }


def _run(arguments: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DISPATCHER), f"/azure tier-b-audit-diagnostics {RUN}{arguments}"],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )


def _calls(env: dict[str, str], key: str) -> list[list[str]]:
    path = Path(env[key])
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _write_calls(calls: list[list[str]]) -> list[list[str]]:
    verbs = {"create", "delete", "apply", "patch", "replace", "edit"}
    return [args for args in calls if any(argument in verbs for argument in args)]


def test_read_only_report_sanitises_data_and_reports_absent_table(tmp_path: Path) -> None:
    env = _environment(tmp_path)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| Connected cluster | kubernetes-audit | kube-audit-admin | Dedicated | yes | read |"
        in result.stdout
    )
    assert (
        "| Provisioned cluster instance | instance-audit | kube-audit | AzureDiagnostics | "
        "yes | read |" in result.stdout
    )
    assert "kube-audit-admin" in result.stdout
    assert (
        "| Microsoft.AKSArc.AzureMonitor | not pinned | stable | yes | Succeeded |" in result.stdout
    )
    assert "| ArcK8sAuditAdmin | 4 | 2026-12-11 16:59:00 |" in result.stdout
    assert "| ArcK8sAudit | table absent |" in result.stdout
    assert "OverQuota" in result.stdout and "yes" in result.stdout
    assert "audit-agent-123" in result.stdout and "ama-logs-abc" in result.stdout
    assert "Pattern 1" in result.stdout
    assert (
        "| 4 | Extension | Microsoft.Insights/diagnosticSettings/write | Warning |" in result.stdout
    )
    assert "Details contain <value>" in result.stdout
    assert CANARY not in result.stdout + result.stderr
    assert _write_calls(_calls(env, "AZ_LOG")) == []
    assert _write_calls(_calls(env, "KUBECTL_LOG")) == []
    assert all(
        "--tail=200" in args
        for args in _calls(env, "KUBECTL_LOG")
        if args[0] == "-n" and args[2] == "logs"
    )
    assert any(
        args[:3] == ["rest", "--method", "get"]
        and "HybridContainerService/provisionedClusterInstances/default/providers/"
        "Microsoft.Insights/diagnosticSettings"
        in args[args.index("--url") + 1]
        for args in _calls(env, "AZ_LOG")
    )


@pytest.mark.parametrize("cli_object", [False, True])
@pytest.mark.parametrize("rest_array", [False, True])
def test_settings_support_array_and_object_responses(
    tmp_path: Path, cli_object: bool, rest_array: bool
) -> None:
    env = _environment(tmp_path)
    if cli_object:
        env["CLI_OBJECT"] = "1"
    if rest_array:
        env["REST_ARRAY"] = "1"

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| Connected cluster | kubernetes-audit | kube-audit-admin | Dedicated | yes | read |"
        in result.stdout
    )
    assert (
        "| Provisioned cluster instance | instance-audit | kube-audit | AzureDiagnostics | "
        "yes | read |" in result.stdout
    )


@pytest.mark.parametrize(
    ("flat_cli", "category_group", "missing_destination", "category", "destination"),
    [
        (True, False, False, "kube-audit-admin", "Dedicated"),
        (True, True, False, "kube-audit-admin", "Dedicated"),
        (True, False, True, "kube-audit-admin", "unknown"),
    ],
)
def test_flat_cli_category_and_destination_variants(
    tmp_path: Path,
    flat_cli: bool,
    category_group: bool,
    missing_destination: bool,
    category: str,
    destination: str,
) -> None:
    env = _environment(
        tmp_path,
        flat_cli=flat_cli,
        category_group=category_group,
        missing_destination=missing_destination,
    )

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        f"| Connected cluster | kubernetes-audit | {category} | {destination} | yes | read |"
        in result.stdout
    )
    if missing_destination:
        assert (
            "| Provisioned cluster instance | instance-audit | kube-audit | unknown | yes | read |"
            in result.stdout
        )


def test_category_group_is_reported_for_available_categories(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["OFFERED_CATEGORY_GROUP"] = "auditAll"

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "| auditAll | Logs |" in result.stdout


def test_mixed_cli_shape_merges_flat_fields_with_properties(tmp_path: Path) -> None:
    env = _environment(tmp_path, mixed_cli=True)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| Connected cluster | kubernetes-audit | kube-audit-admin | Dedicated | yes | read |"
        in result.stdout
    )


def test_no_enabled_log_categories_reports_none(tmp_path: Path) -> None:
    env = _environment(tmp_path, no_logs=True)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| Connected cluster | kubernetes-audit | none | Dedicated | yes | read |" in result.stdout
    )


@pytest.mark.parametrize(
    ("missing_logs", "enabled_missing_category", "expected"),
    [
        (True, False, "unknown"),
        (False, True, "unknown"),
    ],
)
def test_missing_logs_or_category_reports_unknown(
    tmp_path: Path,
    missing_logs: bool,
    enabled_missing_category: bool,
    expected: str,
) -> None:
    env = _environment(
        tmp_path,
        missing_logs=missing_logs,
        enabled_missing_category=enabled_missing_category,
    )

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        f"| Connected cluster | kubernetes-audit | {expected} | Dedicated | yes | read |"
        in result.stdout
    )


def test_disabled_logs_report_none(tmp_path: Path) -> None:
    env = _environment(tmp_path, disabled_logs=True)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        "| Connected cluster | kubernetes-audit | none | Dedicated | yes | read |" in result.stdout
    )


@pytest.mark.parametrize(
    ("extension", "expected"),
    [
        (
            {
                "properties": {
                    "version": "1.2.3",
                    "releaseTrain": "stable",
                    "autoUpgradeMinorVersion": False,
                }
            },
            "| - | 1.2.3 | stable | no | - |",
        ),
        (
            {
                "version": "2.0",
                "releaseTrain": "preview",
                "autoUpgradeMinorVersion": False,
                "properties": {
                    "version": "1.0",
                    "releaseTrain": "stable",
                    "autoUpgradeMinorVersion": True,
                },
            },
            "| - | 2.0 | preview | no | - |",
        ),
        ({}, "| - | not pinned | - | unknown | - |"),
        (
            {
                "extensionType": "bad | data",
                "version": "bad | data",
                "releaseTrain": "bad | data",
                "provisioningState": "bad | data",
            },
            "| withheld | withheld | withheld | unknown | withheld |",
        ),
    ],
)
def test_extension_fields_and_placeholders(
    tmp_path: Path, extension: dict[str, object], expected: str
) -> None:
    env = _environment(tmp_path)
    env["EXTENSION_JSON"] = json.dumps(extension)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert expected in result.stdout


@pytest.mark.parametrize(("value", "expected"), [("-", "-"), ("bad | data", "withheld")])
def test_setting_and_category_values_are_sanitised(
    tmp_path: Path, value: str, expected: str
) -> None:
    env = _environment(tmp_path)
    env.update(SETTING_NAME=value, SETTING_CATEGORY=value, OFFERED_CATEGORY=value)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert (
        f"| Connected cluster | {expected} | {expected} | Dedicated | yes | read |" in result.stdout
    )
    assert f"| {expected} | - |" in result.stdout
    assert "bad | data" not in result.stdout


@pytest.mark.parametrize(
    ("audit_table", "control_table", "diagnostics_table"),
    [
        ("ArcK8sAuditAdmin", "ArcK8sControlPlane", "AzureDiagnostics"),
        ("arck8sauditadmin", "ARCK8SCONTROLPLANE", "azurediagnostics"),
    ],
)
def test_query_uses_exact_workspace_table_name(
    tmp_path: Path, audit_table: str, control_table: str, diagnostics_table: str
) -> None:
    env = _environment(
        tmp_path,
        audit_table=audit_table,
        control_table=control_table,
        diagnostics_table=diagnostics_table,
    )

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    queries = [
        json.loads(line) for line in Path(env["QUERY_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert {audit_table, control_table, diagnostics_table} <= {
        query.splitlines()[0] for query in queries
    }
    assert "| ArcK8sAuditAdmin | 4 | 2026-12-11 16:59:00 |" in result.stdout
    assert "| ArcK8sAudit | table absent |" in result.stdout


def test_probe_creates_and_deletes_only_one_configmap_in_test_namespace(tmp_path: Path) -> None:
    env = _environment(tmp_path)

    result = _run(" probe", env)

    assert result.returncode == 0, result.stderr + result.stdout
    writes = _write_calls(_calls(env, "KUBECTL_LOG"))
    assert len(writes) == 2
    create, delete = writes
    assert create[:4] == ["-n", "tier-a-tests", "create", "configmap"]
    assert delete[:4] == ["-n", "tier-a-tests", "delete", "configmap"]
    assert create[4] == delete[4]
    assert re.fullmatch(r"audit-probe-[0-9a-f]{6}", create[4])
    assert re.search(
        r"Probe ConfigMap created at \(UTC\): \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", result.stdout
    )
    assert re.search(
        r"Probe ConfigMap deleted at \(UTC\): \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", result.stdout
    )
    assert CANARY not in result.stdout + result.stderr
    assert _write_calls(_calls(env, "AZ_LOG")) == []


def test_refused_provisioned_instance_read_reports_only_error_code(tmp_path: Path) -> None:
    env = _environment(tmp_path, refuse_instance_settings=True)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "not supported (NoRegisteredProviderFound)" in result.stdout
    assert CANARY not in result.stdout + result.stderr


def test_malformed_customer_id_is_not_used_in_a_workspace_query(tmp_path: Path) -> None:
    env = _environment(tmp_path, invalid_customer_id=True)

    result = _run("", env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "Platform workspace query: unavailable" in result.stdout
    assert all(args[:3] != ["rest", "--method", "post"] for args in _calls(env, "AZ_LOG"))
    assert CANARY not in result.stdout + result.stderr
