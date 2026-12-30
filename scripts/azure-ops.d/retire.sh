#!/usr/bin/env bash
# Usage: ./deploy.sh retire
# Previews or removes the prepared resource group and optional federation identity.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh retire"
  cp_init
  local bootstrap exists stacks
  exists="$(az group exists --name "$AZURE_RESOURCE_GROUP" \
    --subscription "$AZURE_SUBSCRIPTION_ID" -o tsv --only-show-errors)" ||
    cp_fail "Could not check the resource group."
  case "$exists" in
    true)
      stacks="$(az stack group list --resource-group "$AZURE_RESOURCE_GROUP" \
        --subscription "$AZURE_SUBSCRIPTION_ID" -o json --only-show-errors)" ||
        cp_fail "Could not list deployment stacks."
      jq -e 'type == "array" and all(.[]; (.name | type) == "string")' \
        <<<"$stacks" >/dev/null || cp_fail "Deployment stack inventory is malformed."
      if jq -e 'length > 0' <<<"$stacks" >/dev/null; then
        jq -r '.[] | "Remaining deployment stack: \(.name)"' <<<"$stacks"
        cp_fail "Remove deployment stacks before retirement with ./deploy.sh down --all."
      fi
      ;;
    false) ;;
    *) cp_fail "Could not determine whether the resource group exists." ;;
  esac
  bootstrap="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bootstrap-test-subscription.sh"
  local -a args=(--subscription "$AZURE_SUBSCRIPTION_ID" --resource-group "$AZURE_RESOURCE_GROUP"
    --location "$AZURE_LOCATION" --remove)
  [ "${CP_ASSUME_YES:-false}" != true ] || args+=(--yes)
  bash "$bootstrap" "${args[@]}"
}

main "$@" 2>&1 | cp_sanitise
