# ruff: noqa: S603, S607

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMANDS = ROOT / "scripts/azure-ops.d"
CHECKS = (
    "tier-a-e2e.sh",
    "incident-drill.sh",
    "link-loss-check.sh",
    "telemetry-canary-check.sh",
)


@pytest.mark.parametrize("command", CHECKS)
def test_check_role_assignments_are_identified_and_not_replayed(command: str) -> None:
    source = (COMMANDS / command).read_text(encoding="utf-8")
    creates = re.findall(r"\baz\s+role\s+assignment\s+create\b[^\n]*", source.replace("\\\n", " "))
    assert creates
    assert all('--description "cp-run=${CP_RUN_ID}/${RUN_ID}"' in create for create in creates)
    assert "CP_AZ_RETRY_NO_REPLAY=true" in source
    assert "export CP_AZ_RETRY=true" in source or re.search(
        r'export CP_AZ_RETRY="\$\{CP_AZ_RETRY:-true\}"', source
    )
    assert "cp_enable_az_retries" in source


@pytest.mark.parametrize("command", CHECKS)
def test_check_run_commands_use_the_remaining_budget(command: str) -> None:
    source = (COMMANDS / command).read_text(encoding="utf-8")
    assert 'remaining="$(cp_remaining)"' in source
    assert "CP_VM_RUN_COMMAND_TIMEOUT_SECONDS=" in source
    assert "cp_vm_run_command" in source


def _kill_switch_function(command: str) -> str:
    source = (COMMANDS / command).read_text(encoding="utf-8")
    match = re.search(r"check_site_kill_switch\(\) \{.*?\n\}", source, re.DOTALL)
    assert match is not None
    return match.group()


@pytest.mark.parametrize("command", CHECKS)
@pytest.mark.parametrize(
    ("access", "expected_status", "expected_message"),
    [
        ("Allow", 0, ""),
        ("Deny", 1, "./deploy.sh site-up r123abc"),
    ],
)
def test_check_detects_an_interrupted_kill_switch(
    command: str, access: str, expected_status: int, expected_message: str
) -> None:
    script = f"""
CP_NAME_PREFIX=cp
CP_RUN_ID=r123abc
RG_SITE=rg-site
az() {{ printf '%s\\n' "$FAKE_ACCESS"; }}
{_kill_switch_function(command)}
check_site_kill_switch
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"FAKE_ACCESS": access},
        timeout=10,
    )
    assert result.returncode == expected_status
    assert expected_message in result.stderr
