"""Tests for the image digest command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
INDEX = "sha256:" + "1" * 64
AMD64 = "sha256:" + "2" * 64
ARM64 = "sha256:" + "3" * 64
ATTESTATION = "sha256:" + "4" * 64


def _environment(tmp_path: Path) -> dict[str, str]:
    docker = tmp_path / "docker"
    docker.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$@" >> "{tmp_path}/docker-arguments.txt"
cat <<'JSON'
{{"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
 "digest": "{INDEX}", "manifests": [
  {{"digest": "{AMD64}", "platform": {{"os": "linux", "architecture": "amd64"}}}},
  {{"digest": "{ARM64}", "platform": {{"os": "linux", "architecture": "arm64", "variant": "v8"}}}},
  {{"digest": "{ATTESTATION}", "platform": {{"os": "unknown", "architecture": "unknown"}}}}]}}
JSON
""",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    return {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}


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


def test_prints_index_and_platform_digests(tmp_path: Path) -> None:
    result = _run(
        "./deploy.sh image-digests docker.io/example/image:v1.2.3", _environment(tmp_path)
    )
    assert result.returncode == 0, result.stdout
    assert f"| docker.io/example/image:v1.2.3 | index | {INDEX} |" in result.stdout
    assert f"| docker.io/example/image:v1.2.3 | linux/amd64 | {AMD64} |" in result.stdout
    assert f"| docker.io/example/image:v1.2.3 | linux/arm64/v8 | {ARM64} |" in result.stdout
    assert ATTESTATION not in result.stdout
    arguments = (tmp_path / "docker-arguments.txt").read_text(encoding="utf-8").split()
    assert arguments[:3] == ["buildx", "imagetools", "inspect"]


@pytest.mark.parametrize(
    "reference",
    ["example/image", "docker.io/example/image", "docker.io/example/image@sha256:abc", "$(id)"],
)
def test_refuses_references_without_registry_and_tag(tmp_path: Path, reference: str) -> None:
    result = _run(f"./deploy.sh image-digests {reference}", _environment(tmp_path))
    assert result.returncode != 0
    assert "Invalid image reference" in result.stdout
    assert not (tmp_path / "docker-arguments.txt").exists()
