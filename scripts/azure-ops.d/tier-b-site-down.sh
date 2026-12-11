#!/usr/bin/env bash
# Usage: /azure tier-b-site-down <run>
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

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-b-site-down <run>"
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
  local removed=0 state registry disk_name remaining resources leftovers extension_status
  local sql_instances sql_leftovers type name id
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  if ! tier_b_site_stack_state_final "$state"; then
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 1
    cp_wait "Tier B site stack operation ($state)" "$remaining" tier_b_site_stack_finished || return 1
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
    cp_stack_down "$TIER_B_SITE_STACK" "$RG_SITE" || {
      if az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
        --only-show-errors --output none >/dev/null 2>&1; then
        az aksarc delete --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
          --yes --only-show-errors --output none >/dev/null || return 1
      fi
      cp_stack_down "$TIER_B_SITE_STACK" "$RG_SITE" || return 1
    }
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

  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  sql_instances="$(tier_b_site_sql_instances "$CP_RUN_ID" <<<"$resources")" || return 1
  while IFS=$'\t' read -r type name id; do
    [ -n "$id" ] || continue
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 1
    if ! timeout "$remaining" az resource delete --ids "$id" --only-show-errors >/dev/null 2>&1; then
      printf 'Could not remove resource: %s %s\n' "$type" "$name"
      return 1
    fi
    printf 'Removed resource: %s %s\n' "$type" "$name"
    removed=1
  done <<<"$sql_instances"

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
  leftovers="$(jq -r --arg run "$CP_RUN_ID" '
    .[] | select((.tags // {}).layer == "tier-b-site" and (.tags // {}).run == $run)
    | select((.type | ascii_downcase) != "microsoft.azurestackhci/galleryimages")
    | [.type, .name] | @tsv
  ' <<<"$resources")"
  sql_leftovers="$(tier_b_site_sql_instances "$CP_RUN_ID" <<<"$resources")" || return 1
  if [ -n "$leftovers" ] || [ -n "$sql_leftovers" ]; then
    printf '%s\n' "$leftovers" "$sql_leftovers" | while IFS=$'\t' read -r type name _; do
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
