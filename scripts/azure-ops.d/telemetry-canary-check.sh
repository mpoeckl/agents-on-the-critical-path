#!/usr/bin/env bash
# Usage: /azure telemetry-canary-check <run>
# Checks that neither zone exports canary values or fields outside the telemetry allowlist.
# shellcheck source=scripts/azure-ops.d/_site.sh
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

TELEMETRY_ROWS=""
TELEMETRY_FAILED=false
TELEMETRY_ROLE_ASSIGNMENT=""
TELEMETRY_BODY=""
TELEMETRY_RESPONSE=""
TELEMETRY_REMOTE_SCRIPT=""
TELEMETRY_TOKEN=""
TELEMETRY_START=""
TELEMETRY_WORKSPACE=""
TELEMETRY_PROM_ENDPOINT=""
TELEMETRY_ROLE_PRINCIPAL=""
TELEMETRY_ROLE_SCOPE=""
TELEMETRY_ROLE_STARTED=false
TELEMETRY_NAMES="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/config/telemetry/collector-names.json"
TELEMETRY_ALLOWLIST="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/config/telemetry/allowlist.yaml"

telemetry_add_result() {
  local name="$1" count="$2" result="$3"
  TELEMETRY_ROWS+="${name}"$'\t'"${count}"$'\t'"${result}"$'\n'
  [ "$result" = Passed ] || TELEMETRY_FAILED=true
}

telemetry_on_exit() {
  local status=$? id
  trap - EXIT
  if [ "$TELEMETRY_ROLE_STARTED" = true ] && [ -z "$TELEMETRY_ROLE_ASSIGNMENT" ] &&
    [ -n "$TELEMETRY_ROLE_PRINCIPAL" ] && [ -n "$TELEMETRY_ROLE_SCOPE" ]; then
    while IFS= read -r id; do
      [ -n "$id" ] || continue
      if ! az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1; then
        status=1
      fi
    done < <(az role assignment list --scope "$TELEMETRY_ROLE_SCOPE" \
      --assignee "$TELEMETRY_ROLE_PRINCIPAL" -o json --only-show-errors 2>/dev/null |
      jq -r '.[] | select(.roleDefinitionName == "Monitoring Data Reader") | .id // empty')
  fi
  if [ -n "$TELEMETRY_ROLE_ASSIGNMENT" ]; then
    if az role assignment delete --ids "$TELEMETRY_ROLE_ASSIGNMENT" \
      --only-show-errors >/dev/null 2>&1; then
      TELEMETRY_ROLE_ASSIGNMENT=""
    else
      echo "The temporary workspace role could not be removed." >&2
      status=1
    fi
  fi
  rm -f "${TELEMETRY_BODY:-}" "${TELEMETRY_RESPONSE:-}" "${TELEMETRY_REMOTE_SCRIPT:-}"
  if [ -n "$TELEMETRY_ROWS" ]; then
    printf '%s' "$TELEMETRY_ROWS" | cp_table "Check" "Count" "Result"
  fi
  [ "$TELEMETRY_FAILED" = false ] || status=1
  exit "$status"
}

telemetry_execution_status() {
  local status
  status="$(az containerapp job execution show --name "$1" --resource-group "$RG_CLOUD" \
    --job-execution-name "$2" --query properties.status -o tsv --only-show-errors \
    2>/dev/null)" || return 1
  [[ "$status" =~ ^(Succeeded|Failed|Stopped|Running|Processing)$ ]] || return 1
  [ "$status" = Succeeded ]
}

telemetry_wait_execution() {
  local job="$1" execution="$2" stop=$((SECONDS + 300)) interval
  interval="${TELEMETRY_POLL_INTERVAL:-60}"
  [[ "$interval" =~ ^[0-9]+$ ]] || interval=60
  while true; do
    telemetry_execution_status "$job" "$execution" && return 0
    (( SECONDS < stop )) || return 1
    sleep "$interval"
  done
}

