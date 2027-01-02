# ruff: noqa: S603, S607

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import shlex
import subprocess
import time
from pathlib import Path

import pytest
from critical_path.core.ids import IdPrefix, is_generated_id

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "deploy.sh"
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
GUID = "12345678-9ABC-4def-8123-456789abcdef"


@pytest.mark.parametrize(
    ("error", "active", "transient"),
    [
        ("ERROR: (Conflict) Resource already exists.", False, False),
        ("ERROR: (Conflict) Another operation is in progress.", False, True),
        ("ERROR: (Conflict) Resource already exists.", True, True),
        ("ERROR: (HTTP 409) Resource already exists.", False, False),
        ("ERROR: (HCRP409) Provider busy.", False, True),
        ("ERROR: (Forbidden) Operation in progress.", True, False),
        ("ERROR: (Unauthorized) Operation in progress.", True, False),
        ("ERROR: (ResourceNotFound) Operation in progress.", True, False),
    ],
)
def test_wait_transient_error_classifies_conflicts(
    error: str, active: bool, transient: bool
) -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_wait_transient_error "$1"', "test", error],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CP_WAIT_ACTIVE": str(active).lower()},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is transient


def test_progress_wait_uses_selected_transient_predicate(tmp_path: Path) -> None:
    script = """
source "$CP_LIBRARY"
probe() {
  if [ ! -f "$CALLS" ]; then
    : >"$CALLS"
    echo "ERROR: (Conflict) Provider-specific temporary condition." >&2
    return 1
  fi
}
custom_predicate() { [[ "$1" == *"Provider-specific temporary condition"* ]]; }
CP_WAIT_TRANSIENT_PREDICATE=custom_predicate CP_WAIT_INTERVAL=0 cp_wait_progress test 10 probe
"""
    result = subprocess.run(
        ["bash", "-c", script],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CALLS": str(tmp_path / "calls")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_progress_wait_retries_conflict_after_observing_running_operation(
    tmp_path: Path,
) -> None:
    script = """
source "$CP_LIBRARY"
probe() {
  local count=0
  [ ! -f "$CALLS" ] || count="$(<"$CALLS")"
  count=$((count + 1))
  echo "$count" >"$CALLS"
  case "$count" in
    1)
      echo running
      CP_WAIT_ACTIVE=true
      return 1
      ;;
    2)
      echo "ERROR: (Conflict) temporary response." >&2
      return 1
      ;;
  esac
}
CP_WAIT_INTERVAL=0 cp_wait_progress test 10 probe
"""
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["bash", "-c", script],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CALLS": str(calls)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.read_text().strip() == "3"


def test_progress_wait_stops_on_unobserved_conflict_and_masks_message(
    tmp_path: Path,
) -> None:
    secret = "A" * 48
    script = """
source "$CP_LIBRARY"
probe() {
  echo "ERROR: (Conflict) temporary credential TOKEN_VALUE" >&2
  return 1
}
CP_WAIT_INTERVAL=0 cp_wait_progress test 10 probe
"""
    result = subprocess.run(
        ["bash", "-c", script.replace("TOKEN_VALUE", secret)],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "<redacted>" in result.stderr
    assert secret not in result.stderr


@pytest.mark.parametrize(
    "value",
    [
        "cor-0123456789ABCDEFGHJKMNPQRS",
        "case-0123456789ABCDEFGHJKMNPQRS",
        "<id>",
        "<redacted>",
        GUID,
        "",
    ],
)
def test_generated_id_validator_matches_framework(value: str) -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_generated_id_ok "$1"', "test", value],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert (result.returncode == 0) == is_generated_id(value)


@pytest.mark.parametrize("fallback", [False, True])
def test_new_id_matches_framework_format(fallback: bool) -> None:
    shell = 'source "$CP_LIBRARY"; '
    if fallback:
        shell += "od() { return 1; }; "
    shell += "cp_new_id cor"
    result = subprocess.run(
        ["bash", "-o", "pipefail", "-c", shell],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert is_generated_id(result.stdout.strip(), IdPrefix.CORRELATION)


@pytest.mark.parametrize("prefix", ["", "a", "UPPER", "ninechars", "a-"])
def test_new_id_rejects_invalid_prefix(prefix: str) -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_new_id "$1"', "test", prefix],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert result.stdout == ""


def test_progress_wait_stops_on_signal_status(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; probe() { echo called >>"$CALLS"; return 143; }; '
            'cp_wait_progress "test" 20 probe',
        ],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CALLS": str(calls)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 143
    assert calls.read_text(encoding="utf-8").splitlines() == ["called"]


@pytest.mark.parametrize("stage", ["initial-show", "create", "poll-show"])
def test_managed_vm_run_command_preserves_local_signal(stage: str, tmp_path: Path) -> None:
    shell = r"""
source "$CP_LIBRARY"
az() {
  case "$1 $2 $3" in
    "account show --query")
      printf 'active-subscription\\n'
      ;;
    "version --output json")
      printf '{"azure-cli":"2.70.0"}\\n'
      ;;
    "vm run-command show")
      if [ "$STAGE" = initial-show ] || { [ "$STAGE" = poll-show ] && [ -f "$CREATED" ]; }; then
        return 143
      fi
      echo "ERROR: (ResourceNotFound) absent" >&2
      return 1
      ;;
    "vm run-command create")
      [ "$STAGE" != create ] || return 143
      touch "$CREATED"
      ;;
  esac
}
cp_vm_run_command rg-test vm-test operation "echo hello"
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "AZURE_LOCATION": "eastus",
            "CP_WAIT_INTERVAL": "0",
            "STAGE": stage,
            "CREATED": str(tmp_path / "created"),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 143


def test_managed_vm_run_command_does_not_propagate_remote_exit() -> None:
    shell = r"""
source "$CP_LIBRARY"
az() {
  case "$1 $2 $3" in
    "vm run-command show") echo "ERROR: (ResourceNotFound) absent" >&2; return 1 ;;
    "vm run-command create") return 0 ;;
  esac
}
cp_vm_run_command_wait() {
  CP_VM_RUN_COMMAND_RESOURCE='{"properties":{"provisioningState":"Succeeded",
    "instanceView":{"executionState":"Failed","exitCode":143}}}'
}
cp_vm_run_command rg-test vm-test operation "echo hello"
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "AZURE_LOCATION": "eastus"},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 1


