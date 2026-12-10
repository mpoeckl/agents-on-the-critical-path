"""Tests for Tier B site reporting helpers."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SITE_SCRIPT = "scripts/azure-ops.d/_tier_b_site.sh"
RUN = "t1a2b3c"


def _bash(
    command: str,
    *,
    input_text: str = "",
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", "-c", command],
        cwd=ROOT,
        input=input_text,
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | (env or {}),
    )


def _result_lines(*records: dict[str, object]) -> str:
    return "\n".join(json.dumps(record) for record in records)


def _contains_null(value: object) -> bool:
    if isinstance(value, dict):
        return any(_contains_null(item) for item in value.values())
    if isinstance(value, list):
        return any(_contains_null(item) for item in value)
    return value is None


def test_test_rows_from_lines_prints_only_matching_validated_results() -> None:
    lines = "\n".join(
        [
            "ordinary log output",
            json.dumps({"run": "t000000", "check": "ignored", "outcome": "failed"}),
            json.dumps({"run": RUN, "event": "unrelated", "message": "ignored"}),
            json.dumps({"run": RUN, "check": "manifest-ready", "outcome": "passed", "code": None}),
            json.dumps(
                {"run": RUN, "check": "service-health", "outcome": "failed", "code": "timeout"}
            ),
            json.dumps({"run": RUN, "summary": "tier-a-tests", "passed": 1, "failed": 1}),
            "not JSON",
        ]
    )

    result = _bash(
        f'source {SITE_SCRIPT}; tier_b_site_test_rows_from_lines "$RUN_ID"',
        input_text=lines,
        env={"RUN_ID": RUN},
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "manifest-ready\tpassed\t-",
        "service-health\tfailed\ttimeout",
        "summary\tpassed 1\tfailed 1",
    ]


@pytest.mark.parametrize(
    "records",
    [
        (
            {"run": RUN, "check": "valid", "outcome": "passed", "code": None},
            {"run": RUN, "summary": "tier-a-tests", "passed": 0, "failed": 0},
        ),
        (
            {"run": RUN, "check": "valid", "outcome": "passed", "code": None},
            {"run": RUN, "summary": "tier-a-tests", "passed": 0, "failed": 1},
        ),
    ],
)
def test_test_rows_from_lines_requires_consistent_summary(
    records: tuple[dict[str, object], ...],
) -> None:
    result = _bash(
        f'source {SITE_SCRIPT}; tier_b_site_test_rows_from_lines "$RUN_ID"',
        input_text=_result_lines(*records),
        env={"RUN_ID": RUN},
    )

    assert result.returncode != 0
    assert result.stdout == ""


def test_test_rows_from_lines_rejects_missing_or_ambiguous_summary() -> None:
    check = {"run": RUN, "check": "valid", "outcome": "passed", "code": None}
    for summaries in ([], [{"run": RUN, "summary": "tier-a-tests", "passed": 1, "failed": 0}] * 2):
        result = _bash(
            f'source {SITE_SCRIPT}; tier_b_site_test_rows_from_lines "$RUN_ID"',
            input_text=_result_lines(check, *summaries),
            env={"RUN_ID": RUN},
        )

        assert result.returncode != 0
        assert result.stdout == ""


@pytest.mark.parametrize(
    "check",
    [
        {"check": "contains spaces", "outcome": "passed", "code": None},
        {"check": 42, "outcome": "passed", "code": None},
        {"check": "valid", "outcome": "unknown", "code": None},
        {"check": "valid", "outcome": "passed", "code": "contains spaces"},
        {"check": "valid", "outcome": "passed", "code": 42},
    ],
)
def test_test_rows_from_lines_rejects_invalid_check_fields(check: dict[str, object]) -> None:
    lines = _result_lines(
        {"run": RUN, **check},
        {"run": RUN, "summary": "tier-a-tests", "passed": 1, "failed": 0},
    )

    result = _bash(
        f'source {SITE_SCRIPT}; tier_b_site_test_rows_from_lines "$RUN_ID"',
        input_text=lines,
        env={"RUN_ID": RUN},
    )

    assert result.returncode != 0
    assert result.stdout == ""


def test_set_extra_namespace_variables_keeps_only_parameter_value_or_reference(
    tmp_path: Path,
) -> None:
    current = {
        "parameters": {
            "location": {"value": "westeurope", "type": "string", "expression": None},
            "identity": {
                "reference": {"keyVault": {"id": "/vault/id"}, "secretName": "identity"},
                "type": "secureString",
                "expression": None,
            },
            "enabled": {"value": True, "reference": None, "expression": None},
            "array": {"value": ["one", 2], "expression": None},
            "object": {"value": {"nested": "value"}, "expression": None},
            "number": {"value": 42, "expression": None},
            "rawString": "raw",
            "rawBoolean": False,
            "rawNumber": 7,
            "rawArray": [1, 2],
        }
    }
    parameter_file = tmp_path / "parameters.json"
    args_file = tmp_path / "stack-up-args"
    key_vault_id = (
        "/subscriptions/test/resourceGroups/rg-site/providers/Microsoft.KeyVault/vaults/site"
    )
    result = _bash(
        f"""
        source {SITE_SCRIPT}
        az() {{ printf '%s\\n' "$STACK_PARAMETERS"; }}
        cp_stack_up() {{ printf '%s\\n' "$@" >"$STACK_UP_ARGS"; }}
        cp_remaining() {{ printf '0\\n'; }}
        TIER_B_SITE_STACK=cp-tierb-site-r1a2b3c
        RG_SITE=rg-site
        CP_RUN_ID=r1a2b3c
        tier_b_site_set_extra_namespace_variables \
          '{{"namespace":"test"}}' "$PARAMETER_FILE" "$DEPLOYMENT_ROOT" "$KEY_VAULT_ID"
        """,
        env={
            "STACK_PARAMETERS": json.dumps(current),
            "STACK_UP_ARGS": str(args_file),
            "PARAMETER_FILE": str(parameter_file),
            "DEPLOYMENT_ROOT": str(ROOT),
            "KEY_VAULT_ID": key_vault_id,
        },
    )

    assert result.returncode == 0, result.stderr
    assert parameter_file.stat().st_mode & 0o777 == 0o600
    written = json.loads(parameter_file.read_text(encoding="utf-8"))["parameters"]
    assert written == {
        "location": {"value": "westeurope"},
        "identity": {"reference": {"keyVault": {"id": "/vault/id"}, "secretName": "identity"}},
        "enabled": {"value": True},
        "array": {"value": ["one", 2]},
        "object": {"value": {"nested": "value"}},
        "number": {"value": 42},
        "rawString": {"value": "raw"},
        "rawBoolean": {"value": False},
        "rawNumber": {"value": 7},
        "rawArray": {"value": [1, 2]},
        "extraNamespaceVariables": {"value": {"namespace": "test"}},
        "sqlAdminPassword": {
            "reference": {
                "keyVault": {"id": key_vault_id},
                "secretName": "tierb-r1a2b3c-sql",
            }
        },
    }
    assert not _contains_null(written)
    assert args_file.read_text(encoding="utf-8").splitlines() == [
        "cp-tierb-site-r1a2b3c",
        "rg-site",
        str(ROOT / "infra/tier-b/site.bicep"),
        str(parameter_file),
        "none",
    ]


@pytest.fixture
def fake_tools(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    return bin_dir


def test_test_result_rows_reads_and_filters_local_job_logs(
    tmp_path: Path, fake_tools: Path
) -> None:
    site_temp = tmp_path / "site"
    site_temp.mkdir()
    (site_temp / "kubeconfig").write_text("test config", encoding="utf-8")
    kubectl = fake_tools / "kubectl"
    kubectl.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$LOG_LINES"\n',
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    lines = _result_lines(
        {"run": RUN, "check": "database-ready", "outcome": "passed", "code": None},
        {"run": RUN, "summary": "tier-a-tests", "passed": 1, "failed": 0},
        {"run": "t000000", "check": "other-run", "outcome": "failed", "code": "internal"},
    )

    result = _bash(
        f"""
        source {SITE_SCRIPT}
        cp_stack_output() {{ touch "$WORKSPACE_ACCESSED"; return 1; }}
        az() {{ touch "$WORKSPACE_ACCESSED"; return 1; }}
        tier_b_site_test_result_rows "$RUN_ID"
        """,
        env={
            "RUN_ID": RUN,
            "TIER_B_SITE_TEMP_DIR": str(site_temp),
            "PATH": f"{fake_tools}:{os.environ['PATH']}",
            "LOG_LINES": lines,
            "WORKSPACE_ACCESSED": str(tmp_path / "workspace-accessed"),
        },
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "database-ready\tpassed\t-",
        "summary\tpassed 1\tfailed 0",
    ]
    assert not (tmp_path / "workspace-accessed").exists()


@pytest.mark.parametrize("job_status", ["failed", "incomplete"])
def test_test_result_rows_falls_back_to_log_analytics(
    tmp_path: Path, fake_tools: Path, job_status: str
) -> None:
    site_temp = tmp_path / "site"
    site_temp.mkdir()
    (site_temp / "kubeconfig").write_text("test config", encoding="utf-8")
    kubectl = fake_tools / "kubectl"
    kubectl.write_text(
        '#!/bin/sh\nif [ "$JOB_STATUS" = failed ]; then exit 1; fi\n'
        'printf "%s\\n" "$INCOMPLETE_LOG"\n',
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    lines = _result_lines(
        {"run": RUN, "check": "cluster-ready", "outcome": "passed", "code": None},
        {"run": RUN, "summary": "tier-a-tests", "passed": 1, "failed": 0},
    )
    response = json.dumps({"tables": [{"rows": [[line] for line in lines.splitlines()]}]})

    result = _bash(
        f"""
        source {SITE_SCRIPT}
        cp_stack_output() {{ printf '"%s"\\n' '123e4567-e89b-12d3-a456-426614174000'; }}
        az() {{
          printf '%s\\n' "$@" >"$AZ_ARGS"
          while [ "$1" != "--body" ]; do shift; done
          printf '%s\\n' "${{2#@}}" >"$BODY_PATH"
          cat "${{2#@}}" >"$BODY_COPY"
          printf '%s\\n' "$AZ_RESPONSE"
        }}
        tier_b_site_test_result_rows "$RUN_ID"
        """,
        env={
            "RUN_ID": RUN,
            "TIER_B_SITE_TEMP_DIR": str(site_temp),
            "PATH": f"{fake_tools}:{os.environ['PATH']}",
            "TMPDIR": str(temporary),
            "AZ_RESPONSE": response,
            "JOB_STATUS": job_status,
            "INCOMPLETE_LOG": _result_lines(
                {"run": RUN, "check": "local-check", "outcome": "passed", "code": None}
            ),
            "AZ_ARGS": str(tmp_path / "az-args"),
            "BODY_PATH": str(tmp_path / "body-path"),
            "BODY_COPY": str(tmp_path / "body-copy"),
        },
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "cluster-ready\tpassed\t-",
        "summary\tpassed 1\tfailed 0",
    ]
    arguments = (tmp_path / "az-args").read_text(encoding="utf-8").splitlines()
    assert arguments[:3] == ["rest", "--method", "post"]
    assert arguments[arguments.index("--url") + 1] == (
        "https://api.loganalytics.io/v1/workspaces/123e4567-e89b-12d3-a456-426614174000/query"
    )
    body = json.loads((tmp_path / "body-copy").read_text(encoding="utf-8"))
    assert body["timespan"] == "P1D"
    assert "PodNamespace == 'tier-a-tests'" in body["query"]
    assert f"PodName startswith 'tier-a-tests-{RUN}-'" in body["query"]
    assert f"Line has '{RUN}'" in body["query"]
    body_path = Path((tmp_path / "body-path").read_text(encoding="utf-8").strip())
    assert not body_path.exists()


def test_test_result_rows_rejects_invalid_run_before_accessing_tools(
    fake_tools: Path,
) -> None:
    result = _bash(
        f'source {SITE_SCRIPT}; tier_b_site_test_result_rows "$RUN_ID"',
        env={"RUN_ID": "invalid", "PATH": str(fake_tools)},
    )

    assert result.returncode != 0
    assert result.stdout == ""


@pytest.mark.parametrize("az_status", [0, 1])
def test_workspace_query_sends_body_and_removes_it(tmp_path: Path, az_status: int) -> None:
    result = _bash(
        f"""
        source {SITE_SCRIPT}
        cp_stack_output() {{ printf '"%s"\\n' "$CUSTOMER_ID"; }}
        az() {{
          printf '%s\\n' "$@" >"$AZ_ARGS"
          while [ "$1" != "--body" ]; do shift; done
          printf '%s\\n' "${{2#@}}" >"$BODY_PATH"
          cat "${{2#@}}" >"$BODY_COPY"
          [ "$AZ_STATUS" = 0 ] || return 1
          printf '%s\\n' '{{"tables":[]}}'
        }}
        tier_b_site_workspace_query "$QUERY"
        """,
        env={
            "RG_PLATFORM": "platform",
            "CUSTOMER_ID": "123e4567-e89b-12d3-a456-426614174000",
            "AZ_STATUS": str(az_status),
            "AZ_ARGS": str(tmp_path / "args"),
            "BODY_PATH": str(tmp_path / "path"),
            "BODY_COPY": str(tmp_path / "body"),
            "QUERY": "ContainerLogV2 | take 1",
        },
    )
    assert result.returncode == az_status
    assert json.loads((tmp_path / "body").read_text()) == {
        "query": "ContainerLogV2 | take 1",
        "timespan": "P1D",
    }
    assert not Path((tmp_path / "path").read_text().strip()).exists()
    assert (tmp_path / "args").read_text().splitlines()[:3] == ["rest", "--method", "post"]
    assert result.stdout == ('{"tables":[]}\n' if az_status == 0 else "")


def test_workspace_query_rejects_invalid_customer_id_without_azure(tmp_path: Path) -> None:
    result = _bash(
        f"""
        source {SITE_SCRIPT}
        cp_stack_output() {{ printf '"invalid"\\n'; }}
        az() {{ touch "$AZ_CALLED"; }}
        tier_b_site_workspace_query "query"
        """,
        env={"RG_PLATFORM": "platform", "AZ_CALLED": str(tmp_path / "called")},
    )
    assert result.returncode != 0
    assert not (tmp_path / "called").exists()


def test_workspace_report_filters_rows_and_keeps_cluster_id_in_query(tmp_path: Path) -> None:
    cluster = "/subscriptions/test/resourceGroups/site/providers/cluster"
    rows = [
        ["Table, all clusters", "KubeEvents", "12 records"],
        ["Table, this cluster", "ContainerLogV2", "3 records, newest 2026-12-10 05:30"],
        ["other source", "KubeEvents", "1 records"],
        ["Table, all clusters", "bad/table", "1 records"],
        ["Table, this cluster", "KubeEvents", "bad|value"],
        ["Table, this cluster", "KubeEvents"],
        ["Table, this cluster", "KubeEvents", "1 records", "extra"],
    ]
    result = _bash(
        f"""
        source {SITE_SCRIPT}
        az() {{ printf '%s\\n' "$CLUSTER_ID"; }}
        tier_b_site_workspace_query() {{
          printf '%s' "$1" >"$QUERY_FILE"
          printf '%s\\n' "$RESPONSE"
        }}
        tier_b_site_report_workspace
        """,
        env={
            "TIER_B_SITE_CLUSTER": "cluster",
            "RG_SITE": "site",
            "CLUSTER_ID": cluster,
            "QUERY_FILE": str(tmp_path / "query"),
            "RESPONSE": json.dumps({"tables": [{"rows": rows}]}),
        },
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "| Workspace, last two hours | Table | Records |",
        "| --- | --- | --- |",
        "| Table, all clusters | KubeEvents | 12 records |",
        "| Table, this cluster | ContainerLogV2 | 3 records, newest 2026-12-10 05:30 |",
    ]
    query = (tmp_path / "query").read_text()
    assert f"tolower('{cluster}')" in query
    assert "ago(2h)" in query
    assert cluster not in result.stdout + result.stderr


@pytest.mark.parametrize("case", ["empty", "unreadable", "invalid", "query-failed"])
def test_workspace_report_handles_empty_or_unavailable(case: str) -> None:
    result = _bash(
        f"""
        source {SITE_SCRIPT}
        az() {{
          [ "$CASE" != unreadable ] || return 1
          if [ "$CASE" = invalid ]; then echo "not-an-id"; else echo "/subscriptions/test"; fi
        }}
        tier_b_site_workspace_query() {{
          [ "$CASE" != query-failed ] || return 1
          echo '{{"tables":[{{"rows":[]}}]}}'
        }}
        tier_b_site_report_workspace
        """,
        env={"TIER_B_SITE_CLUSTER": "cluster", "RG_SITE": "site", "CASE": case},
    )
    assert result.returncode == 0, result.stderr
    if case == "empty":
        assert result.stdout.splitlines() == [
            "| Workspace, last two hours | Table | Records |",
            "| --- | --- | --- |",
            "| none |  |  |",
        ]
    else:
        assert result.stdout == "Workspace records: unavailable\n"