telemetry_node_probe() {
  local token="$1" library="$2" raw="$3" response message result
  TELEMETRY_REMOTE_SCRIPT="$(mktemp)"
  chmod 600 "$TELEMETRY_REMOTE_SCRIPT"
  printf 'set -- %q %q %q\n' "$token" "$library" "$raw" >"$TELEMETRY_REMOTE_SCRIPT"
  cat "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/tier-a/telemetry_canary.sh" \
    >>"$TELEMETRY_REMOTE_SCRIPT"
  response="$(az vm run-command invoke --resource-group "$RG_SITE" --name "$(site_node_name)" \
    --command-id RunShellScript --scripts "@$TELEMETRY_REMOTE_SCRIPT" \
    --output json --only-show-errors 2>/dev/null)" || return 1
  message="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[^\\n]+)\\n\\n\\[stderr\\]\\n\\s*\\z") | .out
  ' <<<"$response")" || return 1
  result="$(jq -ce '
    select(type == "object" and .admitted == true and .succeeded == true and
      (.raw | type == "object" and
        .traces == 200 and .logs == 200 and .metrics == 200))
  ' <<<"$message")" || return 1
  printf '%s\n' "$result"
}

telemetry_cloud_probe() {
  local token="$1" library="$2" raw="$3" name definition execution response logs result
  name="${CP_NAME_PREFIX:-cp}-telemetry-canary"
  definition="$(az containerapp job show --name "$name" --resource-group "$RG_CLOUD" \
    --query "{id:id,container:properties.template.containers[0]}" -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e '(.id | type == "string" and startswith("/subscriptions/")) and
    (.container.name == "telemetry-canary") and
    (.container.image | type == "string" and
      test("(^|/)workflow-host@sha256:[0-9a-f]{64}$")) and
    (.container.command == ["python","-m","critical_path.telemetry.canary"]) and
    (.container.resources | type == "object" and has("cpu") and has("memory"))' \
    <<<"$definition" >/dev/null || return 1
  TELEMETRY_BODY="$(mktemp)"
  chmod 600 "$TELEMETRY_BODY"
  jq --arg token "$token" --arg library "$library" --arg raw "$raw" '
    .container as $container |
    {
      containers: [
        $container |
        {
          name, image, command,
          args: (.args // []),
          resources,
          env: ((.env // [] | map(select(.name != "CANARY_TOKEN" and
            .name != "CANARY_LIBRARY_RUN_ID" and .name != "CANARY_RAW_RUN_ID"))) + [
              {name: "CANARY_TOKEN", value: $token},
              {name: "CANARY_LIBRARY_RUN_ID", value: $library},
              {name: "CANARY_RAW_RUN_ID", value: $raw}
            ])
        }
      ]
    }
  ' <<<"$definition" >"$TELEMETRY_BODY" || return 1
  response="$(az rest --method post \
    --url "https://management.azure.com$(jq -r '.id' <<<"$definition")/start?api-version=2025-01-01" \
    --headers Content-Type=application/json --body "@$TELEMETRY_BODY" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  execution="$(jq -er '.name | strings | select(test("^[A-Za-z0-9._-]{1,128}$"))' \
    <<<"$response")" || return 1
  rm -f "$TELEMETRY_BODY"
  TELEMETRY_BODY=""
  telemetry_wait_execution "$name" "$execution" || return 1
  logs="$(az containerapp job logs show --name "$name" --resource-group "$RG_CLOUD" \
    --execution "$execution" --container telemetry-canary --only-show-errors \
    2>/dev/null)" || return 1
  result="$(CANARY_EXPECTED_TOKEN="$token" CANARY_EXPECTED_LIBRARY="$library" \
    CANARY_EXPECTED_RAW="$raw" python3 -c '
import json
import os
import sys

try:
    records = [json.loads(line) for line in sys.stdin if line.startswith("{")]
    item = next(
        record for record in reversed(records)
        if record.get("token") == os.environ["CANARY_EXPECTED_TOKEN"]
        and record.get("libraryRunId") == os.environ["CANARY_EXPECTED_LIBRARY"]
        and record.get("rawRunId") == os.environ["CANARY_EXPECTED_RAW"]
    )
    statuses = item.get("raw", {})
    if not all(statuses.get(key) == 200 for key in ("traces", "logs", "metrics")):
        raise ValueError
    print("{\"valid\":true}")
