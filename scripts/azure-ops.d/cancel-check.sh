#!/usr/bin/env bash
# Usage: ./deploy.sh cancel-check <version> [after-arc]
# Proves cleanup of an interrupted Tier A deployment (section 15.7).
set -euo pipefail
command_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$command_dir/_site.sh"

az() {
  local remaining
  if [ -z "${CP_MAX_MINUTES:-}" ]; then
    command az "$@"
    return $?
  fi
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 124
  timeout --kill-after=1 "$remaining" az "$@"
}

deployment_started_probe() {
  local state resources count deployment_id configure connectivity status=0
  if ! kill -0 "$child" 2>/dev/null; then
    echo "ERROR: deployment child exited before resources were ready." >&2
    return 2
  fi
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return $?
  resources="$(site_tagged_resources)" || return $?
  count="$(grep -c . <<<"$resources" || true)"
  if cp_stack_active_state "$state"; then
    cp_stack_settle_probe "$SITE_STACK" "$RG_SITE" || status=$?
    [ "$status" -le 1 ] || return "$status"
  fi
  if [ "$state" = deploying ] && [ -n "$resources" ] && [ "$cancel_mode" = after-arc ]; then
    if ! deployment_id="$(cp_capture_output az stack group show --name "$SITE_STACK" --resource-group "$RG_SITE" \
      --query deploymentId -o tsv --only-show-errors)"; then
      cp_is_not_found "$deployment_id" && return 1
      printf '%s\n' "$deployment_id" >&2
      return 2
    fi
    if [ -n "$deployment_id" ] && [ "$deployment_id" != None ]; then
      if ! configure="$(cp_capture_output az deployment group show --resource-group "$RG_SITE" \
        --name "${deployment_id##*/}" --query properties.parameters.configureCluster.value \
        -o tsv --only-show-errors)"; then
        cp_is_not_found "$configure" && return 1
        printf '%s\n' "$configure" >&2
        return 2
      fi
      if ! connectivity="$(cp_capture_output az connectedk8s show --name "$(site_cluster_name)" \
        --resource-group "$RG_SITE" --query connectivityStatus -o tsv --only-show-errors)"; then
        cp_is_not_found "$connectivity" && return 1
        printf '%s\n' "$connectivity" >&2
        return 2
      fi
      if [ "$configure" = true ] && [ "$connectivity" = Connected ]; then
        started=passed
        printf 'Arc connected and cluster configuration started with %s tagged resources\n' "$count"
        return 0
      fi
    fi
  elif [ "$state" = deploying ] && [ -n "$resources" ]; then
    started=passed
    printf 'deployment started with %s tagged resources\n' "$count"
    return 0
  fi
  printf '%s\t%s\n' "$state" "$count"
  return 1
}

kill_child() {
  [ -n "$child" ] || return 0
  kill -KILL -- "-$child" "$child" 2>/dev/null || true
  kill -KILL -- "-$child" 2>/dev/null || true
  wait "$child" 2>/dev/null || true
  child=""
}

sweep_run() {
  local remaining result=0
  remaining=0
  if [ -n "${CP_MAX_MINUTES:-}" ]; then
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 1
  fi
  timeout --kill-after=1 "$remaining" bash -c '
    source "$1"
    cp_init || exit 1
    CP_DEADLINE=0
    if (( $3 > 0 )); then CP_DEADLINE=$((SECONDS + $3)); fi
    site_install_extensions && site_sweep false "$2"
  ' bash "$command_dir/_site.sh" "$CP_RUN_ID" "$remaining" &
  worker=$!
  wait "$worker" || result=1
  worker=""
  return "$result"
}

nothing_left() {
  local state resources clusters
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  clusters="$(az connectedk8s list --resource-group "$RG_SITE" -o json --only-show-errors)" ||
    return 1
  resources="$(site_tagged_resources)" || return 1
  [ "$state" = not-found ] && [ -z "$resources" ] &&
    jq -e --arg name "$(site_cluster_name)" 'all(.[]; .name != $name)' <<<"$clusters" >/dev/null
}

finish() {
  local status=$?
  trap - EXIT INT TERM
  kill_child
  if [ -n "$worker" ]; then
    kill -KILL -- "-$worker" "$worker" 2>/dev/null || true
    kill -KILL -- "-$worker" 2>/dev/null || true
    wait "$worker" 2>/dev/null || true
  fi
  if [ "$status" -ne 0 ]; then
    if sweep_run; then swept=passed; else swept=failed; fi
    if nothing_left; then empty=passed; else empty=failed; fi
  fi
  rm -f "$deployment_log"
  printf 'deployment started\t%s\ndeployment interrupted\t%s\nsweep\t%s\nnothing left\t%s\n' \
    "$started" "$interrupted" "$swept" "$empty" | cp_table Step Result
  exit "$status"
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] &&
    [[ "${2:-before-arc}" = before-arc || "${2:-before-arc}" = after-arc ]] || {
    echo "Usage: ./deploy.sh cancel-check <version> [after-arc]"
    return 1
  }
  cancel_mode="${2:-before-arc}"
  cp_release_version_check "$1" || return $?
  cp_init || return 1
  cp_deadline 0 || return $?
  CP_RUN_ID="$(cp_new_run_id)"
  export CP_RUN_ID
  CP_SITE_ORIGIN=tier-a-run
  export CP_SITE_ORIGIN
  SITE_STACK="cp-site-$CP_RUN_ID"
  CP_COMMAND_DIR="${CP_COMMAND_DIR:-$command_dir}"
  child="" worker="" started=failed interrupted=skipped swept=skipped empty=skipped
  deployment_log="$(mktemp)"
  trap finish EXIT
  trap 'exit 1' INT TERM
  local began="$SECONDS" wait_status=0
  setsid bash "$CP_COMMAND_DIR/site-up.sh" "$CP_RUN_ID" "$1" >"$deployment_log" 2>&1 &
  child=$!
  site_wait_progress "site deployment start" "${CP_STALL_SECONDS:-1200}" \
    deployment_started_probe || wait_status=$?
  [ "$wait_status" -eq 0 ] || return "$wait_status"
  [ "$started" = passed ] || return 1
  kill -KILL -- "-$child" 2>/dev/null || return 1
  wait "$child" 2>/dev/null || true
  child=""
  interrupted=passed
  printf 'Deployment ran for %s minutes before interruption.\n' "$(((SECONDS - began) / 60))"
  if sweep_run; then swept=passed; else swept=failed; return 1; fi
  if nothing_left; then empty=passed; else empty=failed; return 1; fi
}

exec > >(cp_sanitise | sed -u -E 's/r[0-9a-f]{6}/<run>/g') 2>&1
main "$@"
