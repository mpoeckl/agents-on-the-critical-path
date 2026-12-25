"""Tests for the read-only subscription setup command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GUID = "11111111-2222-4333-8444-555555555555"


@pytest.fixture
def environment(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    scripts = tmp_path / "scripts"
    commands = scripts / "azure-ops.d"
    commands.mkdir(parents=True)
    shutil.copy(ROOT / "scripts/azure-ops.sh", scripts)
    for name in ("setup-check.sh", "lib.sh"):
        shutil.copy(ROOT / "scripts/azure-ops.d" / name, commands)
    (scripts / "bootstrap-test-subscription.sh").write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$@" > "$ARGUMENT_LOG"
printf '| Provisioned item | Status |\\n| identity | %s |\\n' "$TEST_GUID"
printf '| Capability | Needed | Available | Result |\\n| quota | 1 | 0 | gap |\\n'
exit "$CHECK_STATUS"
""",
        encoding="utf-8",
    )
    gh = tmp_path / "gh"
    gh.write_text('#!/usr/bin/env bash\necho called >> "$GH_LOG"\nexit 1\n', encoding="utf-8")
    gh.chmod(0o755)
    env = os.environ | {
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "AZURE_SUBSCRIPTION_ID": "subscription-id",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "ARGUMENT_LOG": str(tmp_path / "arguments"),
        "GH_LOG": str(tmp_path / "gh-log"),
        "TEST_GUID": GUID,
    }
    return scripts / "azure-ops.sh", env


def run_command(
    dispatcher: Path, env: dict[str, str], command: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(dispatcher), command], env=env, text=True, capture_output=True, check=False
    )


@pytest.mark.parametrize(("status", "result"), [(0, "complete"), (1, "gaps")])
def test_setup_check_reports_sanitised_tables(
    environment: tuple[Path, dict[str, str]], status: int, result: str
) -> None:
    dispatcher, env = environment
    env["CHECK_STATUS"] = str(status)
    response = run_command(dispatcher, env, "/azure setup-check")
    assert response.returncode == 0, response.stdout + response.stderr
    assert response.stdout.splitlines()[-2:] == [
        f"Result: {result}",
        "RESULT command=setup-check status=ok exit=0",
    ]
    assert "| Provisioned item | Status |" in response.stdout
    assert "| Capability | Needed | Available | Result |" in response.stdout
    assert GUID not in response.stdout
    assert "<id>" in response.stdout
    assert Path(env["ARGUMENT_LOG"]).read_text(encoding="utf-8").splitlines() == [
        "--subscription",
        "subscription-id",
        "--resource-group",
        "rg-test",
        "--location",
        "swedencentral",
        "--check",
        "--skip-github",
    ]
    assert not Path(env["GH_LOG"]).exists()


def test_setup_check_rejects_arguments(environment: tuple[Path, dict[str, str]]) -> None:
    dispatcher, env = environment
    response = run_command(dispatcher, env, "/azure setup-check unexpected")
    assert response.returncode != 0
    assert not Path(env["ARGUMENT_LOG"]).exists()


@pytest.mark.parametrize("status", [2, 124, 126, 127])
def test_setup_check_fails_when_script_cannot_run(
    environment: tuple[Path, dict[str, str]], status: int
) -> None:
    dispatcher, env = environment
    env["CHECK_STATUS"] = str(status)
    response = run_command(dispatcher, env, "/azure setup-check")
    assert response.returncode != 0
    assert "could not run to completion" in response.stdout
    assert all(not line.startswith("Result:") for line in response.stdout.splitlines())


def test_setup_check_requires_environment(environment: tuple[Path, dict[str, str]]) -> None:
    dispatcher, env = environment
    del env["AZURE_SUBSCRIPTION_ID"]
    response = run_command(dispatcher, env, "/azure setup-check")
    assert response.returncode != 0
    assert not Path(env["ARGUMENT_LOG"]).exists()
