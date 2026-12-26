from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.infra.test_cloud_site import ROOT

SITE_LIB = ROOT / "scripts/azure-ops.d/_site.sh"


def run_shell(
    script: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed executable, scripts are test fixtures
        ["/bin/bash", "-c", script, "bash", str(SITE_LIB)],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CP_WAIT_INTERVAL": "0", "CP_STALL_SECONDS": "1"} | (extra_env or {}),
        timeout=10,
    )


@pytest.mark.parametrize("fail_extension", [False, True])
@pytest.mark.parametrize("extension_version", ["", "1.9.4"])
def test_site_install_extensions_pins_k8s_extension_and_propagates_failure(
    fail_extension: bool,
    extension_version: str,
) -> None:
    result = run_shell(
        r"""
source "$1"
cp_az_extension() {
  printf '%s %s\n' "$1" "$2"
  if [ "$1" = k8s-extension ] && [ "$FAIL_EXTENSION" = 1 ]; then return 7; fi
}
site_install_extensions
""",
        {
            "FAIL_EXTENSION": "1" if fail_extension else "0",
            "CP_K8S_EXTENSION_VERSION": extension_version,
        },
    )
    assert result.returncode == (7 if fail_extension else 0)
    assert result.stdout.splitlines()[-1] == f"k8s-extension {extension_version or '1.9.5'}"


@pytest.mark.parametrize("failure", ["", "flux", "extension"])
def test_site_cluster_removal_deletes_flux_extension_and_cluster(
    tmp_path: Path, failure: str
) -> None:
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
CP_SITE_CLUSTER_NAME=arc-cp-r1a2b3c
az() {
  printf '%s\n' "$*" >&3
  case "$1 $2 $3" in
    "connectedk8s list "*)
      if [ -f "$STATE_DIR/cluster-deleted" ]; then echo '[]'; else
        echo '[{"id":"/cluster","name":"arc-cp-r1a2b3c","tags":{"run":"r1a2b3c"}}]'
      fi ;;
    "k8s-configuration flux list") echo '[{"name":"platform"},{"name":"release"}]' ;;
    "k8s-extension list "*) echo '[{"name":"flux"},{"name":"other"}]' ;;
    "k8s-configuration flux delete")
      if [ "$FAILURE" = flux ]; then echo 'ERROR: (Forbidden) denied' >&2; return 1; fi ;;
    "k8s-extension delete "*)
      if [ "$FAILURE" = extension ]; then echo 'ERROR: (Forbidden) denied' >&2; return 1; fi ;;
    "resource delete --ids") : > "$STATE_DIR/cluster-deleted" ;;
    *) ;;
  esac
}
site_remove_cluster
""",
        {"STATE_DIR": str(tmp_path), "FAILURE": failure},
    )
    assert result.returncode == (0 if not failure else 1), result.stdout + result.stderr
    commands = result.stdout.splitlines()
    flux = [
        i for i, line in enumerate(commands) if line.startswith("k8s-configuration flux delete")
    ]
    extensions = [i for i, line in enumerate(commands) if line.startswith("k8s-extension delete")]
    cluster = next(i for i, line in enumerate(commands) if line.startswith("resource delete --ids"))
    assert len(flux) == len(extensions) == 2
    assert all("--force" in commands[i] for i in flux + extensions)
    assert max(flux) < min(extensions) <= max(extensions) < cluster
    assert any(line.startswith("connectedk8s list") for line in commands[cluster + 1 :])


def test_site_cluster_removal_treats_missing_cluster_as_success() -> None:
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
az() {
  printf '%s\n' "$*" >&3
  echo 'ERROR: (ResourceNotFound) connected cluster not found' >&2
  return 1
}
site_remove_cluster
""",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "connectedk8s list --resource-group rg-site -o json --only-show-errors"
    ]


