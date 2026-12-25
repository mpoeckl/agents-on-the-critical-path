"""Tests for the virtual machine image version command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"


def _image(sku: str, version: str, offer: str = "ubuntu-24_04-lts") -> dict[str, str]:
    return {"publisher": "Canonical", "offer": offer, "sku": sku, "version": version}


IMAGES = [
    _image("server", "24.04.202409030"),
    _image("server", "24.04.202411150"),
    _image("server", "24.04.202601120"),
    _image("server-gen1", "24.04.209912310"),
    _image("server", "24.04.209912300", offer="ubuntu-24_04-lts-daily"),
]


def _environment(tmp_path: Path) -> dict[str, str]:
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
printf '%s\\n' "$AZ_IMAGES"
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return {
        **os.environ,
        "AZ_IMAGES": json.dumps(IMAGES),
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


def test_lists_newest_versions_of_exact_image(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh vm-image-versions Canonical ubuntu-24_04-lts server", env)
    assert result.returncode == 0, result.stdout
    lines = [line for line in result.stdout.splitlines() if "| Canonical |" in line]
    assert [line.split("|")[4].strip() for line in lines] == [
        "24.04.202601120",
        "24.04.202411150",
        "24.04.202409030",
    ]
    assert "209912" not in result.stdout
    arguments = (tmp_path / "az-arguments.txt").read_text(encoding="utf-8")
    assert "--location swedencentral" in arguments
    assert "--all" in arguments


def test_reports_unknown_image(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh vm-image-versions Canonical unknown-offer server", env)
    assert result.returncode == 0, result.stdout
    assert "not found" in result.stdout


def test_refuses_invalid_name_part(tmp_path: Path) -> None:
    env = _environment(tmp_path)
    result = _run("./deploy.sh vm-image-versions Canonical 'ubuntu;id' server", env)
    assert result.returncode != 0
    assert not (tmp_path / "az-arguments.txt").exists()
