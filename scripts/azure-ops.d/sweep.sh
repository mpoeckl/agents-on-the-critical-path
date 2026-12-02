#!/usr/bin/env bash
# Usage: /azure sweep [--all]
# Removes stale or abandoned cloud-site runs.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

main() {
  local all=false
  if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "--all" ]; }; then
    echo "Usage: /azure sweep [--all]"
    return 1
  fi
  [ "$#" -eq 0 ] || all=true
  cp_init || return 1
  trap 'status=$?; rm -f "${SITE_CUSTOM_DATA:-}"; exit "$status"' EXIT
  site_sweep "$all"
}

main "$@" 2>&1 | cp_sanitise
