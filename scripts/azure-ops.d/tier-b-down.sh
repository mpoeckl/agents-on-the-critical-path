#!/usr/bin/env bash
# Usage: /azure tier-b-down <run>
# Removes the LocalBox deployment resources, host stack and temporary password secret.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

tier_b_cleanup_targets() {
  local run="$1" resources custom_id
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  custom_id="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.extendedlocation/customlocations")
    | select((.name | ascii_downcase) == "jumpstart") | .id
  ' <<<"$resources" | head -n 1)"
  jq -r --arg run "$run" --arg custom "$custom_id" '
    def layer_ok: (((.tags // {}).layer // "") == "" or ((.tags // {}).layer == "tier-b"));
    def on_custom:
      ($custom != "")
      and ((.properties.extendedLocation.name // "") == $custom
        or (.properties.customLocationId // "") == $custom
        or (.properties.customLocation.id // "") == $custom);
    def rank:
      (.type | ascii_downcase) as $type
      | if $type == "microsoft.hybridcontainerservice/provisionedclusters"
          or $type == "microsoft.hybridcontainerservice/provisionedclusters/agentpools" then 10
        elif $type == "microsoft.kubernetes/connectedclusters" then 20
        elif $type == "microsoft.azurestackhci/virtualmachines" then 30
        elif $type == "microsoft.azurestackhci/galleryimages" then 40
        elif $type == "microsoft.azurestackhci/logicalnetworks" then 50
        elif $type == "microsoft.extendedlocation/customlocations" then 60
        elif $type == "microsoft.resourceconnector/appliances" then 70
        elif $type == "microsoft.azurestackhci/clusters"
          or ($type | startswith("microsoft.azurestackhci/clusters/")) then 80
        elif $type == "microsoft.hybridcompute/machines" then 90
        elif $type == "microsoft.keyvault/vaults"
          or ($type | startswith("microsoft.keyvault/vaults/")) then 100
        elif $type == "microsoft.storage/storageaccounts" then 110
        else 75 end;
    [
      .[] as $resource
      | select($resource | layer_ok)
      | select(
          (($resource.type | ascii_downcase) == "microsoft.azurestackhci/clusters"
            and ($resource.name | ascii_downcase) == "localboxcluster")
          or (($resource.type | ascii_downcase) == "microsoft.hybridcompute/machines"
            and (["azlhost1","azlhost2"] | index($resource.name | ascii_downcase)) != null)
          or (($resource.type | ascii_downcase) == "microsoft.extendedlocation/customlocations"
            and ($resource.name | ascii_downcase) == "jumpstart")
          or (($resource.type | ascii_downcase) == "microsoft.resourceconnector/appliances"
            and (((($resource.name | ascii_downcase) | test("^(localbox|jumpstart)"))
              or ($resource.tags.run == $run)) or
              (($resource.properties.hostResourceId // "") == $custom)))
          or (($resource.type | ascii_downcase) == "microsoft.keyvault/vaults"
            and ($resource.name | ascii_downcase | test("^localbox-kv-[a-z0-9]{5}$")))
          or (($resource.type | ascii_downcase) == "microsoft.storage/storageaccounts"
            and ($resource.name | ascii_downcase | test("^localboxdiagsa[a-z0-9]{5}$")))
          or (($resource.type | ascii_downcase) == "microsoft.kubernetes/connectedclusters"
            and ($resource.name | ascii_downcase) == "localbox-aks")
          or (($resource.type | ascii_downcase) == "microsoft.hybridcontainerservice/provisionedclusters"
            and (($resource.name | ascii_downcase) == "localbox-aks" or ($resource | on_custom)))
          or (($resource.type | ascii_downcase) == "microsoft.azurestackhci/virtualmachines"
            and ($resource | on_custom))
          or (($resource.type | ascii_downcase) == "microsoft.azurestackhci/galleryimages"
            and ($resource | on_custom))
          or (($resource.type | ascii_downcase) == "microsoft.azurestackhci/logicalnetworks"
            and ($resource | on_custom))
          or ((($resource.tags // {}).run == $run)
            and (($resource.type | ascii_downcase) == "microsoft.azurestackhci/virtualmachines"
              or ($resource.type | ascii_downcase) == "microsoft.azurestackhci/galleryimages"
              or ($resource.type | ascii_downcase) == "microsoft.azurestackhci/logicalnetworks"
              or ($resource.type | ascii_downcase) == "microsoft.hybridcontainerservice/provisionedclusters"
              or ($resource.type | ascii_downcase) == "microsoft.kubernetes/connectedclusters"))
        )
      | [$resource, ($resource | rank)]
    ]
    | sort_by(.[1])
    | .[][0] | [.type, .name, .id] | @tsv
  ' <<<"$resources"
}

tier_b_remove_localbox_roles() {
  local resources assignments provider_id machine_ids assignment role machine machine_id failed=0
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  provider_id="$(az group show --name "$RG_SITE" \
    --query tags.cpAzureLocalProviderObjectId -o tsv --only-show-errors 2>/dev/null || true)"
  machine_ids=""
  for machine in AzLHOST1 AzLHOST2; do
    machine_id="$(az connectedmachine show --resource-group "$RG_SITE" --name "$machine" \
      --query identity.principalId -o tsv --only-show-errors 2>/dev/null || true)"
    [ -z "$machine_id" ] || machine_ids+="${machine_ids:+,}${machine_id}"
  done
  assignments="$(az role assignment list --resource-group "$RG_SITE" --all -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  while IFS=$'\t' read -r assignment role; do
    [ -n "$assignment" ] || continue
    if az role assignment delete --ids "$assignment" --only-show-errors >/dev/null 2>&1; then
      printf 'Removed resource: Microsoft.Authorization/roleAssignments %s\n' "$role"
    else
      printf 'Could not remove resource: Microsoft.Authorization/roleAssignments %s\n' "$role"
      failed=1
    fi
  done < <(jq -r --arg provider "${provider_id,,}" --arg machines "$machine_ids" '
    ($machines | split(",") | map(ascii_downcase)) as $ids
    | .[]
    | ((.roleDefinitionId // "" | ascii_downcase | split("/") | last)) as $role
    | select(
        ($role == "f5819b54-e033-4d82-ac66-4fec3cbf3f4c" and
          ((.principalId // "" | ascii_downcase) == $provider))
        or (($role == "865ae368-6a45-4bd1-8fbf-0d5151f56fc1"
          or $role == "4633458b-17de-408a-b874-0445c86b69e6"
          or $role == "c99c945f8bd14fb1a90301460aae6068")
          and ((.principalId // "" | ascii_downcase) as $principal | $ids | index($principal) != null))
      )
    | [(.id // ""), $role] | @tsv
  ' <<<"$assignments")
  [ "$failed" -eq 0 ]
}

tier_b_resource_absent() {
  tier_b_resource_absent_id "$1"
}

tier_b_resource_absent_id() {
  local id="$1" resources
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  ! jq -e --arg id "${id,,}" '.[] | select((.id | ascii_downcase) == $id)' \
    <<<"$resources" >/dev/null
}

tier_b_remove_resource() {
  local type="$1" name="$2" id="$3" remaining wait_for
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || {
    printf 'Could not remove resource before the deadline: %s %s\n' "$type" "$name"
    return 1
  }
  wait_for="${TIER_B_DELETE_WAIT_SECONDS:-300}"
  (( wait_for <= remaining )) || wait_for="$remaining"
  if ! timeout "$wait_for" az resource delete --ids "$id" --only-show-errors \
    >/dev/null 2>&1; then
    printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
    return 1
  fi
  if cp_wait "resource deletion" "$wait_for" tier_b_resource_absent_id "$id"; then
    printf 'Removed resource: %s %s\n' "$type" "$name"
    return 0
  fi
  printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
  return 1
}

tier_b_secret_remove() {
  local name="$1" vault_name="$2"
  if az keyvault secret show --vault-name "$vault_name" --name "$name" \
    --query id -o tsv --only-show-errors >/dev/null 2>&1; then
    if az keyvault secret delete --vault-name "$vault_name" --name "$name" \
      --only-show-errors >/dev/null 2>&1; then
      printf 'Removed resource: Microsoft.KeyVault/vaults/secrets %s\n' "$name"
      return 0
    fi
    printf 'Could not remove resource: Microsoft.KeyVault/vaults/secrets %s\n' "$name"
    return 1
  fi
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-b-down <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init
  cp_deadline 60
  local run="$1" target type name id remaining removed=0 failed=0 targets_json
  TIER_B_STACK="$(tier_b_stack_name "$run")"
  CP_RUN_ID="$run"
  export CP_RUN_ID
  tier_b_remove_localbox_roles || failed=1
  local -a targets=()
  targets_json="$(tier_b_cleanup_targets "$run")" || return 1
  mapfile -t targets <<<"$targets_json"
  for target in "${targets[@]}"; do
    IFS=$'\t' read -r type name id <<<"$target"
    [ -n "$id" ] || continue
    if tier_b_remove_resource "$type" "$name" "$id"; then
      removed=1
    else
      failed=1
    fi
  done

  if [ "$(cp_stack_state "$TIER_B_STACK" "$RG_SITE")" != not-found ]; then
    if cp_stack_down "$TIER_B_STACK" "$RG_SITE"; then
      printf 'Removed resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
      removed=1
    else
      printf 'Could not remove resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
      failed=1
    fi
  fi

  local secret_name="tierb-${run}-admin" key_vault_name=""
  local platform_state
  platform_state="$(cp_stack_state cp-platform "$RG_PLATFORM" 2>/dev/null || echo not-found)"
  if [ "$platform_state" = succeeded ]; then
    TIER_B_KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId |
      jq -er 'select(type == "string" and length > 0)' 2>/dev/null || true)"
    key_vault_name="${TIER_B_KEY_VAULT_ID##*/}"
    if [ -n "$key_vault_name" ]; then
      tier_b_secret_remove "$secret_name" "$key_vault_name" || failed=1
    fi
  fi

  local leftovers
  leftovers="$(tier_b_cleanup_targets "$run" 2>/dev/null || true)"
  if [ -n "$leftovers" ]; then
    while IFS=$'\t' read -r type name _; do
      [ -z "$type" ] || printf 'Remaining resource: %s %s\n' "$type" "$name"
    done <<<"$leftovers"
    failed=1
  fi
  if [ "$(cp_stack_state "$TIER_B_STACK" "$RG_SITE" 2>/dev/null || echo unknown)" != not-found ]; then
    printf 'Remaining resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
    failed=1
  fi
  if [ "$failed" -ne 0 ]; then
    echo "Tier B cleanup is incomplete."
    return 1
  fi
  if [ "$removed" -eq 0 ]; then
    echo "Tier B run already removed."
  else
    echo "Tier B resources removed."
  fi
}

main "$@" 2>&1 | cp_sanitise