except Exception:
    print("{\"valid\":false}")
' <<<"$logs")"
  jq -e '.valid == true' <<<"$result" >/dev/null || return 1
}

telemetry_workspace_query() {
  local query="$1" customer response
  customer="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer")" || return 1
  TELEMETRY_BODY="$(mktemp)"
  chmod 600 "$TELEMETRY_BODY"
  jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$TELEMETRY_BODY"
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${customer}/query" \
    --resource https://api.loganalytics.io --body "@$TELEMETRY_BODY" \
    -o json --only-show-errors 2>/dev/null)" || {
    rm -f "$TELEMETRY_BODY"
    TELEMETRY_BODY=""
    return 1
  }
  rm -f "$TELEMETRY_BODY"
  TELEMETRY_BODY=""
  printf '%s\n' "$response"
}

telemetry_prom_query() {
  local path="$1"
  az rest --method get --url "${TELEMETRY_PROM_ENDPOINT%/}${path}" \
    --resource https://prometheus.monitor.azure.com \
    -o json --only-show-errors 2>/dev/null
}

telemetry_controls_arrived() {
  local query response prom id table count index
  query="union isfuzzy=true withsource=SourceTable OTelSpans, OTelLogs
| where TimeGenerated >= datetime(${TELEMETRY_START})
| extend RunId = tostring(column_ifexists('Attributes', dynamic({}))['cp.run_id'])
| where RunId in (${TELEMETRY_RUNS_KQL})
| summarize Records = count() by SourceTable, RunId"
  response="$(telemetry_workspace_query "$query")" || return 1
  for index in 0 1 2 3; do
    id="${TELEMETRY_RUN_IDS[$index]}"
    for table in OTelSpans OTelLogs; do
      count="$(jq -r --arg id "$id" --arg table "$table" '
        [.tables[]?.rows[]? | select(.[0] == $table and .[1] == $id) | .[2] |
          numbers] | add // 0
      ' <<<"$response")" || return 1
      if [ "$count" -lt 1 ]; then return 1; fi
    done
  done
  prom="$(telemetry_prom_query "/api/v1/query?query=cp_count")" || return 1
  for id in "${TELEMETRY_RUN_IDS[@]}"; do
    jq -e --arg id "$id" '
      .status == "success" and
      any(.data.result[]?; any(.metric | to_entries[]?; .value == $id))
    ' <<<"$prom" >/dev/null || return 1
  done
  jq -e '.status == "success"' <<<"$prom" >/dev/null
}

telemetry_wait_controls() {
  local stop=$((SECONDS + ${TELEMETRY_CONTROL_WAIT_SECONDS:-1500}))
  local interval="${TELEMETRY_POLL_INTERVAL:-60}"
  while true; do
    if telemetry_controls_arrived; then
      return 0
    fi
    (( SECONDS < stop )) || return 1
    sleep "$interval"
  done
}

telemetry_canary_scan() {
  local query response count
  query="union isfuzzy=true withsource=SourceTable
  OTelLogs, OTelSpans, OTelEvents, OTelResources, ContainerLogV2,
  ContainerAppConsoleLogs, ContainerAppConsoleLogs_CL, ContainerAppSystemLogs,
  ContainerAppSystemLogs_CL, AppTraces, AppRequests, AppDependencies, AppExceptions, AppMetrics
| where TimeGenerated >= datetime(${TELEMETRY_SCAN_START})
| where tostring(pack_all()) contains '${TELEMETRY_TOKEN}'
| summarize Matches = count()"
  response="$(telemetry_workspace_query "$query")" || return 1
  count="$(jq -r '[.tables[]?.rows[]? | .[0] | numbers] | add // 0' <<<"$response")" ||
    return 1
  telemetry_add_result "canary in logs and traces" "$count" "$([ "$count" -eq 0 ] && echo Passed || echo Failed)"

  telemetry_metric_scan
}

