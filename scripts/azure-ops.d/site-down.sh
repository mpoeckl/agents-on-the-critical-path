#!/usr/bin/env bash
# Usage: /azure site-down <run>
# Removes every resource belonging to a cloud-site run.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure site-down <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_NAME_PREFIX
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_install_extensions || return 1
  cp_deadline 25 || return 1
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  # shellcheck disable=SC2034
  SITE_PARAMETERS="$(mktemp)"
  trap site_remove_temp_files EXIT
  site_load_stack_settings || return 1
  local configured
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied 2>/dev/null || echo false)"
  configured="$(site_json_value "$configured" 2>/dev/null || echo false)"
  if [ "$configured" = "true" ]; then
    site_prepare "$1" || return 1
  fi
  site_remove_run
}

main "$@" 2>&1 | cp_sanitise
