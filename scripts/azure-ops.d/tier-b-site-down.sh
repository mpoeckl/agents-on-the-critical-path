#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-site-down <run>
# Removes the Azure Local site while retaining its reusable SQL image.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

tier_b_site_sql_instances() {
  local run="$1"
  jq -r --arg run "$run" --arg sql "sql-t${run#r}" --arg site_sql "sql-tb${run#r}" '
    .[] as $r
    | select(($r.type | ascii_downcase) == "microsoft.azurearcdata/sqlserverinstances")
    | select((["", "tier-b", "tier-b-site"] | index(($r.tags // {}).layer // "")) != null)
    | select((($r.tags // {}).run // $run) == $run)
    | select([$sql, $site_sql] | any(. as $prefix
        | $r.name == $prefix or ($r.name | startswith($prefix + "_"))))
    | $r | [.type, .name, .id] | @tsv
  '
}

tier_b_site_remove_sql_instance() {
  local type="$1" name="$2" id="$3" remaining wait_for started stop elapsed next_progress=60
  local retried=false interval="${CP_WAIT_INTERVAL:-15}"
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  wait_for="${TIER_B_SQL_DELETE_WAIT_SECONDS:-600}"
  (( wait_for <= remaining )) || wait_for="$remaining"
  started="$SECONDS"
  stop=$((started + wait_for))
  tier_b_delete_resource "$type" "$name" "$id" "$wait_for" true || return 1
  while true; do
    remaining=$((stop - SECONDS))
    if (( remaining > 0 )) && tier_b_resource_absent_id "$id" "$remaining"; then
      printf 'Removed resource: %s %s\n' "$type" "$name"
      return 0
    fi
    elapsed=$((SECONDS - started))
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || return 1
    if [ "$retried" = false ] && (( elapsed * 2 >= wait_for )); then
      retried=true
      tier_b_delete_resource "$type" "$name" "$id" "$remaining" true || return 1
      continue
    fi
    if (( elapsed >= next_progress )); then
      printf 'Waiting for SQL Server instance removal (%ss elapsed).\n' "$elapsed"
      next_progress=$((elapsed + 60))
    fi
    cp_keep_signed_in
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || return 1
    if (( remaining < interval )); then
      cp_sleep "$remaining"
    else
      cp_sleep "$interval"
    fi
  done
}

tier_b_site_remove_sql_instances() {
  local instances="$1" type name id
  while IFS=$'\t' read -r type name id; do
    [ -n "$id" ] || continue
    tier_b_site_remove_sql_instance "$type" "$name" "$id" || true
    removed=1
  done <<<"$instances"
}

tier_b_site_remove_leftovers() {
  local run="$1" resources targets orphan=false type name id
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  targets="$(tier_b_cleanup_targets "$run" tier-b-site)" || return 1
  if ! jq -e 'any(.[]; (.type | ascii_downcase) == "microsoft.extendedlocation/customlocations" and (.name | ascii_downcase) == "jumpstart")
    and any(.[]; (.type | ascii_downcase) == "microsoft.resourceconnector/appliances" and (.name | ascii_downcase | test("^(localbox|jumpstart)")))' \
    <<<"$resources" >/dev/null; then
    orphan=true
  fi
  while IFS=$'\t' read -r type name id; do
    [ -n "$id" ] || continue
    case "${type,,}" in
      microsoft.azurearcdata/sqlserverinstances|microsoft.azurestackhci/galleryimages) continue ;;
    esac
    if [ "${type,,}" = "microsoft.azurestackhci/virtualmachineinstances" ]; then
      # VM instances require the Azure Local VM delete command even when their parents exist.
      TIER_B_ORPHAN=true tier_b_remove_resource "$type" "$name" "$id" || {
        printf 'Remaining Tier B site resource: %s %s\n' "$type" "$name"
        return 1
      }
    else
      TIER_B_ORPHAN="$orphan" tier_b_remove_resource "$type" "$name" "$id" || {
        printf 'Remaining Tier B site resource: %s %s\n' "$type" "$name"
        return 1
      }
    fi
  done <<<"$targets"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-b-site-down <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init
  cp_deadline 60
  CP_RUN_ID="$1"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  tier_b_load_platform || return 1
  local removed=0 state registry disk_name remaining resources leftovers extension_status status=0
  local sql_instances sql_leftovers type name
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  if ! tier_b_site_stack_state_final "$state"; then
    cp_stack_settle "$TIER_B_SITE_STACK" "$RG_SITE" || return $?
    state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  fi
  disk_name="sqlimg${CP_RUN_ID#r}"
  if ! tier_b_site_cleanup_import_disk "$disk_name"; then
    echo "Could not remove the SQL image import disk."
    return 1
  fi
  if az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --only-show-errors --output none >/dev/null 2>&1; then
    extension_status=0
    tier_b_site_policy_extension_absent || extension_status=$?
    if [ "$extension_status" -eq 2 ]; then
      echo "Could not read the policy extension state."
      return 1
    elif [ "$extension_status" -eq 1 ]; then
      tier_b_site_delete_policy_extension || {
        echo "Could not remove the policy extension."
        return 1
      }
      removed=1
    fi
  fi
  if [ "$state" != not-found ]; then
    CP_STACK_NO_WAIT=true cp_stack_down "$TIER_B_SITE_STACK" "$RG_SITE" || status=$?
    if (( status != 0 )); then
      case "$status" in 4|75) return "$status" ;; esac
      if az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
        --only-show-errors --output none >/dev/null 2>&1; then
        az aksarc delete --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
          --yes --only-show-errors --output none >/dev/null || return 1
      fi
      CP_STACK_NO_WAIT=true cp_stack_down "$TIER_B_SITE_STACK" "$RG_SITE" || return $?
    fi
    removed=1
  fi

  if az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --only-show-errors --output none >/dev/null 2>&1; then
    az aksarc delete --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
      --yes --only-show-errors --output none >/dev/null || return 1
    removed=1
  fi
  remaining="$(cp_remaining)"
  if (( remaining > 1 )); then
    cp_wait "Azure Local cluster removal" "$remaining" tier_b_site_cluster_absent || true
  fi
  if [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" != not-found ]; then
    echo "Tier B site stack removal is incomplete."
    return 1
  fi

  tier_b_site_remove_leftovers "$CP_RUN_ID" || {
    echo "Tier B site cleanup is incomplete."
    return 1
  }
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  sql_instances="$(tier_b_site_sql_instances "$CP_RUN_ID" <<<"$resources")" || return 1
  tier_b_site_remove_sql_instances "$sql_instances"

  registry="$(cp_stack_output cp-platform "$RG_PLATFORM" registryLoginServer |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_SITE_TOKEN="tierb-${CP_RUN_ID}"
  if az acr token show --name "$TIER_B_SITE_TOKEN" --registry "${registry%%.*}" \
    --resource-group "$RG_PLATFORM" --only-show-errors --output none >/dev/null 2>&1; then
    az acr token delete --name "$TIER_B_SITE_TOKEN" --registry "${registry%%.*}" \
      --resource-group "$RG_PLATFORM" --yes --only-show-errors >/dev/null
    removed=1
  fi

  # shellcheck disable=SC2034
  TIER_B_KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  tier_b_disable_admin_secret "tierb-${CP_RUN_ID}-sql" || return 1
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  sql_instances="$(tier_b_site_sql_instances "$CP_RUN_ID" <<<"$resources")" || return 1
  tier_b_site_remove_sql_instances "$sql_instances"
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  leftovers="$(jq -r --arg run "$CP_RUN_ID" '
    .[] | select((.tags // {}).layer == "tier-b-site" and (.tags // {}).run == $run)
    | select((.type | ascii_downcase) != "microsoft.azurestackhci/galleryimages")
    | [.type, .name] | @tsv
  ' <<<"$resources")"
  sql_leftovers="$(tier_b_site_sql_instances "$CP_RUN_ID" <<<"$resources")" || return 1
  if [ -n "$leftovers" ] || [ -n "$sql_leftovers" ]; then
    printf '%s\n' "$leftovers" "$sql_leftovers" | cut -f1,2 | sort -u | while IFS=$'\t' read -r type name; do
      [ -n "$type" ] || continue
      printf 'Remaining Tier B site resource: %s %s\n' "$type" "$name"
    done
    echo "Tier B site cleanup is incomplete."
    return 1
  fi
  if az disk show --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1; then
    echo "Tier B SQL image import disk remains."
    return 1
  fi
  if az acr token show --name "tierb-${CP_RUN_ID}" --registry "${registry%%.*}" \
    --resource-group "$RG_PLATFORM" --only-show-errors --output none >/dev/null 2>&1; then
    echo "Tier B registry token remains."
    return 1
  fi
  if [ "$removed" -eq 0 ]; then
    echo "Tier B site run already removed."
  else
    echo "Tier B site resources removed; reusable SQL image retained."
  fi
}

tier_b_site_cluster_absent() {
  ! az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --only-show-errors --output none >/dev/null 2>&1
}

main "$@" 2>&1 | cp_sanitise
