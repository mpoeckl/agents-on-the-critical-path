"""Tests for the platform events command of the cloud apps and jobs."""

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
EVENT = (
    "Error creating container: mkdir /app/config/models/profiles: read-only file system"
    " | pod 9f0e1d2c-1111-2222-3333-444455556666"
)
ROWS = [["2026-12-03T16:01:02.1234567Z", "cp-workflow-host--abc", "replica-1", "Failed", EVENT]]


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
    cp "${body#@}" "$AZ_QUERY"
    printf '%s\\n' "$AZ_EVENTS"
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    bicep = tmp_path / "bicep"
    bicep.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
parameters = {
    "parameters": {"namePrefix": {"value": os.environ.get("TEST_NAME_PREFIX", "cp")}}
}
if "--outfile" in sys.argv:
    Path(sys.argv[-1]).write_text(json.dumps(parameters))
else:
    print(json.dumps({"parametersJson": json.dumps(parameters)}))
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    return {
        **os.environ,
        "AZ_LOG": str(tmp_path / "az.log"),
        "AZ_QUERY": str(tmp_path / "query.json"),
        "AZ_EVENTS": json.dumps({"tables": [{"rows": ROWS}]}),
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


def test_lists_the_platform_events_of_an_app(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    env["TEST_NAME_PREFIX"] = "xy"
    result = _run("./deploy.sh cloud-events workflow-host 2", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| 12-03 16:01:02 | cp-workflow-host--abc | replica-1 | Failed |" in result.stdout
    assert "read-only file system" in result.stdout
    assert not re.search(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", result.stdout)
    query = json.loads((tmp_path / "query.json").read_text(encoding="utf-8"))["query"]
    assert "ContainerAppName == 'xy-workflow-host'" in query
    assert "ago(2h)" in query


def test_lists_the_platform_events_of_the_telemetry_collector(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh cloud-events telemetry-collector", env)
    assert result.returncode == 0, result.stdout + result.stderr
    query = json.loads((tmp_path / "query.json").read_text(encoding="utf-8"))["query"]
    assert "ContainerAppName == 'cp-telemetry-collector'" in query
    assert "ago(6h)" in query


@pytest.mark.parametrize(
    "command",
    [
        "./deploy.sh cloud-events",
        "./deploy.sh cloud-events unknown-app",
        "./deploy.sh cloud-events model-smoke 25",
    ],
)
def test_refuses_unknown_names_and_hours(tmp_path: Path, command: str) -> None:
    result = _run(command, _environment(tmp_path))
    assert result.returncode == 1
    assert "Usage: ./deploy.sh cloud-events <app or job> [<hours>]" in result.stdout
    assert not (tmp_path / "az.log").exists()
