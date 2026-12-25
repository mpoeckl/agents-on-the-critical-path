#!/usr/bin/env bash
# Usage: ./deploy.sh flow-diagnostics <minutes>
# Locates where a message flow stopped, without content: the message counts and last access of
# each exchange queue, and the allowlisted spans and log events of the units in the platform
# workspace for the last given minutes.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

FLOW_BODY=""
FLOW_MINUTES=""
FLOW_CUSTOMER_ID=""
QUEUES_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/infra/platform/queues.json"

flow_on_exit() {
  rm -f "${FLOW_BODY:-}"
}

# Prints each value of a row when it uses only the characters of allowlisted values (unit
# names, span names, routes, event types, outcomes and times), and "(withheld)" otherwise.
FLOW_SAFE_ROW='map(tostring | if test("^[A-Za-z0-9 ._:/{}()-]{0,100}$") then . else "(withheld)" end)
  | @tsv'

flow_queue_rows() {
  local namespace_id="$1" queue response
  while IFS= read -r queue; do
    [[ "$queue" =~ ^[a-z0-9-]{1,50}$ ]] || continue
    response="$(az rest --method get \
      --url "https://management.azure.com${namespace_id}/queues/${queue}?api-version=2021-11-01" \
      -o json --only-show-errors 2>/dev/null || printf '{}')"
    jq -r --arg queue "$queue" '
      (.properties // {}) as $queue_properties
      | ($queue_properties.countDetails // {}) as $counts
      | [ $queue,
          ($counts.activeMessageCount // "unknown"),
          ($counts.deadLetterMessageCount // "unknown"),
          ($counts.scheduledMessageCount // "unknown"),
          ($queue_properties.accessedAt // "unknown" | tostring | .[0:19]),
          ($queue_properties.updatedAt // "unknown" | tostring | .[0:19]) ]
      | '"$FLOW_SAFE_ROW" <<<"$response" 2>/dev/null || printf '%s\tunavailable\n' "$queue"
  done < <(jq -r '.[].name' "$QUEUES_FILE")
}

flow_query() {
  local query="$1" response status=0
  FLOW_BODY="$(mktemp)"
  chmod 600 "$FLOW_BODY"
  jq -cn --arg query "$query" --arg span "PT${FLOW_MINUTES}M" '{query:$query,timespan:$span}' \
    >"$FLOW_BODY"
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${FLOW_CUSTOMER_ID}/query" \
    --resource https://api.loganalytics.io --body "@$FLOW_BODY" \
    -o json --only-show-errors 2>/dev/null)" || status=$?
  rm -f "$FLOW_BODY"
  FLOW_BODY=""
  [ "$status" -eq 0 ] || return 1
  jq -r '.tables[0].rows[]? | '"$FLOW_SAFE_ROW" <<<"$response"
}

main() {
  [ "$#" -eq 1 ] && [[ "$1" =~ ^[0-9]{1,4}$ ]] && (( 10#$1 >= 5 && 10#$1 <= 1440 )) || {
    echo "Usage: ./deploy.sh flow-diagnostics <minutes>, with 5 to 1440 minutes."
    return 1
  }
  trap flow_on_exit EXIT
  cp_init || return 1
  cp_deadline 15 || return 1
  FLOW_MINUTES="$((10#$1))"
  az account get-access-token --resource https://api.loganalytics.io \
    -o none --only-show-errors >/dev/null || return 1
  local namespace_id rows
  namespace_id="$(cp_stack_output cp-platform "$RG_PLATFORM" serviceBusNamespaceId |
    jq -er 'select(type == "string" and
      test("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\\.ServiceBus/namespaces/[^/]+$"; "i"))')" || {
    echo "The platform Service Bus namespace is unavailable."
    return 1
  }
  FLOW_CUSTOMER_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId |
    jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))')" || {
    echo "The platform workspace is unavailable."
    return 1
  }

  cp_section "Exchange queues"
  flow_queue_rows "$namespace_id" |
    cp_table "Queue" "Active" "Dead-lettered" "Scheduled" "Last access (UTC)" "Last update (UTC)"

  cp_section "Spans, last ${FLOW_MINUTES} minutes"
  rows="$(flow_query "OTelSpans
| extend Service = coalesce(tostring(column_ifexists('ServiceName', '')), tostring(ResourceAttributes['service.name'])),
    Zone = tostring(Attributes['cp.zone']),
    Route = tostring(Attributes['http.route']),
    Outcome = tostring(Attributes['cp.outcome'])
| summarize Spans = count(), Errors = countif(StatusCode =~ 'Error'), First = min(TimeGenerated), Last = max(TimeGenerated)
    by Service, Zone, Name, Route, Outcome
| extend First = format_datetime(First, 'HH:mm:ss'), Last = format_datetime(Last, 'HH:mm:ss')
| project Service, Zone, Name, Route, Outcome, Spans, Errors, First, Last
| order by First asc
| take 120")" || rows="unavailable"
  printf '%s\n' "$rows" |
    cp_table "Unit" "Zone" "Span" "Route" "Outcome" "Spans" "Errors" "First" "Last"

  cp_section "Log events, last ${FLOW_MINUTES} minutes"
  rows="$(flow_query "OTelLogs
| extend Service = coalesce(tostring(column_ifexists('ServiceName', '')), tostring(ResourceAttributes['service.name'])),
    Zone = tostring(Attributes['cp.zone']),
    Severity = tostring(column_ifexists('SeverityText', '')),
    Event = tostring(Attributes['cp.event_type']),
    Outcome = tostring(Attributes['cp.outcome'])
| summarize Records = count(), First = min(TimeGenerated), Last = max(TimeGenerated)
    by Service, Zone, Severity, Body = tostring(Body), Event, Outcome
| extend First = format_datetime(First, 'HH:mm:ss'), Last = format_datetime(Last, 'HH:mm:ss')
| project Service, Zone, Severity, Body, Event, Outcome, Records, First, Last
| order by First asc
| take 120")" || rows="unavailable"
  printf '%s\n' "$rows" |
    cp_table "Unit" "Zone" "Severity" "Body" "Event" "Outcome" "Records" "First" "Last"

  # The attribute keys of the telemetry canary's records show whether the positive controls
  # carry their run ID; a key that holds a canary token and every value are withheld.
  cp_section "Attribute keys of telemetry canary records, last ${FLOW_MINUTES} minutes"
  rows="$(flow_query "union withsource=SourceTable OTelSpans, OTelLogs
| extend Service = coalesce(tostring(column_ifexists('ServiceName', '')), tostring(ResourceAttributes['service.name']))
| where Service == 'telemetry-canary'
| extend Record = coalesce(tostring(column_ifexists('Name', '')), tostring(column_ifexists('Body', '')))
| mv-expand Key = bag_keys(Attributes) to typeof(string)
| extend RunId = iff(Key == 'cp.run_id',
    iff(tostring(Attributes['cp.run_id']) matches regex '^run-[0-9A-HJKMNP-TV-Z]{26}\$', 'run ID', 'other value'), ''),
    Key = iff(Key startswith 'canary.', 'canary token', Key)
| summarize Records = count() by SourceTable, Record, Key, RunId
| order by SourceTable asc, Record asc, Key asc
| take 120")" || rows="unavailable"
  printf '%s\n' "$rows" |
    cp_table "Table" "Record" "Attribute key" "Run ID value" "Records"
}

main "$@" 2>&1 | cp_sanitise
