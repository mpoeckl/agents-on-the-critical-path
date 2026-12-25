#!/usr/bin/env bash
# Usage: ./deploy.sh partner-path-logs [<hours>]
# Lists the partner path requests from the platform workspace: Application Gateway access and firewall records and API Management gateway records, without content
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -le 1 ] && [[ "${1:-2}" =~ ^([1-9]|1[0-9]|2[0-4])$ ]] || {
    echo "Usage: ./deploy.sh partner-path-logs [<hours>]"
    echo "Hours: 1 to 24 (default 2)."
    return 1
  }
  cp_init || return 1
  cp_deadline 10 || return 1
  local hours="${1:-2}" customer_id query body response status=0
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer_id="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id")" || {
    echo "The platform workspace is unavailable."
    return 1
  }
  # Paths without query strings, status codes, durations, error reasons and rule IDs only:
  # no client addresses, headers, bodies, error messages or matched request data.
  query="let since = ago(${hours}h);
union isfuzzy=true
  (AGWAccessLogs | where TimeGenerated > since
    | project TimeGenerated, Source = 'gateway',
        Request = strcat(tostring(column_ifexists('HttpMethod', '')), ' ',
          tostring(split(tostring(column_ifexists('RequestUri', '')), '?')[0])),
        Status = tostring(column_ifexists('HttpStatus', '')),
        Detail = strcat('backend ', tostring(column_ifexists('ServerStatus', '')),
          ' after ', tostring(column_ifexists('ServerResponseLatency', '')),
          ' s; total ', tostring(column_ifexists('TimeTaken', '')),
          ' s; client certificate ', tostring(column_ifexists('SslClientVerify', '')))),
  (AzureDiagnostics | where TimeGenerated > since and Category == 'ApplicationGatewayAccessLog'
    | project TimeGenerated, Source = 'gateway',
        Request = strcat(tostring(column_ifexists('httpMethod_s', '')), ' ',
          tostring(split(tostring(column_ifexists('requestUri_s', '')), '?')[0])),
        Status = tostring(column_ifexists('httpStatus_d', '')),
        Detail = strcat('backend ', tostring(column_ifexists('serverStatus_s', '')),
          ' after ', tostring(column_ifexists('serverResponseLatency_s', '')),
          ' s; total ', tostring(column_ifexists('timeTaken_d', '')),
          ' s; client certificate ', tostring(column_ifexists('sslClientVerify_s', '')))),
  (AGWFirewallLogs | where TimeGenerated > since
    | project TimeGenerated, Source = 'firewall',
        Request = tostring(split(tostring(column_ifexists('RequestUri', '')), '?')[0]),
        Status = tostring(column_ifexists('Action', '')),
        Detail = strcat('rule ', tostring(column_ifexists('RuleId', '')))),
  (AzureDiagnostics | where TimeGenerated > since and Category == 'ApplicationGatewayFirewallLog'
    | project TimeGenerated, Source = 'firewall',
        Request = tostring(split(tostring(column_ifexists('requestUri_s', '')), '?')[0]),
        Status = tostring(column_ifexists('action_s', '')),
        Detail = strcat('rule ', tostring(column_ifexists('ruleId_s', '')))),
  (ApiManagementGatewayLogs | where TimeGenerated > since
    | project TimeGenerated, Source = 'api management',
        Request = strcat(tostring(column_ifexists('Method', '')), ' ',
          tostring(parse_url(tostring(column_ifexists('Url', ''))).Path)),
        Status = tostring(column_ifexists('ResponseCode', '')),
        Detail = strcat('backend ', tostring(column_ifexists('BackendResponseCode', '')),
          ' after ', tostring(column_ifexists('BackendTime', '')), ' ms; total ',
          tostring(column_ifexists('TotalTime', '')), ' ms; ',
          tostring(column_ifexists('LastErrorSource', '')), ' ',
          tostring(column_ifexists('LastErrorReason', '')), ' ',
          tostring(column_ifexists('LastErrorSection', '')))),
  (AzureDiagnostics | where TimeGenerated > since and Category == 'GatewayLogs'
    | project TimeGenerated, Source = 'api management',
        Request = strcat(tostring(column_ifexists('method_s', '')), ' ',
          tostring(parse_url(tostring(column_ifexists('url_s', ''))).Path)),
        Status = tostring(column_ifexists('responseCode_d', '')),
        Detail = strcat('backend ', tostring(column_ifexists('backendResponseCode_d', '')),
          ' after ', tostring(column_ifexists('backendTime_d', '')), ' ms; total ',
          tostring(column_ifexists('DurationMs', '')), ' ms; ',
          tostring(column_ifexists('lastError_source_s', '')), ' ',
          tostring(column_ifexists('lastError_reason_s', '')), ' ',
          tostring(column_ifexists('lastError_section_s', ''))))
| top 80 by TimeGenerated desc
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
    | map(gsub("[\t\r\n|`]"; " ") | .[0:200]) | @tsv' <<<"$response" |
    cp_table "Time (UTC)" "Source" "Request" "Status" "Detail"
  echo "Records reach the workspace a few minutes after the request."
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@" 2>&1 | cp_sanitise
fi
