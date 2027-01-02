"""Tests for the content-free diagnostics of the cloud provisioning job."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
HELPERS = ROOT / "scripts/azure-ops.d/_provisioning.sh"
FAILURE = "failed:provisioning step=unit:workflow-host:user error=ProgrammingError sql=33134"
LOG = "\n".join(
    [
        "2026-12-03T14:30:01.12345  Connecting to the container 'provision'...",
        "2026-12-03T14:30:05.1234567Z database: present",
        "2026-12-03T14:30:06.1234567Z stdout F migrations: 5 applied",
        f"2026-12-03T14:30:07.1234567+00:00 {FAILURE}\r",
        "2026-12-03T14:30:07.2234567Z content-that-must-not-appear",
        "unit workflow-host: identity created, user created, role created, mapping created x",
    ]
)


def _execution(name: str, status: str, start: str) -> dict[str, object]:
    return {"name": name, "properties": {"status": status, "startTime": start, "endTime": start}}


EXECUTIONS = [
    _execution("cp-provision-cloud-old1234", "Succeeded", "2026-12-03T10:00:00+00:00"),
    _execution("cp-provision-cloud-new5678", "Failed", "2026-12-03T14:29:50+00:00"),
]
EVENT = (
    "Container 'provision' was terminated with exit code '1' and reason 'ProcessExited'"
    " | replica 9f0e1d2c-1111-2222-3333-444455556666"
)
EVENTS = {"tables": [{"rows": [["2026-12-03T14:30:08.1234567Z", "ContainerTerminated", EVENT]]}]}


def _environment(tmp_path: Path) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s AZURE_EXTENSION_DIR=%s\\n' "$*" "${AZURE_EXTENSION_DIR:-}" >> "$AZ_LOG"
query=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--query" ]; then next=$((index + 1)); query="${!next}"; fi
done
case "$1 $2 $3" in
  "extension add --name") exit 0 ;;
  "containerapp job execution") printf '%s\\n' "$AZ_EXECUTIONS" ;;
  "containerapp job logs") printf '%s\\n' "$AZ_LOG_LINES" ;;
  "stack group show")
    if [ "$query" = "outputs.logAnalyticsCustomerId.value" ]; then
      printf '%s\\n' '"12345678-1234-1234-1234-123456789abc"'
    else
      printf 'null\\n'
    fi
    ;;
  "rest --method post") printf '%s\\n' "$AZ_EVENTS" ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    bicep = tmp_path / "bicep"
    bicep.write_text(
        """#!/usr/bin/env python3
import json, sys
from pathlib import Path
parameters = {"parameters": {"namePrefix": {"value": "cp"}}}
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
        "AZ_EXECUTIONS": json.dumps(EXECUTIONS),
        "AZ_LOG_LINES": LOG,
        "AZ_EVENTS": json.dumps(EVENTS),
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


def test_filter_keeps_only_allowlisted_provisioning_lines() -> None:
    result = subprocess.run(
        ["bash", "-c", f'source "{HELPERS}"; cp_provisioning_lines'],
        input=LOG,
        capture_output=True,
        check=True,
        text=True,
    )
    assert result.stdout.splitlines() == ["database: present", "migrations: 5 applied", FAILURE]


def test_provisioning_diagnostics_require_a_job_name(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; CP_PROVISIONING_JOB=""; CP_PROVISIONING_EXTENSION_DIR="$2"; '
            'cp_provisioning_start_or_reuse ""; start_status=$?; '
            'cp_provisioning_stream execution "$2/log" 1 false; stream_status=$?; '
            "cp_provisioning_events execution; events_status=$?; "
            'cp_provisioning_follow execution "$2/follow"; follow_status=$?; '
            'cp_provisioning_report execution "$2/report"; report_status=$?; '
            'printf "%s %s %s %s %s\\n" "$start_status" "$stream_status" "$events_status" '
            '"$follow_status" "$report_status"',
            "_",
            str(HELPERS),
            str(tmp_path),
        ],
        capture_output=True,
        check=False,
        text=True,
        env=_environment(tmp_path),
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "1 1 1 1 1"
    assert result.stderr.count("cloud provisioning job name is unavailable") == 5
    assert "cloud-zone-up" in result.stderr
    assert "cloud-provision-logs" in result.stderr
    assert not (tmp_path / "az.log").exists()


def test_reports_lines_and_events_of_the_latest_execution(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh cloud-provision-logs", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| cp-provision-cloud-new5678 | Failed |" in result.stdout
    assert "Provisioning log lines read: 6" in result.stdout
    assert FAILURE in result.stdout
    assert "database: present" in result.stdout
    assert "content-that-must-not-appear" not in result.stdout
    assert "Connecting" not in result.stdout
    assert "exit code '1'" in result.stdout
    assert "| 14:30:08 | ContainerTerminated |" in result.stdout
    assert not re.search(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", result.stdout)
    calls = (tmp_path / "az.log").read_text(encoding="utf-8").splitlines()
    install = [call for call in calls if call.startswith("extension add --name containerapp")]
    logs = [call for call in calls if call.startswith("containerapp job logs show")]
    assert install and "--version" in install[0] and "AZURE_EXTENSION_DIR=/" in install[0]
    assert logs and "--execution cp-provision-cloud-new5678" in logs[0]
    assert any(
        "containerapp job execution list --name cp-provision-cloud" in call for call in calls
    )
    assert "--follow false" in logs[0]
    assert "AZURE_EXTENSION_DIR=/" in logs[0]
    query = [call for call in calls if call.startswith("rest --method post")]
    assert query and "api.loganalytics.io/v1/workspaces/" in query[0]


def test_refuses_an_invalid_execution_name(tmp_path: Path) -> None:
    result = _run("./deploy.sh cloud-provision-logs Bad/Name", _environment(tmp_path))
    assert result.returncode == 1
    assert "Invalid execution name." in result.stdout


def test_reports_an_unknown_execution(tmp_path: Path) -> None:
    result = _run(
        "./deploy.sh cloud-provision-logs cp-provision-cloud-none000", _environment(tmp_path)
    )
    assert result.returncode == 1
    assert "No execution of the cloud provisioning job was found." in result.stdout
