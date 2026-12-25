#!/usr/bin/env bash
# Usage: ./deploy.sh check
# Checks local tools, subscription access, deployment capabilities and soft-deleted resources.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh check"
  cp_init
  local tool version bootstrap status soft_deleted_output
  local failed=0
  for tool in az jq python3 git flock; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      printf 'Tool %s: missing\n' "$tool"
      failed=1
      continue
    fi
    case "$tool" in
      az) version="$(az version --output json 2>/dev/null |
          jq -r '."azure-cli" // "unavailable"' 2>/dev/null)" || version=unavailable ;;
      jq) version="$(jq --version 2>/dev/null)" || version=unavailable ;;
      python3) version="$(python3 --version 2>&1)" || version=unavailable ;;
      git) version="$(git --version 2>/dev/null)" || version=unavailable ;;
      flock) version="$(flock --version 2>/dev/null | head -n 1)" || version=unavailable ;;
    esac
    printf 'Tool %s: %s\n' "$tool" "${version:-unavailable}"
  done
  (( failed == 0 )) || return 3

  bootstrap="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bootstrap-test-subscription.sh"
  if bash "$bootstrap" --subscription "$AZURE_SUBSCRIPTION_ID" \
    --resource-group "$AZURE_RESOURCE_GROUP" --location "$AZURE_LOCATION" \
    --check --no-federation; then
    status=0
  else
    status=$?
  fi
  case "$status" in
    0) ;;
    1) failed=1 ;;
    *) printf 'Subscription preflight could not complete.\n'; return 3 ;;
  esac

  if soft_deleted_output="$(bash "$(dirname "${BASH_SOURCE[0]}")/soft-deleted.sh" 2>&1)"; then
    printf '%s\n' "$soft_deleted_output"
    if grep -Eiq '(kv-cp-|oai-cp-|cs-cp-|apim-cp-)[A-Za-z0-9-]+' \
      <<<"$soft_deleted_output"; then
      printf 'Potential soft-deleted resource name conflict in %s.\n' "$AZURE_LOCATION"
      failed=1
    fi
  else
    printf '%s\n' "$soft_deleted_output"
    failed=1
  fi
  [ "$failed" -eq 0 ] || return 3
}

main "$@" 2>&1 | cp_sanitise
