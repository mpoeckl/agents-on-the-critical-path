#!/usr/bin/env bash
# Usage: /azure platform-whatif
# Shows the proposed changes to the platform layer
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATH="$root/.tools/bin:$PATH"
export PATH

cleanup_parameters() {
  [ -z "${parameters_file:-}" ] || rm -f -- "$parameters_file"
}

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure platform-whatif"
  cp_init
  local generation result rows
  generation="$(cp_generation cp-platform "$RG_PLATFORM")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || cp_fail "The platform generation is invalid."
  parameters_file="$(mktemp)"
  trap cleanup_parameters EXIT
  AZURE_LOCATION="$CP_LOCATION" CP_GENERATION="$generation" \
    bicep build-params "$root/infra/platform/test.bicepparam" --stdout >"$parameters_file"
  result="$(az deployment group what-if --name cp-platform-whatif \
    --resource-group "$RG_PLATFORM" --template-file "$root/infra/platform/main.bicep" \
    --parameters "@$parameters_file" --only-show-errors -o json)"
  rows="$(jq -r '.changes[]? | [(.resourceId | split("/")[-1]), (.changeType // "unknown")] | @tsv' \
    <<<"$result")"
  printf '%s\n' "$rows" | cp_table "Resource" "Change"
}

main "$@" 2>&1 | cp_sanitise
