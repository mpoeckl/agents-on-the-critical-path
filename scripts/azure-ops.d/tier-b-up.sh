#!/usr/bin/env bash
# Usage: /azure tier-b-up <run> [<instance region>]
# Creates the nested Azure Local host and waits for its bootstrap extension.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

tier_b_extension_succeeded() {
  [ "$(tier_b_extension_state "$1" 2>/dev/null || true)" = Succeeded ]
}

tier_b_report_stack_failure() {
  local run="$1" state code
  state="$(cp_stack_state "$TIER_B_STACK" "$RG_SITE" 2>/dev/null || echo unknown)"
  code="$(tier_b_extension_code "$run" 2>/dev/null || echo unavailable)"
  printf 'Tier B stack state: %s\nBootstrap extension status code: %s\n' "$state" "$code"
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] || {
    echo "Usage: /azure tier-b-up <run> [<instance region>]"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  local run="$1" instance_region="${2:-westeurope}"
  tier_b_region_ok "$instance_region" || {
    echo "The instance region is not supported by LocalBox."
    return 1
  }
  local vm_size="${TIER_B_VM_SIZE:-Standard_E32s_v6}"
  case "$vm_size" in
    Standard_E32s_v6|Standard_E32s_v5) ;;
    *) echo "Unsupported Tier B VM size."; return 1 ;;
  esac

  cp_init
  cp_deadline 60
  CP_RUN_ID="$run"
  export CP_RUN_ID
  TIER_B_STACK="$(tier_b_stack_name "$run")"

  tier_b_load_platform || return 1
  tier_b_prerequisite_ids || return 1
  tier_b_require_providers || return 1
  tier_b_require_empty_environment || return 1
  tier_b_require_free_quota "$CP_LOCATION" "$vm_size" || return 1

  local secret_name="tierb-${run}-admin" expiry parameters_file
  expiry="$(date -u -d '+2 days' +%s)" || return 1
  tier_b_write_admin_secret "$secret_name" "$expiry" || return 1
  parameters_file="$(mktemp)" || return 1
  trap 'rm -f -- "$parameters_file"' EXIT
  if ! tier_b_parameter_file "$parameters_file" "$run" "$instance_region" "$vm_size" "$secret_name"; then
    az keyvault secret delete --vault-name "${TIER_B_KEY_VAULT_ID##*/}" --name "$secret_name" \
      --only-show-errors >/dev/null 2>&1 || true
    echo "Could not prepare the Tier B deployment parameters."
    return 1
  fi

  local root excluded_actions
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  excluded_actions=(
    Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write
    Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete
    Microsoft.Network/virtualNetworks/peer/action
    Microsoft.Network/virtualNetworks/join/action
    Microsoft.Authorization/roleAssignments/write
    Microsoft.Authorization/roleAssignments/delete
    Microsoft.Compute/virtualMachines/runCommand/action
  )
  if ! cp_stack_up "$TIER_B_STACK" "$RG_SITE" "$root/infra/tier-b/main.bicep" \
    "$parameters_file" denyWriteAndDelete "${excluded_actions[@]}"; then
    if [ "$(cp_stack_state "$TIER_B_STACK" "$RG_SITE" 2>/dev/null || echo not-found)" = not-found ]; then
      az keyvault secret delete --vault-name "${TIER_B_KEY_VAULT_ID##*/}" --name "$secret_name" \
        --only-show-errors >/dev/null 2>&1 || true
    else
      tier_b_report_stack_failure "$run"
    fi
    return 1
  fi

  local remaining
  remaining="$(cp_remaining)"
  if (( remaining == 0 )) || ! cp_wait "Tier B bootstrap extension" "$remaining" \
    tier_b_extension_succeeded "$run"; then
    tier_b_report_stack_failure "$run"
    return 1
  fi

  local rows
  rows="$(printf '%s\t%s\t%s\t%s\t%s\n' "$TIER_B_STACK" "$(tier_b_vm_name "$run")" \
    Succeeded "$instance_region" "$TIER_B_LOCALBOX_COMMIT")"
  printf '%s\n' "$rows" | cp_table "Stack" "VM" "Bootstrap extension" "Instance region" "LocalBox commit"
  echo "The nested instance now deploys inside the VM for about five to six hours; follow it with /azure tier-b-status $run."
}

main "$@" 2>&1 | cp_sanitise
