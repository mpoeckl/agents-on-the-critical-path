# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/soft-deleted.sh"
GUID = "12345678-9ABC-4def-8123-456789abcdef"


@pytest.mark.parametrize("status", [0, 1, 4, 75])
def test_sanitising_pipeline_preserves_command_status(status: int) -> None:
    wrapper = "set +e\n" + COMMAND.read_text(encoding="utf-8").rsplit("\nset +e\n", 1)[1]
    script = f"set -o pipefail; main() {{ return {status}; }}; cp_sanitise() {{ cat; }}\n{wrapper}"
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == status


def test_sanitising_pipeline_stops_on_failed_step() -> None:
    wrapper = "set +e\n" + COMMAND.read_text(encoding="utf-8").rsplit("\nset +e\n", 1)[1]
    script = (
        f"set -o pipefail; main() {{ false; echo continued; }}; cp_sanitise() {{ cat; }}\n{wrapper}"
    )
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 1
    assert "continued" not in result.stdout


@pytest.fixture
def fake_az(tmp_path: Path, compiled_parameters: Path) -> tuple[dict[str, str], Path]:
    log_path = tmp_path / "az-arguments.txt"
    az_path = tmp_path / "az"
    az_path.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$AZ_LOG"
name=""
previous=""
for argument in "$@"; do
  if [ "$previous" = "--name" ] || [ "$previous" = "--service-name" ]; then name="$argument"; fi
  previous="$argument"
done
case "$1 $2 $3" in
  "account show"*)
    printf '%s\\n' '{"user":{"type":"servicePrincipal"}}'
    ;;
  "role assignment list"*)
    printf '%s\\n' '[
      {
        "scope": "/subscriptions/12345678-9ABC-4def-8123-456789abcdef",
        "roleDefinitionName": "Contributor",
        "condition": ""
      }
    ]'
    ;;
  "keyvault list-deleted"*) printf '%s\\n' "${AZ_KEYVAULTS:-[]}" ;;
  "cognitiveservices account list-deleted") printf '%s\\n' "${AZ_AI_ACCOUNTS:-[]}" ;;
  "monitor log-analytics workspace"*)
    printf '%s\\n' "${AZ_LOG_WORKSPACES:-[]}"
    ;;
  "apim deletedservice list")
    for argument in "$@"; do
      if [ "$argument" = "--location" ]; then
        echo "unrecognized arguments: --location" >&2
        exit 2
      fi
    done
    printf '%s\\n' "${AZ_APIM_SERVICES:-[]}"
    ;;
  "keyvault purge"*)
    if [[ ",${AZ_DENIED_NAMES:-}," == *",$name,"* ]]; then
      echo "AuthorizationFailed $AZ_TEST_GUID" >&2
      exit 1
    fi
    if [[ ",${AZ_FAILED_NAMES:-}," == *",$name,"* ]]; then
      echo "UnexpectedError $AZ_TEST_GUID" >&2
      exit 1
    fi
    ;;
  "cognitiveservices account purge")
    if [[ ",${AZ_DENIED_NAMES:-}," == *",$name,"* ]]; then
      echo "Forbidden $AZ_TEST_GUID" >&2
      exit 1
    fi
    if [[ ",${AZ_FAILED_NAMES:-}," == *",$name,"* ]]; then
      echo "UnexpectedError $AZ_TEST_GUID" >&2
      exit 1
    fi
    ;;
  "apim deletedservice purge")
    if [[ ",${AZ_DENIED_NAMES:-}," == *",$name,"* ]]; then
      echo "403 $AZ_TEST_GUID" >&2
      exit 1
    fi
    if [[ ",${AZ_FAILED_NAMES:-}," == *",$name,"* ]]; then
      echo "UnexpectedError $AZ_TEST_GUID" >&2
      exit 1
    fi
    ;;
  *) echo "Unexpected Azure command" >&2; exit 2 ;;
esac
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    env = os.environ | {
        "AZ_LOG": str(log_path),
        "AZ_TEST_GUID": GUID,
        "AZURE_SUBSCRIPTION_ID": GUID,
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "CP_DEPLOYER_OBJECT_ID": "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee",
        "CP_BICEP_BIN": str(compiled_parameters),
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
    }
    return env, log_path


