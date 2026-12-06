#!/usr/bin/env bash
# Usage: /azure tier-b-down <run>
# Removes the LocalBox deployment resources, host stack and temporary password secret.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

TIER_B_ROLE_CLEANUP=false
declare -a TIER_B_ROLE_PRINCIPALS=()

tier_b_read_localbox_principals() {
  local resources tags provider_id machine_id principal_id
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  tags="$(az group show --name "$RG_SITE" --query tags -o json --only-show-errors)" || {
    echo "Could not read resource group tags for LocalBox role cleanup."
    return 1
  }
  provider_id="$(jq -r '.cpAzureLocalProviderObjectId // empty' <<<"$tags")"
  if [[ ! "$provider_id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
    echo "Role cleanup skipped: the owner setup tags are missing."
    return 0
  fi
  TIER_B_ROLE_PRINCIPALS=("$provider_id")
  while IFS=$'\t' read -r machine_id; do
    [ -n "$machine_id" ] || continue
    principal_id="$(az resource show --ids "$machine_id" --query identity.principalId \
      -o tsv --only-show-errors)" || {
      echo "Could not read a LocalBox machine identity before cleanup."
      return 1
    }
    if [[ "$principal_id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
      TIER_B_ROLE_PRINCIPALS+=("$principal_id")
    fi
  done < <(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.hybridcompute/machines")
    | select((.name | ascii_downcase) == "azlhost1" or (.name | ascii_downcase) == "azlhost2")
    | .id // empty
  ' <<<"$resources")
  TIER_B_ROLE_CLEANUP=true
}

tier_b_remove_localbox_roles() {
  [ "$TIER_B_ROLE_CLEANUP" = true ] || return 0
  local assignments scope assignment role failed=0
  scope="$(az group show --name "$RG_SITE" --query id -o tsv --only-show-errors)" || {
    echo "Could not read the resource group scope for LocalBox role cleanup."
    return 1
  }
  # Principal names are not needed, and filling them would call Microsoft Graph, which the
  # pipeline identity cannot read and whose token it may no longer be able to obtain.
  assignments="$(az role assignment list --scope "$scope" --fill-principal-name false \
    -o json --only-show-errors)" || {
    echo "Could not list role assignments at the resource group scope; LocalBox cleanup is incomplete."
    return 1
  }
  local principal_json
  principal_json="$(printf '%s\n' "${TIER_B_ROLE_PRINCIPALS[@]}" | jq -Rsc 'split("\n") | map(ascii_downcase)')"
  while IFS=$'\t' read -r assignment role; do
    [ -n "$assignment" ] || continue
    if az role assignment delete --ids "$assignment" --only-show-errors >/dev/null 2>&1; then
      printf 'Removed resource: Microsoft.Authorization/roleAssignments %s\n' "$role"
    else
      printf 'Could not remove resource: Microsoft.Authorization/roleAssignments %s\n' "$role"
      failed=1
    fi
  done < <(jq -r --arg scope "${scope,,}" --argjson principals "$principal_json" '
    .[]
    | select((.scope // "" | ascii_downcase) == $scope)
    | select((.principalId // "" | ascii_downcase) as $principal
      | $principals | index($principal) != null)
    | [(.id // ""), (.roleDefinitionName // .roleDefinitionId // "unknown")] | @tsv
  ' <<<"$assignments")
  [ "$failed" -eq 0 ]
}

tier_b_resource_absent_id() {
  local id="$1" resources
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  ! jq -e --arg id "${id,,}" '.[] | select((.id | ascii_downcase) == $id)' \
    <<<"$resources" >/dev/null
}

tier_b_remove_resource() {
  local type="$1" name="$2" id="$3" remaining wait_for response status code
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || {
    printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
    return 1
  }
  wait_for="${TIER_B_DELETE_WAIT_SECONDS:-300}"
  (( wait_for <= remaining )) || wait_for="$remaining"
  if response="$(timeout "$wait_for" az resource delete --ids "$id" --only-show-errors 2>&1)"; then
    :
  else
    status=$?
    if [ "$status" -eq 124 ]; then
      printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
      return 1
    fi
    code="$(grep -Eo '\([A-Za-z0-9]+\)' <<<"$response" | head -n 1 || true)"
    if [ -n "$code" ]; then
      printf 'Could not remove resource: %s %s [%s]\n' "$type" "$name" "${code:1:${#code}-2}"
    else
      printf 'Could not remove resource: %s %s\n' "$type" "$name"
    fi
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
  tier_b_disable_admin_secret "$1"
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
  local run="$1" target type name id removed=0 failed=0 targets_json site_stack stacks
  local stack_state stack_resource_ids='[]' resources_json='[]' skipped_ids='[]'
  local stack_removed=false post_stack_resources='[]'
  TIER_B_STACK="$(tier_b_stack_name "$run")"
  CP_RUN_ID="$run"
  export CP_RUN_ID
  site_stack="cp-tierb-site-${run}"
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  if jq -e --arg name "$site_stack" 'any(.[]; .name == $name)' <<<"$stacks" >/dev/null; then
    bash "$(dirname "${BASH_SOURCE[0]}")/tier-b-site-down.sh" "$run" || return 1
  fi
  tier_b_read_localbox_principals || return 1
  stack_state="$(cp_stack_state "$TIER_B_STACK" "$RG_SITE")" || return 1
  if [ "$stack_state" != not-found ]; then
    stack_resource_ids="$(az stack group show --name "$TIER_B_STACK" --resource-group "$RG_SITE" \
      --query 'resources[].id' -o json --only-show-errors)" || {
      echo "Could not read resources managed by the host stack."
      return 1
    }
    resources_json="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || {
      echo "Could not read resources managed by the host stack."
      return 1
    }
    # The resource list of the group exceeds the size limit of a single command-line argument,
    # so jq reads it from standard input.
    skipped_ids="$(jq -c --argjson stack_ids "$stack_resource_ids" '
      ($stack_ids | map(strings | ascii_downcase)) as $ids
      | [.[]? as $resource
        | select(
            ($ids | index(($resource.id // "") | ascii_downcase)) != null
            or ($ids | index(($resource.managedBy // "") | ascii_downcase)) != null
          )
        | $resource.id // empty]
    ' <<<"$resources_json")" || return 1
  fi
  local -a targets=()
  targets_json="$(tier_b_cleanup_targets "$run")" || return 1
  mapfile -t targets <<<"$targets_json"
  for target in "${targets[@]}"; do
    IFS=$'\t' read -r type name id <<<"$target"
    [ -n "$id" ] || continue
    if jq -e --arg id "${id,,}" 'any(.[]; ascii_downcase == $id)' \
      <<<"$skipped_ids" >/dev/null; then
      continue
    fi
    if tier_b_remove_resource "$type" "$name" "$id"; then
      removed=1
    else
      failed=1
    fi
  done

  if [ "$stack_state" != not-found ]; then
    if cp_stack_down "$TIER_B_STACK" "$RG_SITE"; then
      printf 'Removed resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
      removed=1
      stack_removed=true
    else
      printf 'Could not remove resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
      failed=1
    fi
  fi

  if [ "$stack_removed" = true ] && [ "$skipped_ids" != '[]' ]; then
    post_stack_resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || {
      echo "Could not verify host stack resources after removal."
      failed=1
      post_stack_resources='[]'
    }
    for target in "${targets[@]}"; do
      IFS=$'\t' read -r type name id <<<"$target"
      [ -n "$id" ] || continue
      jq -e --arg id "${id,,}" 'any(.[]; ascii_downcase == $id)' \
        <<<"$skipped_ids" >/dev/null || continue
      jq -e --arg id "${id,,}" 'any(.[]; (.id // "" | ascii_downcase) == $id)' \
        <<<"$post_stack_resources" >/dev/null || continue
      if tier_b_remove_resource "$type" "$name" "$id"; then
        removed=1
      else
        failed=1
      fi
    done
  fi

  tier_b_remove_localbox_roles || failed=1

  local secret_name="tierb-${run}-admin"
  local platform_state
  platform_state="$(cp_stack_state cp-platform "$RG_PLATFORM" 2>/dev/null || echo not-found)"
  if [ "$platform_state" != not-found ]; then
    TIER_B_KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId |
      jq -er 'select(type == "string" and length > 0)' 2>/dev/null || true)"
    if [ -n "$TIER_B_KEY_VAULT_ID" ]; then
      tier_b_secret_remove "$secret_name" || failed=1
    else
      echo "Could not read the platform Key Vault ID to disable the Tier B secret."
      failed=1
    fi
  fi

  local leftovers
  leftovers="$(tier_b_cleanup_targets "$run")" || {
    echo "Could not verify remaining LocalBox resources."
    failed=1
  }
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
