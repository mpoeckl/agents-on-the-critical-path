#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-down <run>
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

tier_b_secret_remove() {
  tier_b_disable_admin_secret "$1"
}

tier_b_cleanup_gate() {
  local run="$1" resources targets blockers type name id eligible remaining orphan orphan_failed
  local previous="" changed=$SECONDS stall="${CP_STALL_SECONDS:-1200}" interval="${CP_WAIT_INTERVAL:-15}" delay
  [[ "$stall" =~ ^[1-9][0-9]*$ && "$interval" =~ ^[0-9]+$ ]] || return 1
  while true; do
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 2
    resources="$(tier_b_timed_az "$remaining" resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || {
      [ "$(cp_remaining)" -gt 0 ] && return 1
      return 2
    }
    targets="$(tier_b_cleanup_targets "$run")" || return 1
    blockers="$(jq -r --arg rg "$RG_SITE" --arg targets "$targets" '
      ($targets | split("\n") | map(split("\t") | .[2] // "" | ascii_downcase)) as $ids
      | [if type != "array" then error("Invalid resource list") else .[] end
      | (.type // "" | ascii_downcase) as $type
      | (.id // "" | ascii_downcase) as $id
      | ((.extendedLocation.name // "" | ascii_downcase)
          | endswith("/resourcegroups/" + ($rg | ascii_downcase) + "/providers/microsoft.extendedlocation/customlocations/jumpstart")) as $on_custom
      | (($ids | index($id)) != null) as $eligible
      | select(
          ($on_custom and $type != "microsoft.extendedlocation/customlocations")
          or ($eligible and ([
            "microsoft.azurestackhci/logicalnetworks",
            "microsoft.azurestackhci/storagecontainers",
            "microsoft.azurestackhci/galleryimages",
            "microsoft.azurestackhci/networkinterfaces",
            "microsoft.azurestackhci/virtualmachines",
            "microsoft.azurestackhci/virtualmachineinstances",
            "microsoft.hybridcontainerservice/provisionedclusters",
            "microsoft.hybridcontainerservice/provisionedclusters/agentpools"
          ] | index($type)) != null)
        )
      | [.type, .name, .id, ($eligible | tostring), ($ids | index($id) // 999999)]]
      | sort_by(.[4]) | .[] | .[0:4] | @tsv
    ' <<<"$resources")" || return 1
    [ -n "$blockers" ] || return 0
    if [ "$blockers" != "$previous" ]; then
      previous="$blockers"
      changed=$SECONDS
    elif (( SECONDS - changed >= stall )); then
      echo "Tier B cleanup stalled: blocking resources have not changed."
      while IFS=$'\t' read -r type name _; do
        printf 'Remaining resource: %s %s\n' "$type" "$name"
      done <<<"$blockers"
      return 4
    fi
    orphan=false
    if ! jq -e 'any(.[]; (.type | ascii_downcase) == "microsoft.extendedlocation/customlocations" and (.name | ascii_downcase) == "jumpstart")
      and any(.[]; (.type | ascii_downcase) == "microsoft.resourceconnector/appliances" and (.name | ascii_downcase | test("^(localbox|jumpstart)")))' \
      <<<"$resources" >/dev/null; then orphan=true; fi
    orphan_failed=false
    while IFS=$'\t' read -r type name id eligible; do
      printf 'Blocking resource: %s %s\n' "$type" "$name"
      if [ "$eligible" = true ]; then
        if ! TIER_B_ORPHAN="$orphan" tier_b_remove_resource "$type" "$name" "$id"; then
          if [ "$orphan" = true ] && [ "$(cp_remaining)" -gt 0 ]; then
            if [[ "${TIER_B_DELETE_LAST_CODE,,}" =~ ^(conflict|resourceinuse|operationinprogress|anotheroperationinprogress)$ ]] &&
              tier_b_orphan_lower_rank_remains "$type" "$id" "$resources"; then
              printf 'Retrying in-use resource %s %s after lower-ranked resources are removed.\n' "$type" "$name"
            else
              printf 'Remaining resource: %s %s\n' "$type" "$name"
              printf 'Manual action for %s %s: remove the resource in the Azure portal; open a support request if the provider refuses.\n' "$type" "$name"
              orphan_failed=true
            fi
          fi
        fi
      fi
    done <<<"$blockers"
    [ "$orphan_failed" = false ] || return 1
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 2
    (( SECONDS - changed < stall )) || continue
    delay="$interval"
    (( delay <= remaining )) || delay="$remaining"
    (( delay <= stall - (SECONDS - changed) )) || delay=$((stall - (SECONDS - changed)))
    cp_sleep "$delay" || return $?
  done
}

tier_b_cleanup_continue() {
  printf 'Tier B cleanup reached the maximum run time; resume with tier-b-down %s.\n' "$1"
  return 75
}

tier_b_gate_or_finish() {
  local run="$1" status=0
  tier_b_cleanup_gate "$run" || status=$?
  [ "$status" -ne 0 ] || return 0
  if [ "$status" -eq 2 ]; then
    tier_b_cleanup_continue "$run" || return $?
  else
    echo "Tier B cleanup is incomplete."
  fi
  return "$status"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-b-down <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init
  cp_deadline 60
  local run="$1" target type name id failed=0 targets_json site_stack stacks
  local stack_state stack_resource_ids='[]' resources_json='[]' skipped_ids='[]' orphan=false stack_remaining=false status=0
  TIER_B_STACK="$(tier_b_stack_name "$run")"
  CP_RUN_ID="$run"
  export CP_RUN_ID
  site_stack="cp-tierb-site-${run}"
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  if jq -e --arg name "$site_stack" 'any(.[]; .name == $name)' <<<"$stacks" >/dev/null; then
    bash "$(dirname "${BASH_SOURCE[0]}")/tier-b-site-down.sh" "$run" || status=$?
    if (( status != 0 )); then
      if (( status == 75 )); then tier_b_cleanup_continue "$run"; return $?; fi
      return "$status"
    fi
  fi
  cp_deadline 60
  TIER_B_DELETE_ERROR_DETAIL=true
  export TIER_B_DELETE_ERROR_DETAIL
  tier_b_read_localbox_principals || return 1
  tier_b_remove_localbox_roles || {
    printf 'LocalBox role cleanup is incomplete. Run ./deploy.sh tier-b-down %s again.\n' "$run"
    return 1
  }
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
  if ! grep -qi '^Microsoft.ExtendedLocation/customLocations[[:space:]]' <<<"$targets_json" ||
    ! grep -qi '^Microsoft.ResourceConnector/appliances[[:space:]]' <<<"$targets_json"; then
    orphan=true
  fi
  mapfile -t targets <<<"$targets_json"
  for target in "${targets[@]}"; do
    IFS=$'\t' read -r type name id <<<"$target"
    [ -n "$id" ] || continue
    case "${type,,}" in
      microsoft.extendedlocation/customlocations|microsoft.resourceconnector/appliances|microsoft.azurestackhci/clusters)
        tier_b_gate_or_finish "$run" || return $? ;;
    esac
    if jq -e --arg id "${id,,}" 'any(.[]; ascii_downcase == $id)' \
      <<<"$skipped_ids" >/dev/null; then
      continue
    fi
    TIER_B_ORPHAN="$orphan" tier_b_remove_resource "$type" "$name" "$id" || true
  done

  tier_b_gate_or_finish "$run" || return $?
  if [ "$stack_state" != not-found ]; then
    if cp_stack_down "$TIER_B_STACK" "$RG_SITE"; then
      printf 'Removed resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
    else
      printf 'Could not remove resource: Microsoft.Resources/deploymentStacks %s\n' "$TIER_B_STACK"
    fi
  fi

  targets_json="$(tier_b_cleanup_targets "$run")" || return 1
  orphan=false
  if ! grep -qi '^Microsoft.ExtendedLocation/customLocations[[:space:]]' <<<"$targets_json" ||
    ! grep -qi '^Microsoft.ResourceConnector/appliances[[:space:]]' <<<"$targets_json"; then
    orphan=true
  fi
  mapfile -t targets <<<"$targets_json"
  for target in "${targets[@]}"; do
    IFS=$'\t' read -r type name id <<<"$target"
    [ -n "$id" ] || continue
    case "${type,,}" in
      microsoft.extendedlocation/customlocations|microsoft.resourceconnector/appliances|microsoft.azurestackhci/clusters)
        tier_b_gate_or_finish "$run" || return $? ;;
    esac
    TIER_B_ORPHAN="$orphan" tier_b_remove_resource "$type" "$name" "$id" || true
  done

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
    stack_remaining=true
  fi
  if [ "$failed" -ne 0 ]; then
    if { [ -n "$leftovers" ] || [ "$stack_remaining" = true ]; } && [ "$(cp_remaining)" -eq 0 ]; then
      tier_b_cleanup_continue "$run" || return $?
      return 75
    fi
    echo "Tier B cleanup is incomplete."
    return 1
  fi
  echo "Tier B resources removed."
}

main "$@" 2>&1 | cp_sanitise
