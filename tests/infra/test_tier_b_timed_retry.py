# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def azure(tmp_path: Path) -> tuple[dict[str, str], Path]:
    counter = tmp_path / "count"
    (tmp_path / "sitecustomize.py").write_text(
        'import sys, time\nif sys.argv[0] == "-c": time.sleep = lambda seconds: None\n',
        encoding="utf-8",
    )
    executable = tmp_path / "az"
    executable.write_text(
        """#!/usr/bin/env python3
import json, os, pathlib, sys, time
with pathlib.Path(os.environ["AZ_CALLS"]).open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
counter = pathlib.Path(os.environ["AZ_COUNT"])
count = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(count))
responses = json.loads(os.environ["AZ_RESPONSES"])
response = responses[min(count - 1, len(responses) - 1)]
time.sleep(response.get("delay", 0))
args = sys.argv[1:]
command_file = pathlib.Path(os.environ["AZ_COMMAND_STATE"])
if args[:3] == ["vm", "run-command", "show"]:
    if not command_file.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        sys.exit(1)
    command = json.loads(command_file.read_text())
    print(json.dumps({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": "Succeeded", "exitCode": 0,
            "output": command["output"], "error": "",
        }},
    }))
    sys.exit(0)
if args[:3] == ["vm", "run-command", "create"]:
    if response.get("status", 0):
        sys.stderr.write(response.get("err", ""))
        sys.exit(response.get("status", 0))
    output = response.get("out", "")
    try:
        output = json.loads(output)["value"][0]["message"]
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    command_file.write_text(json.dumps({
        "hash": args[args.index("--tags") + 1].split("=", 1)[1],
        "output": output,
    }))
    sys.exit(0)
if args[:3] == ["vm", "run-command", "delete"]:
    command_file.unlink(missing_ok=True)
    sys.exit(0)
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
            "PYTHONPATH": str(tmp_path),
            "AZ_COUNT": str(counter),
            "AZ_CALLS": str(tmp_path / "calls"),
            "RG_SITE": "site",
            "AZURE_LOCATION": "westeurope",
            "AZ_COMMAND_STATE": str(tmp_path / "run-command.json"),
            "CP_AZ_RETRY": "true",
        },
        counter,
    )


def run(
    azure: tuple[dict[str, str], Path],
    command: str,
    responses: list[dict[str, object]],
    *,
    retry: bool = True,
) -> tuple[subprocess.CompletedProcess[str], int]:
    env, counter = azure
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b.sh; cp_enable_az_retries; " + command,
        ],
        cwd=ROOT,
        env=env | {"AZ_RESPONSES": json.dumps(responses), "CP_AZ_RETRY": str(retry).lower()},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    return result, int(counter.read_text()) if counter.exists() else 0


def test_timed_absence_retries_and_keeps_notice_out_of_json(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        'tier_b_resource_absent_id "/gone" 5',
        [
            {"status": 1, "err": "ERROR: (TooManyRequests) private detail"},
            {"out": '[{"id": "/other"}]\n', "err": "discard warning"},
        ],
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == ""
    assert result.stderr == "ERROR: (TooManyRequests) attempt 1\n"


@pytest.mark.parametrize(
    ("output", "expected"),
    [('[{"id": "/GONE"}]', 1), ("not json", 1), ("{}", 1), ("[]", 0)],
)
def test_timed_absence_preserves_validation(
    azure: tuple[dict[str, str], Path], output: str, expected: int
) -> None:
    result, count = run(azure, 'tier_b_resource_absent_id "/gone" 5', [{"out": output}])
    assert result.returncode == expected
    assert count == 1


def test_delete_is_not_replayed_and_masks_service_message(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        'TIER_B_DELETE_ERROR_DETAIL=true tier_b_delete_resource type name "/id" 5',
        [
            {
                "status": 1,
                "out": "private output",
                "err": "ERROR: (TooManyRequests) blocked 11111111-2222-4333-8444-555555555555 "
                "token=example-value\nretry later",
            }
        ],
    )
    assert result.returncode == 1
    assert count == 1
    assert result.stdout == (
        "Could not remove resource: type name [TooManyRequests] "
        "blocked <id> token=<redacted> retry later\n"
    )
    assert result.stderr == ""


@pytest.mark.parametrize("retry", [True, False])
def test_delete_not_found_and_success_discard_output(
    azure: tuple[dict[str, str], Path], retry: bool
) -> None:
    result, count = run(
        azure,
        'tier_b_delete_resource type name "/id" 5 true',
        [{"status": 1, "out": "private output", "err": "ERROR: (ResourceNotFound) detail"}],
        retry=retry,
    )
    assert result.returncode == 0
    assert count == 1
    assert result.stdout == result.stderr == ""


def test_disabled_retry_uses_az_executable_unchanged(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        "tier_b_timed_az 5 resource list",
        [{"status": 1, "out": "raw stdout", "err": "raw stderr"}],
        retry=False,
    )
    assert result.returncode == 1
    assert count == 1
    assert result.stdout == "raw stdout"
    assert result.stderr == "raw stderr"


def test_timed_absence_respects_timeout(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, 'tier_b_resource_absent_id "/gone" 1', [{"delay": 2, "out": "[]"}])
    assert result.returncode == 1
    assert count == 1
    assert result.stdout == ""


@pytest.mark.parametrize("retry", [True, False])
def test_delete_timeout_preserves_deadline_message(
    azure: tuple[dict[str, str], Path], retry: bool
) -> None:
    result, count = run(
        azure,
        'tier_b_delete_resource type name "/id" 1',
        [{"delay": 2, "out": "late output"}],
        retry=retry,
    )
    assert result.returncode == 1
    assert count == 1
    assert result.stdout == "Could not remove resource before its deadline: type name\n"
    assert result.stderr == ""


def test_status_run_command_is_not_replayed(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        "source <(sed -n '/^tier_b_log_progress()/,/^tier_b_step_rows()/p' "
        "scripts/azure-ops.d/tier-b-status.sh | sed '$d'); "
        "tier_b_log_progress r123456",
        [{"status": 1, "err": "ERROR: (TooManyRequests) private detail"}],
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == "Log progress: unavailable\nErrors in logs: no\n"
    assert result.stderr == ""


def test_status_run_command_parses_stdout(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        "source <(sed -n '/^tier_b_log_progress()/,/^tier_b_step_rows()/p' "
        "scripts/azure-ops.d/tier-b-status.sh | sed '$d'); "
        "tier_b_log_progress r123456",
        [
            {
                "out": json.dumps(
                    {"value": [{"message": "__TIERB_STEP:1/5\n__TIERB_ERROR:is corrupt"}]}
                ),
                "err": "discard warning",
            }
        ],
    )
    assert result.returncode == 0
    assert count == 3
    assert result.stdout == (
        "[Build cluster - Step 1/5]\nErrors in logs: yes\nLog error categories: is corrupt\n"
    )
    assert result.stderr == ""


def test_e2e_build_invoke_is_not_replayed(azure: tuple[dict[str, str], Path]) -> None:
    script = azure[1].parent / "script"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    result, count = run(
        azure,
        "source <(sed -n '/^run_build_script()/,/^submit_partner_message()/p' "
        "scripts/azure-ops.d/tier-b-e2e.sh | sed '$d'); "
        "RG_PLATFORM=platform; BUILD_MACHINE_NAME=build; CP_DEADLINE=$((SECONDS + 60)); "
        f"run_build_script {script}",
        [
            {"out": "[]"},
            {
                "status": 1,
                "err": "ERROR: (TooManyRequests) private detail "
                "11111111-2222-4333-8444-555555555555",
            },
        ],
    )
    assert result.returncode == 1
    assert count == 3
    calls = [
        json.loads(line)
        for line in (azure[1].parent / "calls").read_text(encoding="utf-8").splitlines()
    ]
    assert [call[:3] for call in calls] == [
        ["resource", "list", "--resource-group"],
        ["vm", "run-command", "show"],
        ["vm", "run-command", "create"],
    ]
    assert "TooManyRequests" in result.stderr
    assert "private detail" in result.stderr
    assert "11111111-2222-4333-8444-555555555555" not in result.stderr


def test_e2e_cleanup_delete_is_not_replayed(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        "source <(sed -n '/^cleanup()/,/^main()/p' "
        "scripts/azure-ops.d/tier-b-e2e.sh | sed '$d'); "
        "CURRENT_STEP=; TEMP_DIR=; RUN_ID=; BUILD_MACHINE_STARTED=false; "
        "INGRESS_RUN_COMMAND_URL=https://example.invalid; "
        "remove_test_release() { :; }; remove_role_assignments() { :; }; "
        "tier_b_site_stop_proxy() { :; }; print_step_table() { :; }; cleanup",
        [{"status": 1, "err": "ERROR: (TooManyRequests) private detail"}],
    )
    assert result.returncode == 1
    assert count == 1
    assert result.stdout == result.stderr == ""
