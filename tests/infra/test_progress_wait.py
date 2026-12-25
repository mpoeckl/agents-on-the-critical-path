# ruff: noqa: S603, S607

from __future__ import annotations

import os
import subprocess
from pathlib import Path

LIBRARY = Path(__file__).resolve().parents[2] / "scripts/azure-ops.d/lib.sh"


def run_wait(script: str, **environment: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", f'source "$CP_LIBRARY"; {script}'],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "CP_WAIT_INTERVAL": "1",
            "CP_PROGRESS_SECONDS": "1",
        }
        | environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )


def test_running_operation_remains_progress_until_completion() -> None:
    result = run_wait(
        "calls=0; probe() { calls=$((calls + 1)); "
        'echo unchanged; CP_WAIT_ACTIVE=true; [ "$calls" -ge 4 ]; }; '
        'cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 0, result.stderr
    assert "operation running" in result.stdout


def test_zero_poll_interval_retries_until_complete() -> None:
    result = run_wait(
        "calls=0; probe() { calls=$((calls + 1)); echo unchanged; "
        '[ "$calls" -ge 3 ]; }; cp_wait_progress "stack example" 2 probe',
        CP_WAIT_INTERVAL="0",
    )
    assert result.returncode == 0, result.stderr


def test_zero_stall_or_progress_interval_is_invalid() -> None:
    for stall, progress in (("0", "1"), ("1", "0")):
        result = run_wait(
            f'probe() {{ return 0; }}; cp_wait_progress "stack example" {stall} probe',
            CP_PROGRESS_SECONDS=progress,
        )
        assert result.returncode != 0
        assert "Invalid progress wait interval" in result.stderr


def test_unchanged_parent_without_running_operation_stalls() -> None:
    result = run_wait(
        'probe() { echo unchanged; return 1; }; cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 4
    assert "stack example: stalled" in result.stderr
    assert "progress token changed" in result.stderr


def test_maximum_runtime_stops_polling() -> None:
    result = run_wait(
        "probe() { echo unchanged; CP_WAIT_ACTIVE=true; return 1; }; "
        'cp_wait_progress "stack example" 2 probe',
        CP_MAX_MINUTES="0",
    )
    assert result.returncode == 75


def test_maximum_runtime_is_inherited_by_child_shell() -> None:
    result = run_wait(
        'cp_deadline 1; before="$CP_MAX_END_EPOCH"; '
        'bash -c \'source "$CP_LIBRARY"; cp_deadline 1; printf "%s" "$CP_MAX_END_EPOCH"\' '
        '| grep -Fx "$before"',
        CP_MAX_MINUTES="2",
    )
    assert result.returncode == 0, result.stderr


def test_deadline_uses_maximum_not_legacy_duration() -> None:
    result = run_wait("cp_deadline 999; cp_remaining", CP_MAX_MINUTES="0")
    assert result.returncode == 0
    assert result.stdout.strip() == "0"


def test_unlimited_deadline_uses_zero_and_remaining_uses_sentinel() -> None:
    result = run_wait(
        "unset CP_MAX_MINUTES CP_MAX_END_EPOCH; cp_deadline 1; "
        'printf "%s " "$CP_DEADLINE"; cp_remaining'
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "0 999999999"


def test_unlimited_bounded_call_does_not_invoke_timeout() -> None:
    result = run_wait(
        "unset CP_MAX_MINUTES CP_MAX_END_EPOCH; cp_deadline 1; "
        'timeout() { return 42; }; cp_bounded printf "completed\\n"'
    )
    assert result.returncode == 0
    assert result.stdout == "completed\n"


def test_unlimited_remaining_succeeds_in_failed_exit_trap() -> None:
    result = run_wait(
        'set -e; trap \'remaining="$(cp_remaining)"; echo "$remaining"\' EXIT; exit 1'
    )
    assert result.returncode == 1
    assert result.stdout.strip() == "999999999"


def test_probe_failure_is_not_reported_as_stall() -> None:
    result = run_wait(
        'probe() { echo "ERROR: (AuthorizationFailed) denied 127.0.0.1" >&2; return 3; }; '
        'cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 1
    assert "AuthorizationFailed" in result.stderr
    assert "denied <ip>" in result.stderr
    assert "127.0.0.1" not in result.stderr


def test_transient_probe_error_is_retried() -> None:
    result = run_wait(
        'calls=0; probe() { calls=$((calls + 1)); [ "$calls" -gt 1 ] && return 0; '
        'echo "ERROR: HTTP 429 throttled" >&2; return 1; }; '
        'cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 0, result.stderr


def test_stall_reports_last_masked_service_error() -> None:
    result = run_wait(
        'probe() { echo "ERROR: HTTP 503 unavailable 127.0.0.1" >&2; return 1; }; '
        'cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 4
    assert "HTTP 503 unavailable <ip>" in result.stderr
    assert "127.0.0.1" not in result.stderr


def test_pending_probe_ignores_notices() -> None:
    result = run_wait(
        'calls=0; probe() { calls=$((calls + 1)); [ "$calls" -gt 2 ] && return 0; '
        'echo "WARNING: notice" >&2; echo unchanged; return 1; }; '
        'cp_wait_progress "stack example" 3 probe'
    )
    assert result.returncode == 0, result.stderr


def test_probe_reports_error_after_notice() -> None:
    result = run_wait(
        'probe() { printf "WARNING: notice\\nERROR: (AuthorizationFailed) denied\\n" >&2; '
        'return 1; }; cp_wait_progress "stack example" 2 probe'
    )
    assert result.returncode == 1
    assert "ERROR: (AuthorizationFailed) denied" in result.stderr
    assert "WARNING: notice" not in result.stderr