telemetry_metric_scan() {
  local names names_json name encoded series token_found=0 outside=0
  local allowed_keys
  # The Azure Monitor managed Prometheus ingestion layer adds these target labels. The
  # Prometheus data model documents job and instance as target labels:
  # https://learn.microsoft.com/azure/azure-monitor/metrics/prometheus-metrics-overview
  names="$(telemetry_prom_query "/api/v1/label/__name__/values?start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}")" || return 1
  jq -e '.status == "success" and (.data | type == "array")' <<<"$names" >/dev/null || return 1
  names_json="$(jq -c '.' "$TELEMETRY_NAMES")"
  allowed_keys="$(jq -c '.attributes | keys' "$TELEMETRY_NAMES")"
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    encoded="$(jq -rn --arg name "$name" '"{__name__=" + ($name | @json) + "}" | @uri')"
    series="$(telemetry_prom_query "/api/v1/series?match%5B%5D=${encoded}&start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}")" ||
      return 1
    jq -e --arg token "$TELEMETRY_TOKEN" --argjson names "$names_json" \
      --argjson allowed "$allowed_keys" '
      .status == "success" and (.data | type == "array") and
      all(.data[]; ((. as $series |
        all([($series | keys[]), ($series | to_entries[] | .value)][]; type == "string" and
          (ascii_downcase | contains($token | ascii_downcase) | not))
        and ($series.__name__ as $metric |
          (($names.metric_names | map(gsub("\\."; "_")) | index($metric)) != null))
        and all($series | keys[]; . as $label |
          $label == "__name__" or $label == "job" or $label == "instance" or
          ($allowed | map(gsub("\\."; "_")) | index($label)) != null)
      )))
    ' <<<"$series" >/dev/null || outside=1
    if jq -e --arg token "$TELEMETRY_TOKEN" '
      any(.data[]?; . as $series |
        any([($series | keys[]), ($series | to_entries[] | .value)][]; type == "string" and
          (ascii_downcase | contains($token | ascii_downcase))))
    ' <<<"$series" >/dev/null; then
      token_found=1
    fi
  done < <(jq -r '.data[]? | strings' <<<"$names")
  telemetry_add_result "canary in metrics" "$token_found" \
    "$([ "$token_found" -eq 0 ] && echo Passed || echo Failed)"
  telemetry_add_result "metric names and labels" "$outside" \
    "$([ "$outside" -eq 0 ] && echo Passed || echo Failed)"
}

telemetry_field_scan() {
  local query response scan
  query="union isfuzzy=true withsource=SourceTable OTelSpans, OTelLogs, OTelEvents, OTelResources
| where TimeGenerated >= datetime(${TELEMETRY_START})
| project SourceTable, Row = pack_all()"
  response="$(telemetry_workspace_query "$query")" || return 1
  scan="$(CANARY_ALLOWLIST="$TELEMETRY_NAMES" python3 -c '
import json
import os
import re
import sys

allow = json.load(open(os.environ["CANARY_ALLOWLIST"], encoding="utf-8"))
attributes = allow["attributes"]
violations = 0

def permitted(name, value):
    rule = attributes.get(name)
    if rule is None:
        return False
    kind = rule["type"]
    if kind == "string":
        return isinstance(value, str) and (
            re.fullmatch(rule["pattern"], value) is not None
            if "pattern" in rule else value in rule.get("values", [])
        )
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool) and (
            value >= rule.get("minimum", 0) and value <= rule.get("maximum", float("inf"))
        )
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and (
            value >= rule.get("minimum", 0) and value <= rule.get("maximum", float("inf"))
        )
    return False

