# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

LIBRARY = Path(__file__).resolve().parents[2] / "scripts/azure-ops.d/lib.sh"
NOT_FOUND_ERRORS = json.loads(
    (Path(__file__).parent / "fixtures/azure_not_found.json").read_text(encoding="utf-8")
)["cases"]


@pytest.fixture
def azure(tmp_path: Path) -> tuple[dict[str, str], Path]:
    counter = tmp_path / "count"
    executable = tmp_path / "az"
    (tmp_path / "sitecustomize.py").write_text(
        """import os
import sys
import time

if sys.argv[0] == "-c":
    real_sleep = time.sleep
    def fake_sleep(seconds):
        if seconds < 1:
            real_sleep(seconds)
        else:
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
with open(os.environ["AZ_CALLS"], "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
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
            "AZ_CALLS": str(tmp_path / "calls"),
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
        timeout=15,
    )
    return result, int(counter.read_text()) if counter.exists() else 0


def _masked_error_line(error: str) -> str:
    message = next(
        (line for line in error.splitlines() if line.lstrip().startswith("ERROR")),
        next((line for line in error.splitlines() if line.strip()), ""),
    )
    message = re.sub(r"[A-Za-z0-9+/=_-]{40,}", "<redacted>", message)
    return message.replace("00000000-0000-0000-0000-000000000000", "<id>")


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ERROR: (TooManyRequests) secret", "TooManyRequests"),
        ("HTTP 429 secret", "429"),
        ("status code: 429 secret", "429"),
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
    assert result.stderr == "".join(f"ERROR: (429) attempt {n}\n" for n in range(1, 5)) + (
        "ERROR: 429 secret\n"
    )
    assert (azure[1].parent / "delays").read_text().splitlines() == ["30", "60", "120"]


def test_configured_retry_delays_preserve_attempt_count_and_mask_code(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, _ = azure
    env["CP_AZ_RETRY_DELAYS"] = "1 2 3"
    result, count = run(azure, [{"status": 1, "err": "ERROR: (TooManyRequests)"}])
    assert result.returncode == 1
    assert count == 4
    assert result.stdout == ""
    assert result.stderr == (
        "ERROR: (TooManyRequests) attempt 1\n"
        "ERROR: (TooManyRequests) attempt 2\n"
        "ERROR: (TooManyRequests) attempt 3\n"
        "ERROR: (TooManyRequests) attempt 4\n"
        "ERROR: (TooManyRequests)\n"
    )
    assert (azure[1].parent / "delays").read_text().splitlines() == ["1", "2", "3"]


def test_invalid_retry_delays_fail_with_configuration_error(
    azure: tuple[dict[str, str], Path],
) -> None:
    env, _ = azure
    env["CP_AZ_RETRY_DELAYS"] = "1 2"
    result, count = run(azure, [{"status": 1, "err": "ERROR: (TooManyRequests)"}])
    assert result.returncode == 1
    assert count == 0
    assert result.stderr == ("CP_AZ_RETRY_DELAYS must contain three non-negative integers\n")


def test_retry_call_accepts_unlimited_command_deadline(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, [{"out": "{}\n"}], "cp_deadline 15; az resource show")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "{}\n"
    assert count == 1


@pytest.mark.parametrize("error", ["resource-429", "ERROR: resource-429 failed"])
def test_resource_name_is_not_a_throttling_error(
    azure: tuple[dict[str, str], Path], error: str
) -> None:
    result, count = run(azure, [{"status": 1, "err": error}])
    assert result.returncode == 1
    assert count == 1
    assert result.stderr.splitlines() == ["ERROR: (Unknown) attempt 1", error]


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ERROR: (AuthorizationFailed) HTTP 429 secret", "AuthorizationFailed"),
        ("HCRP409 invalid input secret", "HCRP409"),
        ("ERROR: (InvalidResourceType) HTTP 503 secret", "InvalidResourceType"),
        (
            'ERROR: (DeploymentFailed) HTTP 503 {"code":"InvalidTemplate","message":"secret"}',
            "InvalidTemplate",
        ),
        (
            'ERROR: (DeploymentFailed) HTTP 429 {"code":"QuotaExceeded","message":"secret"}',
            "QuotaExceeded",
        ),
    ],
)
def test_real_errors_fail_fast(azure: tuple[dict[str, str], Path], error: str, code: str) -> None:
    result, count = run(azure, [{"status": 1, "err": error}])
    assert result.returncode == 1
    assert count == 1
    assert result.stderr.splitlines()[0] == f"ERROR: ({code}) attempt 1"
    assert result.stderr.splitlines()[1] == error.splitlines()[0]


@pytest.mark.parametrize(
    "code",
    ["RequestDisallowedByPolicy", "SkuNotAvailable"],
)
def test_real_errors_keep_code_and_mask_message(
    azure: tuple[dict[str, str], Path], code: str
) -> None:
    guid = "11111111-2222-4333-8444-555555555555"
    body = "word " * 100
    error = f"ERROR: ({code}) resource {guid} was rejected {body}"
    result, count = run(azure, [{"status": 1, "err": error}])
    assert result.returncode == 1
    assert count == 1
    prefix = f"ERROR: ({code}) resource <id> was rejected "
    assert result.stderr.splitlines() == [
        f"ERROR: ({code}) attempt 1",
        (prefix + body)[:240],
    ]
    assert len(result.stderr.splitlines()[1]) == 240
    assert guid not in result.stderr


@pytest.mark.parametrize(
    ("command", "count", "success"),
    [
        ("az resource show", 1, False),
        ("CP_AZ_RETRY_NOT_FOUND=true az resource show", 2, True),
        ("CP_AZ_RETRY_NOT_FOUND=true az resource create", 1, False),
    ],
)
@pytest.mark.parametrize("error", NOT_FOUND_ERRORS.values(), ids=NOT_FOUND_ERRORS)
def test_not_found_is_only_retried_for_explicit_post_create_reads(
    azure: tuple[dict[str, str], Path], command: str, count: int, success: bool, error: str
) -> None:
    result, calls = run(
        azure,
        [{"status": 1, "err": error}, {"out": "{}\n"}],
        command,
    )
    assert calls == count
    assert (result.returncode == 0) is success
    if success:
        assert result.stderr == "ERROR: (ResourceNotFound) attempt 1\n"
    else:
        assert result.stderr.splitlines() == [
            "ERROR: (ResourceNotFound) attempt 1",
            _masked_error_line(error),
        ]


def test_expected_not_found_exhaustion_keeps_code_without_final_error(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [{"status": 3, "err": "ERROR: (ResourceNotFound) private response"}],
        "CP_AZ_EXPECT_NOT_FOUND=true CP_AZ_RETRY_NOT_FOUND=true az resource show",
    )
    assert result.returncode == 3
    assert count == 4
    assert result.stderr == (
        "INFO: (ResourceNotFound) attempt 1\n"
        "INFO: (ResourceNotFound) attempt 2\n"
        "INFO: (ResourceNotFound) attempt 3\n"
        "ResourceNotFound\n"
    )


@pytest.mark.parametrize(
    "error",
    [
        "WARNING: notice\nERROR: (SkuNotAvailable) 11111111-2222-4333-8444-555555555555 "
        "example@example.test 192.0.2.1",
        "ERROR: (SkuNotAvailable) eyJabcdefghijk.payload.signature " + "x" * 50,
        "WARNING: notice\nfirst message\nlast message",
        "ERROR: (SkuNotAvailable) " + "word " * 100,
    ],
)
def test_retry_and_wait_mask_service_messages_identically(
    azure: tuple[dict[str, str], Path], error: str
) -> None:
    env, _ = azure
    retry, count = run(azure, [{"status": 1, "err": error}])
    wait = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_wait_error_message "$ERROR_TEXT"'],
        env=env | {"ERROR_TEXT": error},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert retry.returncode == 1
    assert count == 1
    assert wait.returncode == 0
    assert retry.stderr.splitlines()[1:] == wait.stdout.splitlines()


def test_expected_not_found_retry_notice_is_informational(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [
            {"status": 3, "err": "ERROR: (ResourceNotFound) private response"},
            {"out": "{}\n"},
        ],
        "CP_AZ_EXPECT_NOT_FOUND=true CP_AZ_RETRY_NOT_FOUND=true az resource show",
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stderr == "INFO: (ResourceNotFound) attempt 1\n"


def test_retry_not_found_alone_keeps_existing_final_error(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [{"status": 3, "err": "ERROR: (ResourceNotFound) private response"}],
        "CP_AZ_RETRY_NOT_FOUND=true az resource show",
    )
    assert result.returncode == 3
    assert count == 4
    assert (
        result.stderr
        == "".join(f"ERROR: (ResourceNotFound) attempt {attempt}\n" for attempt in range(1, 5))
        + "ERROR: (ResourceNotFound) private response\n"
    )


def test_expected_not_found_mode_preserves_unexpected_failures(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [{"status": 3, "err": "ERROR: (AuthorizationFailed) private response"}],
        "CP_AZ_EXPECT_NOT_FOUND=true az resource show",
    )
    assert result.returncode == 3
    assert count == 1
    assert result.stderr == (
        "ERROR: (AuthorizationFailed) attempt 1\nERROR: (AuthorizationFailed) private response\n"
    )


@pytest.mark.parametrize("error", NOT_FOUND_ERRORS.values(), ids=NOT_FOUND_ERRORS)
@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("cp_stack_state stack rg", "not-found\n"),
        ("CP_NEW_GENERATION=example cp_generation stack rg", "gexample\n"),
        ("tier_b_host_stack_state", "not-found\n"),
        ("tier_b_site_stack_wait_state", "not-found\n"),
        ("tier_b_site_sql_extension_state", "not-found\n"),
    ],
)
def test_missing_resource_readers_accept_raw_and_wrapped_errors(
    azure: tuple[dict[str, str], Path], error: str, wrapped: bool, command: str, expected: str
) -> None:
    result, count = run(
        azure,
        [{"status": 3, "err": error}],
        'source "$(dirname "$CP_LIBRARY")/_tier_b_site.sh"; '
        f"CP_AZ_RETRY={str(wrapped).lower()}; {command}",
    )
    assert result.returncode == 0
    assert count == 1
    assert result.stdout == expected
    assert result.stderr == ""


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.parametrize("reader", ["state", "generation"])
@pytest.mark.parametrize("code", ["AuthorizationFailed", "UnrecognisedCode"])
def test_stack_read_failures_report_only_sanitised_codes(
    azure: tuple[dict[str, str], Path], wrapped: bool, reader: str, code: str
) -> None:
    command = "cp_stack_state" if reader == "state" else "cp_generation"
    result, count = run(
        azure,
        [{"status": 3, "err": f"ERROR: ({code}) private response\n", "out": "private output\n"}],
        f"CP_AZ_RETRY={str(wrapped).lower()}; {command} stack rg",
    )
    assert result.returncode != 0
    assert count == 1
    assert result.stdout == ""
    expected_code = code
    assert result.stderr == f"Unable to read deployment stack {reader} (code {expected_code}).\n"


@pytest.mark.parametrize(
    "command",
    [
        "az vm run-command create",
        "az rest --method post",
        "az rest --method get --method post",
        "az resource delete",
        "az stack group delete",
    ],
)
def test_mutations_are_not_replayed(azure: tuple[dict[str, str], Path], command: str) -> None:
    result, count = run(azure, [{"status": 1, "err": "ERROR: 429 secret"}], command)
    assert result.returncode == 1
    assert count == 1
    assert result.stderr == "ERROR: (429) attempt 1\nERROR: 429 secret\n"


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
        "CP_MAX_MINUTES=1; cp_max_init; CP_MAX_END_EPOCH=$(($(date +%s) + 5)); az resource show",
    )
    assert result.returncode == 75
    assert count == 1
    assert not (azure[1].parent / "delays").exists()
    assert result.stdout == ""
    assert result.stderr == "az: maximum run time reached\n"


def test_running_call_is_stopped_at_deadline(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(
        azure,
        [{"delay": 10, "out": "late secret"}],
        "CP_MAX_MINUTES=1; cp_max_init; CP_MAX_END_EPOCH=$(($(date +%s) + 5)); az resource show",
    )
    assert result.returncode == 75
    assert count == 1
    assert not (azure[1].parent / "delays").exists()
    assert result.stdout == ""
    assert result.stderr == "az: maximum run time reached\n"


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
        "CP_DEADLINE=$((SECONDS + 120)); cp_bounded az resource delete",
    )
    assert result.returncode == 1
    assert count == 1


@pytest.mark.parametrize(
    "command",
    [
        "az stack group create",
        "az rest --method put --url example",
        "az rest --method=PUT --url example",
        "az resource create",
        "az resource update",
        "CP_DEADLINE=$((SECONDS + 500)); cp_bounded az resource update",
    ],
)
@pytest.mark.parametrize(
    "error",
    [
        "ERROR: (TooManyRequests) secret",
        "ERROR: (DeploymentFailed) HTTP status code: 503 secret",
        "ERROR: (HCRP409) secret",
        "ERROR: (Conflict) another operation is in progress secret",
        'ERROR: {"code":"AnotherOperationInProgress","message":"secret"}',
        "Connection reset by peer secret",
    ],
)
def test_safe_writes_retry_transient_errors(
    azure: tuple[dict[str, str], Path], command: str, error: str
) -> None:
    result, count = run(
        azure, [{"status": 1, "err": error, "out": "secret"}, {"out": "result\n"}], command
    )
    assert result.returncode == 0
    assert count == 2
    assert result.stdout == "result\n"
    assert "secret" not in result.stderr
    assert (azure[1].parent / "delays").read_text().splitlines() == ["30"]


def test_write_retries_are_exhausted_with_backoff(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, [{"status": 1, "err": "ERROR: 429 secret"}], "az resource update")
    assert result.returncode == 1
    assert count == 4
    assert (azure[1].parent / "delays").read_text().splitlines() == ["30", "60", "120"]


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        ("ERROR: (TooManyRequests) secret", 75, "TooManyRequests"),
        ("ERROR: (InvalidResourceType) HTTP 429 secret", 1, "InvalidResourceType"),
        ("ERROR: (SECRET_CANARY) secret", 1, "SECRET_CANARY"),
    ],
)
def test_external_retry_classifies_without_replay_or_message_leak(
    azure: tuple[dict[str, str], Path], error: str, status: int, code: str
) -> None:
    result, count = run(
        azure,
        [{"status": 1, "err": error, "out": "secret"}],
        "CP_AZ_RETRY_NO_REPLAY=true CP_AZ_RETRY_TRANSIENT_EXIT=true az resource create",
    )
    assert result.returncode == status
    assert count == 1
    assert result.stdout == ""
    assert result.stderr.splitlines() == [f"ERROR: ({code}) attempt 1", error]


def test_external_retry_does_not_retry_unsafe_commands(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [{"status": 75, "err": "HTTP 429 secret"}],
        "CP_AZ_RETRY_NO_REPLAY=true CP_AZ_RETRY_TRANSIENT_EXIT=true az rest --method post",
    )
    assert result.returncode == 1
    assert count == 1


def test_stack_external_retry_preserves_generation_read_retries(
    azure: tuple[dict[str, str], Path],
) -> None:
    result, count = run(
        azure,
        [
            {"out": "Succeeded\n"},
            {"status": 1, "err": "ERROR: 429 secret"},
            {"out": "generation\n"},
            {"out": "/deployments/old\n"},
            {"status": 1, "err": "ERROR: 429 secret"},
        ],
        "CP_STACK_NO_WAIT=true CP_STACK_EXTERNAL_RETRY=true "
        "cp_stack_up cp-platform group template params none",
    )
    assert count == 5
    assert result.returncode == 75
    assert result.stderr.count("ERROR: (429) attempt 1\n") == 2
    assert result.stderr.count("ERROR: 429 secret\n") == 1
    assert (azure[1].parent / "delays").read_text().splitlines() == ["30"]
    calls = [json.loads(line) for line in (azure[1].parent / "calls").read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 1


def test_external_backoff_respects_deadline(azure: tuple[dict[str, str], Path]) -> None:
    result, _ = run(
        azure,
        [],
        """sleep() { printf '%s\\n' "$1"; }
        cp_az_retry_delay 1; cp_az_retry_delay 2; cp_az_retry_delay 3
        CP_DEADLINE=$((SECONDS + 30)); cp_az_retry_delay 1; printf 'status=%s\\n' "$?"
        CP_DEADLINE=0; CP_AZ_WAIT_DEADLINE=$((SECONDS + 60)); cp_az_retry_delay 2
        printf 'status=%s\\n' "$?"
        cp_az_retry_delay 4; printf 'status=%s\\n' "$?" """,
    )
    assert result.stdout == "30\n60\n120\nstatus=124\nstatus=124\nstatus=1\n"


def test_release_read_bounded_reads_retry(azure: tuple[dict[str, str], Path]) -> None:
    outputs = json.dumps(
        {
            "registryLoginServer": {"value": "example.azurecr.io"},
            "buildIdentityClientId": {"value": "1" * 36},
            "buildMachineName": {"value": "machine"},
        }
    )
    result, count = run(
        azure,
        [
            {"status": 1, "err": "ERROR: 429 secret"},
            {"out": outputs},
            {"out": "[]"},
            {"status": 1, "err": "ERROR: 429 secret"},
            {"out": "PowerState/unknown"},
        ],
        "AZURE_RESOURCE_GROUP=rg AZURE_LOCATION=region cp_release_read abcdef0-1 site",
    )
    assert result.returncode == 1
    assert count == 5
    assert result.stderr == (
        "ERROR: (429) attempt 1\nERROR: (429) attempt 1\nBuild machine state is unavailable.\n"
    )
    assert "secret" not in result.stdout


def test_release_read_does_not_replay_unsafe_bounded_calls(
    azure: tuple[dict[str, str], Path],
) -> None:
    value = "Ab12" * 16
    identifier = "11111111-2222-4333-8444-555555555555"
    error = f"ERROR: (TooManyRequests) Retry later. sig={value} {identifier}"
    outputs = json.dumps(
        {
            "registryLoginServer": {"value": "example.azurecr.io"},
            "buildIdentityClientId": {"value": "1" * 36},
            "buildMachineName": {"value": "machine"},
        }
    )
    result, count = run(
        azure,
        [
            {"out": outputs},
            {"out": "[]"},
            {"out": "PowerState/deallocated"},
            {},
            {"out": "[]"},
            {"status": 1, "err": "ERROR: (ResourceNotFound) run command absent"},
            {"status": 1, "err": error},
            {"status": 1, "err": error},
        ],
        "AZURE_RESOURCE_GROUP=rg AZURE_LOCATION=region CP_RELEASE_READ_ATTEMPTS=3 "
        "cp_release_read abcdef0-1 site",
    )
    assert result.returncode == 1
    assert count == 8
    assert value not in result.stdout + result.stderr
    assert identifier not in result.stdout + result.stderr
    calls = [
        json.loads(line)
        for line in Path(azure[0]["AZ_CALLS"]).read_text(encoding="utf-8").splitlines()
    ]
    assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == 1


def test_not_found_probes_normalise_404_code(azure: tuple[dict[str, str], Path]) -> None:
    result, count = run(azure, [{"status": 1, "err": "HTTP status: 404 secret"}])
    assert result.returncode == 1
    assert count == 1
    assert result.stderr == "ERROR: (ResourceNotFound) attempt 1\nHTTP status: 404 secret\n"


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
