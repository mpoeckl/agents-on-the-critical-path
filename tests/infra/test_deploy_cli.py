# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import runpy
import signal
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
 if [[ " $* " == *" -o json "* ]]; then
   printf '%s\\n' '{"user":{"type":"servicePrincipal","name":"test-principal"}}'
 else
   printf '%s\\n' "${AZ_ACTIVE_SUBSCRIPTION:-active-subscription}"
 fi
elif [ "$1 $2 $3" = "stack group list" ]; then
  printf '%s\\n' "${AZ_STACKS_JSON:-[]}"
elif [ "$1 $2 $3" = "role assignment list" ]; then
 printf '%s\\n' "${AZ_ROLE_ASSIGNMENTS_JSON:-[]}"
elif [ "$1 $2" = "resource list" ]; then
  printf '%s\\n' "${AZ_RESOURCES_JSON:-[]}"
elif [ "$1 $2" = "group show" ]; then
  if [ -f "$HOME/up-state.json" ]; then cat "$HOME/up-state.json"; else echo '{"tags":{}}'; fi
elif [ "$1 $2" = "tag update" ]; then
  if [ "${CP_FAIL_COMPLETED:-false}" = true ] && [[ " $* " == *" cpUpStatus=completed "* ]]; then
    exit 1
  fi
  if [[ " $* " == *" --operation Delete "* ]]; then
    echo '{"tags":{}}' >"$HOME/up-state.json"
  else
    tags='{}'
    for arg in "$@"; do
      case "$arg" in
        cpUp*=*) tags="$(jq --arg k "${arg%%=*}" --arg v "${arg#*=}" '. + {($k):$v}' <<<"$tags")" ;;
      esac
    done
    jq -n --argjson tags "$tags" '{tags:$tags}' >"$HOME/up-state.json"
  fi
fi
""",
        encoding="utf-8",
    )
    fake_az.chmod(0o755)
    fake_bicep = tmp_path / "bicep"
    parameters = json.dumps({"parameters": {"namePrefix": {"value": "cp"}}})
    fake_bicep.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = "--version" ]; then echo "${BICEP_VERSION:-Bicep CLI version 0.50.24}";'
        " else\n"
        'if [ -n "${BICEP_WARNING_STREAM:-}" ]; then\n'
        '  warning="main.bicep(1,1) : Warning use-recent-api-versions: '
        'API version 2025-01-01 is 731 days old, should be no more than 730 days old."\n'
        '  if [ "$BICEP_WARNING_STREAM" = stdout ]; then echo "$warning";'
        ' else echo "$warning" >&2; fi\nfi\n'
        'if [ "$3" = --outfile ]; then\n'
        f"printf '%s\\n' '{parameters}' >\"$4\"\nelse\n"
        f"printf '%s\\n' '{json.dumps({'parametersJson': parameters})}'\nfi\nfi\n",
        encoding="utf-8",
    )
    fake_bicep.chmod(0o755)
    env = os.environ.copy()
    env.update(
        {
            "AZURE_SUBSCRIPTION_ID": "",
            "AZURE_LOCATION": "",
            "AZURE_RESOURCE_GROUP": "",
            "CP_DEPLOYER_OBJECT_ID": "22222222-2222-2222-2222-222222222222",
            "AZ_ACTIVE_SUBSCRIPTION": "active-subscription",
            "AZ_ROLE_ASSIGNMENTS_JSON": json.dumps(
                [
                    {
                        "roleDefinitionId": (
                            "/subscriptions/active-subscription/providers/"
                            "Microsoft.Authorization/roleDefinitions/"
                            "b24988ac-6180-42a0-ab88-20f7382dd24c"
                        ),
                        "roleDefinitionName": "Contributor",
                        "scope": "/subscriptions/active-subscription",
                        "condition": "",
                    }
                ]
            ),
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "CP_LOG_DIR": str(tmp_path / "logs"),
            "CP_BICEP_BIN": str(fake_bicep),
            "CP_WAIT_INTERVAL": "0",
            "CP_AZ_RETRY_DELAYS": "0 0 0",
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


def install_step_fake(tmp_path: Path, env: dict[str, str]) -> Path:
    calls = tmp_path / "steps.txt"
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(
        """#!/bin/bash
if [[ "$1" == */up.sh || "$1" == */verify.sh || "$1" == */down.sh ||
      ( "$1" == */vault-remove.sh && "${2:-}" == "--preflight" ) ]]; then
  exec /bin/bash "$@"
fi
    if [[ "$1" == */tier-b-down.sh && "${2:-}" == "--preflight" ]]; then
      printf 'tier-b-down-preflight\\t%s\\n' "${3:-}" >>"$CP_STEP_CALLS"
      if [ "${CP_TIER_B_PREFLIGHT_FAIL_RUN:-}" = "${3:-}" ]; then
        exit 3
      fi
      exit 0
    fi
if [ -n "${CP_GENERATION_CALLS:-}" ]; then
  printf '%s\\n' "$CP_NEW_GENERATION" >>"$CP_GENERATION_CALLS"
fi
step="${1##*/}"
step="${step%.sh}"
if [ "$step" = "build-release" ] && [ -n "${CP_BUILD_CALLS:-}" ]; then
  printf '%s\\t%s\\n' "$CP_RELEASE_NUMBER" "$CP_RUN_ID" >>"$CP_BUILD_CALLS"
fi
printf '%s' "$step" >>"$CP_STEP_CALLS"
shift
printf '\\t%s' "$@" >>"$CP_STEP_CALLS"
printf '\\n' >>"$CP_STEP_CALLS"
if [ "$step" = "${CP_STEP_SLEEP:-}" ]; then
  sleep 30
fi
if [ "$step" = "verify-empty" ]; then
  printf 'Resource group rg-test is empty.\\n'
fi
if [ "$step" = "vault-remove" ] && [ -n "${CP_VAULT_CALLS:-}" ]; then
  printf '%s\\t%s\\n' "${CP_ASSUME_YES:-false}" "${CP_VAULT_SKIP_VERIFY:-false}" \
    >>"$CP_VAULT_CALLS"
fi
if [ "$step" = "vault-remove" ] && [ "${CP_VAULT_PRESENT:-false}" = true ]; then
  printf 'Recovery Services vault: vault1\\n'
  if [ "${CP_VAULT_MANUAL:-false}" = true ]; then
    printf '  manual: MAB mars-server\\n'
    printf 'Manual fallback: section 16.6 of docs/16-getting-started.md.\\n'
  else
    printf 'Next: ./deploy.sh --yes vault-remove\\n'
  fi
fi
if [ "$step" = "vault-remove" ] && [ -n "${CP_VAULT_FAKE_STATUS:-}" ]; then
  printf 'Backup retention blocks deletion until 2027-02-20.\\n'
  printf 'Resume with ./deploy.sh --yes vault-remove\\n'
  exit "$CP_VAULT_FAKE_STATUS"
fi
if [ "$step" = "${CP_STEP_FAILURE:-}" ]; then
  status="${CP_STEP_STATUS:-1}"
  if [ "$status" != 75 ] || [ "$(grep -c "^$step" "$CP_STEP_CALLS")" -eq 1 ]; then
    exit "$status"
  fi
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_bash.chmod(0o755)
    fake_git = tmp_path / "git"
    fake_git.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = "-C" ]; then shift 2; fi\n'
        'case "$1" in\n'
        '  rev-parse) printf "%s\\n" "$CP_SOURCE_COMMIT" ;;\n'
        '  status) printf "%s" "${CP_FAKE_SOURCE_CHANGES:-}" ;;\n'
        '  ls-remote) printf "%s\\trefs/heads/main\\n" "$CP_SOURCE_COMMIT" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    env["CP_STEP_CALLS"] = str(calls)
    env["CP_SOURCE_COMMIT"] = "a" * 40
    env["CP_SOURCE_REPOSITORY"] = "https://example.org/owner/repository.git"
    return calls


