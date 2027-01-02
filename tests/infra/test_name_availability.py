"""Tests for the global name availability check of the deployment preflight."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.infra.tools import provider_inventory_json

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
TYPE = "Microsoft.CognitiveServices/accounts"
NAME = "oai-cp-test1234"
RESOURCE_ID = f"/subscriptions/test-subscription/resourceGroups/rg-test/providers/{TYPE}/{NAME}"
NAME_CHECK = f"cp_deployment_name_available test-subscription {TYPE} {NAME}"
PREFLIGHT = (
    "cp_deployment_soft_delete_preflight rg-test main.bicep parameters.json swedencentral "
    "cp-platform denyWriteAndDelete example/action"
)
REFUSED = (
    'ERROR: Forbidden({"error":{"code":"AuthorizationFailed","message":"The client has no '
    "authorization to perform action "
    "'Microsoft.CognitiveServices/checkDomainAvailability/action' at the subscription.\"}})"
)
INVALID = "ERROR: (BadRequest) The request is invalid."
UNVERIFIED = (
    f"Availability of {NAME} was not verified: the signed-in identity may not call "
    "Microsoft.CognitiveServices/checkDomainAvailability at the subscription scope."
)
FAILED = f"Could not check availability of {NAME}"
FAKE_AZ = """#!/bin/bash
printf '%s\\n' "$*" >>"$FAKE_AZ_CALLS"
case "$1 $2 $3" in
  "stack group show")
    if [[ " $* " == *" --query resources[].id "* ]]; then
      if [ "${FAKE_MANAGED_FAIL:-}" = 1 ]; then
        echo 'ERROR: (Forbidden) stack read refused' >&2
        exit 1
      fi
      printf '%s\\n' "${FAKE_MANAGED:-[]}"
      exit 0
    fi
    if [ "${FAKE_STACK_EXISTS:-}" = 1 ]; then echo Failed
    else echo 'ERROR: (ResourceNotFound) stack not found' >&2; exit 1; fi ;;
  "group show --name") echo /subscriptions/test-subscription/resourceGroups/rg-test ;;
  "stack-whatif group create")
    if [ "${FAKE_STACK_WHAT_IF_FAIL:-}" = 1 ]; then
      printf '%s\\n' "$FAKE_ERROR" >&2
      exit 1
    fi
    printf '%s\\n' "$FAKE_STACK_WHAT_IF" ;;
  "stack-whatif group delete") exit 0 ;;
  "deployment group what-if")
    if [ "${FAKE_WHAT_IF_FAIL:-}" = 1 ]; then
      printf '%s\\n' "${FAKE_ERROR:-ERROR: (BadRequest) Request from 192.0.2.1 rejected.}" >&2
      exit 1
    fi
    echo "WARNING: /path/main.bicep: linter warning" >&2
    if [[ " $* " == *" --no-pretty-print "* ]]; then
      printf '%s\\n' "$FAKE_WHAT_IF"
    else
      echo "Note: The result may contain false positive predictions (noise)."
    fi ;;
  "keyvault show-deleted --name")
    if [ "${FAKE_DELETED:-}" = 1 ]; then
      echo "WARNING: deleted vault notice" >&2
      echo '{}'
      exit 0
    fi
    echo "ERROR: (ResourceNotFound) The deleted vault was not found." >&2
    exit 3 ;;
  "cognitiveservices account show-deleted")
    if [ "${FAKE_DELETED:-}" = 1 ]; then echo '{}'; exit 0; fi
    echo "ERROR: (ResourceNotFound) The deleted account was not found." >&2
    exit 3 ;;
  "apim deletedservice show")
    if [ "${FAKE_DELETED:-}" = 1 ]; then echo '{}'; exit 0; fi
    echo "ERROR: (ResourceNotFound) The deleted service was not found." >&2
    exit 3 ;;
  "rest --method post")
    printf 'post\\n' >>"$FAKE_CALLS"
    printf '%s\\n' "$FAKE_REST_ERROR" >&2
    exit 1 ;;
  "provider list --output")
    echo "WARNING: provider inventory notice" >&2
    printf '%s\\n' "$FAKE_PROVIDERS" ;;
  *)
    echo "Unexpected az command: $*" >&2
    exit 2 ;;
