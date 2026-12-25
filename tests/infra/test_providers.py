"""Tests for the resource provider command of the Azure operations dispatcher."""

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
BOOTSTRAP = ROOT / "scripts/bootstrap-test-subscription.sh"


def _required() -> list[str]:
    text = BOOTSTRAP.read_text(encoding="utf-8")
    match = re.search(r"for ns in (.*?); do", text, re.S)
    assert match
    return re.findall(r"Microsoft\.[A-Za-z]+", match.group(1))


def _environment(tmp_path: Path, states: list[dict[str, str]]) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
printf '%s\\n' "$AZ_PROVIDERS"
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_PROVIDERS": json.dumps(states),
        "AZ_LOG": str(tmp_path / "az-arguments.txt"),
        "AZURE_LOCATION": "swedencentral",
        "AZURE_RESOURCE_GROUP": "rg-test",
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
    )


def test_bootstrap_registers_the_providers_of_api_management_and_sql_vms() -> None:
    required = _required()
    assert len(required) == len(set(required))
    assert "Microsoft.Web" in required
    assert "Microsoft.SqlVirtualMachine" in required


def test_lists_the_state_of_every_required_provider(tmp_path: Path) -> None:
    required = _required()
    states = [
        {"namespace": name.lower() if index == 0 else name, "state": "Registered"}
        for index, name in enumerate(required)
        if name not in {"Microsoft.Web", "Microsoft.SqlVirtualMachine"}
    ]
    states.append({"namespace": "Microsoft.Web", "state": "NotRegistered"})
    states.append({"namespace": "Microsoft.Unrelated", "state": "Registered"})
    env = _environment(tmp_path, states)
    result = _run("./deploy.sh providers", env)
    assert result.returncode == 0, result.stdout
    rows = {
        line.split("|")[1].strip(): line.split("|")[2].strip()
        for line in result.stdout.splitlines()
        if line.startswith("| Microsoft.")
    }
    assert list(rows) == required
    assert rows["Microsoft.Web"] == "NotRegistered"
    assert rows["Microsoft.SqlVirtualMachine"] == "NotFound"
    assert rows[required[0]] == "Registered"
    assert "Microsoft.Unrelated" not in result.stdout
    arguments = (tmp_path / "az-arguments.txt").read_text(encoding="utf-8")
    assert arguments.startswith("provider list")


def test_refuses_arguments(tmp_path: Path) -> None:
    env = _environment(tmp_path, [])
    result = _run("./deploy.sh providers Microsoft.Web", env)
    assert result.returncode != 0
    assert not (tmp_path / "az-arguments.txt").exists()
