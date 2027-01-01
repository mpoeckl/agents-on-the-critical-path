"""Tests for the resource provider command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
PROVIDERS = COMMAND_DIRECTORY / "_providers.sh"


def _names(classification: str, layer: str) -> list[str]:
    return subprocess.check_output(
        [
            "bash",
            "-c",
            'source "$1"; cp_provider_names "$2" "$3"',
            "bash",
            str(PROVIDERS),
            classification,
            layer,
        ],
        text=True,
    ).splitlines()


def _required() -> list[str]:
    return _names("required", "all")


@pytest.mark.parametrize(
    ("layer", "template"),
    [
        ("platform", "infra/platform/main.bicep"),
        ("cloud-zone", "infra/cloud-zone/main.bicep"),
        ("site", "infra/sites/cloud/main.bicep"),
        ("tier-b", "infra/sites/azure-local/main.bicep"),
        ("tier-b", "infra/tier-b/main.bicep"),
        ("tier-b", "infra/tier-b/site.bicep"),
    ],
)
def test_compiled_template_namespaces_are_classified(layer: str, template: str) -> None:
    compiled = json.loads(
        subprocess.check_output(
            [require_tool("bicep"), "build", "--stdout", str(ROOT / template)], text=True
        )
    )
    namespaces: set[str] = set()

    def visit(value: object) -> None:
        if isinstance(value, dict):
            resource_type = value.get("type")
            if (
                isinstance(resource_type, str)
                and isinstance(value.get("apiVersion"), str)
                and resource_type.lower().startswith("microsoft.")
            ):
                namespaces.add(resource_type.split("/", 1)[0].lower())
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(compiled)
    required = {name.lower() for name in _names("required", layer)}
    optional = {name.lower() for name in _names("optional", layer)}
    assert not required & optional
    assert namespaces <= required | optional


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
