#!/usr/bin/env bash
# Usage: ./deploy.sh check
# Checks local tools, subscription access, deployment capabilities and soft-deleted resources.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh check"
  cp_init
  local tool version bootstrap status soft_deleted_output platform_group_id cloud_group_id
  local platform_generation cloud_generation planned_names compare_status
  local failed=0
  for tool in az jq python3 git flock bicep; do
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
      bicep) version="$(bicep --version 2>/dev/null)" || version=unavailable ;;
    esac
    printf 'Tool %s: %s\n' "$tool" "${version:-unavailable}"
    if [ "$tool" = bicep ]; then
      printf 'Bicep minimum: 0.50.24\n'
      if [[ ! "$version" =~ ^Bicep\ CLI\ version\ ([0-9]+)\.([0-9]+)\.([0-9]+)([[:space:]]|$) ]] ||
        ! python3 -c 'import sys; sys.exit(tuple(map(int, sys.argv[1:])) < (0, 50, 24))' \
          "${BASH_REMATCH[1]:-0}" "${BASH_REMATCH[2]:-0}" "${BASH_REMATCH[3]:-0}"; then
        printf 'Bicep 0.50.24 or newer is required.\n'
        failed=1
      fi
    fi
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

  if soft_deleted_output="$(cp_capture_output bash "$(dirname "${BASH_SOURCE[0]}")/soft-deleted.sh" --json)"; then
    platform_group_id="$(az group show --name "$RG_PLATFORM" --subscription "$AZURE_SUBSCRIPTION_ID" \
      --query id -o tsv --only-show-errors 2>/dev/null)" || platform_group_id=""
    cloud_group_id="$(az group show --name "$RG_CLOUD" --subscription "$AZURE_SUBSCRIPTION_ID" \
      --query id -o tsv --only-show-errors 2>/dev/null)" || cloud_group_id=""
    if [ -n "$platform_group_id" ] && [ -n "$cloud_group_id" ] &&
      platform_generation="$(cp_generation cp-platform "$RG_PLATFORM" true)" &&
      cloud_generation="$(cp_generation cp-cloud "$RG_CLOUD" true)" &&
      { [ -z "$platform_generation" ] || [[ "$platform_generation" =~ ^g[0-9a-f]{6}$ ]]; } &&
      { [ -z "$cloud_generation" ] || [[ "$cloud_generation" =~ ^g[0-9a-f]{6}$ ]]; }; then
      if planned_names="$(python3 "$(dirname "${BASH_SOURCE[0]}")/_planned_resource_names.py" \
        "$platform_group_id" "$cloud_group_id" "$platform_generation" "$cloud_generation" \
        <<<"$soft_deleted_output")"; then
        compare_status=0
      else
        compare_status=$?
      fi
      if [ "$compare_status" -ne 0 ] && [ "$compare_status" -ne 3 ]; then
        printf 'Could not compare soft-deleted resources with planned names.\n'
        if [ "$compare_status" -eq 2 ]; then
          printf 'The soft-deleted resource list is not a valid JSON list of named objects.\n'
        else
          printf 'The planned-name comparison failed (exit %s).\n' "$compare_status"
        fi
        planned_names=""
        failed=1
      fi
      if [ -n "$planned_names" ]; then
        while IFS=$'\t' read -r resource_type resource_name state; do
          [ -n "$resource_name" ] || continue
          if [ "$state" = conflict ]; then
            printf 'Soft-deleted %s resource %s conflicts with this deployment. Run ./deploy.sh down --all --purge or ./deploy.sh soft-deleted purge.\n' \
              "$resource_type" "$resource_name"
            failed=1
          elif [ "$state" = unknown ]; then
            printf 'Soft-deleted %s resource %s cannot be compared until its generation is known.\n' \
              "$resource_type" "$resource_name"
          else
            printf 'Soft-deleted %s resource %s is not a planned name conflict.\n' \
              "$resource_type" "$resource_name"
          fi
        done <<<"$planned_names"
      fi
    else
      printf 'Could not determine planned resource names for the soft-deleted preflight: resource-group IDs or stack generations are unavailable or invalid.\n'
      failed=1
    fi
  else
    status=$?
    printf 'Could not list soft-deleted resources (exit %s).\n' "$status"
    failed=1
  fi
  [ "$failed" -eq 0 ] || return 3
}

main "$@" 2>&1 | cp_sanitise
