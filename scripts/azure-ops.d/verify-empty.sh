#!/usr/bin/env bash
# Usage: ./deploy.sh verify-empty
# Reports resources and group-scoped role assignments left unmanaged after deployment removal.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh verify-empty"
  cp_init
  local group status=0
  declare -A seen=()
  for group in "$RG_PLATFORM" "$RG_CLOUD" "$RG_SITE"; do
    [ -z "${seen[$group]:-}" ] || continue
    seen["$group"]=1
    cp_section "Verify empty: $group"
    cp_verify_empty_group "$group" || status=1
  done
  return "$status"
}

main "$@" 2>&1 | cp_sanitise