def test_up_refuses_dirty_source_before_any_step(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env["CP_FAKE_SOURCE_CHANGES"] = " M tracked.txt\n"
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "up"], cli_env)
    assert result.returncode == 3
    assert "Source tree is not clean." in result.stderr
    assert not calls.exists()


def test_sigint_preserves_result_on_stdout_and_in_log(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env["CP_STEP_SLEEP"] = "platform-up"
    process = subprocess.Popen(
        ["/bin/bash", str(DEPLOY), "--config", str(deployment_config(tmp_path)), "up"],
        env=cli_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if calls.exists() and "platform-up" in calls.read_text():
                break
            time.sleep(0.01)
        else:
            pytest.fail("The deployment step did not start.")
        os.killpg(process.pid, signal.SIGINT)
        output, _ = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)
    assert process.returncode == 75
    result_lines = [line for line in output.splitlines() if line.startswith("RESULT ")]
    assert len(result_lines) == 1
    assert "status=incomplete exit=75" in result_lines[0]
    log = next((tmp_path / "logs").glob("*-up.log")).read_text()
    assert [line for line in log.splitlines() if line.startswith("RESULT ")] == result_lines


def test_term_stop_closes_caller_pipes_promptly(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env["CP_STEP_SLEEP"] = "platform-up"
    process = subprocess.Popen(
        ["/bin/bash", str(DEPLOY), "--config", str(deployment_config(tmp_path)), "platform-up"],
        env=cli_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if calls.exists() and "platform-up" in calls.read_text():
                break
            time.sleep(0.01)
        else:
            pytest.fail("The deployment step did not start.")
        os.kill(process.pid, signal.SIGTERM)
        output, error = process.communicate(timeout=4)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)
    assert process.returncode == 75, output + error
    assert "RESULT command=platform-up status=incomplete exit=75" in output


def test_local_config_is_ignored_by_release_preflight(tmp_path: Path) -> None:
    checkout = tmp_path / "source"
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    (checkout / ".gitignore").write_text((ROOT / ".gitignore").read_text(), encoding="utf-8")
    (checkout / "deploy.env").write_text("AZURE_RESOURCE_GROUP=rg-test\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(checkout), "add", ".gitignore"], check=True)
    tree = subprocess.check_output(["git", "-C", str(checkout), "write-tree"], text=True).strip()
    commit = subprocess.run(
        [
            "git",
            "-C",
            str(checkout),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit-tree",
            tree,
        ],
        input="fixture\n",
        text=True,
        capture_output=True,
        check=True,
    ).stdout.strip()
    subprocess.run(["git", "-C", str(checkout), "update-ref", "HEAD", commit], check=True)
    status = subprocess.check_output(
        ["git", "-C", str(checkout), "status", "--porcelain"], text=True
    )
    assert status == ""

    fake_git = tmp_path / "git"
    real_git = subprocess.check_output(["which", "git"], text=True).strip()
    fake_git.write_text(
        "#!/bin/bash\n"
        'if [ "$1" = ls-remote ]; then printf "%s\\trefs/heads/main\\n" "$CP_SOURCE_COMMIT";\n'
        'else exec "$REAL_GIT" "$@"; fi\n',
        encoding="utf-8",
    )
    fake_git.chmod(0o755)
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            'source "$1"; cp_release_preflight "$2"',
            "test",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
            str(checkout),
        ],
        env=os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REAL_GIT": real_git,
            "CP_SOURCE_COMMIT": commit,
            "CP_SOURCE_REPOSITORY": "https://example.org/team/project.git",
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def deployment_config(tmp_path: Path, *, run: str | None = None) -> Path:
    config = tmp_path / "deploy.env"
    config.write_text(
        "AZURE_SUBSCRIPTION_ID=active-subscription\n"
        "AZURE_LOCATION=eastus\n"
        "AZURE_RESOURCE_GROUP=rg-test\n"
        "CP_RELEASE_NUMBER=release-1\n" + (f"\nCP_RUN_ID={run}\n" if run else ""),
        encoding="utf-8",
    )
    return config


def test_help_uses_command_file_reader_from_any_directory(tmp_path: Path) -> None:
    result = run_deploy(["help"], os.environ.copy(), cwd=tmp_path)
    assert result.returncode == 0
    assert "./deploy.sh exchange-public-check" in result.stdout
    assert "./deploy.sh site-isolation-check <run>" in result.stdout
    assert "./deploy.sh tier-b-e2e <run>" in result.stdout
    assert "Confirms that Service Bus" in result.stdout


def test_help_for_one_command_uses_shared_usage_reader() -> None:
    result = run_deploy(["help", "site-isolation-check"], os.environ.copy())
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == "./deploy.sh site-isolation-check <run>"


def test_help_for_platform_up_documents_fidelity_profile_duration() -> None:
    result = run_deploy(["help", "platform-up"], os.environ.copy())
    assert result.returncode == 0
    assert result.stdout.splitlines()[0] == "./deploy.sh platform-up [fidelity] [--force]"
    assert "30 to 45 minutes" in result.stdout


def test_site_up_help_describes_failure_cleanup_budget() -> None:
    result = run_deploy(["help", "site-up"], os.environ.copy())
    assert result.returncode == 0
    assert "1800-second budget that can extend beyond --max-minutes" in result.stdout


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


@pytest.mark.parametrize(
    ("credential_variable", "credential_option"),
    [("AZURE_CLIENT_SECRET", "--password"), ("AZURE_CLIENT_CERTIFICATE_PATH", "--certificate")],
)
def test_service_principal_signs_in_only_when_session_missing(
    tmp_path: Path, cli_env: dict[str, str], credential_variable: str, credential_option: str
) -> None:
    az = tmp_path / "az"
    session = tmp_path / "signed-in"
    az.write_text(
        "#!/bin/bash\n"
        'if [ "$1 $2" = "account show" ]; then\n'
        '  [ -f "$AZ_SESSION" ] || exit 1\n'
        "  echo active-subscription\n"
        'elif [ "$1" = login ]; then\n'
        '  for arg in "$@"; do [ "$arg" != "$EXPECTED_OPTION" ] || touch "$AZ_SESSION"; done\n'
        '  [ -f "$AZ_SESSION" ]\n'
        "fi\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    install_step_fake(tmp_path, cli_env)
    cli_env.update(
        {
            "AZ_SESSION": str(session),
            "EXPECTED_OPTION": credential_option,
            "AZURE_CLIENT_ID": "client",
            "AZURE_TENANT_ID": "tenant",
            credential_variable: "credential-value",
        }
    )
    cli_env.pop(
        "AZURE_CLIENT_CERTIFICATE_PATH"
        if credential_variable == "AZURE_CLIENT_SECRET"
        else "AZURE_CLIENT_SECRET",
        None,
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "status"], cli_env)
    assert result.returncode == 0, result.stdout
    assert session.exists()
    assert "credential-value" not in result.stdout


def test_deployer_object_id_is_read_from_config(tmp_path: Path, cli_env: dict[str, str]) -> None:
    config = deployment_config(tmp_path)
    with config.open("a", encoding="utf-8") as file:
        file.write("CP_DEPLOYER_OBJECT_ID=12345678-9abc-4def-8123-456789abcdef\n")
    observed = tmp_path / "object-id"
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(
        '#!/bin/bash\nprintf "%s" "$CP_DEPLOYER_OBJECT_ID" >"$OBSERVED"\n', encoding="utf-8"
    )
    fake_bash.chmod(0o755)
    cli_env["OBSERVED"] = str(observed)
    cli_env.pop("CP_DEPLOYER_OBJECT_ID", None)
    result = run_deploy(["--config", str(config), "status"], cli_env)
    assert result.returncode == 0, result.stdout
    assert observed.read_text() == "12345678-9abc-4def-8123-456789abcdef"


def test_unknown_config_key_is_rejected_without_sourcing(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    marker = tmp_path / "executed"
    config = tmp_path / "deploy.env"
    config.write_text(f"UNKNOWN_KEY=$(touch {marker})\n", encoding="utf-8")
    result = run_deploy(["--config", str(config), "status"], cli_env)
    assert result.returncode == 2
    assert "Unknown configuration key" in result.stderr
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
    assert "does not match" in result.stderr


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
            'exec 9>"$1"; flock -n 9; printf "held-group\\n" >&9; touch "$2"; sleep 5',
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
        assert lock.read_text() == "held-group\n"
        fake_bash = tmp_path / "bash"
        fake_bash.write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
        fake_bash.chmod(0o755)
        read_only = run_deploy(["--config", str(config), "status"], cli_env)
    finally:
        holder.terminate()
        holder.wait(timeout=5)
    assert result.returncode == 3
    assert "holds the lock for resource group rg-test" in result.stderr
    assert read_only.returncode == 0, read_only.stdout
    assert lock.read_text() == "held-group\n"


def test_max_minutes_rejects_invalid_values(cli_env: dict[str, str]) -> None:
    result = run_deploy(["--max-minutes", "0", "status"], cli_env)
    assert result.returncode == 2
    assert "--max-minutes must be a positive integer" in result.stderr
    assert result.stdout.splitlines()[-1] == "RESULT command=status status=usage exit=2"


def test_unknown_option_emits_result(cli_env: dict[str, str]) -> None:
    result = run_deploy(["--unexpected"], cli_env)
    assert result.returncode == 2
    assert result.stdout.splitlines()[-1] == "RESULT command=deploy status=usage exit=2"


@pytest.mark.parametrize("mask", [True, False])
@pytest.mark.parametrize("output_format", ["text", "markdown"])
def test_output_masks_identifiers_and_wraps_markdown(
    tmp_path: Path, cli_env: dict[str, str], mask: bool, output_format: str
) -> None:
    identifier = "12345678-9abc-4def-8123-456789abcdef"
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(f"#!/bin/bash\nprintf '%s\\n' '{identifier}'\n", encoding="utf-8")
    fake_bash.chmod(0o755)
    options = ["--config", str(deployment_config(tmp_path)), "--output", output_format]
    if not mask:
        options.append("--no-mask")
    result = run_deploy([*options, "status"], cli_env)
    assert result.returncode == 0, result.stdout
    assert ("<id>" if mask else identifier) in result.stdout
    assert (identifier in result.stdout) is not mask
    if output_format == "markdown":
        assert result.stdout.startswith("````text\n")
        assert result.stdout.endswith("````\n")
    else:
        assert not result.stdout.startswith("````")
    log = next((tmp_path / "logs").glob("*-status.log")).read_text()
    assert log == result.stdout


def test_help_after_options_needs_no_configuration(cli_env: dict[str, str]) -> None:
    result = run_deploy(["--yes", "help", "site-isolation-check"], cli_env)
    assert result.returncode == 0
    assert "./deploy.sh site-isolation-check <run>" in result.stdout
    assert result.stdout.splitlines()[-1] == "RESULT command=help status=ok exit=0"


@pytest.mark.parametrize(
    ("help_arguments", "requires_general_help"),
    [(["help"], True), (["help", "up"], False)],
)
def test_help_honours_markdown_output(
    tmp_path: Path,
    cli_env: dict[str, str],
    help_arguments: list[str],
    requires_general_help: bool,
) -> None:
    result = run_deploy(["--output", "markdown", *help_arguments], cli_env)
    assert result.returncode == 0
    if requires_general_help:
        assert "--max-minutes <positive minutes>" in result.stdout
    else:
        assert "./deploy.sh up" in result.stdout
    assert result.stdout.startswith("````text\n")
    assert result.stdout.endswith("````\n")
    assert "RESULT command=help status=ok exit=0\n````\n" in result.stdout
    assert next((tmp_path / "logs").glob("*-help.log")).read_text() == result.stdout


@pytest.mark.parametrize(
    ("arguments", "expected_call"),
    [
        (["whoami"], "account show"),
        (["quota", "eastus"], "vm list-usage"),
        (["skus", "eastus", "Standard_D2s_v5"], "vm list-skus"),
        (["models", "eastus"], "cognitiveservices model"),
        (["rg"], "resource list"),
        (["deployments"], "deployment group"),
    ],
)
def test_info_runs_existing_read_only_builtin(
    tmp_path: Path, cli_env: dict[str, str], arguments: list[str], expected_call: str
) -> None:
    az = tmp_path / "az"
    calls = tmp_path / "az-calls"
    az.write_text(
        "#!/bin/bash\n"
        'printf "%s\\n" "$*" >>"$AZ_CALLS"\n'
        'if [[ "$*" == *"--query id"* ]]; then echo active-subscription;\n'
        'elif [[ "$*" == *"-o tsv"* ]]; then :;\n'
        'else echo "[]"; fi\n',
        encoding="utf-8",
    )
    az.chmod(0o755)
    cli_env["AZ_CALLS"] = str(calls)
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "info", *arguments], cli_env)
    assert result.returncode == 0, result.stdout
    assert expected_call in calls.read_text()
    assert [line for line in result.stdout.splitlines() if line.startswith("RESULT ")] == [
        "RESULT command=info status=ok exit=0"
    ]


@pytest.mark.parametrize("warning_stream", ["", "stderr", "stdout"])
def test_check_rejects_soft_deleted_name_conflicts(
    tmp_path: Path, cli_env: dict[str, str], warning_stream: str
) -> None:
    group_id = "/subscriptions/active-subscription/resourceGroups/rg-test"
    unique_string = runpy.run_path(str(ROOT / "scripts/azure-ops.d/_planned_resource_names.py"))[
        "_unique_string"
    ]
    assert unique_string("hello-world") == "a7wkljktk6wne"
    planned_suffix = unique_string(group_id, "platform", "g123abc")[:8]
    expected_name = f"kv-cp-{planned_suffix}"
    az = tmp_path / "az"
    az.write_text(
        "#!/bin/bash\n"
        'case "$*" in\n'
        '  "account show --query id"*) echo active-subscription ;;\n'
        '  "version --output json") echo \'{"azure-cli":"2.70.0"}\' ;;\n'
        '  "group show --name"*" -o json "*) echo \'{"tags":{}}\' ;;\n'
        '  "group show --name"*) echo "$AZ_GROUP_ID" ;;\n'
        '  "stack group show"*) echo "WARNING: stack notice" >&2; echo g123abc ;;\n'
        '  "keyvault list-deleted"*) printf "%s\\n" "$AZ_DELETED_KV" ;;\n'
        '  "cognitiveservices account list-deleted"*) echo "[]" ;;\n'
        '  "apim deletedservice list"*) echo "[]" ;;\n'
        '  *) echo "[]" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(
        "#!/bin/bash\n"
        '[[ "$1" == */bootstrap-test-subscription.sh ]] && exit 0\n'
        'if [[ "$1" == */soft-deleted.sh ]] && [ -n "${FAKE_SOFT_DELETED:-}" ]; then\n'
        '  printf "%s\\n" "$FAKE_SOFT_DELETED"; exit 0\nfi\n'
        'exec /bin/bash "$@"\n',
        encoding="utf-8",
    )
    fake_bash.chmod(0o755)
    cli_env.update(
        {
            "AZ_GROUP_ID": group_id,
            "BICEP_WARNING_STREAM": warning_stream,
            "AZ_DELETED_KV": json.dumps(
                [
                    {
                        "name": expected_name,
                        "id": (
                            "/subscriptions/active-subscription/providers/"
                            f"Microsoft.KeyVault/locations/eastus/deletedVaults/{expected_name}"
                        ),
                        "location": "eastus",
                        "properties": {
                            "deletionDate": "yesterday",
                            "scheduledPurgeDate": "tomorrow",
                        },
                    }
                ]
            ),
        }
    )
    cli_env["PATH"] = f"{tmp_path}:{cli_env['PATH']}"
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "check"], cli_env)
    assert result.returncode == 3
    assert f"Soft-deleted Key Vault resource {expected_name} conflicts" in result.stdout
    assert "WARNING: stack notice" in result.stdout

    cli_env["AZ_DELETED_KV"] = json.dumps(
        [{"name": "kv-cp-not-planned", "location": "eastus", "deletionDate": "yesterday"}]
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "check"], cli_env)
    assert result.returncode == 0, result.stdout
    assert "Tool bicep: Bicep CLI version 0.50.24" in result.stdout
    assert "Bicep minimum: 0.50.24" in result.stdout
    assert (
        "Soft-deleted Key Vault resource kv-cp-not-planned is not a planned name conflict"
        in result.stdout
    )
    if warning_stream:
        assert "Warning use-recent-api-versions" in result.stdout

    for invalid_list in ("not-json-sensitive-content", "{}", '[{"name":42}]'):
        result = run_deploy(
            ["--config", str(deployment_config(tmp_path)), "check"],
            cli_env | {"FAKE_SOFT_DELETED": invalid_list},
        )
        assert result.returncode == 3
        assert "The soft-deleted resource list is not a valid JSON list of named objects." in (
            result.stdout
        )
        assert invalid_list not in result.stdout


