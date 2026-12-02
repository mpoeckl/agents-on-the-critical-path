#!/usr/bin/env bash
# Usage: /azure cloud-smoke
# Runs the cloud-zone model endpoint smoke job and reports its content-free results.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

execution_status() {
  az containerapp job execution show --name "$1" --resource-group "$RG_CLOUD" \
    --job-execution-name "$2" --query properties.status -o tsv --only-show-errors
}

execution_finished() {
  local status
  status="$(execution_status "$1" "$2")" || return 1
  [[ "$status" == Succeeded || "$status" == Failed || "$status" == Stopped ]]
}

main() {
  [ "$#" -eq 0 ] || { echo "Usage: /azure cloud-smoke"; return 1; }
  cp_init || return 1
  cp_deadline 10 || return 1

  local workspace execution status query result rows failed
  workspace="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  workspace="$(jq -er 'select(type == "string" and length > 0)' <<<"$workspace")" || {
    echo "The platform Log Analytics workspace ID is unavailable."
    return 1
  }
  execution="$(az containerapp job start --name cp-model-smoke --resource-group "$RG_CLOUD" \
    --query name -o tsv --only-show-errors)" || return 1
  [[ "$execution" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || {
    echo "The model smoke job did not return an execution."
    return 1
  }
  cp_wait "cloud model smoke" 600 execution_finished cp-model-smoke "$execution" || true
  status="$(execution_status cp-model-smoke "$execution" 2>/dev/null || echo unknown)"

  query="ContainerAppConsoleLogs_CL
    | where ContainerAppName_s == 'cp-model-smoke'
    | where ContainerName_s == 'model-smoke'
    | where ContainerGroupName_s == '$execution'
    | order by TimeGenerated asc
    | project Log_s"
  result="$(az monitor log-analytics query --workspace "$workspace" \
    --analytics-query "$query" --timespan PT1H -o json --only-show-errors)" || return 1
  rows="$(jq -cer '[.tables[0].rows[][0] | fromjson]' <<<"$result")" || {
    echo "The model smoke job returned no valid result lines."
    return 1
  }
  jq -r '.[] | [.role, .outcome, (.reportedModel // "unknown"), (.expectedModel // "unknown"), (.durationSeconds | tostring)] | @tsv' \
    <<<"$rows" | cp_table "Role" "Outcome" "Reported model" "Expected model" "Duration (s)"
  failed="$(jq -r 'length != 1 or any(.[]; .check != "model-role" or .zone != "cloud" or .outcome != "ok")' \
    <<<"$rows")"
  [ "$status" = Succeeded ] && [ "$failed" = false ]
}

main "$@"