def inspect(value, parent=""):
    global violations
    if isinstance(value, dict):
        for key, child in value.items():
            lower = key.lower()
            if lower in {"attributes", "resourceattributes"} and isinstance(child, dict):
                violations += sum(not permitted(name, item) for name, item in child.items())
            if lower in {"operationname", "spanname"} and child not in allow["span_names"]:
                violations += 1
            elif lower in {"eventname"} and child not in allow["event_names"]:
                violations += 1
            elif lower in {"body"} and child not in allow["log_bodies"]:
                violations += 1
            elif lower in {"statusmessage", "statusdescription"} and child not in (None, ""):
                violations += 1
            if lower == "name" and parent == "events" and child not in allow["event_names"]:
                violations += 1
            inspect(child, lower)
    elif isinstance(value, list):
        for child in value:
            inspect(child, parent)

try:
    result = json.load(sys.stdin)
    for table in result.get("tables", []):
        for row in table.get("rows", []):
            for value in row:
                inspect(value)
    print(violations)
except Exception:
    print("-1")
 ' <<<"$response")" || return 1
  [[ "$scan" =~ ^[0-9]+$ ]] || return 1
  telemetry_add_result "fields outside allowlist" "$scan" \
    "$([ "$scan" -eq 0 ] && echo Passed || echo Failed)"
}

main() {
  if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: /azure telemetry-canary-check <run>"
    return 1
  fi
  trap telemetry_on_exit EXIT
  trap 'exit 1' INT TERM
  cp_init || return 1
  cp_deadline 60 || return 1
  CP_RUN_ID="$1"
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_RUN_ID CP_NAME_PREFIX
  SITE_STACK="cp-site-$1"

  local state configured configs customer principal principal_id assignment existing_assignment
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || { echo "The site run stack must have succeeded."; return 1; }
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied)" || return 1
  [ "$(jq -r 'if . == true or . == "true" then "true" else "false" end' <<<"$configured")" = true ] || {
    echo "The site has no release configuration."
    return 1
  }
  site_load_stack_settings || return 1
  [ "$CP_IDENTITY_MODE" = workload-identity ] || {
    echo "The telemetry check requires workload identity mode."
    return 1
  }
  configs="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e '. as $configs |
    all(["release-telemetry-collector","release-workflow-host"][];
      . as $name | any($configs[]; .name == $name and .complianceState == "Compliant"))' \
    <<<"$configs" >/dev/null || {
    echo "The site telemetry collector and workflow host releases must be compliant."
    return 1
  }
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" = succeeded ] || { echo "The cloud stack must have succeeded."; return 1; }
  az containerapp show --name "${CP_NAME_PREFIX}-telemetry-collector" \
    --resource-group "$RG_CLOUD" -o none --only-show-errors >/dev/null 2>&1 || {
    echo "The cloud telemetry collector is unavailable."
    return 1
  }
  az containerapp job show --name "${CP_NAME_PREFIX}-telemetry-canary" \
    --resource-group "$RG_CLOUD" -o none --only-show-errors >/dev/null 2>&1 || {
    echo "The cloud telemetry canary job is unavailable."
    return 1
  }
  customer="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  jq -e 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer" >/dev/null || { echo "The Log Analytics workspace is unavailable."; return 1; }
  TELEMETRY_WORKSPACE="$(cp_stack_output cp-platform "$RG_PLATFORM" azureMonitorWorkspaceId)" || return 1
  jq -e 'select(type == "string" and test("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\\.Monitor/accounts/[^/]+$"))' \
    <<<"$TELEMETRY_WORKSPACE" >/dev/null || { echo "The Azure Monitor workspace is unavailable."; return 1; }
  TELEMETRY_PROM_ENDPOINT="$(
    cp_stack_output cp-platform "$RG_PLATFORM" azureMonitorWorkspaceQueryEndpoint
  )" || return 1
  jq -e 'select(type == "string" and test("^https://[A-Za-z0-9.-]+/?$"))' \
    <<<"$TELEMETRY_PROM_ENDPOINT" >/dev/null || { echo "The Prometheus endpoint is unavailable."; return 1; }
  [ -f "$TELEMETRY_NAMES" ] || { echo "The telemetry allowlist names are unavailable."; return 1; }
  [ -f "$TELEMETRY_ALLOWLIST" ] || { echo "The telemetry allowlist is unavailable."; return 1; }

  principal="$(az account show --query user.name -o tsv --only-show-errors)" || return 1
  principal_id="$(az ad sp show --id "$principal" --query id -o tsv --only-show-errors)" || return 1
  TELEMETRY_ROLE_SCOPE="$(jq -r '.' <<<"$TELEMETRY_WORKSPACE")"
  existing_assignment="$(az role assignment list --scope "$TELEMETRY_ROLE_SCOPE" \
    --assignee "$principal_id" -o json --only-show-errors 2>/dev/null |
    jq -r '.[] | select(.roleDefinitionName == "Monitoring Data Reader") | .id' | head -n 1)"
  if [ -n "$existing_assignment" ]; then
    TELEMETRY_ROLE_SCOPE=""
  else
    assignment="$(az role assignment create --assignee-object-id "$principal_id" \
      --assignee-principal-type ServicePrincipal --role "Monitoring Data Reader" \
      --scope "$TELEMETRY_WORKSPACE" -o json --only-show-errors)" || return 1
    TELEMETRY_ROLE_STARTED=true
    TELEMETRY_ROLE_PRINCIPAL="$principal_id"
    TELEMETRY_ROLE_ASSIGNMENT="$(jq -er '.id | strings | select(length > 0)' \
      <<<"$assignment")" || return 1
  fi

  TELEMETRY_TOKEN="canary.$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  local -a TELEMETRY_RUN_IDS=()
  local index id
  for index in 0 1 2 3; do
    id="$(python3 -c '
