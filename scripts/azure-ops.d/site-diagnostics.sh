#!/usr/bin/env bash
# Usage: ./deploy.sh site-diagnostics <run>
# Reports the state of an existing cloud site run without changing it: its stack and connection, every Flux configuration and the node diagnostics.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh site-diagnostics <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 20 || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_NAME_PREFIX CP_RUN_ID
  local state
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != not-found ] || {
    echo "The site run does not exist."
    return 1
  }
  site_install_extensions || return 1
  site_load_stack_settings || return 1
  site_report_state
}

main "$@" 2>&1 | cp_sanitise
