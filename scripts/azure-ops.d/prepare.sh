#!/usr/bin/env bash
# Usage: ./deploy.sh prepare
# Registers deployment providers and prepares the tagged resource group without federation.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh prepare"
  cp_init
  local bootstrap
  bootstrap="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bootstrap-test-subscription.sh"
  bash "$bootstrap" --subscription "$AZURE_SUBSCRIPTION_ID" \
    --resource-group "$AZURE_RESOURCE_GROUP" --location "$AZURE_LOCATION" \
    --no-federation
}

main "$@" 2>&1 | cp_sanitise
