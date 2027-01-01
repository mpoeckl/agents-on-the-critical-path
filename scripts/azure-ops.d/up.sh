#!/usr/bin/env bash
# Usage: ./deploy.sh up [--tier-b]
# Deploys the platform, release, cloud zone and Tier A site in order.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

interrupted=false
trap 'interrupted=true; cp_interrupt_request' INT TERM

run_step() {
  local step="$1" status
  shift
  while :; do
    printf '\nStep: %s\n' "$step"
    if bash "$(dirname "${BASH_SOURCE[0]}")/$step.sh" "$@"; then
      return 0
    else
      status=$?
    fi
    if [ "$interrupted" = true ] || cp_interrupted; then
      return 75
    fi
    if [ "$status" -eq 75 ] && [ -z "${CP_MAX_MINUTES:-}" ]; then
      printf 'Step %s is resumable; retrying from Azure state.\n' "$step"
      continue
    fi
    return "$status"
  done
}

main() {
  local tier_b=false run version status
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --tier-b) [ "$tier_b" = false ] || cp_fail "Duplicate --tier-b option."; tier_b=true ;;
      *) cp_fail "Usage: ./deploy.sh up [--tier-b]" ;;
    esac
    shift
  done
  cp_validate_mirror_credentials || return 1
  cp_init
  cp_release_source "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)" || return $?
  cp_up_state_read || return $?
  if [ -z "${CP_RELEASE_NUMBER:-}${CP_RUN_ID:-}" ] && [ -n "$CP_UP_STORED_VERSION" ]; then
    if [ "$CP_UP_STORED_COMMIT" = "$CP_SOURCE_COMMIT" ]; then
      CP_RELEASE_NUMBER="$CP_UP_STORED_VERSION"
      CP_RUN_ID="$CP_UP_STORED_RUN"
      printf 'Resuming release %s, run %s\n' "$CP_RELEASE_NUMBER" "$CP_RUN_ID"
    elif [ "$CP_UP_STORED_STATUS" = incomplete ]; then
      printf 'Unfinished release %s, run %s. Resume with the stored commit, run ./deploy.sh down first, or set CP_RELEASE_NUMBER or CP_RUN_ID explicitly.\n' \
        "$CP_UP_STORED_VERSION" "$CP_UP_STORED_RUN" >&2
      return 1
    fi
  fi
  if [ -n "${CP_RELEASE_NUMBER:-}" ]; then
    version="$CP_RELEASE_NUMBER"
    cp_release_version_check "$version" || return $?
  else
    version="$(cp_release_default_version)" || return $?
    CP_RELEASE_NUMBER="$version"
  fi
  export CP_RELEASE_NUMBER
  if [ -n "${CP_RUN_ID:-}" ]; then
    run="$CP_RUN_ID"
  else
    run="r$(printf '%s\n' "$AZURE_SUBSCRIPTION_ID/$AZURE_RESOURCE_GROUP/$CP_SOURCE_COMMIT/$version" |
      sha256sum | cut -c1-6)"
  fi
  cp_run_id_ok "$run" || cp_fail "Invalid run ID."
  export CP_RUN_ID="$run"
  cp_release_preflight "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)" || return $?
  run_step check
  # The run state is stored after the read-only check has passed, so a run that stops in the
  # check leaves no state that a later run from another commit would first have to clear.
  cp_up_state_write incomplete || return $?
  run_step platform-up
  run_step mirror-images
  run_step registry-check
  run_step build-release
  run_step cloud-zone-up "$version"
  run_step cloud-smoke
  printf 'Run ID: %s\nRelease version: %s\n' "$run" "$version"
  run_step site-up "$run" "$version"
  if [ "$tier_b" = true ]; then
    if [ -n "${TIER_B_INSTANCE_REGION:-}" ]; then
      run_step tier-b-up "$run" "$TIER_B_INSTANCE_REGION"
    else
      run_step tier-b-up "$run"
    fi
    run_step tier-b-site-up "$run" "$version"
  fi
  cp_up_state_write completed || {
    status=$?
    echo "Deployment finished, but its state could not be marked completed. A new commit will be refused until ./deploy.sh down or an explicit CP_RELEASE_NUMBER or CP_RUN_ID is used." >&2
    return "$status"
  }
}

main "$@"