@pytest.mark.parametrize("version", ["0.50.23", "0.49.99", "unavailable", "0.50.24-preview"])
def test_check_rejects_old_or_unrecognised_bicep(
    tmp_path: Path, cli_env: dict[str, str], version: str
) -> None:
    cli_env["BICEP_VERSION"] = f"Bicep CLI version {version}"
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "check"], cli_env)
    assert result.returncode == 3
    assert f"Tool bicep: Bicep CLI version {version}" in result.stdout
    assert "Bicep 0.50.24 or newer is required." in result.stdout


@pytest.mark.parametrize(("command", "expected_status"), [("check", 0), ("up", 3)])
def test_missing_stacks_only_conflict_when_generation_is_known(
    tmp_path: Path, cli_env: dict[str, str], command: str, expected_status: int
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    group_id = "/subscriptions/active-subscription/resourceGroups/rg-test"
    unique_string = runpy.run_path(str(ROOT / "scripts/azure-ops.d/_planned_resource_names.py"))[
        "_unique_string"
    ]
    name = f"kv-cp-{unique_string(group_id, 'platform', 'g123abc')[:8]}"
    cli_env["AZ_GROUP_ID"] = group_id
    cli_env["AZ_DELETED_KV"] = json.dumps(
        [{"name": name, "location": "eastus", "properties": {"deletionDate": "yesterday"}}]
    )
    cli_env.pop("CP_NEW_GENERATION", None)
    (tmp_path / "az").write_text(
        "#!/bin/bash\n"
        'case "$*" in\n'
        '  "account show --query id"*) echo active-subscription ;;\n'
        '  "version --output json") echo \'{"azure-cli":"2.70.0"}\' ;;\n'
        '  "group show --name"*" -o json "*) echo \'{"tags":{}}\' ;;\n'
        '  "group show --name"*) echo "$AZ_GROUP_ID" ;;\n'
        '  "stack group show"*) echo "(DeploymentStackNotFound) not found" >&2; exit 1 ;;\n'
        '  "keyvault list-deleted"*) echo "$AZ_DELETED_KV" ;;\n'
        '  "cognitiveservices account list-deleted"*|"apim deletedservice list"*) echo "[]" ;;\n'
        '  *) echo "[]" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    fake_od = tmp_path / "od"
    fake_od.write_text("#!/bin/bash\necho 123abc\n", encoding="utf-8")
    fake_od.chmod(0o755)
    fake_bash = tmp_path / "bash"
    fake_bash.write_text(
        "#!/bin/bash\n"
        'case "$1" in\n'
        "  */bootstrap-test-subscription.sh) exit 0 ;;\n"
        '  */up.sh|*/check.sh|*/soft-deleted.sh) exec /bin/bash "$@" ;;\n'
        '  *) echo "$1" >>"$CP_STEP_CALLS"; exit 0 ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), command], cli_env)
    assert result.returncode == expected_status, result.stdout
    if command == "up":
        assert f"Soft-deleted Key Vault resource {name} conflicts" in result.stdout
        assert not calls.exists()
    else:
        assert (
            f"Soft-deleted Key Vault resource {name} cannot be compared "
            "until its generation is known" in result.stdout
        )


def test_up_uses_documented_order_and_prints_run_and_version(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    generation_calls = tmp_path / "generations.txt"
    cli_env["CP_GENERATION_CALLS"] = str(generation_calls)
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "up"], cli_env)
    assert result.returncode == 0, result.stdout
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "check",
        "platform-up",
        "mirror-images",
        "registry-check",
        "build-release",
        "cloud-zone-up",
        "cloud-smoke",
        "site-up",
    ]
    assert len(set(generation_calls.read_text().splitlines())) == 1
    assert "Run ID: r" in result.stdout
    assert "Release version: release-1" in result.stdout


def test_up_resumes_persisted_release_and_run(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    build_calls = tmp_path / "builds.txt"
    cli_env["CP_BUILD_CALLS"] = str(build_calls)
    fake_date = tmp_path / "date"
    fake_date.write_text(
        '#!/bin/bash\nif [ "$*" = "-u +%Y%m%d%H%M" ]; then echo "$FAKE_CLOCK"; '
        'else exec /bin/date "$@"; fi\n',
        encoding="utf-8",
    )
    fake_date.chmod(0o755)
    cli_env["FAKE_CLOCK"] = "202612301100"
    config = deployment_config(tmp_path)
    config.write_text(config.read_text().replace("CP_RELEASE_NUMBER=release-1\n", ""))
    cli_env.update({"CP_STEP_FAILURE": "site-up", "CP_STEP_STATUS": "75"})
    first = run_deploy(["--max-minutes", "1", "--config", str(config), "up"], cli_env)
    assert first.returncode == 75, first.stdout + first.stderr
    state = json.loads((tmp_path / "up-state.json").read_text())["tags"]
    assert state["cpUpStatus"] == "incomplete"
    assert f"./deploy.sh --max-minutes 1 --config {config} up" in first.stdout
    cli_env.pop("CP_STEP_FAILURE")
    cli_env["FAKE_CLOCK"] = "202612301200"
    second = run_deploy(["--config", str(config), "up"], cli_env)
    assert second.returncode == 0, second.stdout + second.stderr
    assert (
        f"Resuming release {state['cpUpReleaseVersion']}, run {state['cpUpRunId']}" in second.stdout
    )
    sites = [
        line.split("\t") for line in calls.read_text().splitlines() if line.startswith("site-up")
    ]
    assert len(sites) == 2
    assert all(line[1:] == [state["cpUpRunId"], state["cpUpReleaseVersion"]] for line in sites)
    assert (
        build_calls.read_text().splitlines()
        == [f"{state['cpUpReleaseVersion']}\t{state['cpUpRunId']}"] * 2
    )
    assert json.loads((tmp_path / "up-state.json").read_text())["tags"]["cpUpStatus"] == "completed"


def test_up_override_and_unfinished_commit_guard(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    config.write_text(config.read_text().replace("CP_RELEASE_NUMBER=release-1\n", ""))
    cli_env["CP_STEP_FAILURE"] = "platform-up"
    first = run_deploy(["--config", str(config), "up"], cli_env)
    assert first.returncode == 1
    state = json.loads((tmp_path / "up-state.json").read_text())["tags"]
    before = calls.read_text()
    cli_env["CP_SOURCE_COMMIT"] = "b" * 40
    blocked = run_deploy(["--config", str(config), "up"], cli_env)
    assert blocked.returncode == 1
    assert state["cpUpRunId"] in blocked.stderr
    assert calls.read_text() == before
    cli_env.pop("CP_STEP_FAILURE")
    cli_env["CP_RELEASE_NUMBER"] = "override-1"
    overridden = run_deploy(["--config", str(config), "up"], cli_env)
    assert overridden.returncode == 0, overridden.stdout + overridden.stderr
    assert (
        json.loads((tmp_path / "up-state.json").read_text())["tags"]["cpUpReleaseVersion"]
        == "override-1"
    )
    removed = run_deploy(["--config", str(config), "down"], cli_env)
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert json.loads((tmp_path / "up-state.json").read_text())["tags"] == {}


def test_up_reports_completion_state_write_failure(tmp_path: Path, cli_env: dict[str, str]) -> None:
    install_step_fake(tmp_path, cli_env)
    cli_env["CP_FAIL_COMPLETED"] = "true"
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "up"], cli_env)
    assert result.returncode == 1
    assert "Deployment finished, but its state could not be marked completed" in result.stderr
    assert "./deploy.sh down" in result.stderr
    assert (
        json.loads((tmp_path / "up-state.json").read_text())["tags"]["cpUpStatus"] == "incomplete"
    )


def test_up_explicit_run_id_alone_replaces_stored_run(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    config.write_text(config.read_text().replace("CP_RELEASE_NUMBER=release-1\n", ""))
    cli_env["CP_STEP_FAILURE"] = "platform-up"
    assert run_deploy(["--config", str(config), "up"], cli_env).returncode == 1
    original = json.loads((tmp_path / "up-state.json").read_text())["tags"]
    cli_env.pop("CP_STEP_FAILURE")
    cli_env["CP_RUN_ID"] = "rabcdef"
    result = run_deploy(["--config", str(config), "up"], cli_env)
    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads((tmp_path / "up-state.json").read_text())["tags"]
    assert original["cpUpRunId"] != "rabcdef"
    assert state["cpUpRunId"] == "rabcdef"


def test_up_stores_no_run_state_when_check_fails(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    config.write_text(config.read_text().replace("CP_RELEASE_NUMBER=release-1\n", ""))
    cli_env.update({"CP_STEP_FAILURE": "check", "CP_STEP_STATUS": "3"})
    stopped = run_deploy(["--config", str(config), "up"], cli_env)
    assert stopped.returncode == 3, stopped.stdout + stopped.stderr
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == ["check"]
    assert not (tmp_path / "up-state.json").exists()
    cli_env.pop("CP_STEP_FAILURE")
    cli_env.pop("CP_STEP_STATUS")
    cli_env["CP_SOURCE_COMMIT"] = "b" * 40
    result = run_deploy(["--config", str(config), "up"], cli_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Unfinished release" not in result.stderr
    assert "Resuming release" not in result.stdout
    state = json.loads((tmp_path / "up-state.json").read_text())["tags"]
    assert state["cpUpStatus"] == "completed"


def test_up_stops_at_first_failed_step(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env["CP_STEP_FAILURE"] = "mirror-images"
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "up"], cli_env)
    assert result.returncode == 1
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "check",
        "platform-up",
        "mirror-images",
    ]


def test_up_retries_resumable_step_without_maximum_runtime(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env.update({"CP_STEP_FAILURE": "mirror-images", "CP_STEP_STATUS": "75"})
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "up"], cli_env)
    assert result.returncode == 0, result.stdout
    steps = [line.split("\t", 1)[0] for line in calls.read_text().splitlines()]
    mirror_positions = [index for index, step in enumerate(steps) if step == "mirror-images"]
    assert len(mirror_positions) == 2
    assert steps[mirror_positions[1] + 1] == "registry-check"


def test_up_does_not_retry_after_signal(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env.update(
        {
            "AZURE_SUBSCRIPTION_ID": "active-subscription",
            "AZURE_LOCATION": "eastus",
            "AZURE_RESOURCE_GROUP": "rg-test",
            "CP_RELEASE_NUMBER": "release-1",
            "CP_STEP_SLEEP": "platform-up",
        }
    )
    process = subprocess.Popen(
        ["/bin/bash", str(ROOT / "scripts/azure-ops.d/up.sh")],
        env=cli_env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if calls.exists() and "platform-up" in calls.read_text():
                break
            time.sleep(0.01)
        else:
            pytest.fail("The deployment step did not start.")
        os.killpg(process.pid, signal.SIGTERM)
        output, _ = process.communicate(timeout=10)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)
    assert process.returncode == 75, output
    assert sum(line.startswith("platform-up") for line in calls.read_text().splitlines()) == 1


def test_up_adds_tier_b_chain_after_tier_a_site(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "up", "--tier-b"], cli_env)
    assert result.returncode == 0, result.stdout
    steps = [line.split("\t", 1)[0] for line in calls.read_text().splitlines()]
    assert steps[-2:] == ["tier-b-up", "tier-b-site-up"]


def test_verify_runs_documented_tier_a_and_tier_b_order(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "verify", "r123456", "--tier-b"], cli_env)
    assert result.returncode == 0, result.stdout
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "tier-a-test",
        "site-isolation-check",
        "exchange-public-check",
        "release-signature-check",
        "release-admission-check",
        "tier-a-e2e",
        "telemetry-canary-check",
        "link-loss-check",
        "incident-drill",
        "extension-versions",
        "tier-b-e2e",
        "tier-b-policy-check",
        "tier-b-audit-diagnostics",
    ]


