# ruff: noqa: S603, S607

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.infra.test_cloud_zone import ROOT

pytest_plugins = ("tests.infra.test_cloud_zone",)

COMMAND = ROOT / "scripts/azure-ops.d/site-isolation-check.sh"
RUN = "r123abc"


def _run(command: Path, env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    env["AZ_REMAINING_RESOURCES"] = env["AZ_SITE_RUN_RESOURCES"]
    return subprocess.run(
        ["bash", str(command), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


def test_site_isolation_check_starts_probe_and_reports_content_free_result(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Peering | Connected |" in result.stdout
    assert "| Targets | 4 |" in result.stdout
    assert "| Execution | Succeeded |" in result.stdout
    assert "10.44.0.4" not in result.stdout
    assert "sql-cp-test.database.windows.net" not in result.stdout
    commands = log.read_text(encoding="utf-8")
    assert "containerapp job start --name cp-site-probe" in commands
    assert "PROBE_TARGETS=10.44.0.4:22,10.44.0.4:443,10.44.0.4:6443,10.44.0.4:10250" in commands
    assert "PROBE_CONTROL=sql-cp-test.database.windows.net:1433" in commands
    assert "containerapp job show --name cp-site-probe" in commands
    assert (
        "--container-name site-probe --image registry.example.test/workflow-host:release"
        in commands
    )
    assert "network vnet peering list" in commands


@pytest.mark.parametrize(
    ("failure", "environment"),
    [
        ("target connected", {"AZ_EXECUTION_STATUS": "Failed"}),
        ("target refused", {"AZ_EXECUTION_STATUS": "Failed"}),
        ("target unreachable", {"AZ_EXECUTION_STATUS": "Failed"}),
        ("failed control", {"AZ_EXECUTION_STATUS": "Failed"}),
    ],
)
def test_site_isolation_check_fails_for_failed_probe_execution(
    fake_az: tuple[dict[str, str], Path],
    failure: str,
    environment: dict[str, str],
) -> None:
    env, _ = fake_az
    env.update(environment)
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 1
    assert "Execution" in result.stdout
    assert "Failed" in result.stdout
    assert failure not in result.stdout
    assert "10.44.0.4" not in result.stdout


def test_site_isolation_check_refuses_disconnected_peering(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_SITE_PEERING_STATE"] = "Disconnected"
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 1
    assert "peering is not connected" in result.stdout
    assert "containerapp job start" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("cloud_state", "site_state"),
    [("Failed", "Succeeded"), ("Succeeded", "Failed")],
)
def test_site_isolation_check_requires_successful_stacks(
    fake_az: tuple[dict[str, str], Path],
    cloud_state: str,
    site_state: str,
) -> None:
    env, log = fake_az
    env["AZ_CLOUD_STATE"] = cloud_state
    env["AZ_SITE_STATE"] = site_state
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 1
    assert "stack must have succeeded" in result.stdout
    assert "containerapp job start" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("arguments", [(), (RUN, "extra"), ("invalid",)])
def test_site_isolation_check_refuses_missing_or_wrong_arguments(
    fake_az: tuple[dict[str, str], Path], arguments: tuple[str, ...]
) -> None:
    env, log = fake_az
    result = _run(COMMAND, env, *arguments)
    assert result.returncode == 1
    assert "Usage: /azure site-isolation-check <run>" in result.stdout
    assert not log.exists() or "stack group show" not in log.read_text(encoding="utf-8")
