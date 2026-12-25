#!/usr/bin/env bash
# Usage: ./deploy.sh providers
# Lists the registration state of the resource providers that the test deployments use, as registered by scripts/bootstrap-test-subscription.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# The provider list of the one-time subscription setup is the only list of required providers.
required_providers() {
  python3 - "$root/scripts/bootstrap-test-subscription.sh" <<'PY'
import re
import sys

text = open(sys.argv[1], encoding="utf-8").read()
match = re.search(r"for ns in (.*?); do", text, re.S)
if not match:
    raise SystemExit(1)
names = re.findall(r"Microsoft\.[A-Za-z]+", match.group(1))
if not names or len(names) != len(set(names)):
    raise SystemExit(1)
print("\n".join(names))
PY
}

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh providers"
  local names states rows
  names="$(required_providers)" || cp_fail "Could not read the required providers."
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