def test_verify_stops_at_first_failed_check(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env["CP_STEP_FAILURE"] = "release-signature-check"
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "verify", "r123456"], cli_env)
    assert result.returncode == 1
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "tier-a-test",
        "site-isolation-check",
        "exchange-public-check",
        "release-signature-check",
    ]


def test_down_removes_runs_and_stacks_in_dependency_order(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    config = deployment_config(tmp_path)
    cli_env["AZ_STACKS_JSON"] = (
        '[{"name":"cp-site-r123456","tags":{"run":"r123456"}},'
        '{"name":"cp-tierb-r123456","tags":{}},'
        '{"name":"cp-tierb-site-r123456","tags":{"run":"r123456"}}]'
    )
    result = run_deploy(["--config", str(config), "down", "--all"], cli_env)
    assert result.returncode == 0, result.stdout
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "tier-b-down-preflight",
        "site-down",
        "tier-b-down",
        "cloud-zone-down",
        "platform-down",
        "vault-remove",
        "status",
        "sweep",
        "soft-deleted",
        "verify-empty",
    ]
    assert "Step: verify-empty" in result.stdout
    assert "Resource group rg-test is empty." in result.stdout


def test_down_all_yes_preflights_vault_rights_before_removing_anything(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env.update(
        {
            "AZ_STACKS_JSON": '[{"name":"cp-site-r123456","tags":{"run":"r123456"}}]',
            "AZ_RESOURCES_JSON": json.dumps(
                [
                    {
                        "id": (
                            "/subscriptions/active-subscription/resourceGroups/rg-test/"
                            "providers/Microsoft.RecoveryServices/vaults/vault1"
                        ),
                        "name": "vault1",
                        "type": "Microsoft.RecoveryServices/vaults",
                    }
                ]
            ),
            "AZ_ROLE_ASSIGNMENTS_JSON": json.dumps(
                [
                    {
                        "roleDefinitionId": (
                            "/subscriptions/active-subscription/providers/"
                            "Microsoft.Authorization/roleDefinitions/"
                            "5e467623-bb1f-42f4-a55d-6e525e11384b"
                        ),
                        "scope": "/subscriptions/active-subscription/resourceGroups/rg-test",
                    }
                ]
            ),
        }
    )
    result = run_deploy(
        ["--yes", "--config", str(deployment_config(tmp_path)), "down", "--all"], cli_env
    )
    assert result.returncode == 3
    assert "Backup Contributor alone cannot delete the vault" in result.stdout + result.stderr
    assert not calls.exists()


def test_down_stops_at_first_failed_removal(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env.update(
        {
            "CP_STEP_FAILURE": "tier-b-down",
            "AZ_STACKS_JSON": (
                '[{"name":"cp-site-r123456","tags":{"run":"r123456"}},'
                '{"name":"cp-tierb-r123456","tags":{}}]'
            ),
        }
    )
    config = deployment_config(tmp_path)
    result = run_deploy(["--config", str(config), "down"], cli_env)
    assert result.returncode == 1
    assert [line.split("\t", 1)[0] for line in calls.read_text().splitlines()] == [
        "tier-b-down-preflight",
        "site-down",
        "tier-b-down",
    ]


def test_down_preflights_tier_b_runs_before_any_removal(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    cli_env.update(
        {
            "AZ_STACKS_JSON": (
                '[{"name":"cp-site-r123456","tags":{"run":"r123456"}},'
                '{"name":"cp-tierb-r123456","tags":{}},'
                '{"name":"cp-tierb-r234567","tags":{}}]'
            ),
            "CP_TIER_B_PREFLIGHT_FAIL_RUN": "r234567",
        }
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "down"], cli_env)
    assert result.returncode == 3
    assert calls.read_text().splitlines() == [
        "tier-b-down-preflight\tr123456",
        "tier-b-down-preflight\tr234567",
    ]


def test_down_failed_site_removal_preserves_state(tmp_path: Path, cli_env: dict[str, str]) -> None:
    install_step_fake(tmp_path, cli_env)
    state = {"tags": {"cpUpRunId": "r123456"}}
    (tmp_path / "up-state.json").write_text(json.dumps(state), encoding="utf-8")
    cli_env.update(
        {
            "CP_STEP_FAILURE": "site-down",
            "AZ_STACKS_JSON": '[{"name":"cp-site-r123456","tags":{"run":"r123456"}}]',
        }
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "down"], cli_env)
    assert result.returncode == 1
    assert json.loads((tmp_path / "up-state.json").read_text()) == state


def test_down_all_clears_state(tmp_path: Path, cli_env: dict[str, str]) -> None:
    install_step_fake(tmp_path, cli_env)
    (tmp_path / "up-state.json").write_text(
        json.dumps({"tags": {"cpUpRunId": "r123456"}}), encoding="utf-8"
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "down", "--all"], cli_env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads((tmp_path / "up-state.json").read_text())["tags"] == {}


@pytest.mark.parametrize(
    ("manual", "expected"),
    [
        (False, "Next: ./deploy.sh --yes vault-remove"),
        (True, "Next: complete the manual fallback in section 16.6 before vault removal."),
    ],
)
def test_down_all_preview_reports_next_vault_action(
    tmp_path: Path, cli_env: dict[str, str], manual: bool, expected: str
) -> None:
    install_step_fake(tmp_path, cli_env)
    cli_env.update(
        CP_VAULT_PRESENT="true",
        CP_VAULT_MANUAL=str(manual).lower(),
        CP_STEP_FAILURE="verify-empty",
    )
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "down", "--all"], cli_env)
    assert result.returncode == 1
    assert result.stdout.rfind(expected) > result.stdout.rfind("Step: verify-empty")