@pytest.fixture(scope="session")
def compiled_parameters(tmp_path_factory: pytest.TempPathFactory) -> Path:
    directory = tmp_path_factory.mktemp("soft-deleted-parameters")
    for layer in ("platform", "cloud-zone"):
        result = subprocess.run(
            ["bicep", "build-params", str(ROOT / f"infra/{layer}/test.bicepparam"), "--stdout"],
            capture_output=True,
            check=True,
            text=True,
        )
        (directory / f"{layer}.json").write_text(result.stdout, encoding="utf-8")
    executable = directory / "bicep"
    executable.write_text(
        "#!/usr/bin/env bash\n"
        '[ "$1" = build-params ] || exit 1\n'
        'if [ -n "${BICEP_WARNING_STREAM:-}" ]; then\n'
        '  if [ "$BICEP_WARNING_STREAM" = stdout ]; then\n'
        '    echo "Warning use-recent-api-versions: stale API version"\n'
        '  else echo "Warning use-recent-api-versions: stale API version" >&2; fi\nfi\n'
        'case "$2" in\n'
        f'  "{ROOT}/infra/platform/test.bicepparam") parameters="{directory}/platform.json" ;;\n'
        f'  "{ROOT}/infra/cloud-zone/test.bicepparam") '
        f'parameters="{directory}/cloud-zone.json" ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
        'if [ "$3" = --outfile ]; then jq -r .parametersJson "$parameters" >"$4"\n'
        'elif [ "$3" = --stdout ]; then cat "$parameters"; else exit 1; fi\n',
        encoding="utf-8",
    )
    executable.chmod(0o755)
    return executable


@pytest.mark.parametrize("warning_stream", ["stderr", "stdout"])
def test_json_listing_separates_bicep_warnings(
    fake_az: tuple[dict[str, str], Path], warning_stream: str
) -> None:
    env, _ = fake_az
    env["BICEP_WARNING_STREAM"] = warning_stream
    env["AZ_KEYVAULTS"] = json.dumps([{"name": "kv-cp-test", "location": "swedencentral"}])
    result = run_command(env, "--json")
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)[0]["name"] == "kv-cp-test"
    assert "Warning use-recent-api-versions" in result.stderr


def run_command(env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(COMMAND), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
    )


