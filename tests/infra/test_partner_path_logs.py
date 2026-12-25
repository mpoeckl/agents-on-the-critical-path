"""Tests for the partner path log command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
ROWS = [
    [
        "2026-12-03T18:01:02.1234567Z",
        "gateway",
        "POST /partner/v1/messages",
        "401",
        "backend 401; client certificate SUCCESS",
    ],
    [
        "2026-12-03T18:01:02.2234567Z",
        "api management",
        "POST /partner/v1/messages",
        "401",
        "backend 0; validate-jwt TokenSignatureKeyNotFound inbound",
    ],
    [
        "2026-12-03T18:01:03.1234567Z",
        "firewall",
        "/partner/v1/messages|9f0e1d2c-1111-2222-3333-444455556666",
        "Blocked",
        "rule 949110",
    ],
]


def _environment(tmp_path: Path) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
query=""
body=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then next=$((index + 1)); query="${!next}"; fi
  if [ "${!index}" = "--body" ]; then next=$((index + 1)); body="${!next}"; fi
done
case "$1 $2 $3" in
  "stack group show")
    if [ "$query" = "outputs.logAnalyticsCustomerId.value" ]; then
      printf '%s\\n' '"12345678-1234-1234-1234-123456789abc"'
    else
      printf 'null\\n'
    fi
    ;;
  "rest --method post")
    [ "${AZ_QUERY_FAIL:-0}" = 0 ] || exit 1
    cp "${body#@}" "$AZ_QUERY"
    printf '%s\\n' "$AZ_ROWS"
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_QUERY": str(tmp_path / "query.json"),
        "AZ_ROWS": json.dumps({"tables": [{"rows": ROWS}]}),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }


def _run(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            str(COMMAND_DIRECTORY / f"{shlex.split(command)[1]}.sh"),
            *shlex.split(command)[2:],
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=120,
    )


def test_lists_gateway_firewall_and_api_management_records(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh partner-path-logs 3", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "| 12-03 18:01:02 | gateway | POST /partner/v1/messages | 401 |"
        " backend 401; client certificate SUCCESS |"
    ) in result.stdout
    assert "validate-jwt TokenSignatureKeyNotFound inbound" in result.stdout
    assert "| firewall | /partner/v1/messages " in result.stdout
    assert not re.search(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", result.stdout)
    query = json.loads((tmp_path / "query.json").read_text(encoding="utf-8"))["query"]
    assert "ago(3h)" in query
    for table in ("AGWAccessLogs", "AGWFirewallLogs", "ApiManagementGatewayLogs"):
        assert table in query
    for category in ("ApplicationGatewayAccessLog", "ApplicationGatewayFirewallLog", "GatewayLogs"):
        assert f"Category == '{category}'" in query
    for column in ("ServerResponseLatency", "TimeTaken", "BackendTime", "TotalTime"):
        assert column in query
    for column in ("ClientIp", "DetailedData", "LastErrorMessage", "RequestBody", "Headers"):
        assert column not in query


def test_reports_a_failed_query_without_details(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["AZ_QUERY_FAIL"] = "1"
    result = _run("./deploy.sh partner-path-logs", env)
    assert result.returncode == 1
    assert "The platform workspace could not be queried." in result.stdout


@pytest.mark.parametrize(
    "command",
    [
        "./deploy.sh partner-path-logs 0",
        "./deploy.sh partner-path-logs 25",
        "./deploy.sh partner-path-logs 1 2",
    ],
)
def test_refuses_invalid_hours(tmp_path: Path, command: str) -> None:
    result = _run(command, _environment(tmp_path))
    assert result.returncode == 1
    assert "Usage: ./deploy.sh partner-path-logs [<hours>]" in result.stdout
    assert not (tmp_path / "az.log").exists()
