from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.infra.test_cloud_site import ROOT

SITE_LIB = ROOT / "scripts/azure-ops.d/_site.sh"


def run_shell(
    script: str, extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script, "bash", str(SITE_LIB)],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | (extra_env or {}),
        timeout=10,
    )


def test_site_cluster_removal_deletes_flux_extension_and_cluster() -> None:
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
      echo '[{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.Kubernetes/connectedClusters/arc-cp-r1a2b3c","name":"arc-cp-r1a2b3c","tags":{"run":"r1a2b3c"}}]'
      ;;
    "k8s-configuration flux list") echo '[{"name":"platform"},{"name":"release"}]' ;;
    *) ;;
  esac
}
site_remove_cluster
""",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    commands = result.stdout.splitlines()
    flux_deletes = [line for line in commands if line.startswith("k8s-configuration flux delete")]
    assert len(flux_deletes) == 2
    extension_delete = next(
        index for index, line in enumerate(commands) if line.startswith("k8s-extension delete")
    )
    cluster_delete = next(
        index for index, line in enumerate(commands) if line.startswith("resource delete --ids")
    )
    assert "--force" in commands[extension_delete]
    assert commands.index(flux_deletes[0]) < extension_delete < cluster_delete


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


def test_run_cleanup_removes_run_scoped_residuals_and_orphan_hub_peering() -> None:
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
SITE_STACK=cp-site-r1a2b3c
RG_SITE=rg-site
RG_PLATFORM=rg-platform
RG_CLOUD=rg-cloud
CP_KEY_VAULT_ID=''
az() {
  printf '%s\n' "$*" >&3
  case "$1 $2 $3" in
    "resource list --resource-group")
      group=''
      for ((i=1; i<=$#; i++)); do
        if [ "${!i}" = --resource-group ]; then j=$((i + 1)); group="${!j}"; fi
      done
      if [ "$group" = rg-site ]; then
        cat <<'JSON'
[{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.Compute/disks/osdisk-cp-site-r1a2b3c-0","type":"Microsoft.Compute/disks","name":"osdisk-cp-site-r1a2b3c-0","tags":{"run":"r1a2b3c","layer":"site"}}]
JSON
      elif [ "$group" = rg-platform ]; then
        cat <<'JSON'
[{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.KeyVault/vaults/kv-test","type":"Microsoft.KeyVault/vaults","name":"kv-test","tags":{"layer":"platform"}},{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.OperationalInsights/workspaces/logs","type":"Microsoft.OperationalInsights/workspaces","name":"logs","tags":{"layer":"platform"}},{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.Network/virtualNetworks/hub","type":"Microsoft.Network/virtualNetworks","name":"hub","tags":{"layer":"platform"}}]
JSON
      else
        echo '[]'
      fi
      ;;
    "identity list "*) echo '[{"name":"id-cp-site-r1a2b3c","principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}]' ;;
    "role assignment list")
      echo '[{"id":"/assignments/run","principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","principalName":"site","roleDefinitionName":"Contributor"},{"id":"/assignments/unknown","principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","principalName":"Unknown","roleDefinitionName":"Contributor"}]'
      ;;
    "identity federated-credential list") echo '[{"name":"boundary-gateway-r1a2b3c"}]' ;;
    "identity federated-credential delete"*|"role assignment delete"*|"resource delete "*|"rest --method delete") ;;
    "network vnet peering"*)
      echo '[{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.Network/virtualNetworks/hub/virtualNetworkPeerings/to-old-site","name":"to-old-site","properties":{"remoteVirtualNetwork":{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.Network/virtualNetworks/deleted"}}}]'
      ;;
    "resource show "*)
      echo 'ERROR: (ResourceNotFound) remote VNet not found' >&2
      return 1
      ;;
    *) echo '{}' ;;
  esac
}
site_tagged_resources
""",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    commands = result.stdout.splitlines()
    assert any(
        line.startswith("/assignments/run\tMicrosoft.Authorization/roleAssignments")
        for line in commands
    )
    assert any(
        line.startswith("/assignments/unknown\tMicrosoft.Authorization/roleAssignments")
        for line in commands
    )
    assert any(line.startswith("boundary-gateway-r1a2b3c\t") for line in commands)
    assert any(line.startswith("osdisk-cp-site-r1a2b3c-0\t") for line in commands)
    assert any(
        line.startswith(
            "/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.Network/"
            "virtualNetworks/hub/virtualNetworkPeerings/to-old-site\t"
        )
        for line in commands
    )
    assert not any(" delete " in line for line in commands)
    assert not any(line.startswith("rest --method delete") for line in commands)