@pytest.mark.parametrize(
    ("mode", "initial_hash", "old_states", "new_states", "expected", "creates"),
    [
        ("reuse", "matching", "Running,Succeeded", "", 0, 0),
        ("replace", "different", "Running,Failed", "Running,Succeeded", 0, 1),
        ("long", "absent", "", "Running,Running,Succeeded", 0, 1),
        ("failure", "absent", "", "Failed", 1, 1),
        ("bad-exit", "absent", "", "ExitFailure", 1, 1),
        ("initialising", "absent", "", "None,Running,Succeeded", 0, 1),
        ("creating", "different", "Creating,Running,Succeeded", "Succeeded", 0, 1),
        ("provision-failed", "absent", "", "ProvisionFailed", 1, 1),
    ],
)
@pytest.mark.parametrize("shape", ["flattened", "nested"])
def test_managed_vm_run_command_progress_and_reuse(
    tmp_path: Path,
    mode: str,
    initial_hash: str,
    old_states: str,
    new_states: str,
    expected: int,
    creates: int,
    shape: str,
) -> None:
    script = "echo hello"
    digest = hashlib.sha256(f"{script}\0arg1=value\0".encode()).hexdigest()
    shell = r"""
source "$CP_LIBRARY"
az() {
  printf '%s\n' "$1 $2 $3" >>"$CALLS"
  case "$1 $2 $3" in
    "vm run-command create")
      printf '%s\n' "$@" >"$CREATE_ARGS"
      touch "$CREATED"
      ;;
    "vm run-command delete") touch "$DELETED" ;;
    "vm run-command show")
      if [ -f "$CREATED" ]; then
        sequence="$NEW_STATES"; counter="$NEW_COUNT"; hash="$EXPECTED_HASH"
      else
        [ "$INITIAL_HASH" != absent ] || {
          echo 'ERROR: (ResourceNotFound) absent' >&2
          return 1
        }
        sequence="$OLD_STATES"; counter="$OLD_COUNT"; hash="$INITIAL_HASH"
      fi
      count=0
      [ ! -f "$counter" ] || read -r count <"$counter"
      IFS=, read -r -a states <<<"$sequence"
      index=$count
      (( index < ${#states[@]} )) || index=$((${#states[@]} - 1))
      state="${states[index]}"
      printf '%s\n' "$((count + 1))" >"$counter"
      provisioning=Succeeded
      [ "$state" != Creating ] || { provisioning=Creating; state=None; }
      [ "$state" != ProvisionFailed ] || { provisioning=Failed; state=None; }
      exit_code=0
      [ "$state" != ExitFailure ] || { state=Succeeded; exit_code=3; }
      jq -cn --arg hash "$hash" --arg state "$state" --arg provisioning "$provisioning" \
        --arg error "$FAILURE_MESSAGE" --arg shape "$SHAPE" --argjson exit "$exit_code" '
        {tags:{"cp-script-hash":$hash},provisioningState:$provisioning,
          instanceView:({output:"hello",
            error:(if $state == "Failed" or $exit != 0 then $error else "" end),
            exitCode:(if $state == "Failed" then 1 else $exit end)}
            + if $state == "None" then {} else {executionState:$state} end)} |
        if $shape == "nested" then {tags, properties: {provisioningState, instanceView}}
        else . end'
      ;;
  esac
}
cp_vm_run_command rg-test vm-test operation 'echo hello' \
  --parameters arg1=value --protected-parameters "example=$CANARY"
"""
    env = os.environ | {
        "CP_LIBRARY": str(LIBRARY),
        "AZURE_LOCATION": "eastus",
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "1",
        "CP_WAIT_INTERVAL": "0",
        "SHAPE": shape,
        "CALLS": str(tmp_path / "calls"),
        "CREATE_ARGS": str(tmp_path / "create-args"),
        "CREATED": str(tmp_path / "created"),
        "DELETED": str(tmp_path / "deleted"),
        "OLD_COUNT": str(tmp_path / "old-count"),
        "NEW_COUNT": str(tmp_path / "new-count"),
        "EXPECTED_HASH": digest,
        "INITIAL_HASH": digest if initial_hash == "matching" else initial_hash,
        "OLD_STATES": old_states,
        "NEW_STATES": new_states,
        "FAILURE_MESSAGE": f"ERROR: (GuestFailed) short-secret {GUID}",
        "CANARY": "short-secret",
    }
    result = subprocess.run(
        ["bash", "-c", shell], env=env, capture_output=True, text=True, check=False, timeout=15
    )
    assert result.returncode == expected, result.stdout + result.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls.count("vm run-command create") == creates
    assert calls.count("vm run-command delete") == (1 if mode in {"replace", "creating"} else 0)
    if mode in {"replace", "creating"}:
        assert calls.index("vm run-command delete") > 1
        assert calls.index("vm run-command delete") < calls.index("vm run-command create")
    if creates:
        args = (tmp_path / "create-args").read_text(encoding="utf-8").splitlines()
        assert args[args.index("--async-execution") + 1] == "true"
        assert args[args.index("--timeout-in-seconds") + 1] == "86400"
        assert args[args.index("--tags") + 1] == f"cp-script-hash={digest}"
    if mode == "initialising":
        assert int((tmp_path / "new-count").read_text(encoding="utf-8")) == 3
    if expected == 0:
        message = json.loads(result.stdout)["value"][0]["message"]
        assert message == "Enable succeeded: \n[stdout]\nhello\n\n[stderr]\n"
    if mode in {"failure", "bad-exit"}:
        assert "GuestFailed" in result.stderr
        assert "<redacted>" in result.stderr and "<id>" in result.stderr
        assert "short-secret" not in result.stdout + result.stderr
        assert GUID not in result.stdout + result.stderr


@pytest.mark.parametrize("shape", ["flattened", "nested"])
@pytest.mark.parametrize(("state", "expected"), [("Running", 1), ("Succeeded", 0), ("Failed", 0)])
def test_managed_vm_run_command_probe_states(shape: str, state: str, expected: int) -> None:
    resource = {"provisioningState": "Succeeded", "instanceView": {"executionState": state}}
    if shape == "nested":
        resource = {"properties": resource}
    shell = """
source "$CP_LIBRARY"
cp_vm_run_command_read() { printf '%s\\n' "$RESOURCE"; }
cp_vm_run_command_probe
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "RESOURCE": json.dumps(resource)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == expected
    assert f"Succeeded\t{state}" in result.stdout


@pytest.mark.parametrize(
    ("resource", "message"),
    [
        ('{"tags":{}}', "holds no status"),
        ('{"properties":{}}', "holds no status"),
        ("[]", "holds no status"),
        ("not json", "is not JSON"),
    ],
)
@pytest.mark.parametrize("reader", ["probe", "inventory", "existing"])
def test_managed_vm_run_command_rejects_malformed_status(
    tmp_path: Path, resource: str, message: str, reader: str
) -> None:
    shell = """
source "$CP_LIBRARY"
cp_vm_run_command_read() { printf '%s\\n' "$RESOURCE"; }
az() {
  if [ "$1 $2" = "resource list" ]; then
    echo '[{"id":"/virtualMachines/vm-test/runCommands/cp-test","name":"cp-test"}]'
  fi
}
case "$READER" in
  probe)
    cp_vm_run_command_probe; status=$?
    echo "$CP_VM_RUN_COMMAND_PROBE_ERROR" >&2; exit "$status" ;;
  inventory) RG_PLATFORM=rg-test; cp_build_machine_wait_for_run_commands rg-test vm-test ;;
  existing) cp_vm_run_command rg-test vm-test test 'echo hello' ;;
esac
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "AZURE_LOCATION": "eastus",
            "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path),
            "RESOURCE": resource,
            "READER": reader,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (5 if reader == "probe" else 1)
    assert (message if reader == "probe" else "status response is malformed") in result.stderr


@pytest.mark.parametrize("shape", ["flattened", "nested"])
@pytest.mark.parametrize(
    ("state", "waits"), [("Running", True), ("Succeeded", False), ("Failed", False)]
)
def test_build_machine_inventory_reads_run_command_states(
    shape: str, state: str, waits: bool
) -> None:
    resource = {"provisioningState": "Succeeded", "instanceView": {"executionState": state}}
    if shape == "nested":
        resource = {"properties": resource}
    shell = """
source "$CP_LIBRARY"
RG_PLATFORM=rg-test
az() { echo '[{"id":"/virtualMachines/vm-test/runCommands/cp-test","name":"cp-test"}]'; }
cp_vm_run_command_read() { printf '%s\\n' "$RESOURCE"; }
cp_vm_run_command_wait() { echo waited; }
cp_build_machine_wait_for_run_commands rg-test vm-test
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "RESOURCE": json.dumps(resource)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert ("waited" in result.stdout) is waits


@pytest.mark.parametrize("timeout", ["0", "-1", "invalid"])
def test_managed_vm_run_command_rejects_invalid_timeout(timeout: str) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_vm_run_command rg-test vm-test operation "echo hello"',
        ],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "AZURE_LOCATION": "eastus",
            "CP_VM_RUN_COMMAND_TIMEOUT_SECONDS": timeout,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert "positive execution timeout" in result.stderr


@pytest.mark.parametrize(("state", "expected"), [("Pending", 4), ("Running", 1)])
def test_managed_vm_run_command_bounds_pending_and_running_waits(
    tmp_path: Path, state: str, expected: int
) -> None:
    shell = r"""
source "$CP_LIBRARY"
az() {
  case "$1 $2 $3" in
    "vm run-command create") touch "$CREATED" ;;
    "vm run-command show")
      [ -f "$CREATED" ] || { echo 'ERROR: (ResourceNotFound) absent' >&2; return 1; }
      jq -cn --arg state "$STATE" \
        '{provisioningState:"Succeeded",instanceView:{executionState:$state}}'
      ;;
  esac
}
cp_sleep() { SECONDS=$((SECONDS + $1)); }
cp_vm_run_command rg-test vm-test operation 'echo hello'
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "AZURE_LOCATION": "eastus",
            "CP_VM_RUN_COMMAND_TIMEOUT_SECONDS": "5",
            "CP_VM_RUN_COMMAND_STALL_SECONDS": "3" if state == "Pending" else "10",
            "CP_WAIT_INTERVAL": "1",
            "CP_PROGRESS_SECONDS": "60",
            "CREATED": str(tmp_path / "created"),
            "STATE": state,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    if state == "Running":
        assert result.stderr.count("did not finish within the execution time limit") == 1
        assert "stalled" not in result.stderr
    else:
        assert "stalled" in result.stderr


