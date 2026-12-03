#!/usr/bin/env bash
# Usage: /azure platform-whatif [fidelity]
# Shows the proposed changes to the platform layer
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATH="$root/.tools/bin:$PATH"
export PATH

cleanup_parameters() {
  [ -z "${parameters_file:-}" ] || rm -f -- "$parameters_file"
}

build_parameters() {
  local generation="$1" destination="$2" parameter_file="$3"
  local bicep_bin="${CP_BICEP_BIN:-bicep}"
  if ! AZURE_LOCATION="$CP_LOCATION" CP_GENERATION="$generation" \
    "$bicep_bin" build-params "$parameter_file" --stdout 2>/dev/null |
    jq -er '.parametersJson | select(type == "string" and length > 0)' \
      >"$destination" 2>/dev/null; then
    cp_fail "Could not compile platform parameters."
  fi
}

main() {
  [ "$#" -le 1 ] || cp_fail "Usage: /azure platform-whatif [fidelity]"
  local parameter_file="$root/infra/platform/test.bicepparam"
  if [ "$#" -eq 1 ]; then
    [ "$1" = "fidelity" ] || cp_fail "Usage: /azure platform-whatif [fidelity]"
    parameter_file="$root/infra/platform/fidelity.bicepparam"
  fi
  cp_init
  local generation result rows
  generation="$(cp_generation cp-platform "$RG_PLATFORM")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || cp_fail "The platform generation is invalid."
  parameters_file="$(mktemp)"
  trap cleanup_parameters EXIT
  build_parameters "$generation" "$parameters_file" "$parameter_file"
  result="$(az deployment group what-if --name cp-platform-whatif \
    --resource-group "$RG_PLATFORM" --template-file "$root/infra/platform/main.bicep" \
    --parameters "@$parameters_file" --no-pretty-print --only-show-errors -o json)"
  rows="$(jq -r '.changes[]? | [(.resourceId | split("/")[-1]), (.changeType // "unknown")] | @tsv' \
    <<<"$result")"
  printf '%s\n' "$rows" | cp_table "Resource" "Change"
}

main "$@" 2>&1 | cp_sanitise