esac
"""


def _run(
    tmp_path: Path, command: str, error: str, **overrides: str
) -> subprocess.CompletedProcess[str]:
    fake_az = tmp_path / "az"
    fake_az.write_text(FAKE_AZ, encoding="utf-8")
    fake_az.chmod(0o755)
    what_if = {"changes": [{"changeType": "Create", "resourceId": RESOURCE_ID}]}
    environment = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "FAKE_WHAT_IF": json.dumps(what_if),
        "FAKE_REST_ERROR": error,
        "FAKE_CALLS": str(tmp_path / "calls"),
        "FAKE_AZ_CALLS": str(tmp_path / "az-calls"),
        **overrides,
    }
    return subprocess.run(
        ["/bin/bash", "-c", f'source "$1"; {command}', "test", str(LIBRARY)],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (REFUSED, 0, UNVERIFIED),
        (INVALID, 1, FAILED),
    ],
)
def test_refused_name_check_leaves_the_name_unverified(
    tmp_path: Path, error: str, status: int, message: str
) -> None:
    result = _run(tmp_path, NAME_CHECK, error)
    assert result.returncode == status, result.stdout + result.stderr
    assert message in result.stderr
    assert (tmp_path / "calls").read_text(encoding="utf-8") == "post\n"


def test_soft_delete_preflight_continues_after_refused_name_check(tmp_path: Path) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED)
    assert result.returncode == 0, result.stdout + result.stderr
    assert UNVERIFIED in result.stderr


@pytest.mark.parametrize("flag", ["", "--no-pretty-print"])
def test_what_if_fake_respects_pretty_print(tmp_path: Path, flag: str) -> None:
    result = _run(tmp_path, f"command az deployment group what-if {flag} --output json", REFUSED)
    assert result.returncode == 0
    if flag:
        assert json.loads(result.stdout)["changes"][0]["resourceId"] == RESOURCE_ID
    else:
        assert result.stdout.startswith("Note: The result may contain false positive predictions")


def test_soft_delete_preflight_detects_deleted_vault_with_warning(tmp_path: Path) -> None:
    vault = RESOURCE_ID.replace(TYPE, "Microsoft.KeyVault/vaults").replace(NAME, "kv-test")
    result = _run(
        tmp_path,
        PREFLIGHT,
        REFUSED,
        FAKE_WHAT_IF=json.dumps({"changes": [{"changeType": "Create", "resourceId": vault}]}),
        FAKE_DELETED="1",
    )
    assert result.returncode == 1
    assert "Computed Key Vault name kv-test is soft-deleted" in result.stderr
    assert "Could not read computed resource names" not in result.stderr


def test_soft_delete_preflight_reports_masked_what_if_error(tmp_path: Path) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED, FAKE_WHAT_IF_FAIL="1")
    assert result.returncode == 1
    assert "Could not calculate deployment resource names for the soft-delete preflight." in (
        result.stderr
    )
    assert "ERROR: (BadRequest) Request from <ip> rejected." in result.stderr
    assert "192.0.2.1" not in result.stderr


@pytest.mark.parametrize("stack", ["cp-platform", "cp-cloud"])
@pytest.mark.parametrize(
    ("resource_type", "message"),
    [
        ("Microsoft.KeyVault/vaults", "Key Vault"),
        ("Microsoft.CognitiveServices/accounts", "Azure AI account"),
        ("Microsoft.ApiManagement/service", "API Management"),
    ],
)
def test_existing_stack_checks_new_soft_deleted_names(
    tmp_path: Path, stack: str, resource_type: str, message: str
) -> None:
    new_id = RESOURCE_ID.replace(TYPE, resource_type)
    preview = {
        "properties": {
            "changes": {
                "resourceChanges": [
                    {"changeType": "noChange", "id": RESOURCE_ID},
                    {"changeType": "create", "id": new_id},
                ]
            }
        }
    }
    result = _run(
        tmp_path,
        PREFLIGHT.replace("cp-platform", stack),
        REFUSED,
        FAKE_STACK_EXISTS="1",
        FAKE_WHAT_IF_FAIL="1",
        FAKE_STACK_WHAT_IF=json.dumps(preview),
        FAKE_DELETED="1",
    )
    assert result.returncode == 1
    assert f"Computed {message} name {NAME} is soft-deleted" in result.stderr
    calls = (tmp_path / "az-calls").read_text(encoding="utf-8")
    assert "deployment group what-if" not in calls
    assert f"/deploymentStacks/{stack}" in calls
    assert "--deny-settings-mode denyWriteAndDelete" in calls
    assert "--deny-settings-excluded-actions example/action" in calls
    assert "--action-on-unmanage deleteAll" in calls
    assert "stack-whatif group delete" in calls


@pytest.mark.parametrize("stack", ["cp-platform", "cp-cloud"])
def test_existing_stack_skips_managed_resources(tmp_path: Path, stack: str) -> None:
    preview = {
        "properties": {
            "changes": {"resourceChanges": [{"changeType": "create", "id": RESOURCE_ID}]}
        }
    }
    result = _run(
        tmp_path,
        PREFLIGHT.replace("cp-platform", stack),
        REFUSED,
        FAKE_STACK_EXISTS="1",
        FAKE_WHAT_IF_FAIL="1",
        FAKE_STACK_WHAT_IF=json.dumps(preview),
        FAKE_DELETED="1",
        FAKE_MANAGED=json.dumps([RESOURCE_ID.upper()]),
    )
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "az-calls").read_text(encoding="utf-8")
    assert "deployment group what-if" not in calls
    assert "cognitiveservices account show-deleted" not in calls


def test_first_deployment_uses_plain_what_if(tmp_path: Path) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED)
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "az-calls").read_text(encoding="utf-8")
    assert "deployment group what-if" in calls
    assert "stack-whatif group create" not in calls


@pytest.mark.parametrize("existing", ["", "1"])
def test_preflight_reports_full_masked_error_line(tmp_path: Path, existing: str) -> None:
    identifier = "12345678-1234-1234-1234-123456789abc"
    error = f"ERROR: Denied for {identifier}: " + "details " * 40 + "action was refused."
    result = _run(
        tmp_path,
        PREFLIGHT,
        REFUSED,
        FAKE_STACK_EXISTS=existing,
        FAKE_WHAT_IF_FAIL="1",
        FAKE_STACK_WHAT_IF_FAIL="1",
        FAKE_ERROR=error,
    )
    assert result.returncode == 1
    assert error.replace(identifier, "<id>") in result.stderr
    assert identifier not in result.stderr
    if existing:
        assert "stack-whatif group delete" in (tmp_path / "az-calls").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "preview",
    [
        "{}",
        '{"properties":{"error":{}}}',
        '{"properties":{"changes":{"resourceChanges":[{"changeType":"create"}]}}}',
        '{"properties":{"changes":{"resourceChanges":[{"changeType":"unsupported"}]}}}',
        '{"properties":{"changes":{"resourceChanges":[{"changeType":"unsupported",'
        '"type":"Microsoft.KeyVault/vaults"}]}}}',
        '{"properties":{"changes":{"resourceChanges":[{"changeType":"create",'
        '"id":"/subscriptions/a/resourceGroups/b/providers/Microsoft.KeyVault/vaults/[name]"}]}}}',
    ],
)
def test_existing_stack_rejects_incomplete_preview(tmp_path: Path, preview: str) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED, FAKE_STACK_EXISTS="1", FAKE_STACK_WHAT_IF=preview)
    assert result.returncode == 1
    assert "Could not read computed resource names" in result.stderr


def test_existing_stack_reports_masked_error_from_preview_result(tmp_path: Path) -> None:
    identifier = "12345678-1234-1234-1234-123456789abc"
    message = f"Denied for {identifier}: " + "details " * 40 + "action was refused."
    preview = {"properties": {"error": {"code": "Denied", "message": message}}}
    result = _run(
        tmp_path, PREFLIGHT, REFUSED, FAKE_STACK_EXISTS="1", FAKE_STACK_WHAT_IF=json.dumps(preview)
    )
    assert result.returncode == 1
    assert f"Denied: {message.replace(identifier, '<id>')}" in result.stderr
    assert identifier not in result.stderr


@pytest.mark.parametrize("overrides", [{"FAKE_MANAGED_FAIL": "1"}, {"FAKE_MANAGED": "{}"}])
def test_existing_stack_rejects_unreadable_managed_resources(
    tmp_path: Path, overrides: dict[str, str]
) -> None:
    preview = {"properties": {"changes": {"resourceChanges": []}}}
    result = _run(
        tmp_path,
        PREFLIGHT,
        REFUSED,
        FAKE_STACK_EXISTS="1",
        FAKE_STACK_WHAT_IF=json.dumps(preview),
        **overrides,
    )
    assert result.returncode == 1
    assert "Could not read managed resource names" in result.stderr


@pytest.mark.parametrize("output", ["{}", "[]", '{"changes":{}}', '{"changes":[]} {}', "invalid"])
def test_soft_delete_preflight_rejects_invalid_what_if_output(tmp_path: Path, output: str) -> None:
    result = _run(tmp_path, PREFLIGHT, REFUSED, FAKE_WHAT_IF=output)
    assert result.returncode == 1
    assert "Could not read computed resource names from the deployment preflight." in result.stderr


def test_provider_preflight_ignores_successful_warning(tmp_path: Path) -> None:
    result = _run(
        tmp_path,
        "cp_deployment_provider_preflight platform",
        REFUSED,
        FAKE_PROVIDERS=provider_inventory_json("platform"),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: provider inventory notice" in result.stderr


@pytest.mark.parametrize("status", [0, 3])
def test_capture_output_preserves_stdin_and_separates_success_diagnostics(status: int) -> None:
    script = """
source "$1"
probe() {
  read -r value
  printf 'output: %s\\n' "$value"
  printf 'diagnostic\\n' >&2
  return "$2"
}
cp_capture_output probe ignored "$2" <<<"input"
"""
    result = subprocess.run(
        ["/bin/bash", "-c", script, "test", str(LIBRARY), str(status)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == status
    assert result.stdout == ("output: input\n" + ("diagnostic\n" if status else ""))
    assert result.stderr == ("diagnostic\n" if status == 0 else "")
