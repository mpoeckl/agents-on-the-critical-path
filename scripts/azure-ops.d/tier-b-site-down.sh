#!/usr/bin/env bash
# Usage: /azure tier-b-site-down <run>
# Removes the Azure Local site, its SQL image, pull token and temporary SQL password.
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
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  tier_b_load_platform || return 1
  local removed=0 state registry
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  if [ "$state" = deploying ]; then
    cp_wait "Tier B site stack deployment" 3600 tier_b_site_stack_finished \
      "$TIER_B_SITE_STACK" "$RG_SITE" || return 1
  fi
  if [ "$state" != not-found ]; then
    if az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
      --only-show-errors --output none >/dev/null 2>&1; then
      az connectedk8s delete --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
        --yes --only-show-errors --output none >/dev/null
      removed=1
    fi
    cp_stack_down "$TIER_B_SITE_STACK" "$RG_SITE"
    removed=1
  fi

  registry="$(cp_stack_output cp-platform "$RG_PLATFORM" registryLoginServer |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  if az stack-hci-vm image show --resource-group "$RG_SITE" --name "$TIER_B_SITE_IMAGE" \
    --only-show-errors --output none >/dev/null 2>&1; then
    az stack-hci-vm image delete --resource-group "$RG_SITE" --name "$TIER_B_SITE_IMAGE" \
      --yes --only-show-errors --output none >/dev/null
    removed=1
  fi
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
  if [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" != not-found ]; then
    echo "Tier B site cleanup is incomplete."
    return 1
  fi
  if [ "$removed" -eq 0 ]; then
    echo "Tier B site run already removed."
  else
    echo "Tier B site resources removed."
  fi
}

tier_b_site_stack_finished() {
  [ "$(cp_stack_state "$1" "$2")" != deploying ]
}

main "$@" 2>&1 | cp_sanitise
