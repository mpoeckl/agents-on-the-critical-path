#!/usr/bin/env bash
# Usage: ./deploy.sh sweep [--all]
# Removes stale or abandoned cloud-site runs.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

main() {
  local all=false
  if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--all" ]; }; then
    echo "Usage: ./deploy.sh sweep [--all]"
    return 1
  fi
  [ "$#" -eq 0 ] || all=true
  cp_init || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_NAME_PREFIX
  site_install_extensions || return 1
  trap site_remove_custom_data EXIT
  site_sweep "$all"
}

main "$@" 2>&1 | cp_sanitise