def test_down_all_streams_vault_exit_75_and_resume_line(
    tmp_path: Path, cli_env: dict[str, str]
) -> None:
    install_step_fake(tmp_path, cli_env)
    cli_env["CP_VAULT_FAKE_STATUS"] = "75"
    result = run_deploy(
        ["--yes", "--config", str(deployment_config(tmp_path)), "down", "--all"], cli_env
    )
    assert result.returncode == 75
    assert "Backup retention blocks deletion until 2027-02-20." in result.stdout
    assert "Resume with ./deploy.sh --yes vault-remove" in result.stdout


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ([], ["tier-b-down-preflight", "site-down", "tier-b-down"]),
        (
            ["--all"],
            [
                "tier-b-down-preflight",
                "site-down",
                "tier-b-down",
                "cloud-zone-down",
                "platform-down",
                "vault-remove",
                "status",
                "sweep",
                "soft-deleted",
                "verify-empty",
            ],
        ),
        (
            ["--all", "--purge"],
            [
                "tier-b-down-preflight",
                "site-down",
                "tier-b-down",
                "cloud-zone-down",
                "platform-down",
                "vault-remove",
                "status",
                "sweep",
                "soft-deleted\tpurge",
                "verify-empty",
            ],
        ),
    ],
)
def test_down_scope_and_explicit_purge(
    tmp_path: Path, cli_env: dict[str, str], options: list[str], expected: list[str]
) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    vault_calls = tmp_path / "vault-calls.txt"
    cli_env["CP_VAULT_CALLS"] = str(vault_calls)
    cli_env["AZ_STACKS_JSON"] = (
        '[{"name":"cp-site-r123456","tags":{"run":"r123456"}},'
        '{"name":"cp-tierb-r123456","tags":{}}]'
    )
    result = run_deploy(
        ["--yes", "--config", str(deployment_config(tmp_path)), "down", *options], cli_env
    )
    assert result.returncode == 0, result.stdout
    actual = calls.read_text().splitlines()
    assert [
        line.rstrip("\t") if line.startswith("soft-deleted") else line.split("\t", 1)[0]
        for line in actual
    ] == expected
    if "--all" in options:
        assert vault_calls.read_text() == "true\ttrue\n"
    else:
        assert not vault_calls.exists()


def test_down_rejects_purge_without_all(tmp_path: Path, cli_env: dict[str, str]) -> None:
    calls = install_step_fake(tmp_path, cli_env)
    result = run_deploy(["--config", str(deployment_config(tmp_path)), "down", "--purge"], cli_env)
    assert result.returncode != 0
    assert "--purge requires --all" in result.stdout
    assert not calls.exists()
