# ruff: noqa: S603, S607

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DISPATCHER = ROOT / "scripts/azure-ops.sh"
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
GUID = "12345678-9ABC-4def-8123-456789abcdef"


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log_path = tmp_path / "az-arguments.txt"
    az_path = tmp_path / "az"
    az_path.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$AZ_LOG"
case "$1 $2 $3" in
  "stack group show")
    if [[ " $* " == *"tags.generation"* ]]; then
      printf '%s\\n' "${AZ_STACK_GENERATION:-}"
    elif [[ " $* " == *"provisioningState"* ]]; then
      printf '%s\\n' "${AZ_STACK_STATE:-Succeeded}"
    else
      printf '{}\\n'
    fi
    ;;
  "stack group list") printf '%s\\n' "${AZ_STACKS:-[]}" ;;
  group\\ list\\ *) printf '%s\\n' "${AZ_GROUPS:-[]}" ;;
  "connectedk8s list") printf '%s\\n' "${AZ_CLUSTERS:-[]}" ;;
  "vm list -d") printf '%s\\n' "${AZ_VMS:-[]}" ;;
  "apim list") printf '%s\\n' "${AZ_APIM:-[]}" ;;
  "network application-gateway list") printf '%s\\n' "${AZ_GATEWAYS:-[]}" ;;
  resource\\ list\\ *) printf '%s\\n' "${AZ_RESOURCES:-[]}" ;;
  "keyvault list-deleted") printf '%s\\n' "${AZ_DELETED_KV:-[]}" ;;
  "cognitiveservices account list-deleted") printf '%s\\n' "${AZ_DELETED_AI:-[]}" ;;
  "apim deletedservice list") printf '%s\\n' "${AZ_DELETED_APIM:-[]}" ;;
  *) printf '{}\\n' ;;
esac
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log_path),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, log_path


def run_azure(command: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DISPATCHER), command],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_help_lists_command_file_usage(fake_az: tuple[dict[str, str], Path]) -> None:
    output = run_azure("/azure help", fake_az[0]).stdout
    assert "Deployment, test and removal" in output
    assert "`/azure status`" in output


@pytest.mark.parametrize("word", ["missing", "bad/name", "..", "unknown-command"])
def test_dispatcher_refuses_unknown_and_invalid_words(
    fake_az: tuple[dict[str, str], Path], word: str
) -> None:
    result = run_azure(f"/azure {word}", fake_az[0])
    assert result.returncode == 1
    assert "Unknown command" in result.stdout


def test_status_outputs_tables_without_identifiers(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    env["AZ_RESOURCES"] = (
        '[{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/a",'
        '"name":"id-critical-path-github","type":"Microsoft.ManagedIdentity/userAssignedIdentities"},'
        '{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/b",'
        '"name":"id-critical-path-github/github-main",'
        '"type":"Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials"},'
        '{"id":"/subscriptions/' + GUID + '/resourceGroups/rg-test/providers/example/c",'
        '"name":"' + GUID + '","type":"Example/unmanaged"}]'
    )
    result = run_azure("/azure status", env)
    assert result.returncode == 0, result.stdout
    assert "## Deployment stacks" in result.stdout
    assert "## Site runs" in result.stdout
    assert "| none |" in result.stdout
    assert "pipeline identity (not managed by a stack)" in result.stdout
    assert "<id>" in result.stdout
    assert GUID.lower() not in result.stdout.lower()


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
            f"source '{LIBRARY}'; cp_init; cp_stack_up stack rg main.bicep '{params}' "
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
    assert "--deny-settings-excluded-actions" in args
    assert "Microsoft.Network/virtualNetworks/write" in args
    assert "Microsoft.Network/networkSecurityGroups/write" in args
