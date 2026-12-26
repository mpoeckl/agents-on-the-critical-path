#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-up <run> [<instance region>] [--force]
# Creates or resumes the nested Azure Local host and follows its deployment.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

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
  local run="$1" report="${2:-true}" state code
  state="$(tier_b_host_stack_state 2>/dev/null || echo unknown)"
  state="${state,,}"
  code="$(tier_b_extension_code "$run" 2>/dev/null || echo unavailable)"
  printf 'Tier B stack state: %s\nBootstrap extension status code: %s\n' "$state" "$code"
  if [ "$report" = true ]; then
    cp_report_stack_failure "$(tier_b_stack_name "$run")" "$RG_SITE" >&2
  fi
}

tier_b_up_continuation() {
  local command
  printf -v command 'tier-b-up %s' "$1"
  shift
  while [ "$#" -gt 0 ]; do
    command+=" $1"
    shift
  done
  printf 'Tier B reached the maximum run time; resume with %s.\n' "$command"
  return 75
}

tier_b_wait_bootstrap() {
  local run="$1" stall="${CP_STALL_SECONDS:-1200}" interval="${CP_WAIT_INTERVAL:-15}"
  local state previous="" changed=$SECONDS elapsed remaining delay present snapshot observed active
  local extension_view fingerprint last_snapshot="" last_extension_view="" capture_status
  [[ "$stall" =~ ^[0-9]+$ && "$interval" =~ ^[0-9]+$ ]] || return 1
  while true; do
    remaining="$(cp_remaining)"
    if (( remaining <= 0 )); then
      return 2
    fi
    if [ "${TIER_B_CAPTURE_PRINCIPALS:-false}" = true ]; then
      capture_status=0
      tier_b_save_localbox_principals || capture_status=$?
      if [ "$capture_status" -eq 3 ]; then
        elapsed=$((SECONDS - changed))
        if (( elapsed >= stall )); then
          echo "Tier B bootstrap stalled while reading LocalBox identities."
          return 4
        fi
        delay="$interval"
        (( delay <= remaining )) || delay="$remaining"
        (( delay <= stall - elapsed )) || delay=$((stall - elapsed))
        cp_sleep "$delay"
        continue
      elif [ "$capture_status" -ne 0 ]; then
        return 1
      fi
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
    active=false
    snapshot="$(TIER_B_SITE_STACK="$TIER_B_STACK" tier_b_site_stack_progress 2>/dev/null)" || snapshot=""
    if [ -n "$snapshot" ]; then
      observed="$(tier_b_site_stack_observe "$snapshot" "$(date +%s)")" || return 1
      active="$(jq -r '.active' <<<"$observed")"
      snapshot="$(jq -c '.snapshot' <<<"$observed")"
      last_snapshot="$snapshot"
    fi
    extension_view="$(az vm extension show --resource-group "$RG_SITE" \
      --vm-name "$(tier_b_vm_name "$run")" --name Bootstrap --instance-view \
      -o json --only-show-errors 2>/dev/null |
      jq -c '[.instanceView.substatuses[]?.code // empty, .substatuses[]?.code // empty]' \
        2>/dev/null)" || extension_view=""
    [ -z "$extension_view" ] || last_extension_view="$extension_view"
    fingerprint="$state|$last_snapshot|$last_extension_view"
    if [ "$fingerprint" != "$previous" ] && [ "$state" != unknown ]; then
      [ -z "$previous" ] || TIER_B_BOOTSTRAP_PROGRESS=true
      previous="$fingerprint"
      changed=$SECONDS
    fi
    if [ "$active" = true ]; then
      changed=$SECONDS
      TIER_B_BOOTSTRAP_PROGRESS=true
    fi
    elapsed=$((SECONDS - changed))
    if (( elapsed >= stall )); then
      printf 'Tier B bootstrap stalled: last state %s; no change for %ss.\n' "$state" "$elapsed"
      tier_b_report_stack_failure "$run"
      return 4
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
    echo "Usage: ./deploy.sh tier-b-up <run> [<instance region>] [--force]"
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
      echo "Usage: ./deploy.sh tier-b-up <run> [<instance region>] [--force]"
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
  TIER_B_CAPTURE_PRINCIPALS=true
  export TIER_B_CAPTURE_PRINCIPALS

  local stack_state secret_name="tierb-${run}-admin" secret_version="" expiry status root stack_json
  stack_state="$(tier_b_host_stack_state)" || return 1
  stack_state="${stack_state,,}"

  if [ "$stack_state" = not-found ]; then
    tier_b_require_tools || return 1
    tier_b_require_localbox_source \
      "https://raw.githubusercontent.com/microsoft/azure_arc/${TIER_B_LOCALBOX_COMMIT}/azure_jumpstart_localbox/artifacts/PowerShell/Bootstrap.ps1" ||
      return 1
    vm_size="$(tier_b_select_vm_size "$CP_LOCATION" "$vm_size")" || return 1
    tier_b_site_require_sql_image "$CP_LOCATION" || return 1
    TIER_B_NEW_STACK=true
    tier_b_load_platform || return 1
    tier_b_require_template_deployment || return 1
    tier_b_prerequisite_ids || return 1
    tier_b_require_providers || return 1
    tier_b_require_empty_environment || return 1
    tier_b_require_free_quota "$CP_LOCATION" "$vm_size" || return 1

    expiry="$(date -u -d '+2 days' +%s)" || return 1
    TIER_B_PARAMETERS_FILE="$(mktemp)" || return 1
    TIER_B_SECRET_NAME="$secret_name"
    trap tier_b_up_cleanup EXIT
    TIER_B_SECRET_ATTEMPTED=true
    secret_version="$(tier_b_write_admin_secret "$secret_name" "$expiry" "" true)" || return 1
    CP_TIER_B_ADMIN_SECRET_VERSION="$secret_version"
    export CP_TIER_B_ADMIN_SECRET_VERSION
  elif [ "$force" = true ] && [ "$stack_state" = failed ]; then
    if ! stack_json="$(az stack group show --name "$TIER_B_STACK" --resource-group "$RG_SITE" \
      -o json --only-show-errors 2>/dev/null)"; then
      echo "Could not verify the host stack secret version; remove the run with ./deploy.sh tier-b-down $run."
      return 1
    fi
    secret_version="$(jq -er '(.tags // {})["cp-admin-secret-version"]
      | select(type == "string" and test("^[A-Fa-f0-9]{32}$"))' <<<"$stack_json")" || {
      echo "The host stack secret version is unavailable; remove the run with ./deploy.sh tier-b-down $run."
      return 1
    }
    tier_b_require_bootstrap_reapply_safe "$run" || return 1
    tier_b_require_tools || return 1
    tier_b_require_localbox_source \
      "https://raw.githubusercontent.com/microsoft/azure_arc/${TIER_B_LOCALBOX_COMMIT}/azure_jumpstart_localbox/artifacts/PowerShell/Bootstrap.ps1" ||
      return 1
    tier_b_load_platform || return 1
    tier_b_require_template_deployment || return 1
    tier_b_prerequisite_ids || return 1
    tier_b_require_providers || return 1
    TIER_B_PARAMETERS_FILE="$(mktemp)" || return 1
    trap tier_b_up_cleanup EXIT
    CP_TIER_B_ADMIN_SECRET_VERSION="$secret_version"
    export CP_TIER_B_ADMIN_SECRET_VERSION
  fi

  if [ -n "$TIER_B_PARAMETERS_FILE" ]; then
    if ! tier_b_parameter_file "$TIER_B_PARAMETERS_FILE" "$run" "$instance_region" \
      "$vm_size" "$secret_name" "$secret_version"; then
      echo "Could not prepare the Tier B deployment parameters."
      return 1
    fi
    root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
    status=0
    CP_STACK_NO_WAIT=true cp_stack_up "$TIER_B_STACK" "$RG_SITE" "$root/infra/tier-b/main.bicep" \
      "$TIER_B_PARAMETERS_FILE" none || status=$?
    if (( status != 0 )); then
      if [ "$(tier_b_host_stack_state 2>/dev/null || echo not-found)" = not-found ]; then
        :
      else
        tier_b_report_stack_failure "$run" false
      fi
      case "$status" in
        4|75) return "$status" ;;
        *) return 1 ;;
      esac
    fi
  fi

  if tier_b_wait_bootstrap "$run"; then
    :
  else
    status=$?
    if [ "$status" -eq 2 ]; then tier_b_up_continuation "${original[@]}"; return $?; fi
    return "$status"
  fi
  local rows
  rows="$(printf '%s\t%s\t%s\t%s\t%s\n' "$TIER_B_STACK" "$(tier_b_vm_name "$run")" \
    "Succeeded, removed" "$instance_region" "$TIER_B_LOCALBOX_COMMIT")"
  printf '%s\n' "$rows" | cp_table "Stack" "VM" "Bootstrap extension" "Instance region" "LocalBox commit"
  if bash "$(dirname "${BASH_SOURCE[0]}")/tier-b-status.sh" "$run" --wait; then
    return 0
  else
    status=$?
    if [ "$status" -eq 75 ]; then tier_b_up_continuation "${original[@]}"; return $?; fi
    return "$status"
  fi
}

main "$@" 2>&1 | cp_sanitise
