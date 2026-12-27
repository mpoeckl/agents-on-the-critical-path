#!/usr/bin/env bash
# Usage: ./deploy.sh cloud-events <app or job> [<hours>]
# Lists the platform events of a cloud worker app or job from the platform workspace: revisions, replicas, image pulls, probes, container starts and exits
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

names='^(workflow-host|exchange-relay|notification-service|partner-exchange|telemetry-collector|provision-cloud|model-smoke|site-probe)$'

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] && [[ "$1" =~ $names ]] &&
    [[ "${2:-6}" =~ ^([1-9]|1[0-9]|2[0-4])$ ]] || {
    echo "Usage: ./deploy.sh cloud-events <app or job> [<hours>]"
    echo "Apps and jobs: workflow-host, exchange-relay, notification-service, partner-exchange, telemetry-collector, provision-cloud, model-smoke, site-probe; hours: 1 to 24 (default 6)."
    return 1
  }
  cp_init || return 1
  cp_deadline 10 || return 1
  local cloud_name_prefix resource hours="${2:-6}" customer_id query body response status=0
  cloud_name_prefix="$(cp_name_prefix cloud-zone)" || return 1
  resource="${cloud_name_prefix}-$1"
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer_id="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id")" || {
    echo "The platform workspace is unavailable."
    return 1
  }
  # System logs of the environment only; console output of the apps is not collected.
  query="union isfuzzy=true
  (ContainerAppSystemLogs
    | where ContainerAppName == '${resource}' or JobName == '${resource}'
    | project TimeGenerated, RevisionName, ReplicaName, Reason, Log),
  (AzureDiagnostics
    | where Category == 'ContainerAppSystemLogs'
    | extend ContainerAppName = tostring(column_ifexists('ContainerAppName_s', '')),
        JobName = tostring(column_ifexists('JobName_s', '')),
        RevisionName = tostring(column_ifexists('RevisionName_s', '')),
        ReplicaName = tostring(column_ifexists('ReplicaName_s', '')),
        Reason = tostring(column_ifexists('Reason_s', '')),
        Log = tostring(column_ifexists('Log_s', ''))
    | where ContainerAppName == '${resource}' or JobName == '${resource}'
    | project TimeGenerated, RevisionName, ReplicaName, Reason, Log)
| where TimeGenerated > ago(${hours}h)
| top 60 by TimeGenerated desc
| order by TimeGenerated asc"
  body="$(mktemp)"
  chmod 600 "$body"
  jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$body"
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${customer_id}/query" \
    --resource https://api.loganalytics.io --body "@$body" -o json --only-show-errors \
    2>/dev/null)" || status=$?
  rm -f "$body"
  [ "$status" -eq 0 ] || {
    echo "The platform workspace could not be queried."
    return 1
  }
  jq -r '.tables[0].rows[]?
    | [(.[0] | tostring | .[5:19] | sub("T"; " ")), (.[1] | tostring), (.[2] | tostring),
       (.[3] | tostring), (.[4] | tostring)]
    | map(gsub("[\t\r\n|`]"; " ") | .[0:300]) | @tsv' <<<"$response" |
    cp_table "Time (UTC)" "Revision" "Replica" "Reason" "Event"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@" 2>&1 | cp_sanitise
fi