def test_managed_vm_wait_preserves_maximum_run_time_exit() -> None:
    shell = r"""
source "$CP_LIBRARY"
cp_vm_run_command_probe() { echo running; CP_WAIT_ACTIVE=true; return 1; }
CP_VM_RUN_COMMAND_NAME=cp-test
CP_WAIT_LIMIT_END=$((SECONDS + 125))
CP_MAX_END_EPOCH=$(($(date +%s) - 1))
cp_vm_run_command_wait
"""
    result = subprocess.run(
        ["bash", "-c", shell],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 75
    assert "did not finish within the execution time limit" not in result.stderr


def test_managed_vm_wait_stops_on_shared_interrupt(tmp_path: Path) -> None:
    interrupt = tmp_path / "interrupt"
    polling = tmp_path / "polling"
    calls_after = tmp_path / "calls-after"
    shell = r"""
source "$CP_LIBRARY"
az() {
  case "$1 $2 $3" in
    "vm run-command create") touch "$CREATED" ;;
    "vm run-command show")
      [ ! -e "$CP_INTERRUPT_FILE" ] || touch "$CALLS_AFTER"
      [ -e "$CREATED" ] || { echo 'ERROR: (ResourceNotFound) absent' >&2; return 1; }
      touch "$POLLING"
      echo '{"properties":{"instanceView":{"executionState":"Running"}}}'
      ;;
  esac
}
cp_vm_run_command rg-test vm-test operation 'echo hello'
"""
    process = subprocess.Popen(
        ["bash", "-c", shell],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "AZURE_LOCATION": "eastus",
            "CP_INTERRUPT_FILE": str(interrupt),
            "CP_WAIT_INTERVAL": "60",
            "CREATED": str(tmp_path / "created"),
            "POLLING": str(polling),
            "CALLS_AFTER": str(calls_after),
        },
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not polling.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert polling.exists()
        interrupt.touch()
        process.wait(timeout=6)
        assert process.returncode == 75
        assert not calls_after.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_sleep_stops_on_shared_interrupt(tmp_path: Path) -> None:
    interrupt = tmp_path / "interrupt"
    process = subprocess.Popen(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_sleep 60'],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "CP_INTERRUPT_FILE": str(interrupt)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.2)
        interrupt.touch()
        process.wait(timeout=6)
        assert process.returncode == 75
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize(
    ("interval", "interrupted", "expected", "error"),
    [
        ("0", False, 0, ""),
        ("0", True, 0, ""),
        ("1", True, 75, ""),
        ("0.1", False, 2, "Invalid sleep interval.\n"),
        ("-1", False, 0, ""),
        ("-2", True, 0, ""),
        ("abc", False, 2, "Invalid sleep interval.\n"),
    ],
)
def test_sleep_interval_validation(
    tmp_path: Path, interval: str, interrupted: bool, expected: int, error: str
) -> None:
    marker = tmp_path / "interrupt"
    if interrupted:
        marker.touch()
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; sleep() { exit 99; }; cp_sleep "$INTERVAL"'],
        env=os.environ
        | {"CP_LIBRARY": str(LIBRARY), "CP_INTERRUPT_FILE": str(marker), "INTERVAL": interval},
        capture_output=True,
        text=True,
        check=False,
        timeout=5,
    )
    assert result.returncode == expected
    assert result.stderr == error


def test_invalid_wait_interval_fails_before_azure(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text('#!/bin/sh\ntouch "$AZ_CALLED"\n', encoding="utf-8")
    az.chmod(0o755)
    marker = tmp_path / "called"
    result = subprocess.run(
        ["bash", str(DISPATCHER), "info", "whoami"],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_CALLED": str(marker),
            "CP_WAIT_INTERVAL": "0.5",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert result.stderr == "Invalid CP_WAIT_INTERVAL.\n"
    assert not marker.exists()


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("abcdef0-42", 0),
        ("abcdef0-202612231037", 0),
        ("release_candidate-1", 0),
        (".release", 1),
        ("-release", 1),
        ("release+1", 1),
        ("1.2.3.4", 1),
        ("a" * 40, 1),
    ],
)
def test_release_version_validator(version: str, expected: int) -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_release_version_valid "$VERSION"'],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY), "VERSION": version},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected


@pytest.mark.parametrize(
    "command",
    [
        "site-up r123456 1.2.3.4",
        "tier-a-run 1.2.3.4",
        "tier-b-site-up r123456 1.2.3.4",
        "cloud-zone-up 1.2.3.4",
        "cancel-check 1.2.3.4",
    ],
)
def test_invalid_release_version_fails_preflight_before_azure(tmp_path: Path, command: str) -> None:
    az_log = tmp_path / "az.log"
    fake_az = tmp_path / "az"
    fake_az.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "$*" == "account show --query id --output tsv --only-show-errors" ]]; then\n'
        '  printf "%s\\n" active-subscription\n'
        "else\n"
        '  printf \'%s\\n\' "$*" >>"$AZ_LOG"\n'
        "fi\n",
        encoding="utf-8",
    )
    fake_az.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            str(DISPATCHER),
            "--subscription",
            "active-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg-test",
            *shlex.split(command),
        ],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_LOG": str(az_log),
            "AZURE_RESOURCE_GROUP": "rg-test",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 3, result.stdout + result.stderr
    assert "Invalid release version." in result.stdout + result.stderr
    assert not az_log.exists()


def test_release_read_rejects_invalid_version_before_azure(tmp_path: Path) -> None:
    az_log = tmp_path / "az.log"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_release_read 1.2.3.4 site',
        ],
        env=os.environ
        | {
            "CP_LIBRARY": str(LIBRARY),
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_LOG": str(az_log),
            "AZURE_RESOURCE_GROUP": "rg-test",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 1
    assert result.stderr == "Invalid release version.\n"
    assert not az_log.exists()


def test_masking_preserves_ordinary_service_message() -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_mask_text'],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        input="The client secret has expired.\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "The client secret has expired.\n"


def test_masking_preserves_whitespace_around_guid_and_ip() -> None:
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_mask_text'],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        input=f"boot\t{GUID}\t10.40.0.4\x1b[31m\r\x00\x7f\n\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == "boot\t<id>\t<ip> [31m   \n\n"


def test_masking_preserves_only_a_whole_lowercase_oci_digest() -> None:
    digest = "a" * 64
    shell = (
        'source "$CP_LIBRARY"; '
        'printf "%s\\n" "$DIGEST" "$BARE" "$UPPER" "$SHORT" "$TOKEN" | cp_mask_text'
    )
    env = os.environ | {
        "CP_LIBRARY": str(LIBRARY),
        "DIGEST": f"sha256:{digest}",
        "BARE": digest,
        "UPPER": "SHA256:" + "A" * 64,
        "SHORT": "sha256:" + "b" * 63,
        "TOKEN": "eyJabcdefgh.abcdefgh",
    }
    result = subprocess.run(
        ["bash", "-c", shell], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        f"sha256:{digest}",
        "<redacted>",
        "SHA256:<redacted>",
        "sha256:<redacted>",
        "<token>",
    ]


def test_masking_exempts_only_whole_public_key_markers() -> None:
    key = "A" * 64
    lines = [
        f"PUBLIC_KEY_SPKI platform={key}",
        f"PUBLIC_KEY_SPKI release={key}",
        key,
        f"PUBLIC_KEY_SPKI other={key}",
        f"PUBLIC_KEY_SPKI platform={key} token",
        f"prefix PUBLIC_KEY_SPKI platform={key}",
    ]
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_mask_text'],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        input="\n".join(lines) + "\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines()[:2] == lines[:2]
    assert all(key not in line and "<redacted>" in line for line in result.stdout.splitlines()[2:])


def test_cp_sanitise_streams_each_line_before_producer_finishes() -> None:
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; '
            '{ printf "first\\n"; sleep 2; printf "second\\n"; } | cp_sanitise',
        ],
        env=os.environ | {"CP_LIBRARY": str(LIBRARY)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    ready, _, _ = select.select([process.stdout], [], [], 1)
    assert ready, "first line was buffered until the producer finished"
    started = time.monotonic()
    assert process.stdout.readline() == "first\n"
    assert time.monotonic() - started < 1
    assert process.poll() is None
    output, error = process.communicate(timeout=5)
    assert process.returncode == 0, error
    assert output == "second\n"


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log_path = tmp_path / "az-arguments.txt"
    az_path = tmp_path / "az"
    az_path.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$AZ_LOG"
resource_group=""
query=""
for ((index = 1; index <= $#; index++)); do
  if [ "${!index}" = "--resource-group" ]; then
    next=$((index + 1))
    resource_group="${!next}"
  elif [ "${!index}" = "--query" ]; then
    next=$((index + 1))
    query="${!next}"
  fi
done
case "$1 $2 $3" in
  "account show -o"*)
    printf '{"user":{"type":"%s","name":"fake-app"}}\\n' "${AZ_ACCOUNT_TYPE:-servicePrincipal}"
    ;;
  "account show --query")
    printf 'active-subscription\\n'
    ;;
  "stack group show")
    if [ -n "${AZ_STACK_ERROR:-}" ]; then
      printf '%s\\n' "$AZ_STACK_ERROR" >&2
      exit 1
    fi
    if [ "$query" = "tags.generation" ]; then
      printf '%s\\n' "${AZ_STACK_GENERATION:-None}"
    elif [ "$query" = "provisioningState" ]; then
      printf '%s\\n' "${AZ_STACK_STATE:-Succeeded}"
    else
      printf '{}\\n'
    fi
    ;;
  "stack group list")
    variable="AZ_STACKS_${resource_group//-/_}"
    if [ -n "${AZ_STACKS_FILE:-}" ]; then
      cat "$AZ_STACKS_FILE"
    else
      printf '%s\\n' "${!variable:-${AZ_STACKS:-[]}}"
    fi
    ;;
  "stack group delete") exit 0 ;;
  group\\ show\\ *) printf '%s\\n' "${AZ_PIPELINE_IDENTITY:-}" ;;
  group\\ list\\ *) printf '%s\\n' "${AZ_GROUPS:-[]}" ;;
  "connectedk8s list") printf '%s\\n' "${AZ_CLUSTERS:-[]}" ;;
  "role assignment list")
    if [ -n "${AZ_ROLE_ERROR:-}" ]; then
      printf '%s\\n' "$AZ_ROLE_ERROR" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_ROLE_ASSIGNMENTS:-[]}"
    ;;
  "role definition list")
    if [ -n "${AZ_ROLE_DEFINITION_ERROR:-}" ]; then
      printf '%s\\n' "$AZ_ROLE_DEFINITION_ERROR" >&2
      exit 1
    fi
    printf '%s\\n' "${AZ_ROLE_DEFINITIONS:-[]}"
    ;;
  "vm list -d")
    variable="AZ_VMS_${resource_group//-/_}"
    printf '%s\\n' "${!variable:-${AZ_VMS:-[]}}"
    ;;
  "apim list") printf '%s\\n' "${AZ_APIM:-[]}" ;;
  "vm list-skus "*) printf '%s\\n' "${AZ_SKUS:-[]}" ;;
  "network application-gateway list") printf '%s\\n' "${AZ_GATEWAYS:-[]}" ;;
  resource\\ list\\ *) printf '%s\\n' "${AZ_RESOURCES:-[]}" ;;
  "keyvault list-deleted "*) printf '%s\\n' "${AZ_DELETED_KV:-[]}" ;;
  "keyvault purge --name "*) : ;;
  "cognitiveservices account list-deleted") printf '%s\\n' "${AZ_DELETED_AI:-[]}" ;;
  "apim deletedservice list") printf '%s\\n' "${AZ_DELETED_APIM:-[]}" ;;
  "monitor log-analytics workspace list-deleted-workspaces")
    printf '%s\\n' "${AZ_DELETED_LOG:-[]}"
    ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    bicep_path = tmp_path / "bicep"
    bicep_path.write_text(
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
    bicep_path.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log_path),
        "AZURE_SUBSCRIPTION_ID": "active-subscription",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "CP_CONFIG": str(tmp_path / "deploy.env"),
        "CP_LOG_DIR": str(tmp_path / "logs"),
        "CP_BICEP_BIN": str(bicep_path),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    (tmp_path / "deploy.env").touch()
    return env, log_path


