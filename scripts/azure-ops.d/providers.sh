#!/usr/bin/env bash
# Usage: ./deploy.sh providers
# Lists the registration state of the resource providers that the test deployments use, as registered by scripts/bootstrap-test-subscription.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh providers"
  local names states rows
  names="$(cp_provider_names required all)" || cp_fail "Could not read the required providers."
  cp_init
  states="$(az provider list --query '[].{namespace:namespace,state:registrationState}' \
    -o json --only-show-errors)" || cp_fail "Could not list the resource providers."
  rows="$(jq -r --arg names "$names" '
    (map({key: (.namespace | ascii_downcase), value: .state}) | from_entries) as $state
    | $names | split("\n")[] | select(length > 0)
    | [., ($state[ascii_downcase] // "NotFound")] | @tsv' <<<"$states")" ||
    cp_fail "Could not read the provider states."
  printf '%s\n' "$rows" | cp_table "Provider" "State"
}

main "$@" 2>&1 | cp_sanitise