import secrets
alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
number = secrets.randbits(128)
print("run-" + "".join(alphabet[(number >> shift) & 31] for shift in range(125, -1, -5)))
')"
    TELEMETRY_RUN_IDS+=("$id")
  done
  TELEMETRY_RUNS_KQL="$(printf "'%s'," "${TELEMETRY_RUN_IDS[@]}")"
  TELEMETRY_RUNS_KQL="${TELEMETRY_RUNS_KQL%,}"
  TELEMETRY_START="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  TELEMETRY_SCAN_START="$(date -u -d "$TELEMETRY_START -5 minutes" +%Y-%m-%dT%H:%M:%SZ)"
  TELEMETRY_START_EPOCH="$(date -u -d "$TELEMETRY_START" +%s)"
  TELEMETRY_NOW_EPOCH="$(date -u +%s)"

  if telemetry_node_probe "$TELEMETRY_TOKEN" \
    "${TELEMETRY_RUN_IDS[0]}" "${TELEMETRY_RUN_IDS[1]}" >/dev/null; then
    telemetry_add_result "site probe" 1 Passed
  else
    telemetry_add_result "site probe" 0 Failed
    return 1
  fi
  if telemetry_cloud_probe "$TELEMETRY_TOKEN" \
    "${TELEMETRY_RUN_IDS[2]}" "${TELEMETRY_RUN_IDS[3]}"; then
    telemetry_add_result "cloud probe" 1 Passed
  else
    telemetry_add_result "cloud probe" 0 Failed
    return 1
  fi
  if ! telemetry_wait_controls; then
    telemetry_add_result "site library control" 0 Failed
    telemetry_add_result "site raw control" 0 Failed
    telemetry_add_result "cloud library control" 0 Failed
    telemetry_add_result "cloud raw control" 0 Failed
    telemetry_add_result "canary in logs and traces" 0 "Not run"
    telemetry_add_result "canary in metrics" 0 "Not run"
    telemetry_add_result "fields outside allowlist" 0 "Not run"
    telemetry_add_result "metric names and labels" 0 "Not run"
    echo "Positive telemetry controls did not arrive before the deadline."
    return 1
  fi
  telemetry_add_result "site library control" 1 Passed
  telemetry_add_result "site raw control" 1 Passed
  telemetry_add_result "cloud library control" 1 Passed
  telemetry_add_result "cloud raw control" 1 Passed
  sleep "${TELEMETRY_SETTLE_SECONDS:-300}"
  TELEMETRY_NOW_EPOCH="$(date -u +%s)"
  telemetry_canary_scan || return 1
  telemetry_field_scan || return 1
}

main "$@"
