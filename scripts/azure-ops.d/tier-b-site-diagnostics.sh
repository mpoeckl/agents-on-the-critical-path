#!/usr/bin/env bash
# Usage: /azure tier-b-site-diagnostics <run>
# Reports why the Azure Local site is not compliant without changing it: the Flux objects that are not compliant and, through the cluster-connect proxy, the pods and Flux objects that are not ready and the latest warning events.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

TIER_B_SITE_TEMP_DIR=""
# shellcheck disable=SC2034
TIER_B_SITE_PROXY_PID=""

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-b-site-diagnostics <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 20 || return 1
  tier_b_site_install_extensions || return 1
  CP_RUN_ID="$1"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  # Used by the sourced cluster connectivity and diagnostics helpers.
  # shellcheck disable=SC2034
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  local state
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != not-found ] || {
    echo "The Tier B site does not exist."
    return 1
  }
  printf 'Tier B site stack: %s\nStack state: %s\n' "$TIER_B_SITE_STACK" "$state"
  tier_b_site_report_flux_objects || true
  if ! tier_b_site_cluster_connected; then
    echo "The connected cluster is not Connected; its workloads cannot be read."
    return 0
  fi
  TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TIER_B_SITE_TEMP_DIR"
  tier_b_site_report_cluster_state
}

tier_b_site_diagnostics_run() {
  local status=0
  main "$@" || status=$?
  tier_b_site_stop_proxy || true
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  return "$status"
}

tier_b_site_diagnostics_run "$@" 2>&1 | cp_sanitise
