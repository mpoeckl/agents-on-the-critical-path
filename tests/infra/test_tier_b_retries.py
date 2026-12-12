# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

LIBRARY = Path(__file__).resolve().parents[2] / "scripts/azure-ops.d/lib.sh"


@pytest.fixture
def azure(tmp_path: Path) -> tuple[dict[str, str], Path]:
    counter = tmp_path / "count"
    executable = tmp_path / "az"
    (tmp_path / "sitecustomize.py").write_text(
        """import os
import sys
import time

if sys.argv[0] == "-c":
    def fake_sleep(seconds):
        with open(os.environ["AZ_DELAYS"], "a", encoding="utf-8") as log:
            log.write(f"{seconds}\\n")
    time.sleep = fake_sleep
""",
        encoding="utf-8",
    )
    executable.write_text(
        """#!/usr/bin/env python3
import json
import os
import pathlib
import sys
import time

counter = pathlib.Path(os.environ["AZ_COUNT"])
count = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(count))
responses = json.loads(os.environ["AZ_RESPONSES"])
response = responses[min(count - 1, len(responses) - 1)]
time.sleep(response.get("delay", 0))
sys.stdout.write(response.get("out", ""))
sys.stderr.write(response.get("err", ""))
sys.exit(response.get("status", 0))
""",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return (
        os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_COUNT": str(counter),
            "AZ_DELAYS": str(tmp_path / "delays"),
            "CP_LIBRARY": str(LIBRARY),
            "CP_AZ_RETRY": "true",
            "PYTHONPATH": str(tmp_path),
        },
        counter,
    )


def run(
    azure: tuple[dict[str, str], Path],
    responses: list[dict[str, object]],
    command: str = "az resource show",
) -> tuple[subprocess.CompletedProcess[str], int]:
    env, counter = azure
    result = subprocess.run(
        ["bash", "-c", f'source "$CP_LIBRARY"; cp_enable_az_retries; {command}'],
        env=env | {"AZ_RESPONSES": json.dumps(responses)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return result, int(counter.read_text()) if counter.exists() else 0


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ERROR: (TooManyRequests) secret", "TooManyRequests"),
        ("HTTP status code: 503 secret", "5xx"),
        ("(HCRP409) another operation is in progress secret", "HCRP409"),
        ("Connection reset by peer secret", "ConnectionReset"),
    ],
)
def test_transient_reads_retry_without_exposing_errors(
    azure: tuple[dict[str, str], Path], error: str, code: str
) -> None:
    result, count = run(
        azure,
        [
            {"status": 1, "err": error, "out": "discard this"},
            {"out": '{"ok": true}\n\n', "err": "discard warning"},
        ],
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == '{"ok": true}\n\n'
    assert result.stderr == f"ERROR: ({code}) attempt 1\n"


def test_exhaustion_and_non_transient_errors(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, [{"status": 2, "err": "ERROR: 429 secret"}])
    assert result.returncode == 2
    assert count == 4
    assert result.stdout == ""
    assert result.stderr == "".join(f"ERROR: (429) attempt {n}\n" for n in range(1, 5))
    assert (azure[1].parent / "delays").read_text().splitlines() == ["30", "60", "120"]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ERROR: (AuthorizationFailed) HTTP 429 secret", "AuthorizationFailed"),
        ("HCRP409 invalid input secret", "HCRP409"),
    ],
)
def test_real_errors_fail_fast(azure: tuple[dict[str, str], Path], error: str, code: str) -> None:
    result, count = run(azure, [{"status": 1, "err": error}])
    assert result.returncode == 1
    assert count == 1
    assert result.stderr == f"ERROR: ({code}) attempt 1\n"


@pytest.mark.parametrize(
    ("command", "count", "success"),
    [
        ("az resource show", 1, False),
        ("CP_AZ_RETRY_NOT_FOUND=true az resource show", 2, True),
        ("CP_AZ_RETRY_NOT_FOUND=true az resource create", 1, False),
    ],
)
def test_not_found_is_only_retried_for_explicit_post_create_reads(
    azure: tuple[dict[str, str], Path], command: str, count: int, success: bool
) -> None:
    result, calls = run(
        azure,
        [{"status": 1, "err": "(ResourceNotFound) secret"}, {"out": "{}\n"}],
        command,
    )
    assert calls == count
    assert (result.returncode == 0) is success
    assert result.stderr == "ERROR: (ResourceNotFound) attempt 1\n"