def run_azure(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    arguments = shlex.split(command)
    return subprocess.run(
        [
            "bash",
            str(DISPATCHER),
            "--subscription",
            "active-subscription",
            "--location",
            "swedencentral",
            "--resource-group",
            "rg-test",
            *arguments,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_help_lists_command_file_usage(fake_az: tuple[dict[str, str], Path]) -> None:
    output = run_azure("help", fake_az[0]).stdout
    assert "Usage: ./deploy.sh [options]" in output
    for path in sorted((ROOT / "scripts/azure-ops.d").glob("*.sh")):
        if path.name.startswith("_") or path.name == "lib.sh":
            continue
        usage = next(
            line.removeprefix("# Usage: ")
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("# Usage: ")
        )
        assert usage in output


@pytest.mark.parametrize("word", ["missing", "bad/name", "..", "unknown-command"])
def test_dispatcher_refuses_unknown_and_invalid_words(
    fake_az: tuple[dict[str, str], Path], word: str
) -> None:
    result = run_azure(word, fake_az[0])
    assert result.returncode in {2, 3}
    assert "Unknown command" in result.stderr or "Invalid command" in result.stderr


def test_skus_reports_trusted_launch_and_generations(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_SKUS"] = json.dumps(
        [
            {
                "name": "Standard_NC24ads_A100_v4",
                "capabilities": [
                    {"name": "vCPUs", "value": "24"},
                    {"name": "MemoryGB", "value": "220"},
                    {"name": "HyperVGenerations", "value": "V2"},
                ],
                "restrictions": [],
            },
            {
                "name": "Standard_NC4as_T4_v3",
                "capabilities": [
                    {"name": "vCPUs", "value": "4"},
                    {"name": "TrustedLaunchDisabled", "value": "True"},
                ],
                "restrictions": [{"reasonCode": "NotAvailableForSubscription"}],
            },
        ]
    )
    result = run_azure(
        "info skus swedencentral Standard_NC24ads_A100_v4 Standard_NC4as_T4_v3 Standard_X1", env
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Trusted launch | Generations | Restrictions |" in result.stdout
    assert "| Standard_NC24ads_A100_v4 | 24 | 220 | yes | V2 |  |" in result.stdout
    assert "| Standard_NC4as_T4_v3 | 4 |  | no |  | NotAvailableForSubscription |" in result.stdout
    assert "| Standard_X1 | | | | | not offered |" in result.stdout


def test_status_outputs_tables_without_identifiers(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env.update(
        {
            "PLATFORM_RESOURCE_GROUP": "rg-platform",
            "CLOUD_RESOURCE_GROUP": "rg-cloud",
            "SITE_RESOURCE_GROUP": "rg-site",
            "AZ_STACKS_rg_platform": (
                '[{"name":"cp-platform","provisioningState":"succeeded",'
                '"systemData":{"createdAt":"2026-12-01T20:50:30.812101+00:00"},'
                '"tags":{"layer":"platform","generation":"g351f93"}}]'
            ),
            "AZ_STACKS_rg_site": (
                '[{"name":"cp-site-r1a2b3c","provisioningState":"Succeeded",'
                '"resources":[{"id":"/subscriptions/' + GUID + '/managed"}],'
                '"tags":{"run":"r1a2b3c","createdAt":"2026-12-01T00:00:00Z",'
                '"layer":"site","generation":"g123abc"}},'
                '{"name":"cp-tierb-r1a2b3c","provisioningState":"Succeeded",'
                '"tags":{"run":"r1a2b3c","createdAt":"2026-12-01T00:00:00Z",'
                '"layer":"tier-b","generation":"g456def"}}]'
            ),
            "AZ_VMS_rg_platform": '[{"name":"build-vm","powerState":"VM running"}]',
            "AZ_VMS_rg_cloud": '[{"name":"cloud-vm","powerState":"VM deallocated"}]',
            "AZ_VMS_rg_site": (
                '[{"name":"site-vm","powerState":"VM running"},'
                '{"name":"tierb-r1a2b3c","powerState":"VM running"}]'
            ),
        }
    )
    env["AZ_RESOURCES"] = (
        '[{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/a",'
        '"name":"id-critical-path-github","type":"Microsoft.ManagedIdentity/userAssignedIdentities"},'
        '{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/b",'
        '"name":"id-critical-path-github/github-main",'
        '"type":"Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials"},'
        '{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/c",'
        '"name":"' + GUID + '","type":"Example/unmanaged"}]'
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout
    assert "## Deployment stacks" in result.stdout
    assert "## Site runs" in result.stdout
    assert "| r1a2b3c | Succeeded |" in result.stdout
    assert "| cp-site-r1a2b3c | Succeeded | site | g123abc | r1a2b3c |" in result.stdout
    assert "| cp-tierb-r1a2b3c | Succeeded | tier-b | g456def | r1a2b3c |" in result.stdout
    platform_row = r"\| cp-platform \| succeeded \| platform \| g351f93 \| none \| [0-9]+ \|"
    assert re.search(platform_row, result.stdout)
    assert "build-vm" in result.stdout
    assert "cloud-vm" in result.stdout
    assert "site-vm" in result.stdout
    assert "tierb-r1a2b3c" in result.stdout
    assert "VM running" in result.stdout
    assert "| none |" in result.stdout
    assert "pipeline identity (not managed by a stack)" in result.stdout
    assert "<id>" in result.stdout
    assert GUID.lower() not in result.stdout.lower()


def test_status_lists_a_shared_group_once_and_skips_endpoint_interfaces(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    group = f"/subscriptions/{GUID}/resourceGroups/rg-test/providers"
    endpoint = f"{group}/Microsoft.Network/privateEndpoints/pe-kv-cp-abc"
    env["AZ_STACKS_rg_test"] = (
        '[{"name":"cp-platform","provisioningState":"succeeded",'
        '"resources":[{"id":"' + endpoint + '"}],'
        '"tags":{"layer":"platform","generation":"g351f93"}}]'
    )
    env["AZ_RESOURCES"] = (
        '[{"id":"' + endpoint + '","name":"pe-kv-cp-abc",'
        '"type":"Microsoft.Network/privateEndpoints"},'
        '{"id":"' + group + "/Microsoft.Network/networkInterfaces/pe-kv-cp-abc.nic." + GUID + '",'
        '"name":"pe-kv-cp-abc.nic.' + GUID + '","type":"Microsoft.Network/networkInterfaces"},'
        '{"id":"' + group + '/Example/leftover","name":"leftover","type":"Example/leftover"}]'
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout
    assert result.stdout.count("| leftover | Example/leftover |") == 1
    assert "networkInterfaces" not in result.stdout
    assert "\n\n## Site runs\n" in result.stdout


def test_status_omits_automatic_sql_master_and_vm_owned_os_disk(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    vm_id = (
        "/subscriptions/sub/resourceGroups/rg-test/providers/"
        "Microsoft.Compute/virtualMachines/build"
    )
    env["AZ_STACKS_rg_test"] = json.dumps([{"name": "cp-platform", "resources": [{"id": vm_id}]}])
    env["AZ_RESOURCES"] = json.dumps(
        [
            {"id": vm_id, "name": "build", "type": "Microsoft.Compute/virtualMachines"},
            {
                "id": vm_id + "/providers/Microsoft.Compute/disks/os",
                "name": "build_disk-os-01",
                "type": "Microsoft.Compute/disks",
                "managedBy": vm_id,
            },
            {
                "id": (
                    "/subscriptions/sub/resourceGroups/rg-test/providers/"
                    "Microsoft.Sql/servers/sql/databases/master"
                ),
                "name": "sql/master",
                "type": "Microsoft.Sql/servers/databases",
            },
        ]
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "build_disk-os-01" not in result.stdout
    assert "sql/master" not in result.stdout


def test_status_recognises_tagged_pipeline_identity(fake_az: tuple[dict[str, str], Path]) -> None:
    env, _ = fake_az
    env["AZ_PIPELINE_IDENTITY"] = "custom-pipeline"
    env["AZ_RESOURCES"] = json.dumps(
        [
            {
                "id": "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/custom-pipeline",
                "name": "custom-pipeline",
                "type": "Microsoft.ManagedIdentity/userAssignedIdentities",
            },
            {
                "id": "/providers/Example/unrelated/custom-pipeline",
                "name": "custom-pipeline",
                "type": "Example/unrelated",
            },
        ]
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout
    assert "pipeline identity (not managed by a stack)" in result.stdout
    assert "| custom-pipeline | Example/unrelated |" in result.stdout


@pytest.mark.parametrize("command", ["status", "soft-deleted"])
def test_status_and_soft_deleted_report_missing_bicep(
    fake_az: tuple[dict[str, str], Path], command: str
) -> None:
    env, log = fake_az
    env["CP_BICEP_BIN"] = "/missing/bicep"
    result = run_azure(command, env)
    assert result.returncode == 1
    assert "Required deployment tool is missing: bicep" in result.stdout + result.stderr
    assert "./deploy.sh check" in result.stdout + result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "stack" not in calls
    assert "keyvault" not in calls


@pytest.mark.parametrize(
    ("role", "scope", "account_type"),
    [
        ("inherited Owner", "/providers/Microsoft.Management/managementGroups/root", "user"),
        ("subscription Contributor", "/subscriptions/active-subscription", "servicePrincipal"),
        (
            "subscription optional purge role",
            "/subscriptions/active-subscription",
            "servicePrincipal",
        ),
    ],
)
def test_subscription_purge_preflight_accepts_unconditioned_assignments(
    fake_az: tuple[dict[str, str], Path], role: str, scope: str, account_type: str
) -> None:
    env, log = fake_az
    env["CP_DEPLOYER_OBJECT_ID"] = GUID
    env["AZ_ACCOUNT_TYPE"] = account_type
    role_name = {
        "inherited Owner": "Owner",
        "subscription Contributor": "Contributor",
        "subscription optional purge role": "Critical Path Soft-Deleted Resource Purger",
    }[role]
    env["AZ_ROLE_ASSIGNMENTS"] = json.dumps(
        [{"roleDefinitionName": role_name, "scope": scope, "condition": ""}]
    )
    if role == "subscription optional purge role":
        env["AZ_ROLE_DEFINITIONS"] = json.dumps(
            [
                {
                    "roleName": "Critical Path Soft-Deleted Resource Purger",
                    "isCustom": True,
                    "assignableScopes": ["/subscriptions/active-subscription"],
                    "permissions": [
                        {
                            "actions": [
                                "Microsoft.KeyVault/locations/deletedVaults/purge/action",
                                "Microsoft.CognitiveServices/locations/resourceGroups/deletedAccounts/delete",
                                "Microsoft.ApiManagement/locations/deletedservices/delete",
                            ],
                            "notActions": [],
                        }
                    ],
                }
            ]
        )
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_subscription_purge_preflight',
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env | {"CP_LIBRARY": str(LIBRARY)},
    )
    assert result.returncode == 0, f"{role}: {result.stdout}{result.stderr}"
    calls = log.read_text(encoding="utf-8")
    assert "--assignee-object-id" in calls
    assert "--fill-principal-name\nfalse" in calls
    assert "--include-inherited" in calls
    assert ("--include-groups" in calls) is (account_type == "user")
    assert "--scope\n/subscriptions/active-subscription" in calls
    assert "--all" not in calls


@pytest.mark.parametrize(
    ("role_assignments", "role_error", "expected"),
    [
        ("[]", "denied", "Could not read inherited subscription role assignments"),
        (
            '[{"roleDefinitionName":"Owner","scope":"/","condition":"limited"}]',
            "",
            "Missing purge permission",
        ),
        (
            '[{"roleDefinitionName":"Contributor","scope":"/subscriptions/active-subscription",'
            '"condition":"limited"}]',
            "",
            "Missing purge permission",
        ),
        (
            '[{"roleDefinitionName":"Contributor",'
            '"scope":"/subscriptions/active-subscription/resourceGroups/rg-test","condition":""}]',
            "",
            "Missing purge permission",
        ),
        (
            '[{"roleDefinitionName":"Critical Path Soft-Deleted Resource Purger",'
            '"scope":"/subscriptions/active-subscription","condition":""}]',
            "",
            "role definition is missing",
        ),
        ("not-json", "", "inventory is malformed"),
    ],
)
def test_subscription_purge_preflight_fails_closed_without_provable_rights(
    fake_az: tuple[dict[str, str], Path],
    role_assignments: str,
    role_error: str,
    expected: str,
) -> None:
    env, _ = fake_az
    env["CP_DEPLOYER_OBJECT_ID"] = GUID
    env["AZ_ROLE_ASSIGNMENTS"] = role_assignments
    env["AZ_ROLE_ERROR"] = role_error
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$CP_LIBRARY"; cp_subscription_purge_preflight',
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env | {"CP_LIBRARY": str(LIBRARY)},
    )
    assert result.returncode != 0
    assert expected in result.stderr


@pytest.mark.parametrize(
    ("role_assignments", "role_error"),
    [
        ("[]", ""),
        ("[]", "denied"),
    ],
)
def test_down_all_purge_preflights_permissions_before_state_changes(
    fake_az: tuple[dict[str, str], Path], role_assignments: str, role_error: str
) -> None:
    env, log = fake_az
    env["CP_DEPLOYER_OBJECT_ID"] = GUID
    env["AZ_ROLE_ASSIGNMENTS"] = role_assignments
    env["AZ_ROLE_ERROR"] = role_error
    result = run_azure("down --all --purge", env)
    assert result.returncode != 0
    assert "refusing to purge" in result.stderr or "Missing purge permission" in result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "role\nassignment\nlist" in calls
    assert "stack group list" not in calls
    assert "stack group delete" not in calls


def test_soft_deleted_purge_checks_permissions_before_purge(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_DELETED_KV"] = json.dumps(
        [{"name": "kv-cp-platform-test", "location": "swedencentral"}]
    )
    env["CP_DEPLOYER_OBJECT_ID"] = GUID
    env["AZ_ROLE_ASSIGNMENTS"] = "[]"
    result = run_azure("soft-deleted purge", env)
    assert result.returncode != 0
    assert "Critical Path Soft-Deleted Resource Purger" in result.stdout + result.stderr
    calls = log.read_text(encoding="utf-8")
    assert "role\nassignment\nlist" in calls
    assert "keyvault\npurge" not in calls


def test_soft_deleted_purge_accepts_subscription_contributor(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_DELETED_KV"] = json.dumps(
        [{"name": "kv-cp-platform-test", "location": "swedencentral"}]
    )
    env["CP_DEPLOYER_OBJECT_ID"] = GUID
    env["AZ_ROLE_ASSIGNMENTS"] = json.dumps(
        [
            {
                "roleDefinitionName": "Contributor",
                "scope": "/subscriptions/active-subscription",
                "condition": "",
            }
        ]
    )
    result = run_azure("soft-deleted purge", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "purged" in result.stdout
    assert "keyvault\npurge" in log.read_text(encoding="utf-8")


def test_status_reports_unlabelled_unknown_assignments_without_labelled_or_other_groups(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["SITE_RESOURCE_GROUP"] = "rg-site"
    env["AZ_ROLE_ASSIGNMENTS"] = json.dumps(
        [
            {
                "id": "/subscriptions/active-subscription/resourceGroups/rg-site/providers/"
                "Microsoft.KeyVault/vaults/kv/providers/Microsoft.Authorization/"
                "roleAssignments/unknown",
                "scope": "/subscriptions/active-subscription/resourceGroups/RG-SITE/"
                "providers/Microsoft.KeyVault/vaults/kv/secrets/secret",
                "principalType": "unknown",
            },
            {
                "id": "/subscriptions/active-subscription/resourceGroups/rg-other/providers/"
                "Microsoft.Authorization/roleAssignments/outside",
                "scope": "/subscriptions/active-subscription/resourceGroups/rg-other",
                "principalType": "Unknown",
            },
            {
                "id": "/subscriptions/active-subscription/resourceGroups/rg-site/providers/"
                "Microsoft.Authorization/roleAssignments/labelled",
                "scope": "/subscriptions/active-subscription/resourceGroups/rg-site",
                "principalType": "Unknown",
                "description": "cp-run=r1a2b3c/role",
            },
        ]
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "## Unlabelled Unknown role assignments (informational)" in result.stdout
    assert (
        "| /subscriptions/active-subscription/resourceGroups/rg-site/providers/"
        "Microsoft.KeyVault/vaults/kv/providers/Microsoft.Authorization/"
        "roleAssignments/unknown | /subscriptions/active-subscription/resourceGroups/RG-SITE/"
        "providers/Microsoft.KeyVault/vaults/kv/secrets/secret | unknown | "
        "review and remove manually |"
    ) in result.stdout
    assert "possible deleted identity, not proof" in result.stdout
    assert "roleAssignments/outside" not in result.stdout
    assert "roleAssignments/labelled" not in result.stdout
    assert "## Connected clusters" in result.stdout


@pytest.mark.parametrize(
    ("role_assignments", "role_error"),
    [
        (
            '[{"id":"/invalid","scope":"/subscriptions/active-subscription/resourceGroups/rg-test",'
            '"principalType":"Unknown"}]',
            "",
        ),
        ("[]", "ERROR: role assignment list unavailable"),
    ],
)
def test_status_role_assignment_report_failures_are_informational(
    fake_az: tuple[dict[str, str], Path], role_assignments: str, role_error: str
) -> None:
    env, _ = fake_az
    env["AZ_ROLE_ASSIGNMENTS"] = role_assignments
    env["AZ_ROLE_ERROR"] = role_error
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "## Unlabelled Unknown role assignments (informational)" in result.stdout
    assert "## Connected clusters" in result.stdout
    assert "## Soft-deleted resources" in result.stdout
    expected_message = (
        "Informational: could not list role assignments"
        if role_error
        else "Informational: malformed role-assignment data"
    )
    assert expected_message in result.stdout + result.stderr


def test_status_reads_stack_lists_larger_than_one_argument(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, _ = fake_az
    group = f"/subscriptions/{GUID}/resourceGroups/rg-test/providers/Example"
    managed = [{"id": f"{group}/managed/item-{index:05d}"} for index in range(3000)]
    stacks = [
        {
            "name": "cp-platform",
            "provisioningState": "succeeded",
            "resources": managed,
            "parameters": {"large": {"value": "x" * 150000}},
            "tags": {"layer": "platform", "generation": "g351f93"},
        }
    ]
    stacks_file = tmp_path / "stacks.json"
    stacks_file.write_text(json.dumps(stacks), encoding="utf-8")
    assert stacks_file.stat().st_size > 131072
    env["AZ_STACKS_FILE"] = str(stacks_file)
    env["AZ_RESOURCES"] = json.dumps(
        [
            {"id": managed[0]["id"], "name": "item-00000", "type": "Example/managed"},
            {"id": f"{group}/leftover", "name": "leftover", "type": "Example/leftover"},
        ]
    )
    result = run_azure("status", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Argument list too long" not in result.stdout
    assert result.stdout.count("| leftover | Example/leftover |") == 1
    assert "item-00000" not in result.stdout


def test_epoch_reads_the_time_formats_of_azure() -> None:
    times = [
        "2026-12-01T20:50:30Z",
        "2026-12-01T20:50:30.812101+00:00",
        "2026-12-01T21:50:30+01:00",
        "2026-12-01T15:50:30.5-05:00",
    ]
    program = "map(cp_epoch)"
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; jq -nc --argjson times '{json.dumps(times)}' "
            f"\"$CP_JQ_TIME\"'$times | {program}'",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    assert json.loads(result.stdout) == [1796158230] * len(times)


def test_sanitise_replaces_upper_and_lowercase_guids() -> None:
    result = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; printf '%s\\n' '{GUID} {GUID.lower()}' | cp_sanitise"],
        capture_output=True,
        check=True,
        text=True,
    )
    assert result.stdout == "<id> <id>\n"


def test_generation_reads_existing_tag_and_creates_new_value(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    existing = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_generation stack rg"],
        capture_output=True,
        check=True,
        text=True,
        env=env | {"AZ_STACK_GENERATION": "g123abc"},
    )
    assert existing.stdout.strip() == "g123abc"
    generated = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_generation stack rg"],
        capture_output=True,
        check=True,
        text=True,
        env=env | {"AZ_STACK_GENERATION": ""},
    )
    assert re.fullmatch(r"g[0-9a-f]{6}", generated.stdout.strip())


def test_missing_stack_generation_and_removal_succeed(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_STACK_ERROR"] = "DeploymentStackNotFound"
    generated = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_generation cp-platform rg"],
        capture_output=True,
        check=True,
        text=True,
        env=env,
    )
    assert re.fullmatch(r"g[0-9a-f]{6}\n", generated.stdout)
    removed = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_stack_down cp-platform rg"],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert removed.returncode == 0


def test_stack_state_uses_top_level_cli_field(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    result = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_stack_state cp-platform rg"],
        capture_output=True,
        check=True,
        text=True,
        env=env | {"AZ_STACK_STATE": "Failed"},
    )
    # The state is printed in lower case, as Azure returns it for deployment stacks.
    assert result.stdout == "failed\n"
    assert "--query\nprovisioningState\n" in log_path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "operation", ["cp_generation cp-platform rg", "cp_stack_down cp-platform rg"]
)
def test_stack_reads_fail_on_non_not_found_errors(
    fake_az: tuple[dict[str, str], Path], operation: str
) -> None:
    env, _ = fake_az
    env["AZ_STACK_ERROR"] = "AuthorizationFailed"
    result = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; {operation}"],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode != 0
    assert "Unable to read deployment stack" in result.stderr


def test_stack_up_fails_on_non_not_found_error(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, _ = fake_az
    params = tmp_path / "parameters.json"
    params.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_stack_up cp-platform rg main.bicep '{params}' DenyDelete",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env | {"AZ_STACK_ERROR": "InternalServerError"},
    )
    assert result.returncode != 0
    assert "Unable to read deployment stack state (code Unknown)." in result.stderr


@pytest.mark.parametrize(
    ("name", "layer"),
    [
        ("cp-platform", "layer=platform"),
        ("cp-cloud", "layer=cloud-zone"),
        ("cp-site-r1a2b3c", "layer=site"),
    ],
)
def test_stack_up_derives_layer_from_name(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, name: str, layer: str
) -> None:
    env, log_path = fake_az
    params = tmp_path / "parameters.json"
    params.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_stack_up '{name}' rg main.bicep '{params}' DenyDelete",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert layer in log_path.read_text(encoding="utf-8").splitlines()


def test_stack_up_refuses_unknown_stack_name(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log_path = fake_az
    params = tmp_path / "parameters.json"
    params.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_stack_up stack rg main.bicep '{params}' DenyDelete",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode != 0
    assert "Unsupported deployment stack name." in result.stderr
    assert not log_path.exists()


def test_no_wait_stack_up_polls_until_deployment_completes(tmp_path: Path) -> None:
    params = tmp_path / "parameters.json"
    params.write_text("{}", encoding="utf-8")
    calls = tmp_path / "calls.txt"
    script = f"""
source '{LIBRARY}'
state_reads=0
json_reads=0
az() {{
  printf '%s\\n' "$*" >>"$CALLS"
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then
        if [ -f "$CALLS.created" ]; then echo Deploying; else echo Succeeded; fi
      elif [[ " $* " == *" --query tags.generation "* ]]; then
        echo g123abc
      elif [[ " $* " == *" --query deploymentId "* ]]; then
        echo old-deploy
      elif [[ " $* " == *" -o json "* ]]; then
        json_reads=0
        [ ! -f "$CALLS.json_reads" ] || json_reads=$(<"$CALLS.json_reads")
        json_reads=$((json_reads + 1))
        printf '%s' "$json_reads" >"$CALLS.json_reads"
        if (( json_reads == 1 )); then
          echo '{{"properties":{{"provisioningState":"Deploying","deploymentId":"deploy"}}}}'
        else
          echo '{{"properties":{{"provisioningState":"Succeeded","deploymentId":"deploy"}}}}'
        fi
      fi
      ;;
    "stack group create")
      touch "$CALLS.created"
      ;;
    "deployment operation group")
      echo '[{{"properties":{{"provisioningState":"Running"}}}}]'
      ;;
  esac
}}
CP_STACK_NO_WAIT=true CP_STALL_SECONDS=1 CP_WAIT_INTERVAL=1 \
  cp_stack_up cp-platform rg main.bicep '{params}' DenyDelete
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CALLS": str(calls), "CP_PROGRESS_SECONDS": "30"},
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    entries = calls.read_text(encoding="utf-8").splitlines()
    assert any(
        entry.startswith("stack group create ") and "--no-wait" in entry for entry in entries
    )
    assert any(entry.startswith("deployment operation group list ") for entry in entries)


@pytest.mark.parametrize(("action", "state"), [("up", "Failed"), ("down", "Failed")])
def test_no_wait_stack_failure_is_not_success(action: str, state: str) -> None:
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Succeeded
      elif [[ " $* " == *" --query tags.generation "* ]]; then echo g123abc
      elif [[ " $* " == *" --query deploymentId "* ]]; then echo old-deploy
      else echo '{{"properties":{{"provisioningState":"{state}","deploymentId":"new-deploy"}}}}'
      fi ;;
    "stack group create"|"stack group delete") : ;;
  esac
}}
cp_report_stack_failure() {{ echo failure-report; }}
CP_STACK_NO_WAIT=true CP_STALL_SECONDS=1 CP_WAIT_INTERVAL=1 \
  cp_stack_{action} cp-platform rg {"main.bicep /dev/null DenyDelete" if action == "up" else ""}
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=10
    )
    assert result.returncode == 1
    assert "ended in state failed" in result.stderr
    if action == "up":
        assert "failure-report" in result.stderr


@pytest.mark.parametrize(
    "stack",
    ["cp-platform", "cp-cloud", "cp-site-r1a2b3c", "cp-tierb-r1a2b3c", "cp-tierb-site-r1a2b3c"],
)
@pytest.mark.parametrize("action", ["up", "down"])
def test_stack_failures_report_masked_operations(stack: str, action: str) -> None:
    message = f"Failure for {GUID} " + "x" * 250
    operations = json.dumps(
        [
            {
                "properties": {
                    "provisioningState": "Failed",
                    "targetResource": {"resourceType": "Example/type", "resourceName": "item"},
                    "statusCode": "BadRequest",
                    "statusMessage": {"error": {"code": "SkuNotAvailable", "message": message}},
                }
            }
        ]
    )
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Succeeded
      elif [[ " $* " == *" --query tags.generation "* ]]; then echo g123abc
      elif [[ " $* " == *" -o json "* ]]; then echo '{{}}'
      else echo /subscriptions/sub/resourceGroups/rg/providers/Microsoft.Resources/deployments/test
      fi ;;
    "stack group create"|"stack group delete") return 1 ;;
    "deployment operation group") printf '%s\\n' "$OPERATIONS" ;;
  esac
}}
cp_stack_{action} '{stack}' rg {"main.bicep /dev/null none" if action == "up" else ""}
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"OPERATIONS": operations},
        timeout=10,
    )
    assert result.returncode == 1
    assert "SkuNotAvailable" in result.stderr
    assert "Failure for <id>" in result.stderr
    assert GUID not in result.stderr
    line = next(line for line in result.stderr.splitlines() if "SkuNotAvailable" in line)
    assert len(line.split("|")[-2].strip()) <= 240


def test_no_wait_delete_reports_failure_with_unchanged_deployment_id(tmp_path: Path) -> None:
    reads = tmp_path / "reads"
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Succeeded
      elif [[ " $* " == *" --query deploymentId "* ]]; then echo deploy
      else
        n=0; [ ! -f '{reads}' ] || n=$(<'{reads}')
        n=$((n + 1)); echo "$n" >'{reads}'
        if (( n == 1 )); then state=Succeeded; else state=Failed; fi
        printf '{{"provisioningState":"%s","deploymentId":"deploy"}}\\n' "$state"
      fi ;;
    "stack group delete") : ;;
  esac
}}
CP_STACK_NO_WAIT=true CP_STALL_SECONDS=10 CP_WAIT_INTERVAL=1 cp_stack_down cp-platform rg
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=5
    )
    assert result.returncode == 1
    assert "ended in state failed" in result.stderr
    assert int(reads.read_text(encoding="utf-8")) == 2


def test_stack_settle_resets_previous_state() -> None:
    script = f"""
source '{LIBRARY}'
CP_STACK_SETTLED_STATE=failed
az() {{ echo Succeeded; }}
cp_stack_settle cp-platform rg
printf 'state=%s\\n' "$CP_STACK_SETTLED_STATE"
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=5
    )
    assert result.returncode == 0
    assert result.stdout == "state=\n"


def test_no_wait_stack_up_waits_for_new_deployment(tmp_path: Path) -> None:
    reads = tmp_path / "reads"
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Succeeded
      elif [[ " $* " == *" --query tags.generation "* ]]; then echo g123abc
      elif [[ " $* " == *" --query deploymentId "* ]]; then echo old-deploy
      else
        n=0; [ ! -f '{reads}' ] || n=$(<'{reads}')
        n=$((n + 1)); echo "$n" >'{reads}'
        if (( n == 1 )); then id=old-deploy; else id=new-deploy; fi
        printf '{{"provisioningState":"Succeeded","deploymentId":"%s"}}\\n' "$id"
      fi ;;
    "stack group create") : ;;
  esac
}}
CP_STACK_NO_WAIT=true CP_STALL_SECONDS=3 CP_WAIT_INTERVAL=1 \
  cp_stack_up cp-platform rg main.bicep /dev/null DenyDelete
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert int(reads.read_text(encoding="utf-8")) >= 2


def test_no_wait_stale_terminal_state_stalls() -> None:
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Succeeded
      elif [[ " $* " == *" --query tags.generation "* ]]; then echo g123abc
      elif [[ " $* " == *" --query deploymentId "* ]]; then echo old-deploy
      else echo '{{"provisioningState":"Succeeded","deploymentId":"old-deploy"}}'
      fi ;;
    "stack group create") : ;;
  esac
}}
CP_STACK_NO_WAIT=true CP_STALL_SECONDS=1 CP_WAIT_INTERVAL=1 \
  cp_stack_up cp-platform rg main.bicep /dev/null DenyDelete
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=10
    )
    assert result.returncode == 4
    assert "stalled" in result.stderr


def test_fidelity_stack_up_continues_when_failure_report_fails(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    script = f"""
source '{LIBRARY}'
cp_generation() {{ echo g123abc; }}
cp_stack_state() {{
  if [ "${{CP_STACK_SETTLED_STATE:-}}" = failed ]; then echo failed; else echo running; fi
}}
cp_stack_settle() {{ CP_STACK_SETTLED_STATE=failed; return 0; }}
cp_report_stack_failure() {{ return 1; }}
az() {{ printf '%s\\n' "$*" >>'{calls}'; }}
CP_STACK_RESUME_ACTIVE=true cp_stack_up cp-platform rg main.bicep /dev/null DenyDelete
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=5
    )
    assert result.returncode == 0, result.stderr
    assert "Could not report the failed operation for deployment stack cp-platform" in result.stderr
    assert "stack group create" in calls.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "state",
    [
        "Initializing",
        "Validating",
        "Waiting",
        "Deploying",
        "Creating",
        "Deleting",
        "Running",
        "Accepted",
        "InProgress",
    ],
)
@pytest.mark.parametrize("operation_active", [False, True])
def test_non_terminal_stack_state_waits_and_only_active_operation_counts(
    state: str, operation_active: bool
) -> None:
    operations = '[{"properties":{"provisioningState":"Running"}}]' if operation_active else "[]"
    script = f"""
source '{LIBRARY}'
az() {{
  if [[ "$1 $2 $3" == "stack group show" ]]; then
    printf '{{"provisioningState":"%s","deploymentId":"deploy"}}\\n' "$STATE"
  elif [[ "$1 $2 $3 $4" == "deployment operation group list" ]]; then
    echo "$OPERATIONS"
  fi
}}
CP_WAIT_ACTIVE=false
cp_stack_settle_probe cp-platform rg || status=$?
[[ "${{status:-0}}" == 1 && "$CP_WAIT_ACTIVE" == "$EXPECTED_ACTIVE" ]]
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {
            "STATE": state.swapcase(),
            "OPERATIONS": operations,
            "EXPECTED_ACTIVE": str(operation_active).lower(),
        },
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_stack_running_operation_refreshes_stall_window(tmp_path: Path) -> None:
    reads = tmp_path / "reads"
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Deploying
      else
        n=0; [ ! -f '{reads}' ] || n=$(<'{reads}')
        n=$((n + 1)); echo "$n" >'{reads}'
        if (( n <= 3 )); then state=Deploying; else state=Succeeded; fi
        printf '{{"provisioningState":"%s","deploymentId":"deploy"}}\\n' "$state"
      fi ;;
    "deployment operation group") echo '[{{"properties":{{"provisioningState":"Running"}}}}]' ;;
  esac
}}
CP_STALL_SECONDS=1 CP_WAIT_INTERVAL=1 cp_stack_settle cp-platform rg
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, check=False, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr
    assert int(reads.read_text(encoding="utf-8")) >= 4


def test_stack_settle_stall_names_stack_and_state(tmp_path: Path) -> None:
    script = f"""
source '{LIBRARY}'
az() {{
  case "$1 $2 $3" in
    "stack group show")
      if [[ " $* " == *" --query provisioningState "* ]]; then echo Deploying
      elif [[ " $* " == *" -o json "* ]]; then
        echo '{{"properties":{{"provisioningState":"Deploying","deploymentId":"deploy"}}}}'
      fi
      ;;
    "deployment operation group") echo '[]' ;;
  esac
}}
CP_STALL_SECONDS=1 CP_WAIT_INTERVAL=1 cp_stack_settle cp-platform rg
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CP_PROGRESS_SECONDS": "30"},
        timeout=10,
    )
    assert result.returncode == 4
    assert "deployment stack cp-platform in state deploying: stalled" in result.stderr


def test_stack_down_fails_when_resource_group_is_missing() -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; az() {{ "
            "echo 'ERROR: (ResourceGroupNotFound) missing'; return 1; }; "
            "cp_stack_down cp-platform rg",
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 1
    assert "Resource group rg was not found." in result.stderr


def test_cloud_down_missing_resource_group_reports_failed_result(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_STACK_ERROR"] = "ERROR: (ResourceGroupNotFound) missing"
    result = run_azure("cloud-zone-down", env)
    assert result.returncode == 1
    assert "Resource group rg-test was not found." in result.stdout
    assert [line for line in result.stdout.splitlines() if line.startswith("RESULT ")] == [
        "RESULT command=cloud-zone-down status=failed exit=1"
    ]


@pytest.mark.parametrize(
    ("run_id", "valid"),
    [
        ("r1a2b3c", True),
        ("r1a2b3", False),
        ("R1A2B3C", False),
        ("r1a2b3c;x", False),
    ],
)
def test_run_id_validation(run_id: str, valid: bool) -> None:
    result = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; cp_run_id_ok \"$1\"", "bash", run_id],
        check=False,
    )
    assert (result.returncode == 0) is valid


def test_stack_up_passes_deny_mode_and_excluded_actions(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log_path = fake_az
    params = tmp_path / "parameters.json"
    params.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_init; cp_stack_up cp-platform rg main.bicep '{params}' "
            "DenyDelete Microsoft.Network/virtualNetworks/write "
            "Microsoft.Network/networkSecurityGroups/write -- --parameters region=west",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env | {"AZ_STACK_GENERATION": ""},
    )
    assert result.returncode == 0, result.stderr
    args = log_path.read_text(encoding="utf-8").splitlines()
    assert "--action-on-unmanage" in args
    assert "deleteAll" in args
    assert "--deny-settings-mode" in args
    assert "DenyDelete" in args
    excluded = args[args.index("--deny-settings-excluded-actions") + 1].split(" ")
    assert excluded == [
        "Microsoft.Network/virtualNetworks/write",
        "Microsoft.Network/networkSecurityGroups/write",
    ]
    assert args[args.index("--output", args.index("create")) + 1] == "none"
    assert "layer=platform" in args


def _sign_in_fakes(tmp_path: Path) -> dict[str, str]:
    calls = tmp_path / "calls.txt"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf 'az %s\\n' "$*" >> "$CALLS"
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = os.environ | {
        "CALLS": str(calls),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CP_SIGN_IN_RENEW_SECONDS": "2",
    }
    return env


def test_reauth_hook_runs_only_after_sign_in_interval(tmp_path: Path) -> None:
    env = _sign_in_fakes(tmp_path) | {
        "CP_REAUTH_COMMAND": 'printf "renew\\n" >>"$CALLS"; test -n "$CP_SIGN_IN_AT"',
        "CP_SIGN_IN_RENEW_SECONDS": "2",
    }
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_command_start test; az account show; "
            "CP_SIGN_IN_AT=$(($(date +%s) - 10)); export CP_SIGN_IN_AT; "
            "az account show; az account show",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines()
    assert calls == ["az account show", "renew", "az account show", "az account show"]


def test_reauth_at_interval_preserves_sign_in_time_in_child(tmp_path: Path) -> None:
    env = _sign_in_fakes(tmp_path) | {
        "CP_REAUTH_COMMAND": 'printf "renew %s\\n" "$CP_SIGN_IN_AT" >>"$CALLS"',
    }
    date = tmp_path / "date"
    date.write_text("#!/bin/sh\nprintf '100\\n'\n", encoding="utf-8")
    date.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_command_start test; "
            "CP_SIGN_IN_AT=98; export CP_SIGN_IN_AT; "
            f"bash -c 'source \"{LIBRARY}\"; cp_keep_signed_in'",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "calls.txt").read_text(encoding="utf-8") == "renew 100\n"


def test_failed_reauth_hook_is_masked_and_does_not_stop_azure_call(tmp_path: Path) -> None:
    env = _sign_in_fakes(tmp_path) | {
        "CP_REAUTH_COMMAND": (
            "printf 'ERROR: secret abcdefghijklmnopqrstuvwxyz0123456789"
            "ABCDEFGHIJKLMN\\n' >&2; exit 7"
        ),
        "CP_SIGN_IN_RENEW_SECONDS": "2",
    }
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_command_start test; "
            "CP_SIGN_IN_AT=$(($(date +%s) - 10)); export CP_SIGN_IN_AT; az account show",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr
    assert "Azure sign-in renewal failed (exit 7)." in result.stderr
    assert result.stderr.splitlines() == [
        "Azure sign-in renewal failed (exit 7).",
        "ERROR: secret <redacted>",
    ]
    assert "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHIJKLMN" not in result.stderr
    assert result.stderr.count("Azure sign-in renewal failed") == 1
    assert (tmp_path / "calls.txt").read_text(encoding="utf-8").splitlines() == ["az account show"]


def test_azure_call_has_its_own_timeout(tmp_path: Path) -> None:
    env = _sign_in_fakes(tmp_path) | {"CP_AZ_CALL_TIMEOUT": "1"}
    az = Path(env["PATH"].split(":")[0]) / "az"
    az.write_text("#!/usr/bin/env bash\nsleep 10\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", f"source '{LIBRARY}'; az account show"],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=5,
    )
    assert result.returncode == 124


def test_azure_call_succeeds_without_timeout_command(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text("#!/bin/sh\nprintf 'called\\n' >>\"$AZ_LOG\"\n", encoding="utf-8")
    az.chmod(0o755)
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            f"source '{LIBRARY}'; az account show",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"PATH": str(tmp_path), "AZ_LOG": str(tmp_path / "calls")},
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8") == "called\n"


@pytest.mark.parametrize(("exit_code", "expected"), [(1, 75), (0, 0)])
def test_unbounded_azure_call_reports_expired_maximum(
    tmp_path: Path, exit_code: int, expected: int
) -> None:
    az = tmp_path / "az"
    az.write_text(f'#!/bin/sh\n: > "$AZ_FINISHED"\nexit {exit_code}\n', encoding="utf-8")
    az.chmod(0o755)
    date = tmp_path / "date"
    date.write_text(
        '#!/bin/sh\nif [ -e "$AZ_FINISHED" ]; then echo 102; else echo 100; fi\n',
        encoding="utf-8",
    )
    date.chmod(0o755)
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            f"source '{LIBRARY}'; CP_MAX_END_EPOCH=101; az account show",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"PATH": str(tmp_path), "AZ_FINISHED": str(tmp_path / "finished")},
        timeout=5,
    )
    assert (tmp_path / "finished").exists()
    assert result.returncode == expected
    assert result.stderr == ("az: maximum run time reached\n" if expected == 75 else "")


def test_azure_ops_commands_do_not_reference_github_credentials() -> None:
    paths = [ROOT / "deploy.sh", *(ROOT / "scripts" / "azure-ops.d").rglob("*")]
    for path in paths:
        if path.is_file() and "__pycache__" not in path.parts:
            contents = path.read_text(encoding="utf-8")
            for forbidden in ("ACTIONS_ID_TOKEN_REQUEST", "GITHUB_TOKEN", "gh auth"):
                assert forbidden not in contents, f"{forbidden} in {path}"


def test_maximum_runtime_result_is_resumable_before_azure_call(tmp_path: Path) -> None:
    az = tmp_path / "az"
    az.write_text(
        '#!/bin/sh\ntouch "$AZ_CALLED"\nsleep 30\n',
        encoding="utf-8",
    )
    az.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"source '{LIBRARY}'; cp_command_start test-command 'test-command arg'; "
            "az account show",
        ],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "AZ_CALLED": str(tmp_path / "az-called"),
            "CP_MAX_MINUTES": "0",
        },
        timeout=5,
    )
    assert result.returncode == 75
    assert result.stdout.splitlines() == [
        'RESULT command=test-command status=incomplete exit=75 resume="test-command arg"'
    ]
    assert not (tmp_path / "az-called").exists()
