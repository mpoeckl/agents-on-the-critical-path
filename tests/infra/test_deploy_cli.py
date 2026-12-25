# ruff: noqa: S603, S607

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy.sh"


@pytest.fixture
def cli_env(tmp_path: Path) -> dict[str, str]:
    fake_az = tmp_path / "az"
    fake_az.write_text(
        """#!/bin/bash
if [ "$1 $2" = "account show" ]; then
  printf '%s\\n' "${AZ_ACTIVE_SUBSCRIPTION:-active-subscription}"
fi
""",
        encoding="utf-8",
    )
    fake_az.chmod(0o755)
    env = os.environ.copy()
    env.update(
        {
            "AZURE_SUBSCRIPTION_ID": "",
            "AZURE_LOCATION": "",
            "AZURE_RESOURCE_GROUP": "",
            "AZ_ACTIVE_SUBSCRIPTION": "active-subscription",
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "CP_LOG_DIR": str(tmp_path / "logs"),
        }
    )
    return env


def run_deploy(
    args: list[str], env: dict[str, str], *, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["/bin/bash", str(DEPLOY), *args],
        cwd=cwd,
        env=env,
        text=True,
        capture_output=True,
        check=False,
        timeout=10,
    )


def test_help_uses_command_file_reader_from_any_directory(tmp_path: Path) -> None:
    result = run_deploy(["help"], os.environ.copy(), cwd=tmp_path)
    assert result.returncode == 0
    assert "/azure exchange-public-check" in result.stdout
    assert "/azure site-isolation-check <run>" in result.stdout
    assert "/azure tier-b-e2e <run>" in result.stdout
    assert "Confirms that Service Bus" in result.stdout


def test_help_for_one_command_uses_shared_usage_reader() -> None:
    result = run_deploy(["help", "site-isolation-check"], os.environ.copy())
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == "/azure site-isolation-check <run>"


def test_config_is_parsed_with_flag_environment_file_precedence(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    config = tmp_path / "deploy.env"
    config.write_text(
        "AZURE_SUBSCRIPTION_ID=file-subscription\n"
        "AZURE_LOCATION=file-location\n"
        "AZURE_RESOURCE_GROUP=file-group\n",
        encoding="utf-8",
    )
    observed = tmp_path / "observed"
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$AZURE_SUBSCRIPTION_ID" "$AZURE_LOCATION" '
        '"$AZURE_RESOURCE_GROUP" "$CP_MAX_MINUTES" >"$CONFIG_OBSERVED"\n',
        encoding="utf-8",
    )
    fake_bash.chmod(0o755)
    cli_env.update(
        {
            "AZURE_SUBSCRIPTION_ID": "environment-subscription",
            "AZURE_LOCATION": "environment-location",
            "AZURE_RESOURCE_GROUP": "",
            "AZ_ACTIVE_SUBSCRIPTION": "flag-subscription",
            "CONFIG_OBSERVED": str(observed),
        }
    )
    result = run_deploy(
        [
            "--config",
            str(config),
            "--subscription",
            "flag-subscription",
            "--resource-group",
            "flag-group",
            "--max-minutes",
            "17",
            "status",
        ],
        cli_env,
    )
    assert result.returncode == 0, result.stderr
    assert observed.read_text(encoding="utf-8").splitlines() == [
        "flag-subscription",
        "environment-location",
        "flag-group",
        "17",
    ]
    logs = list((tmp_path / "logs").glob("*-status.log"))
    assert len(logs) == 1
    assert "RESULT command=status status=ok exit=0" in logs[0].read_text(encoding="utf-8")


def test_unknown_config_key_is_rejected_without_sourcing(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    marker = tmp_path / "executed"
    config = tmp_path / "deploy.env"
    config.write_text(f"UNKNOWN_KEY=$(touch {marker})\n", encoding="utf-8")
    result = run_deploy(["--config", str(config), "status"], cli_env)
    assert result.returncode == 2
    assert "Unknown configuration key" in result.stdout
    assert not marker.exists()


def test_subscription_mismatch_is_preflight_failure(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    config = tmp_path / "deploy.env"
    config.write_text(
        "AZURE_SUBSCRIPTION_ID=another-subscription\n"
        "AZURE_LOCATION=eastus\n"
        "AZURE_RESOURCE_GROUP=rg-test\n",
        encoding="utf-8",
    )
    result = run_deploy(["--config", str(config), "status"], cli_env)
    assert result.returncode == 3
    assert "does not match" in result.stdout


def test_mutating_command_refuses_held_resource_group_lock(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    config = tmp_path / "deploy.env"
    config.write_text(
        "AZURE_SUBSCRIPTION_ID=active-subscription\n"
        "AZURE_LOCATION=eastus\n"
        "AZURE_RESOURCE_GROUP=rg-test\n",
        encoding="utf-8",
    )
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    lock = log_dir / ".deploy.lock"
    acquired = tmp_path / "lock-acquired"
    holder = subprocess.Popen(
        [
            "/bin/bash",
            "-c",
            'exec 9>"$1"; flock -n 9; touch "$2"; sleep 5',
            "lock-holder",
            str(lock),
            str(acquired),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 5
        while not acquired.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert acquired.exists()
        result = run_deploy(["--config", str(config), "platform-up"], cli_env)
    finally:
        holder.terminate()
        holder.wait(timeout=5)
    assert result.returncode == 3
    assert "holds the lock for resource group rg-test" in result.stdout


def test_max_minutes_rejects_invalid_values(cli_env: dict[str, str]) -> None:
    result = run_deploy(["--max-minutes", "0", "status"], cli_env)
    assert result.returncode == 2
    assert "--max-minutes must be a positive integer" in result.stderr
