# ruff: noqa: S603, S607

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"


def _result_lines(output: str) -> list[str]:
    return [line for line in output.splitlines() if line.startswith("RESULT ")]


@pytest.mark.parametrize(
    ("mode", "expected", "maximum"),
    [
        ("az0", 0, None),
        ("az1", 1, None),
        ("az4", 4, None),
        ("deadline", 75, "0"),
    ],
)
def test_command_result_line_maps_exit_codes(mode: str, expected: int, maximum: str | None) -> None:
    command = r"""
source "$CP_LIBRARY"
cp_command_start providers "/azure providers"
az() { return "${1#az}"; }
case "$1" in
  az0|az1|az4) az "$1"; exit $? ;;
  deadline)
    cp_deadline 1
    probe() { echo pending; CP_WAIT_ACTIVE=true; return 1; }
    cp_wait_progress "provider registration" 30 probe
    exit $?
    ;;
esac
"""
    env = os.environ | {"CP_LIBRARY": str(LIBRARY)}
    if maximum is not None:
        env["CP_MAX_MINUTES"] = maximum
    result = subprocess.run(
        ["bash", "-c", command, "bash", mode],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == expected
    lines = _result_lines(result.stdout)
    assert len(lines) == 1
    status = {0: "ok", 1: "failed", 4: "stalled", 75: "incomplete"}[expected]
    expected_line = f"RESULT command=providers status={status} exit={expected}"
    if expected == 75:
        expected_line += ' resume="/azure providers"'
    assert lines == [expected_line]


def test_sigterm_stops_command_with_resumable_result() -> None:
    command = 'source "$CP_LIBRARY"; cp_command_start providers "/azure providers"; sleep 30'
    process = subprocess.Popen(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    time.sleep(0.1)
    os.killpg(process.pid, signal.SIGTERM)
    stdout, stderr = process.communicate(timeout=10)
    assert process.returncode == 75, stderr
    assert _result_lines(stdout) == [
        'RESULT command=providers status=incomplete exit=75 resume="/azure providers"'
    ]