def test_run_cleanup_verifies_run_scoped_residuals_without_deleting() -> None:
    # Verification is read-only and reports only run-owned resources in the shared group.
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
RG_SITE=rg-site
az() {
  printf '%s\n' "$*" >&3
  case "$1 $2 $3" in
    "account show --query") echo sub ;;
    "resource list --resource-group")
      echo '[{"id":"/disk","type":"Microsoft.Compute/disks",
        "name":"osdisk-cp-site-r1a2b3c-0","tags":{"run":"r1a2b3c"}},
        {"id":"/hub","type":"Microsoft.Network/virtualNetworks",
        "name":"hub","tags":{"layer":"platform"}}]' ;;
    "identity list --resource-group")
      echo '[{"name":"id-cp-site-r1a2b3c",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}]' ;;
    "role assignment list")
      echo '[{"id":"/assignments/run","scope":"/subscriptions/sub/resourcegroups/rg-site",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
        {"id":"/assignments/other-group","scope":"/subscriptions/sub/resourceGroups/rg-other",
        "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
        {"id":"/assignments/unknown","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        "principalType":"Unknown","description":"cp-run=r1a2b3c/t123456"},
        {"id":"/assignments/unrelated","scope":"/subscriptions/sub/resourceGroups/rg-site",
        "principalId":"cccccccc-cccc-cccc-cccc-cccccccccccc","principalType":"Unknown"}]' ;;
    "identity federated-credential list") echo '[{"name":"boundary-gateway-r1a2b3c"}]' ;;
    "network vnet peering")
      echo '[{"id":"/hub/peer-platform-to-site-r1a2b3c",
        "name":"peer-platform-to-site-r1a2b3c",
        "properties":{"remoteVirtualNetwork":{"id":"/site-r1a2b3c"}}}]' ;;
    *) echo '{}' ;;
  esac
}
site_tagged_resources
""",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert any(
        line.startswith("/assignments/run\tMicrosoft.Authorization/roleAssignments")
        for line in lines
    )
    assert any(
        line.startswith("/assignments/unknown\tMicrosoft.Authorization/roleAssignments")
        for line in lines
    )
    assert not any(line.startswith("/assignments/unrelated\t") for line in lines)
    assert not any(line.startswith("/assignments/other-group\t") for line in lines)
    assert any(line.startswith("boundary-gateway-r1a2b3c\t") for line in lines)
    assert any(line.startswith("osdisk-cp-site-r1a2b3c-0\t") for line in lines)
    assert any(line.startswith("/hub/peer-platform-to-site-r1a2b3c\t") for line in lines)
    assert not any(" delete " in line for line in lines)
    assert not any(line.startswith("rest --method delete") for line in lines)


def test_unlabelled_unknown_role_report_is_scoped_and_accepts_nested_scopes() -> None:
    result = run_shell(
        r"""
source "$1"
RG_SITE=rg-site
site_unlabelled_unknown_role_assignments "$ASSIGNMENTS" \
  /subscriptions/sub/resourceGroups/rg-site
""",
        {
            "ASSIGNMENTS": (
                '[{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                "Microsoft.KeyVault/vaults/kv/providers/Microsoft.Authorization/"
                'roleAssignments/unknown","scope":"/subscriptions/sub/resourceGroups/'
                'RG-SITE/providers/Microsoft.KeyVault/vaults/kv/secrets/secret",'
                '"principalType":"Unknown"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-other/providers/'
                'Microsoft.Authorization/roleAssignments/outside","scope":'
                '"/subscriptions/sub/resourceGroups/rg-other","principalType":"Unknown"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                'Microsoft.Authorization/roleAssignments/labelled","scope":'
                '"/subscriptions/sub/resourceGroups/rg-site","principalType":"Unknown",'
                '"description":"cp-run=r1a2b3c/role"},'
                '{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/'
                'Microsoft.Authorization/roleAssignments/known","scope":'
                '"/subscriptions/sub/resourceGroups/rg-site","principalType":"ServicePrincipal"}]'
            )
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.KeyVault/"
        "vaults/kv/providers/Microsoft.Authorization/roleAssignments/unknown\t"
        "/subscriptions/sub/resourceGroups/RG-SITE/providers/Microsoft.KeyVault/"
        "vaults/kv/secrets/secret\tUnknown\treview and remove manually"
    ]


def test_unlabelled_unknown_role_report_rejects_malformed_candidate() -> None:
    result = run_shell(
        r"""
