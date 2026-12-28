#!/usr/bin/env bash
# Usage: ./deploy.sh tier-a-run <version>
# Deploys, tests and removes a Tier A run in one job (section 12.5).
set -euo pipefail
command_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$command_dir/lib.sh"

run_step() {
  local step="$1" limit="$2" began="$SECONDS" remaining result=0
  shift 2
  remaining="$limit"
  local -a step_env=()
  if [ "$step" = sweep ]; then
    step_env+=("CP_SITE_SWEEP_TIER_A=true" "CP_SITE_SWEEP_EXCLUDE_RUN=$CP_RUN_ID")
  fi
  if [ -n "${CP_MAX_MINUTES:-}" ]; then
    (( remaining >= step_grace + 60 )) || { interrupted=true; return 75; }
    remaining=$((remaining - step_grace))
    case "$step" in
      site-up) step_env+=("CP_SITE_UP_BUDGET_SECONDS=$remaining") ;;
      tier-a-test) step_env+=("CP_TIER_A_TEST_BUDGET_SECONDS=$remaining") ;;
    esac
  else
    remaining=0
  fi
  [ "$step" != tier-a-test ] || step_env+=("TIER_A_TEST_KEEP_CONFIGURATION=true")
  cp_section "$step"
  env "${step_env[@]}" timeout --signal=TERM --kill-after="$step_grace" \
    "$remaining" bash "$CP_COMMAND_DIR/$step.sh" "$@" &
  child=$!
  wait "$child" || result=$?
  child=""
  minutes["$step"]=$(((SECONDS - began) / 60))
  if [ "$result" -eq 0 ]; then results["$step"]=passed; else results["$step"]=failed; fi
  if [ "$result" -eq 124 ] || [ "$result" -eq 75 ]; then interrupted=true; return 75; fi
  [ "$result" -eq 0 ] || return 1
}

finish() {
  local status=$? watchdog
  trap - EXIT INT TERM
  if [ -n "$child" ]; then
    kill -TERM -- "-$child" 2>/dev/null || kill -TERM "$child" 2>/dev/null || true
    (sleep "$step_grace"; kill -KILL -- "-$child" 2>/dev/null || kill -KILL "$child" 2>/dev/null || true) >/dev/null 2>&1 &
    watchdog=$!
    wait "$child" 2>/dev/null || true
    while kill -0 -- "-$child" 2>/dev/null && kill -0 "$watchdog" 2>/dev/null; do
      sleep 0.1
    done
    kill "$watchdog" 2>/dev/null || true
    wait "$watchdog" 2>/dev/null || true
    results["$active_step"]=failed
    minutes["$active_step"]=$(((SECONDS - step_started) / 60))
  fi
  if [ "$interrupted" = true ]; then
    printf 'Remove this run with: ./deploy.sh site-down %s\n' "$CP_RUN_ID" >&3
    status=75
  elif [ "$up_started" = true ] && [ "$down_completed" = false ]; then
    if [ -n "${CP_MAX_MINUTES:-}" ] && (( $(cp_remaining) < teardown_reserve )); then
      printf 'Remove this run with: ./deploy.sh site-down %s\n' "$CP_RUN_ID" >&3
      status=75
    else
      run_step site-down "$(cp_remaining)" "$CP_RUN_ID" || status=$?
      if [ "$interrupted" = true ]; then
        printf 'Remove this run with: ./deploy.sh site-down %s\n' "$CP_RUN_ID" >&3
        status=75
      fi
    fi
  fi
  local step
  for step in sweep site-up tier-a-test site-down; do
    printf '%s\t%s\t%s\n' "$step" "${results[$step]}" "${minutes[$step]}"
  done | cp_table Step Result Minutes
  exit "$status"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-a-run <version>"
    return 1
  }
  cp_release_version_check "$1" || return $?
  step_grace="${CP_TIER_A_STEP_GRACE_SECONDS:-120}"
  [[ "$step_grace" =~ ^[0-9]{1,6}$ ]] || { echo "Invalid Tier A step grace."; return 2; }
  step_grace=$((10#$step_grace))
  teardown_reserve="${CP_TIER_A_TEARDOWN_RESERVE_SECONDS:-1500}"
  [[ "$teardown_reserve" =~ ^[0-9]{1,6}$ ]] || {
    echo "Invalid Tier A teardown reserve."
    return 2
  }
  teardown_reserve=$((10#$teardown_reserve))
  cp_deadline 110
  if [ "${CP_RUN_ID+x}" = x ]; then
    cp_run_id_ok "$CP_RUN_ID" || { echo "Invalid run ID."; return 3; }
  else
    CP_RUN_ID="$(cp_new_run_id)"
  fi
  export CP_RUN_ID
  CP_SITE_ORIGIN=tier-a-run
  export CP_SITE_ORIGIN
  CP_COMMAND_DIR="${CP_COMMAND_DIR:-$command_dir}"
  declare -gA results=([sweep]=skipped [site-up]=skipped [tier-a-test]=skipped [site-down]=skipped)
  declare -gA minutes=([sweep]=0 [site-up]=0 [tier-a-test]=0 [site-down]=0)
  child="" up_started=false down_completed=false interrupted=false active_step=site-up step_started="$SECONDS"
  trap finish EXIT
  trap 'interrupted=true; exit 75' INT TERM
  active_step=sweep step_started="$SECONDS"
  local available
  available=$(($(cp_remaining) - teardown_reserve))
  local sweep_status=0
  run_step sweep "$available" || sweep_status=$?
  if [ "$sweep_status" -eq 75 ]; then return 75; fi
  if [ "$sweep_status" -ne 0 ]; then
    echo "The Tier A sweep did not remove every abandoned run; continuing to site preflight."
  fi
  active_step=site-up step_started="$SECONDS"
  up_started=true
  available=$(($(cp_remaining) - teardown_reserve))
  CP_SITE_REMOVE_ON_FAILURE=false run_step site-up "$available" "$CP_RUN_ID" "$1" || return $?
  active_step=tier-a-test step_started="$SECONDS"
  available=$(($(cp_remaining) - teardown_reserve))
  run_step tier-a-test "$available" "$CP_RUN_ID" || return $?
  active_step=site-down step_started="$SECONDS"
  if [ -n "${CP_MAX_MINUTES:-}" ] && (( $(cp_remaining) < teardown_reserve )); then
    interrupted=true
    return 75
  fi
  run_step site-down "$(cp_remaining)" "$CP_RUN_ID" || return $?
  down_completed=true
}

exec 3>&1
exec > >(cp_sanitise) 2>&1
main "$@"