def test_site_run_cleanup_removes_assignments_before_stack_and_secrets_after(
    tmp_path: Path,
) -> None:
    result = run_shell(
        r"""
source "$1"
exec 3>&1
CP_RUN_ID=r1a2b3c
SITE_STACK=cp-site-r1a2b3c
RG_SITE=rg-site
RG_PLATFORM=rg-platform
RG_CLOUD=rg-cloud
CP_WAIT_INTERVAL=0
cp_stack_state() { echo succeeded; }
cp_stack_settle() { :; }
site_remove_cluster() { printf '%s\n' 'cluster delete' >&3; }
cp_stack_down() { : > "$STACK_DELETED"; printf '%s\n' 'stack delete' >&3; }
az() {
  printf '%s\n' "$*" >&3
  case "$1 $2 $3" in
    "account show --query") echo test-subscription ;;
    "resource list --resource-group")
      group=''
      for ((i=1; i<=$#; i++)); do
        if [ "${!i}" = --resource-group ]; then j=$((i + 1)); group="${!j}"; fi
      done
      if [ "$group" = rg-site ] && [ -f "$STACK_DELETED" ] && [ ! -f "$DISK_DELETED" ]; then
        echo '[{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.Compute/disks/osdisk-cp-site-r1a2b3c-0","type":"Microsoft.Compute/disks","name":"osdisk-cp-site-r1a2b3c-0","tags":{"run":"r1a2b3c","layer":"site"}}]'
      elif [ "$group" = rg-platform ]; then
        echo '[{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.KeyVault/vaults/kv-test","type":"Microsoft.KeyVault/vaults","name":"kv-test","tags":{"layer":"platform"}},{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.Network/virtualNetworks/hub","type":"Microsoft.Network/virtualNetworks","name":"hub","tags":{"layer":"platform"}}]'
      else
        echo '[]'
      fi
      ;;
    "identity list --resource-group")
      if [ -f "$STACK_DELETED" ]; then echo '[]'
      else echo '[{"name":"id-cp-site-r1a2b3c","principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","tags":{"run":"r1a2b3c"}}'; fi
      ;;
    "role assignment list")
      if [ -f "$STACK_DELETED" ]; then echo '[]'
      else echo '[{"id":"/assignments/run","principalId":"aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa","principalName":"site"},{"id":"/assignments/unknown","principalId":"bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb","principalName":"Unknown"}]'; fi
      ;;
    "role assignment delete --ids") ;;
    "identity federated-credential list")
      if [ -f "$STACK_DELETED" ]; then echo '[]'
      else echo '[{"name":"boundary-gateway-r1a2b3c"}]'; fi
      ;;
    "identity federated-credential delete") ;;
    "resource delete --ids"*)
      if [[ "$*" == *"Microsoft.Compute/disks"* ]]; then : > "$DISK_DELETED"; fi
      if [[ "$*" == *"virtualNetworkPeerings"* ]]; then : > "$PEERING_DELETED"; fi
      ;;
    "network vnet peering list")
      if [ -f "$PEERING_DELETED" ]; then echo '[]'
      else echo '[{"id":"/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.Network/virtualNetworks/hub/virtualNetworkPeerings/to-old-site","name":"to-old-site","properties":{"remoteVirtualNetwork":{"id":"/subscriptions/sub/resourceGroups/rg-site/providers/Microsoft.Network/virtualNetworks/deleted"}}}]'; fi
      ;;
    "resource show --ids")
      echo 'ERROR: (ResourceNotFound) remote VNet not found' >&2
      return 1
      ;;
    "rest --method delete") ;;
    *) echo '{}' ;;
  esac
}
site_remove_run
""",
        {
            "STACK_DELETED": str(tmp_path / "stack-deleted"),
            "DISK_DELETED": str(tmp_path / "disk-deleted"),
            "PEERING_DELETED": str(tmp_path / "peering-deleted"),
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    commands = result.stdout.splitlines()
    role_delete = next(
        index for index, line in enumerate(commands) if line.startswith("role assignment delete")
    )
    stack_delete = commands.index("stack delete")
    disk_delete = next(
        index for index, line in enumerate(commands) if "Microsoft.Compute/disks" in line
    )
    secret_deletes = [
        index for index, line in enumerate(commands) if line.startswith("rest --method delete")
    ]
    assert role_delete < stack_delete < disk_delete
    assert len(secret_deletes) == 3
    assert all(index > stack_delete for index in secret_deletes)
    assert commands.index("identity federated-credential delete") < stack_delete
    assert not any(
        "resource delete --ids /subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.KeyVault"
        in line
        or "resource delete --ids /subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.OperationalInsights"
        in line
        for line in commands
    )
