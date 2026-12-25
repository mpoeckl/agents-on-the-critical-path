"""Tests for the file digest command of the Azure operations dispatcher."""

# ruff: noqa: S603, S607

from __future__ import annotations

import hashlib
import os
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND_DIRECTORY = ROOT / "scripts/azure-ops.d"
CONTENT = b"release file\n"


def _environment(tmp_path: Path, *, fail: bool = False) -> dict[str, str]:
    curl = tmp_path / "curl"
    failure = "exit 22" if fail else ""
    curl.write_text(
        f"""#!/usr/bin/env bash
printf '%s\\n' "$@" >> "{tmp_path}/curl-arguments.txt"
{failure}
while [ "$#" -gt 0 ]; do
  if [ "$1" = "--output" ]; then
    printf 'release file\\n' > "$2"
  fi
  shift
done
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    return {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RUNNER_TEMP": str(tmp_path)}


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


def test_prints_size_and_digest(tmp_path: Path) -> None:
    url = "https://github.com/example/project/releases/download/v1.0.0%2Bbuild1/tool"
    result = _run(f"./deploy.sh file-digests {url}", _environment(tmp_path))
    assert result.returncode == 0, result.stdout
    digest = hashlib.sha256(CONTENT).hexdigest()
    assert f"| {url} | {len(CONTENT)} | sha256:{digest} |" in result.stdout
    arguments = (tmp_path / "curl-arguments.txt").read_text(encoding="utf-8").splitlines()
    assert "=https" in arguments
    assert not list(tmp_path.glob("file-digests.*"))


def test_failed_download_is_reported(tmp_path: Path) -> None:
    url = "https://get.helm.sh/helm-v0.0.0-linux-amd64.tar.gz"
    result = _run(f"./deploy.sh file-digests {url}", _environment(tmp_path, fail=True))
    assert result.returncode == 0, result.stdout
    assert f"| {url} | failed | none |" in result.stdout


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/example/file",
        "https://example.com/file",
        "https://github.com/example/file?token=abc",
        "$(id)",
    ],
)
def test_refuses_other_urls(tmp_path: Path, url: str) -> None:
    result = _run(f"./deploy.sh file-digests {url}", _environment(tmp_path))
    assert result.returncode != 0
    assert "file-digests" not in "".join(path.name for path in tmp_path.iterdir())
    assert not (tmp_path / "curl-arguments.txt").exists()
