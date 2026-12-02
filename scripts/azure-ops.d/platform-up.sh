#!/usr/bin/env bash
# Usage: /azure platform-up
# Creates or updates the platform layer stack cp-platform
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATH="$root/.tools/bin:$PATH"
export PATH

excluded_actions=(
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete
  Microsoft.Network/virtualNetworks/peer/action
  Microsoft.Network/virtualNetworks/join/action
  Microsoft.Network/privateDnsZones/join/action
  Microsoft.Authorization/roleAssignments/write
  Microsoft.Authorization/roleAssignments/delete
  Microsoft.Compute/virtualMachines/start/action
  Microsoft.Compute/virtualMachines/deallocate/action
  Microsoft.Compute/virtualMachines/runCommand/action
  Microsoft.ContainerRegistry/registries/importImage/action
  Microsoft.ContainerRegistry/registries/generateCredentials/action
  Microsoft.KeyVault/vaults/secrets/write
)

build_parameters() {
  local generation="$1" destination="$2" bicep_bin="${CP_BICEP_BIN:-bicep}"
  if ! AZURE_LOCATION="$CP_LOCATION" CP_GENERATION="$generation" \
    "$bicep_bin" build-params "$root/infra/platform/test.bicepparam" --stdout 2>/dev/null |
    jq -er '.parametersJson | select(type == "string" and length > 0)' \
      >"$destination" 2>/dev/null; then
    cp_fail "Could not compile platform parameters."
  fi
}

cleanup_parameters() {
  [ -z "${parameters_file:-}" ] || rm -f -- "$parameters_file"
}

pipeline_principal_id() {
  local client_id="${AZURE_CLIENT_ID:-}" principal_id
  [ -n "$client_id" ] || cp_fail "Required Azure environment setting is missing: AZURE_CLIENT_ID"
  principal_id="$(az identity list --resource-group "$RG_PLATFORM" \
    --query "[?clientId=='$client_id'].principalId | [0]" -o tsv --only-show-errors)"
  [ -n "$principal_id" ] && [ "$principal_id" != "None" ] ||
    cp_fail "The pipeline identity was not found in the platform resource group."
  printf '%s\n' "$principal_id"
}

ensure_role() {
  local principal_id="$1" group_id="$2" role="$3" exists
  exists="$(az role assignment list --assignee-object-id "$principal_id" --scope "$group_id" \
    --query "[?roleDefinitionName=='$role'].id | [0]" -o tsv --only-show-errors)"
  if [ -z "$exists" ] || [ "$exists" = "None" ]; then
    az role assignment create --assignee-object-id "$principal_id" \
      --assignee-principal-type ServicePrincipal --role "$role" --scope "$group_id" \
      --output none --only-show-errors
  fi
}

update_stack() {
  local parameters_file="$1" generation="$2" remaining status
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The platform stack update exceeded its deadline."
  if CP_NEW_GENERATION="${generation#g}" timeout "$remaining" bash -c '
    source "$1"
    shift
    cp_stack_up "$@"
  ' bash "$root/scripts/azure-ops.d/lib.sh" cp-platform "$RG_PLATFORM" \
    "$root/infra/platform/main.bicep" "$parameters_file" denyWriteAndDelete \
    "${excluded_actions[@]}"; then
    return 0
  else
    status=$?
    [ "$status" -ne 124 ] || cp_fail "The platform stack update exceeded its deadline."
    return "$status"
  fi
}

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure platform-up"
  cp_init
  cp_deadline 75
  local started="$SECONDS" group_id principal_id generation outputs output_names rows
  group_id="$(az group show --name "$RG_PLATFORM" --query id -o tsv --only-show-errors)"
  [ -n "$group_id" ] && [ "$group_id" != "None" ] ||
    cp_fail "The platform resource group could not be read."
  principal_id="$(pipeline_principal_id)"
  ensure_role "$principal_id" "$group_id" "Azure Deployment Stack Owner"
  ensure_role "$principal_id" "$group_id" "Resource Policy Contributor"

  generation="$(cp_generation cp-platform "$RG_PLATFORM")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || cp_fail "The platform generation is invalid."
  parameters_file="$(mktemp)"
  trap cleanup_parameters EXIT
  build_parameters "$generation" "$parameters_file"
  update_stack "$parameters_file" "$generation" >/dev/null

  cp_stack_output cp-platform "$RG_PLATFORM" suffix >/dev/null
  outputs="$(az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs -o json --only-show-errors)"
  output_names="$(jq -r 'keys[]' <<<"$outputs")"
  rows="$(sed -E 's/$/\tlisted/' <<<"$output_names")"
  printf 'Generation: %s\nDuration: %s seconds\n' "$generation" "$((SECONDS - started))"
  printf '%s' "$rows" | cp_table "Output name" "Status"
}

main "$@" 2>&1 | cp_sanitise
