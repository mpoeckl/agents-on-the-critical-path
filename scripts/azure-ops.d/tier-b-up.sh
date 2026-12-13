#!/usr/bin/env bash
# Usage: /azure tier-b-up <run> [<instance region>] [--force]
# Creates or resumes the nested Azure Local host and follows its deployment.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

TIER_B_PARAMETERS_FILE=""
TIER_B_SECRET_NAME=""
TIER_B_SECRET_ATTEMPTED=false

tier_b_up_cleanup() {
  local status=$?
  trap - EXIT
  [ -z "$TIER_B_PARAMETERS_FILE" ] || rm -f -- "$TIER_B_PARAMETERS_FILE"
  if [ "$TIER_B_SECRET_ATTEMPTED" = true ] &&
    [ "$(tier_b_host_stack_state 2>/dev/null || echo unknown)" = not-found ]; then
    tier_b_disable_admin_secret "$TIER_B_SECRET_NAME" || status=1
  fi
  exit "$status"
}

tier_b_report_stack_failure() {
  local run="$1" state code
  state="$(tier_b_host_stack_state 2>/dev/null || echo unknown)"
  state="${state,,}"
  code="$(tier_b_extension_code "$run" 2>/dev/null || echo unavailable)"
  printf 'Tier B stack state: %s\nBootstrap extension status code: %s\n' "$state" "$code"
}

tier_b_up_continuation() {
  local command
  printf -v command 'tier-b-up %s' "$1"
  shift
  while [ "$#" -gt 0 ]; do
    command+=" $1"
    shift
  done
  if [ -n "${CP_CONTINUATION_MARKER:-}" ]; then
    printf '%s\n' "$command" >"$CP_CONTINUATION_MARKER" || return 1
  fi
  printf 'Tier B deadline reached. Continue with /azure %s\n' "$command"
}

