#!/usr/bin/env bash
# Usage: ./deploy.sh sweep [--all|<run>]
# Removes stale or abandoned cloud-site runs.
set -euo pipefail
export CP_AZ_RETRY=true
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
cp_enable_az_retries

main() {
  local all=false only_run=""
  if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--all" ]; }; then
    if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
      echo "Usage: ./deploy.sh sweep [--all|<run>]"
      return 1
    fi
    only_run="$1"
  fi
  [ "$#" -eq 0 ] || [ "$1" != "--all" ] || all=true
  cp_init || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_NAME_PREFIX
  site_install_extensions || return 1
  trap site_remove_custom_data EXIT
  site_sweep "$all" "$only_run"
}

main "$@" 2>&1 | cp_sanitise
