"""Tests for offline infrastructure check orchestration."""

# ruff: noqa: S603, S607

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def environment(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for path in (ROOT / "scripts").glob("*.sh"):
        (scripts / path.name).touch()
    (scripts / "new script.sh").touch()
    shutil.copy(ROOT / "scripts/check-infra.sh", scripts)
    (scripts / "build").mkdir()
    (scripts / "build/nested.sh").touch()
    (tmp_path / "infra").mkdir()
    (tmp_path / "infra/main.bicep").touch()
    (tmp_path / "infra/module.bicep").touch()
    (tmp_path / "infra/test.bicepparam").touch()
    (tmp_path / "deploy").mkdir()
    tools = tmp_path / ".tools/bin"
    tools.mkdir(parents=True)
    stubs = {
        "bicep": """#!/usr/bin/env bash
if [ "$1" = "${WARNING_COMMAND:-}" ]; then
  printf '%s(1,2) : Warning TEST: example\\n' "$2" >&"${WARNING_STREAM:-2}"
fi
printf '%s %s\\n' "$1" "$2" >> "$BICEP_ARGUMENTS"
if [ "$1" = "${FAIL_COMMAND:-}" ]; then exit 42; fi
""",
        "uvx": """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$SHELLCHECK_ARGUMENTS"
""",
        "uv": "#!/usr/bin/env bash\nexit 0\n",
    }
    for name, content in stubs.items():
        path = tools / name
        path.write_text(content, encoding="utf-8")
        path.chmod(0o755)
    env = os.environ | {
        "SHELLCHECK_ARGUMENTS": str(tmp_path / "shellcheck-arguments"),
        "BICEP_ARGUMENTS": str(tmp_path / "bicep-arguments"),
    }
    return scripts / "check-infra.sh", env


def run_check(environment: tuple[Path, dict[str, str]]) -> subprocess.CompletedProcess[str]:
    script, env = environment
    return subprocess.run(
        ["bash", str(script)], env=env, text=True, capture_output=True, check=False
    )


@pytest.mark.parametrize(
    ("command", "file"),
    [("build", "main.bicep"), ("lint", "main.bicep"), ("build-params", "test.bicepparam")],
)
@pytest.mark.parametrize("stream", ["1", "2"])
def test_bicep_warning_fails_with_location(
    environment: tuple[Path, dict[str, str]], command: str, file: str, stream: str
) -> None:
    environment[1].update(WARNING_COMMAND=command, WARNING_STREAM=stream)
    result = run_check(environment)
    assert result.returncode != 0
    assert f"infra/{file}(1,2) : Warning TEST: example" in result.stderr
    assert "failed: Bicep build and lint" in result.stdout


def test_bicep_without_warnings_passes(environment: tuple[Path, dict[str, str]]) -> None:
    result = run_check(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "passed: Bicep build and lint" in result.stdout
    arguments = Path(environment[1]["BICEP_ARGUMENTS"]).read_text()
    assert "build infra/module.bicep" in arguments
    assert "lint infra/module.bicep" in arguments


@pytest.mark.parametrize("command", ["build", "lint", "build-params"])
def test_bicep_failure_without_warnings_fails(
    environment: tuple[Path, dict[str, str]], command: str
) -> None:
    environment[1]["FAIL_COMMAND"] = command
    result = run_check(environment)
    assert result.returncode != 0
    assert "failed: Bicep build and lint" in result.stdout
    assert f"Bicep {command}:" in result.stderr


def test_shellcheck_includes_every_top_level_script(
    environment: tuple[Path, dict[str, str]],
) -> None:
    result = run_check(environment)
    assert result.returncode == 0, result.stdout + result.stderr
    arguments = (
        Path(environment[1]["SHELLCHECK_ARGUMENTS"]).read_text(encoding="utf-8").splitlines()
    )
    expected = {f"scripts/{path.name}" for path in (ROOT / "scripts").glob("*.sh")}
    assert expected | {"scripts/new script.sh", "scripts/build/nested.sh"} <= set(arguments)
    assert "--severity=warning" in arguments
