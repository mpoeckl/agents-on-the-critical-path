#!/usr/bin/env bash
# Usage: ./deploy.sh cloud-provision-logs [<execution>]
# Reports the state, content-free provisioning lines and platform events of a cloud provisioning job execution, by default the latest
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_provisioning.sh"

main() {
  [ "$#" -le 1 ] || {
    echo "Usage: ./deploy.sh cloud-provision-logs [<execution>]"
    return 1
  }
  cp_init || return 1
  CP_CLOUD_NAME_PREFIX="$(cp_name_prefix cloud-zone)" || return 1
  CP_PROVISIONING_JOB="${CP_CLOUD_NAME_PREFIX}-provision-cloud"
  cp_deadline 15 || return 1
  local execution="${1:-}" executions row log_file
  if [ -n "$execution" ] && [[ ! "$execution" =~ $CP_EXECUTION_PATTERN ]]; then
    echo "Invalid execution name."
    return 1
  fi
  executions="$(az containerapp job execution list --name "$CP_PROVISIONING_JOB" \
    --resource-group "$RG_CLOUD" -o json --only-show-errors 2>/dev/null)" || {
    echo "The cloud provisioning job is not deployed."
    return 1
  }
  if [ -z "$execution" ]; then
    execution="$(jq -r '(if type == "array" then . else (.value // []) end)
      | [.[] | select((.properties.startTime // "") != "")]
      | sort_by(.properties.startTime) | last | .name // empty' <<<"$executions")"
  fi
  row="$(jq -r --arg name "$execution" '(if type == "array" then . else (.value // []) end)
    | .[] | select(.name == $name)
    | [.name, (.properties.status // "unknown"), (.properties.startTime // ""),
       (.properties.endTime // "")] | map(tostring) | @tsv' <<<"$executions")"
  [ -n "$execution" ] && [ -n "$row" ] || {
    echo "No execution of the cloud provisioning job was found."
    return 1
  }
  printf '%s\n' "$row" | cp_table "Execution" "Status" "Started" "Ended"
  cp_section "Provisioning lines"
  log_file="$(mktemp)"
  CP_PROVISIONING_EVENTS_WAIT=0 cp_provisioning_report "$execution" "$log_file"
  rm -f "$log_file"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@" 2>&1 | cp_sanitise
fi
