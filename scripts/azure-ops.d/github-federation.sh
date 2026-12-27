#!/usr/bin/env bash
# Usage: ./deploy.sh github-federation --repo <owner/repo> [--identity-name <name>] [--check | --confirm-subjects] [--skip-github]
# Explicitly configures or checks GitHub federation for the named repository.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  local bootstrap checking=false
  local -a args=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --repo|--identity-name)
        [ "$#" -ge 2 ] || cp_fail "Usage: ./deploy.sh github-federation --repo <owner/repo> [--identity-name <name>] [--check | --confirm-subjects] [--skip-github]"
        args+=("$1" "$2"); shift 2 ;;
      --check) checking=true; args+=("$1"); shift ;;
      --confirm-subjects|--skip-github) args+=("$1"); shift ;;
      *) cp_fail "Usage: ./deploy.sh github-federation --repo <owner/repo> [--identity-name <name>] [--check | --confirm-subjects] [--skip-github]" ;;
    esac
  done
  cp_init
  if [ "${CP_ASSUME_YES:-false}" = true ] && [ "$checking" = false ]; then args+=(--confirm-subjects); fi
  bootstrap="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/bootstrap-test-subscription.sh"
  bash "$bootstrap" --subscription "$AZURE_SUBSCRIPTION_ID" \
    --resource-group "$AZURE_RESOURCE_GROUP" --location "$AZURE_LOCATION" \
    --github-federation "${args[@]}"
}

main "$@"
