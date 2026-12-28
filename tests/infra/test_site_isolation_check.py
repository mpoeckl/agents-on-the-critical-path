# ruff: noqa: S603, S607

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.infra.test_cloud_zone import ROOT

pytest_plugins = ("tests.infra.test_cloud_zone",)

COMMAND = ROOT / "scripts/azure-ops.d/site-isolation-check.sh"
RUN = "r123abc"


def _run(command: Path, env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    env["AZ_REMAINING_RESOURCES"] = env["AZ_SITE_RUN_RESOURCES"]
    cloud_vnet_id = env.get(
        "AZ_CLOUD_VNET_ID",
        "/subscriptions/00000000-0000-0000-0000-000000000000"
        "/resourceGroups/rg-test/providers/Microsoft.Network/virtualNetworks/vnet-cp-cloud",
    )
    env["AZ_VNET_PEERINGS"] = json.dumps(
        [
            {
                "peeringState": env.get("AZ_SITE_PEERING_STATE", "Connected"),
                "remoteVirtualNetwork": {"id": cloud_vnet_id},
            }
        ]
    )
    return subprocess.run(
        ["bash", str(command), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


START_URL = (
    "https://management.azure.com/subscriptions/00000000-0000-0000-0000-000000000000"
    "/resourceGroups/rg-test/providers/Microsoft.App/jobs/cp-site-probe/start"
    "?api-version=2025-01-01"
)


def test_site_isolation_check_starts_probe_and_reports_content_free_result(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    capture = tmp_path / "job-start.json"
    env["AZ_JOB_START_CAPTURE"] = str(capture)
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Peering | Connected |" in result.stdout
    assert "| Targets | 4 |" in result.stdout
    assert "| Execution | Succeeded |" in result.stdout
    assert "10.44.0.4" not in result.stdout
    assert "sql-cp-test.database.windows.net" not in result.stdout
    commands = log.read_text(encoding="utf-8")
    assert "containerapp job show --name cp-site-probe" in commands
    assert f"rest --method post --url {START_URL}" in commands
    assert "containerapp job start" not in commands
    assert "10.44.0.4" not in commands
    assert "network vnet peering list" in commands
    # The execution keeps the job's command and resources; only the probe variables change.
    assert json.loads(capture.read_text(encoding="utf-8")) == {
        "containers": [
            {
                "name": "site-probe",
                "image": "registry.example.test/workflow-host:release",
                "command": ["python", "-m", "critical_path.security.reachability"],
                "resources": {"cpu": 0.25, "memory": "0.5Gi"},
                "env": [
                    {
                        "name": "PROBE_TARGETS",
                        "value": "10.44.0.4:22,10.44.0.4:443,10.44.0.4:6443,10.44.0.4:10250",
                    },
                    {"name": "PROBE_CONTROL", "value": "sql-cp-test.database.windows.net:1433"},
                ],
            }
        ]
    }


@pytest.mark.parametrize(
    "definition",
    [
        {"id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/cp-site-probe"},
        {
            "id": "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.App/jobs/cp-site-probe",
            "container": {
                "name": "site-probe",
                "image": "registry.example.test/workflow-host:release",
                "resources": {"cpu": 0.25, "memory": "0.5Gi"},
            },
        },
    ],
)
def test_site_isolation_check_refuses_a_probe_job_without_its_command(
    fake_az: tuple[dict[str, str], Path], definition: dict[str, object]
) -> None:
    env, log = fake_az
    env["AZ_SITE_PROBE_DEFINITION"] = json.dumps(definition)
    result = _run(COMMAND, env, RUN)
    assert result.returncode == 1
    assert "The site isolation probe job is unavailable." in result.stdout
    assert "/start?api-version=" not in log.read_text(encoding="utf-8")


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
    assert "/start?api-version=" not in log.read_text(encoding="utf-8")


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
    assert "/start?api-version=" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize("arguments", [(), (RUN, "extra"), ("invalid",)])
def test_site_isolation_check_refuses_missing_or_wrong_arguments(
    fake_az: tuple[dict[str, str], Path], arguments: tuple[str, ...]
) -> None:
    env, log = fake_az
    result = _run(COMMAND, env, *arguments)
    assert result.returncode == 1
    assert "Usage: ./deploy.sh site-isolation-check <run>" in result.stdout
    assert not log.exists() or "stack group show" not in log.read_text(encoding="utf-8")