@pytest.mark.parametrize(
    "command",
    [
        "az resource create",
        "az vm run-command invoke",
        "az rest --method post",
        "az resource delete",
    ],
)
def test_mutations_are_not_replayed(azure: tuple[dict[str, str], Path], command: str) -> None:
    result, count = run(azure, [{"status": 1, "err": "ERROR: 429 secret"}], command)
    assert result.returncode == 1
    assert count == 1
    assert result.stderr == "ERROR: (429) attempt 1\n"


def test_retry_can_be_disabled(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "raw error\n", "out": "raw output\n"}],
        "CP_AZ_RETRY=false az resource show",
    )
    assert count == 1
    assert result.stdout == "raw output\n"
    assert result.stderr == "raw error\n"


def test_deadline_limits_running_call_and_retry_delay(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "ERROR: 429 secret"}],
        "CP_DEADLINE=$((SECONDS + 1)); az resource show",
    )
    assert result.returncode != 0
    assert count == 1
    assert result.stderr == "ERROR: (429) attempt 1\n"


def test_running_call_is_stopped_at_deadline(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"delay": 2, "out": "late secret"}],
        "CP_DEADLINE=$((SECONDS + 1)); az resource show",
    )
    assert result.returncode == 124
    assert count == 1
    assert result.stdout == ""
    assert result.stderr == "DeadlineExceeded attempt 1\n"


def test_exported_function_works_in_bounded_child_bash(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "ERROR: 429 secret"}, {"out": "ok\n"}],
        """timeout 5 bash -c 'az "$@"' -- resource show""",
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == "ok\n"
    assert result.stderr == "ERROR: (429) attempt 1\n"


def test_rest_get_is_retried(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "ERROR: 429 secret"}, {"out": "{}\n"}],
        "az rest --method get --url example",
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == "{}\n"


@pytest.mark.parametrize(
    "command",
    [
        "az vm get-instance-view",
        "CP_DEADLINE=$((SECONDS + 120)); cp_bounded az acr show",
        "CP_DEADLINE=$((SECONDS + 120)); cp_bounded az network nic show-effective-route-table",
    ],
)
def test_additional_bounded_and_instance_reads_retry(
    azure: tuple[dict[str, str], Path], command: str
) -> None:
    result, count = run(
        azure, [{"status": 1, "err": "ERROR: 429 secret"}, {"out": "{}\n"}], command
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == "{}\n"
    assert result.stderr == "ERROR: (429) attempt 1\n"


def test_bounded_mutation_is_not_replayed(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "ERROR: 429 secret"}],
        "CP_DEADLINE=$((SECONDS + 120)); cp_bounded az resource create",
    )
    assert result.returncode == 1
    assert count == 1


def test_not_found_probes_keep_404_code(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, [{"status": 1, "err": "HTTP status: 404 secret"}])
    assert result.returncode == 1
    assert count == 1
    assert result.stderr == "ERROR: (404) attempt 1\n"


def test_wait_timeout_bounds_retry_budget(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure, [{"status": 1, "err": "ERROR: 429 secret"}], 'cp_wait "test" 1 az resource show'
    )
    assert result.returncode == 1
    assert count == 1
    assert "Timed out" in result.stdout


def test_retry_notice_survives_suppressed_probe_stderr(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": "ERROR: 429 secret"}, {"out": '{"ok": true}\n'}],
        """result="$(az resource show 2>/dev/null)"; printf '%s' "$result" """,
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == '{"ok": true}'
    assert result.stderr == "ERROR: (429) attempt 1\n"


def test_library_does_not_override_az_without_opt_in(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, _ = azure
    result = subprocess.run(
        ["bash", "-c", 'az() { echo original; }; source "$CP_LIBRARY"; az'],
        env=env | {"CP_AZ_RETRY": "false"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.stdout == "original\n"