tier_b_wait_bootstrap() {
  local run="$1" stall="${CP_STALL_SECONDS:-1200}" interval="${CP_WAIT_INTERVAL:-15}"
  local state previous="" changed=$SECONDS elapsed remaining delay present
  [[ "$stall" =~ ^[0-9]+$ && "$interval" =~ ^[0-9]+$ ]] || return 1
  while true; do
    remaining="$(cp_remaining)"
    if (( remaining <= 0 )); then
      [ "${TIER_B_BOOTSTRAP_PROGRESS:-false}" = true ] && return 2
      echo "Tier B bootstrap deadline reached without observed progress."
      tier_b_report_stack_failure "$run"
      return 1
    fi
    state="$(CP_AZ_RETRY_NOT_FOUND="${TIER_B_NEW_STACK:-false}" \
      tier_b_host_stack_state 2>/dev/null)" || state=unknown
    state="${state,,}"
    case "$state" in
      failed|canceled|cancelled) tier_b_report_stack_failure "$run"; return 1 ;;
      succeeded)
        if CP_AZ_RETRY_NOT_FOUND="${TIER_B_NEW_STACK:-false}" tier_b_extension_present "$run"; then
          state="extension:$(tier_b_extension_state "$run" 2>/dev/null || echo unknown)"
          case "${state,,}" in
            extension:succeeded)
              if ! az vm extension delete --resource-group "$RG_SITE" \
                --vm-name "$(tier_b_vm_name "$run")" --name Bootstrap \
                --only-show-errors --output none >/dev/null 2>&1; then
                tier_b_report_stack_failure "$run"
                echo "Could not remove the bootstrap extension."
                return 1
              fi
              TIER_B_BOOTSTRAP_PROGRESS=true
              return 0 ;;
            extension:failed) tier_b_report_stack_failure "$run"; return 1 ;;
          esac
        else
          present=$?
          if [ "$present" -eq 1 ]; then return 0; fi
          state=unknown
        fi
        ;;
    esac
    if [ "$state" != "$previous" ] && [ "$state" != unknown ]; then
      [ -z "$previous" ] || TIER_B_BOOTSTRAP_PROGRESS=true
      previous="$state"
      changed=$SECONDS
    fi
    elapsed=$((SECONDS - changed))
    if (( elapsed >= stall )); then
      printf 'Tier B bootstrap stalled: last progress %s; no change for %ss.\n' "${previous:-none}" "$elapsed"
      tier_b_report_stack_failure "$run"
      return 1
    fi
    remaining="$(cp_remaining)"
    delay="$interval"
    (( delay <= remaining )) || delay="$remaining"
    (( delay <= stall - elapsed )) || delay=$((stall - elapsed))
    cp_sleep "$delay"
  done
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 3 ] || {
    echo "Usage: /azure tier-b-up <run> [<instance region>] [--force]"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  local run="$1" instance_region=westeurope force=false region_set=false arg
  local -a original=("$@")
  shift
  for arg in "$@"; do
    if [ "$arg" = --force ] && [ "$force" = false ]; then
      force=true
    elif [ "$region_set" = false ] && [[ "$arg" != --* ]]; then
      instance_region="$arg"
      region_set=true
    else
      echo "Usage: /azure tier-b-up <run> [<instance region>] [--force]"
      return 1
    fi
  done
  tier_b_region_ok "$instance_region" || {
    echo "The instance region is not supported by LocalBox."
    return 1
  }
  local vm_size="${TIER_B_VM_SIZE:-Standard_E32s_v6}"
  case "$vm_size" in
    Standard_E32s_v6|Standard_E32s_v5) ;;
    *) echo "Unsupported Tier B VM size."; return 1 ;;
  esac

  cp_init
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  cp_deadline 110
  CP_RUN_ID="$run"
  CP_CREATED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  export CP_RUN_ID
  export CP_CREATED_AT
  TIER_B_STACK="$(tier_b_stack_name "$run")"

  local stack_state seconds_today
  stack_state="$(tier_b_host_stack_state)" || return 1
  stack_state="${stack_state,,}"
  seconds_today="$((10#$(date -u +%H) * 3600 + 10#$(date -u +%M) * 60 + 10#$(date -u +%S)))"
  if (( seconds_today + 21600 >= 86400 )); then
    echo "Warning: the nested build may cross the 00:00 UTC nightly stop."
    if [ "$stack_state" = not-found ] && [ "$force" = false ]; then
      echo "Start earlier or use --force to start despite the nightly stop."
      return 1
    fi
  fi

  if [ "$stack_state" = not-found ]; then
  TIER_B_NEW_STACK=true
  tier_b_load_platform || return 1
  tier_b_require_template_deployment || return 1
  tier_b_prerequisite_ids || return 1
  tier_b_require_providers || return 1
  tier_b_require_empty_environment || return 1
  tier_b_require_free_quota "$CP_LOCATION" "$vm_size" || return 1

  local secret_name="tierb-${run}-admin" expiry
  expiry="$(date -u -d '+2 days' +%s)" || return 1
  TIER_B_PARAMETERS_FILE="$(mktemp)" || return 1
  TIER_B_SECRET_NAME="$secret_name"
  trap tier_b_up_cleanup EXIT
  if ! tier_b_parameter_file "$TIER_B_PARAMETERS_FILE" "$run" "$instance_region" \
    "$vm_size" "$secret_name"; then
    echo "Could not prepare the Tier B deployment parameters."
    return 1
  fi
  TIER_B_SECRET_ATTEMPTED=true
  tier_b_write_admin_secret "$secret_name" "$expiry" || return 1

  local root
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  if ! CP_STACK_NO_WAIT=true cp_stack_up "$TIER_B_STACK" "$RG_SITE" "$root/infra/tier-b/main.bicep" \
    "$TIER_B_PARAMETERS_FILE" none; then
    if [ "$(tier_b_host_stack_state 2>/dev/null || echo not-found)" = not-found ]; then
      :
    else
      tier_b_report_stack_failure "$run"
    fi
    return 1
  fi
  fi

  local remaining status
  if tier_b_wait_bootstrap "$run"; then
    :
  else
    status=$?
    if [ "$status" -eq 2 ]; then tier_b_up_continuation "${original[@]}"; return $?; fi
    return 1
  fi
  local rows
  rows="$(printf '%s\t%s\t%s\t%s\t%s\n' "$TIER_B_STACK" "$(tier_b_vm_name "$run")" \
    "Succeeded, removed" "$instance_region" "$TIER_B_LOCALBOX_COMMIT")"
  printf '%s\n' "$rows" | cp_table "Stack" "VM" "Bootstrap extension" "Instance region" "LocalBox commit"
  remaining="$(cp_remaining)"
  if CP_HOST_WAIT_SECONDS="$remaining" \
    bash "$(dirname "${BASH_SOURCE[0]}")/tier-b-status.sh" "$run" --wait; then
    return 0
  else
    status=$?
    if [ "$status" -eq 2 ]; then tier_b_up_continuation "${original[@]}"; return $?; fi
    return 1
  fi
}

main "$@" 2>&1 | cp_sanitise
