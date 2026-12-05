#!/usr/bin/env bash
# Usage: /azure tier-b-site-down <run>
# Removes the Azure Local site while retaining its reusable SQL image.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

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
  local removed=0 state registry disk_name remaining resources leftovers
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  case "$state" in
    deploying|accepted|running|creating|updating)
      remaining="$(cp_remaining)"
      (( remaining > 0 )) || return 1
      cp_wait "Tier B site stack deployment" "$remaining" tier_b_site_stack_finished \
      "$TIER_B_SITE_STACK" "$RG_SITE" || return 1
      ;;
  esac
  disk_name="sqlimg${CP_RUN_ID#r}"
  if ! tier_b_site_cleanup_import_disk "$disk_name"; then
    echo "Could not remove the SQL image import disk."
    return 1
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
  if [ -n "$leftovers" ]; then
    printf '%s\n' "$leftovers" | while IFS=$'\t' read -r type name; do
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

tier_b_site_stack_finished() {
  local current_state
  current_state="$(cp_stack_state "$1" "$2")" || return 1
  case "$current_state" in
    deploying|accepted|running|creating|updating) return 1 ;;
    *) return 0 ;;
  esac
}

tier_b_site_cluster_absent() {
  ! az aksarc show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --only-show-errors --output none >/dev/null 2>&1
}

main "$@" 2>&1 | cp_sanitise
