#!/usr/bin/env bash
# Usage: ./deploy.sh setup-check
# Inspects the test subscription setup and deployment capabilities without changes
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh setup-check"
  [ -n "${AZURE_SUBSCRIPTION_ID:-}" ] && [ -n "${AZURE_RESOURCE_GROUP:-}" ] &&
    [ -n "${AZURE_LOCATION:-}" ] || cp_fail "Subscription, resource group and location are required."
  [[ "$AZURE_SUBSCRIPTION_ID" != --* && "$AZURE_RESOURCE_GROUP" != --* &&
     "$AZURE_LOCATION" != --* ]] || cp_fail "Invalid Azure environment setting."
  cp_deadline 10
  local script remaining status=0
  script="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bootstrap-test-subscription.sh"
  [ -f "$script" ] && [ -r "$script" ] || cp_fail "The subscription setup script cannot be read."
  remaining="$(cp_remaining)"
  [ "$remaining" -gt 0 ] || cp_fail "The subscription setup check exceeded its deadline."
  timeout --kill-after=1 "$remaining" bash "$script" \
    --subscription "$AZURE_SUBSCRIPTION_ID" --resource-group "$AZURE_RESOURCE_GROUP" \
    --location "$AZURE_LOCATION" --check --no-federation || status=$?
  case "$status" in
    0) echo "Result: complete" ;;
    1) echo "Result: gaps" ;;
    *) echo "The subscription setup check could not run to completion."; return 1 ;;
  esac
}

main "$@" 2>&1 | cp_sanitise