source "$1"
site_unlabelled_unknown_role_assignments "$ASSIGNMENTS" \
  /subscriptions/sub/resourceGroups/rg-site
""",
        {
            "ASSIGNMENTS": (
                '[{"id":"/invalid","scope":"/subscriptions/sub/resourceGroups/rg-site",'
                '"principalType":"Unknown"}]'
            )
        },
    )
    assert result.returncode == 1
    assert result.stdout == ""
    assert "Could not validate unlabelled Unknown role assignments." in result.stderr


@pytest.mark.parametrize("vault_group", ["rg-site", "rg-other", "discovery-failed"])
def test_site_run_cleanup_removes_assignments_before_stack_and_secrets_after(
    tmp_path: Path,
    vault_group: str,
) -> None:
    # Direct cleanup replaces redeployment and is confined to the shared resource group.
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
SITE_STACK=cp-site-r1a2b3c
RG_SITE=rg-site
RG_PLATFORM=rg-site
RG_CLOUD=rg-site
cp_stack_state() { echo succeeded; }
cp_stack_settle() { :; }
site_stack_setting() {
  [ "$VAULT_GROUP" != discovery-failed ] || return 1
  echo "\"/subscriptions/sub/resourceGroups/$VAULT_GROUP/providers/"\
"Microsoft.KeyVault/vaults/kv-test\""
}
site_remove_cluster() { echo 'cluster delete' >&3; }
cp_stack_down() {
  [ "$CP_STACK_NO_WAIT" = true ] || return 1
  : > "$STATE_DIR/stack-deleted"; echo 'stack delete' >&3
}
az() {
  printf '%s\n' "$*" >&3
  case "$1 $2 $3" in
    "account show --query") echo sub ;;
    "resource list --resource-group")
      if [ "$VAULT_GROUP" = discovery-failed ] && [ ! -f "$STATE_DIR/stack-deleted" ]; then
        echo 'ERROR: (AuthorizationFailed) vault discovery denied' >&2
        return 1
      fi
      if [ -f "$STATE_DIR/stack-deleted" ] && [ ! -f "$STATE_DIR/disk-deleted" ]; then
        disk='{"id":"/disk","type":"Microsoft.Compute/disks","name":"disk-r1a2b3c","tags":{"run":"r1a2b3c"}},'
      else disk=''; fi
      vault=/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.KeyVault/vaults/kv-test
      workspace=/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.OperationalInsights
      workspace+=/workspaces/logs
      echo "[$disk{\"id\":\"/hub\",\"type\":\"Microsoft.Network/virtualNetworks\",
        \"name\":\"hub\",\"tags\":{\"layer\":\"platform\"}},
        {\"id\":\"$vault\",\"type\":\"Microsoft.KeyVault/vaults\",
        \"name\":\"kv-test\",\"tags\":{\"layer\":\"platform\"}},
        {\"id\":\"$workspace\",\"type\":\"Microsoft.OperationalInsights/workspaces\",
        \"name\":\"logs\",\"tags\":{\"layer\":\"platform\"}}]" ;;
    "identity list --resource-group")
      if [ -f "$STATE_DIR/stack-deleted" ]; then echo '[]'; else
        echo '[{"name":"id-cp-site-r1a2b3c",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}]'
      fi ;;
    "role assignment list")
      if [ -f "$STATE_DIR/stack-deleted" ]; then
        unowned_id=/subscriptions/sub/resourceGroups/rg-site/providers/
        unowned_id+=Microsoft.Authorization/roleAssignments/unowned-unknown
        echo '[{"id":"'"$unowned_id"'",
          "scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalType":"Unknown"}]'
      else
        echo '[{"id":"/assignments/run","scope":"/subscriptions/sub/resourcegroups/rg-site",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
          {"id":"/assignments/other-group","scope":"/subscriptions/sub/resourceGroups/rg-other",
          "principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"},
          {"id":"/assignments/unknown","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","principalType":"Unknown",
          "description":"cp-run=r1a2b3c/t123456"},
          {"id":"/assignments/unrelated","scope":"/subscriptions/sub/resourceGroups/rg-site",
          "principalId":"cccccccc-cccc-cccc-cccc-cccccccccccc","principalType":"Unknown"}]'
      fi ;;
    "identity federated-credential list")
      if [ -f "$STATE_DIR/stack-deleted" ]; then echo '[]'
      else echo '[{"name":"boundary-gateway-r1a2b3c"}]'; fi ;;
    "network vnet peering")
      if [ -f "$STATE_DIR/peering-deleted" ]; then echo '[]'; else
        echo '[{"id":"/peer-old","name":"peer-platform-to-site-r333333",
          "properties":{"remoteVirtualNetwork":{"id":"/deleted"}}},
          {"id":"/peer-unrelated","name":"unrelated","properties":
          {"remoteVirtualNetwork":{"id":"/deleted"}}}]'
      fi ;;
    "resource show --ids") echo 'ERROR: (ResourceNotFound) not found' >&2; return 1 ;;
    "resource delete --ids")
      case "$4" in
        /disk) : > "$STATE_DIR/disk-deleted" ;;
        /peer-old) : > "$STATE_DIR/peering-deleted" ;;
      esac ;;
    *) ;;
  esac
}
site_remove_run
""",
        {"STATE_DIR": str(tmp_path), "VAULT_GROUP": vault_group},
    )
    assert result.returncode == (0 if vault_group == "rg-site" else 1), (
        result.stdout + result.stderr
    )
    commands = result.stdout.splitlines()
    role_deletes = [
        i for i, line in enumerate(commands) if line.startswith("role assignment delete")
    ]
    stack = commands.index("stack delete")
    disk = next(
        i for i, line in enumerate(commands) if line.startswith("resource delete --ids /disk")
    )
    secret_deletes = [
        i for i, line in enumerate(commands) if line.startswith("rest --method delete")
    ]
    assert len(role_deletes) == 2 and max(role_deletes) < stack < disk
    assert "unowned-unknown" in result.stderr
    assert "possible deleted identity; review and remove manually" in result.stderr
    assert not any(
        "role assignment delete --ids" in line and "unowned-unknown" in line for line in commands
    )
    assert not any(
        "role assignment delete --ids /assignments/unrelated" in line for line in commands
    )
    assert not any(
        "role assignment delete --ids /assignments/other-group" in line for line in commands
    )
    assert any("role assignment delete --ids /assignments/run" in line for line in commands)
    assert any("resource delete --ids /peer-old" in line for line in commands)
    assert not any("resource delete --ids /peer-unrelated" in line for line in commands)
    assert not any(
        line.startswith("resource delete --ids ")
        and ("Microsoft.KeyVault/vaults" in line or "Microsoft.OperationalInsights" in line)
        for line in commands
    )
    if vault_group == "rg-site":
        assert len(secret_deletes) == 3 and all(i > stack for i in secret_deletes)
    elif vault_group == "rg-other":
        assert not secret_deletes
        assert "vault is outside the resource group" in result.stderr + result.stdout
    else:
        assert not secret_deletes
        assert "Could not discover the site run vault" in result.stderr + result.stdout
        assert "vault discovery denied" in result.stderr + result.stdout
    assert (
        next(
            i
            for i, line in enumerate(commands)
            if line.startswith("identity federated-credential delete")
        )
        < stack
    )