def test_localbox_vault_is_listed_but_not_automatically_purged(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_KEYVAULTS"] = json.dumps([{"name": "localbox-kv-abcde", "location": "swedencentral"}])
    listed = run_command(env)
    assert listed.returncode == 0, listed.stdout + listed.stderr
    assert "localbox-kv-abcde" in listed.stdout
    purged = run_command(env, "purge")
    assert purged.returncode == 0, purged.stdout + purged.stderr
    assert "review manually" in purged.stdout
    assert "keyvault purge" not in log.read_text()


def test_deleted_log_analytics_workspace_is_listed(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_LOG_WORKSPACES"] = json.dumps(
        [
            {
                "name": "log-cp-oldgeneration",
                "location": "swedencentral",
                "deletionDate": "2026-12-01",
                "scheduledPurgeDate": "2026-12-31",
            },
            {"name": "log-other-region", "location": "westus"},
        ]
    )

    result = run_command(env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "| log-cp-oldgeneration | Log Analytics workspace | 2026-12-01 | 2026-12-31 |" in (
        result.stdout
    )
    assert "log-other-region" not in result.stdout
    assert "monitor log-analytics workspace list-deleted-workspaces" in log.read_text()


def set_resources(env: dict[str, str]) -> None:
    env.update(
        {
            "AZ_KEYVAULTS": json.dumps(
                [
                    {
                        "name": "kv-cp-test",
                        "properties": {"location": "swedencentral"},
                        "deletionDate": "2026-12-01",
                        "scheduledPurgeDate": "2026-12-31",
                    },
                    {
                        "name": "kv-cp-from-id",
                        "id": (
                            f"/subscriptions/{GUID}/providers/Microsoft.KeyVault/"
                            "locations/swedencentral/deletedVaults/kv-cp-from-id"
                        ),
                        "deletionDate": "2026-12-01",
                    },
                    {
                        "name": "kv-not-ours",
                        "location": "swedencentral",
                        "deletionDate": "2026-12-01",
                    },
                    {
                        "name": "kv-cp-other-location",
                        "location": "eastus",
                        "deletionDate": "2026-12-01",
                    },
                ]
            ),
            "AZ_AI_ACCOUNTS": json.dumps(
                [
                    {
                        "name": "oai-cp-test",
                        "location": "swedencentral",
                        "resourceGroup": "rg-test",
                        "deletionDate": "2026-12-02",
                        "scheduledPurgeDate": "2027-01-01",
                    },
                    {
                        "name": "cs-cp-test",
                        "location": "swedencentral",
                        "resourceGroup": "rg-test",
                        "id": (
                            f"/subscriptions/{GUID}/resourceGroups/rg-test/"
                            "providers/Microsoft.CognitiveServices/locations/"
                            "swedencentral/resourceGroups/rg-test/deletedAccounts/cs-cp-test"
                        ),
                        "deletionDate": "2026-12-03",
                        "scheduledPurgeDate": "2027-01-02",
                    },
                    {
                        "name": "other-ai-account",
                        "location": "swedencentral",
                        "resourceGroup": "rg-test",
                    },
                    {
                        "name": "cs-cp-other-location",
                        "location": "eastus",
                        "resourceGroup": "rg-test",
                    },
                ]
            ),
            "AZ_APIM_SERVICES": json.dumps(
                [
                    {
                        "serviceName": "apim-cp-test",
                        "location": "Sweden Central",
                        "deletionDate": "2026-12-04",
                        "scheduledPurgeDate": "2027-01-03",
                    },
                    {
                        "serviceName": "apim-not-ours",
                        "location": "Sweden Central",
                    },
                    {
                        "serviceName": "apim-cp-other-location",
                        "location": "East US",
                    },
                ]
            ),
        }
    )


def test_listing_filters_by_resource_prefix_and_location(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    set_resources(env)

    result = run_command(env)

    assert result.returncode == 0, result.stdout + result.stderr
    for name in ("kv-cp-test", "kv-cp-from-id", "oai-cp-test", "cs-cp-test", "apim-cp-test"):
        assert name in result.stdout
    for name in (
        "kv-not-ours",
        "other-ai-account",
        "apim-not-ours",
        "apim-cp-other-location",
        "other-location",
    ):
        assert name not in result.stdout
    assert "| kv-cp-test | Key Vault | 2026-12-01 | 2026-12-31 |" in result.stdout
    assert "| apim-cp-test | API Management | 2026-12-04 | 2027-01-03 |" in result.stdout
    assert GUID.lower() not in result.stdout.lower()
    calls = log_path.read_text(encoding="utf-8")
    assert "keyvault list-deleted -o json" in calls
    apim_list = next(
        line for line in calls.splitlines() if line.startswith("apim deletedservice list")
    )
    assert apim_list == "apim deletedservice list -o json --only-show-errors"


def test_listing_uses_compiled_custom_prefix(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, log = fake_az
    bicep = tmp_path / "bicep"
    bicep.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "parameters = {'parameters': {'namePrefix': {'value': 'xy'}}}\n"
        "if '--outfile' in sys.argv:\n"
        "    Path(sys.argv[-1]).write_text(json.dumps(parameters))\n"
        "else:\n"
        "    print(json.dumps({'parametersJson': json.dumps(parameters)}))\n",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    env["CP_BICEP_BIN"] = str(bicep)
    env["AZ_KEYVAULTS"] = json.dumps(
        [
            {"name": "kv-xy-test", "location": "swedencentral"},
            {"name": "kv-cp-other", "location": "swedencentral"},
        ]
    )
    env["AZ_LOG_WORKSPACES"] = json.dumps(
        [
            {"name": "log-xy-oldgeneration", "location": "swedencentral"},
            {"name": "log-cp-oldgeneration", "location": "swedencentral"},
        ]
    )
    result = run_command(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "kv-xy-test" in result.stdout
    assert "kv-cp-other" not in result.stdout
    assert "log-xy-oldgeneration" in result.stdout
    assert "log-cp-oldgeneration" not in result.stdout
    result = run_command(env, "purge")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "keyvault purge --name kv-xy-test" in log.read_text(encoding="utf-8")
    assert "review manually" in result.stdout
    assert "log-xy-oldgeneration" in result.stdout
    assert "log-analytics workspace purge" not in log.read_text(encoding="utf-8")


def test_purge_continues_and_reports_each_result(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log_path = fake_az
    set_resources(env)
    env["AZ_DENIED_NAMES"] = "oai-cp-test"
    env["AZ_FAILED_NAMES"] = "cs-cp-test"

    result = run_command(env, "purge")

    assert result.returncode == 1
    assert "| kv-cp-test | Key Vault | 2026-12-01 | 2026-12-31 | purged |" in result.stdout
    assert (
        "| oai-cp-test | Azure AI services | 2026-12-02 | 2027-01-01 | no permission |"
        in result.stdout
    )
    assert "| cs-cp-test | Azure AI services | 2026-12-03 | 2027-01-02 | failed |" in result.stdout
    assert "| apim-cp-test | API Management | 2026-12-04 | 2027-01-03 | purged |" in result.stdout
    assert GUID.lower() not in (result.stdout + result.stderr).lower()
    calls = log_path.read_text(encoding="utf-8")
    for name in ("kv-cp-test", "kv-cp-from-id", "oai-cp-test", "cs-cp-test", "apim-cp-test"):
        assert name in calls


def test_purge_succeeds_when_every_resource_is_purged(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    set_resources(env)

    result = run_command(env, "purge")

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("| purged |") == 5


def test_command_has_thirty_minute_deadline_and_sanitises_output() -> None:
    source = COMMAND.read_text(encoding="utf-8")
    assert re.search(r"cp_deadline 30\b", source)
    assert '( set -e; main "$@" ) 2>&1 | cp_sanitise' in source
