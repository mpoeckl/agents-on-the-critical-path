#!/usr/bin/env bash
# Usage: /azure tier-a-run <version>
# Deploys, tests and removes a Tier A run in one job (section 12.5).
set -euo pipefail
command_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$command_dir/lib.sh"

run_step() {
  local step="$1" limit="$2" began="$SECONDS" remaining result=0
  shift 2
  remaining="$(cp_remaining)"
  (( remaining < limit )) || remaining="$limit"
  local -a step_env=()
  if [ "$step" = site-up ]; then
    step_env+=("CP_SITE_UP_BUDGET_SECONDS=$remaining")
  fi
  cp_section "$step"
  if (( remaining > 0 )); then
    env "${step_env[@]}" timeout --signal=TERM --kill-after="$step_grace" \
      "$remaining" bash "$CP_COMMAND_DIR/$step.sh" "$@" &
    child=$!
    wait "$child" || result=1
    child=""
  else
    result=1
  fi
  minutes["$step"]=$(((SECONDS - began) / 60))
  if [ "$result" -eq 0 ]; then results["$step"]=passed; else results["$step"]=failed; fi
  return "$result"
}

finish() {
  local status=$? watchdog
  trap - EXIT INT TERM
  if [ -n "$child" ]; then
    kill -TERM "$child" 2>/dev/null || true
    (sleep "$step_grace"; kill -KILL -- "-$child" 2>/dev/null || kill -KILL "$child" 2>/dev/null || true) >/dev/null 2>&1 &
    watchdog=$!
    wait "$child" 2>/dev/null || true
    kill "$watchdog" 2>/dev/null || true
    wait "$watchdog" 2>/dev/null || true
    results["$active_step"]=failed
    minutes["$active_step"]=$(((SECONDS - step_started) / 60))
  fi
  if [ "$interrupted" = true ]; then
    printf 'Remove this run with: site-down %s\n' "$CP_RUN_ID" >&3
    status=75
  elif [ "$up_started" = true ] && [ "$down_completed" = false ]; then
    run_step site-down "$(cp_remaining)" "$CP_RUN_ID" || status=1
  fi
  local step
  for step in site-up tier-a-test site-down; do
    printf '%s\t%s\t%s\n' "$step" "${results[$step]}" "${minutes[$step]}"
  done | cp_table Step Result Minutes
  exit "$status"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-a-run <version>"
    return 1
  }
  cp_release_version_check "$1" || return $?
  step_grace="${CP_TIER_A_STEP_GRACE_SECONDS:-120}"
  [[ "$step_grace" =~ ^[0-9]{1,6}$ ]] || { echo "Invalid Tier A step grace."; return 2; }
  step_grace=$((10#$step_grace))
  cp_deadline 110
  if [ "${CP_RUN_ID+x}" = x ]; then
    cp_run_id_ok "$CP_RUN_ID" || { echo "Invalid run ID."; return 3; }
  else
    CP_RUN_ID="$(cp_new_run_id)"
  fi
  export CP_RUN_ID
  CP_COMMAND_DIR="${CP_COMMAND_DIR:-$command_dir}"
  declare -gA results=([site-up]=skipped [tier-a-test]=skipped [site-down]=skipped)
  declare -gA minutes=([site-up]=0 [tier-a-test]=0 [site-down]=0)
  child="" up_started=false down_completed=false interrupted=false active_step=site-up step_started="$SECONDS"
  trap finish EXIT
  trap 'interrupted=true; exit 75' INT TERM
  up_started=true
  # A new site takes up to 70 minutes. Reserving the documented 25-minute teardown budget
  # within the 110-minute deadline leaves about 15 minutes for the Tier A test.
  CP_SITE_REMOVE_ON_FAILURE=false run_step site-up 4200 "$CP_RUN_ID" "$1" || return 1
  active_step=tier-a-test step_started="$SECONDS"
  local available
  available=$(($(cp_remaining) - 1500))
  (( available <= 1800 )) || available=1800
  run_step tier-a-test "$available" "$CP_RUN_ID" || return 1
  active_step=site-down step_started="$SECONDS"
  run_step site-down "$(cp_remaining)" "$CP_RUN_ID" || return 1
  down_completed=true
}

exec 3>&1
exec > >(cp_sanitise | sed -u -E 's/r[0-9a-f]{6}/<run>/g') 2>&1
main "$@"
