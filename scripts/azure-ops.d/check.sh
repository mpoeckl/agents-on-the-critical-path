#!/usr/bin/env bash
# Usage: ./deploy.sh check
# Checks local tools, subscription access, deployment capabilities and soft-deleted resources.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh check"
  cp_init
  local tool version bootstrap status soft_deleted_output platform_group_id cloud_group_id
  local platform_generation cloud_generation planned_names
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

  if soft_deleted_output="$(bash "$(dirname "${BASH_SOURCE[0]}")/soft-deleted.sh" --json 2>&1)"; then
    platform_group_id="$(az group show --name "$RG_PLATFORM" --subscription "$AZURE_SUBSCRIPTION_ID" \
      --query id -o tsv --only-show-errors 2>/dev/null)" || platform_group_id=""
    cloud_group_id="$(az group show --name "$RG_CLOUD" --subscription "$AZURE_SUBSCRIPTION_ID" \
      --query id -o tsv --only-show-errors 2>/dev/null)" || cloud_group_id=""
    if [ -n "$platform_group_id" ] && [ -n "$cloud_group_id" ] &&
      platform_generation="$(cp_generation cp-platform "$RG_PLATFORM")" &&
      cloud_generation="$(cp_generation cp-cloud "$RG_CLOUD")" &&
      [[ "$platform_generation" =~ ^g[0-9a-f]{6}$ ]] &&
      [[ "$cloud_generation" =~ ^g[0-9a-f]{6}$ ]]; then
      planned_names="$(python3 "$(dirname "${BASH_SOURCE[0]}")/_planned_resource_names.py" \
        "$platform_group_id" "$cloud_group_id" "$platform_generation" "$cloud_generation" \
        <<<"$soft_deleted_output")" || {
        printf 'Could not compare soft-deleted resources with planned names.\n'
        failed=1
      }
      if [ -n "$planned_names" ]; then
        while IFS=$'\t' read -r resource_type resource_name state; do
          [ -n "$resource_name" ] || continue
          if [ "$state" = conflict ]; then
            printf 'Soft-deleted %s resource %s conflicts with this deployment. Run ./deploy.sh down --all --purge or ./deploy.sh info soft-deleted purge.\n' \
              "$resource_type" "$resource_name"
            failed=1
          else
            printf 'Soft-deleted %s resource %s is not a planned name conflict.\n' \
              "$resource_type" "$resource_name"
          fi
        done <<<"$planned_names"
      fi
    else
      printf 'Could not determine planned resource names for the soft-deleted preflight.\n'
      failed=1
    fi
  else
    printf '%s\n' "$soft_deleted_output"
    failed=1
  fi
  [ "$failed" -eq 0 ] || return 3
}

main "$@" 2>&1 | cp_sanitise
