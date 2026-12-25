#!/usr/bin/env bash
# Usage: ./deploy.sh cancel-check <version>
# Proves cleanup of an interrupted Tier A deployment (section 15.7).
set -euo pipefail
command_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$command_dir/_site.sh"

az() {
  local remaining
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 124
  timeout --kill-after=1 "$remaining" az "$@"
}

deployment_started_probe() {
  local state resources count
  if ! kill -0 "$child" 2>/dev/null; then
    echo "ERROR: deployment child exited before resources were ready." >&2
    return 2
  fi
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return $?
  resources="$(site_tagged_resources)" || return $?
  count="$(grep -c . <<<"$resources" || true)"
  if [ "$state" = deploying ] && [ -n "$resources" ]; then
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
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  timeout --kill-after=1 "$remaining" bash -c '
    source "$1"
    cp_init || exit 1
    CP_DEADLINE=$((SECONDS + $3))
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
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh cancel-check <version>"
    return 1
  }
  cp_release_version_check "$1" || return $?
  cp_init || return 1
  cp_deadline 75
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
  cp_wait_progress "site deployment start" "${CP_STALL_SECONDS:-1200}" \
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
