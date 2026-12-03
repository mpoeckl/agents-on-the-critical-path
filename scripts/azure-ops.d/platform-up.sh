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
  Microsoft.Network/virtualNetworkGateways/join/action
  Microsoft.Authorization/roleAssignments/write
  Microsoft.Authorization/roleAssignments/delete
  Microsoft.Compute/virtualMachines/start/action
  Microsoft.Compute/virtualMachines/deallocate/action
  Microsoft.Compute/virtualMachines/runCommand/action
  Microsoft.ContainerRegistry/registries/importImage/action
  Microsoft.ContainerRegistry/registries/push/write
  Microsoft.ContainerRegistry/registries/generateCredentials/action
  Microsoft.KeyVault/vaults/secrets/write
  Microsoft.KeyVault/vaults/keys/write
  Microsoft.OperationalInsights/workspaces/sharedKeys/action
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

temporary_files=()

new_temporary_file() {
  new_temporary_file_path="$(mktemp)"
  chmod 600 "$new_temporary_file_path"
  temporary_files+=("$new_temporary_file_path")
}

cleanup_platform_files() {
  local path
  for path in "${temporary_files[@]}"; do
    rm -f -- "$path"
  done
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

ensure_pull_token_password() {
  local outputs="$1" registry_login_server key_vault_id token_name secret_resource_id
  local secret_details secret_exists current_expiry now_epoch renewal_threshold
  local secret_state expiry_epoch expiry_date credentials_file password_file body_file
  registry_login_server="$(jq -er '.registryLoginServer.value | strings' <<<"$outputs")"
  key_vault_id="$(jq -er '.keyVaultId.value | strings' <<<"$outputs")"
  token_name="$(jq -er '.pullTokenName.value | strings' <<<"$outputs")"
  secret_resource_id="${key_vault_id}/secrets/registry-pull-password"
  now_epoch="$(date -u +%s)"
  renewal_threshold=$((now_epoch + 10 * 24 * 60 * 60))

  if secret_details="$(az resource show --ids "$secret_resource_id" \
    --api-version 2023-07-01 --query '{name:name,expiry:properties.attributes.exp}' \
    --output json --only-show-errors 2>&1)"; then
    secret_exists="$(jq -r '.name // empty' <<<"$secret_details")"
    current_expiry="$(jq -r '.expiry // empty' <<<"$secret_details")"
  elif grep -Eiq 'ResourceNotFound|could not be found|NotFound' <<<"$secret_details"; then
    secret_exists=""
    current_expiry=""
  else
    cp_fail "Could not read the site pull token secret attributes."
  fi

  if [ -n "$secret_exists" ] && [[ "$current_expiry" =~ ^[0-9]+$ ]] &&
    (( current_expiry > renewal_threshold )); then
    secret_state="current"
    expiry_epoch="$current_expiry"
  else
    if [ -n "$secret_exists" ]; then
      secret_state="renewed"
    else
      secret_state="created"
    fi
    expiry_epoch="$(date -u -d '+30 days' +%s)"
    expiry_date="$(date -u -d "@$expiry_epoch" '+%Y-%m-%dT%H:%M:%SZ')"
    new_temporary_file
    credentials_file="$new_temporary_file_path"
    new_temporary_file
    password_file="$new_temporary_file_path"
    new_temporary_file
    body_file="$new_temporary_file_path"

    if ! az acr token credential generate --name "$token_name" \
      --registry "${registry_login_server%%.*}" --resource-group "$RG_PLATFORM" \
      --password1 --expiration-in-days 30 --output json --only-show-errors \
      >"$credentials_file"; then
      cp_fail "Could not renew the site pull token password."
    fi
    if ! jq -er '.passwords[] | select(.name == "password1") | .value | strings | select(length > 0)' \
      "$credentials_file" >"$password_file"; then
      cp_fail "Could not read the generated site pull token password."
    fi
    jq -n --rawfile value "$password_file" --argjson expiry "$expiry_epoch" \
      '{properties:{value:($value | sub("\\n$";"")),attributes:{enabled:true,exp:$expiry}}}' \
      >"$body_file"
    az rest --method put \
      --url "https://management.azure.com${secret_resource_id}?api-version=2023-07-01" \
      --headers Content-Type=application/json --body "@$body_file" \
      --output none --only-show-errors
  fi

  expiry_date="$(date -u -d "@$expiry_epoch" '+%Y-%m-%d')"
  pull_token_status_row="$(printf '%s\t%s (%s)' registry-pull-password "$secret_state" "$expiry_date")"
}

deallocate_build_machine() {
  local outputs="$1" machine_name power_state remaining
  machine_name="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs")" ||
    cp_fail "The build machine name is missing from platform outputs."
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The build machine power state check exceeded its deadline."
  power_state="$(timeout "$remaining" az vm get-instance-view --resource-group "$RG_PLATFORM" \
    --name "$machine_name" --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    --output tsv --only-show-errors)" || cp_fail "Could not read the build machine power state."
  case "$power_state" in
    PowerState/deallocated) ;;
    PowerState/running|PowerState/stopped|PowerState/starting|PowerState/stopping|PowerState/deallocating)
      remaining="$(cp_remaining)"
      (( remaining > 0 )) || cp_fail "The build machine deallocation exceeded its deadline."
      timeout "$remaining" az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine_name" \
        --output none --only-show-errors || cp_fail "Could not deallocate the build machine."
      power_state="PowerState/deallocated"
      ;;
    *) cp_fail "The build machine power state is unavailable." ;;
  esac
  build_machine_status_row="$(printf 'build machine power state\t%s' "${power_state#PowerState/}")"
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
  trap cleanup_platform_files EXIT
  new_temporary_file
  parameters_file="$new_temporary_file_path"
  build_parameters "$generation" "$parameters_file"
  update_stack "$parameters_file" "$generation" >/dev/null

  outputs="$(az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs -o json --only-show-errors)"
  deallocate_build_machine "$outputs"
  cp_stack_output cp-platform "$RG_PLATFORM" suffix >/dev/null
  output_names="$(jq -r 'keys[]' <<<"$outputs")"
  rows="$(sed -E 's/$/\tlisted/' <<<"$output_names")"
  rows+=$'\n'"$build_machine_status_row"
  ensure_pull_token_password "$outputs"
  rows+=$'\n'"$pull_token_status_row"
  printf 'Generation: %s\nDuration: %s seconds\n' "$generation" "$((SECONDS - started))"
  printf '%s' "$rows" | cp_table "Output name" "Status"
}

main "$@" 2>&1 | cp_sanitise
