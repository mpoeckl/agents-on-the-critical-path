#!/usr/bin/env bash
# Usage: ./deploy.sh telemetry-canary-check <run>
# Checks that neither zone exports canary values or fields outside the telemetry allowlist.
# CP_AZ_RETRY defaults to true; its override is for tests only, not an operator setting.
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
TELEMETRY_ROLE_ID="b0d8363b-8ddd-447d-831f-62ca05bff136"
TELEMETRY_CONTROL_COUNTS=()
TELEMETRY_CONTROL_SPAN_COUNTS=()
TELEMETRY_CONTROL_LOG_COUNTS=()
TELEMETRY_CONTROL_METRIC_COUNTS=()
TELEMETRY_WORKSPACE_STATUS="not run"
TELEMETRY_NAMES_STATUS="not run"
TELEMETRY_SERIES_STATUS="not run"
TELEMETRY_WORKSPACE_ERROR="none"
TELEMETRY_NAMES_ERROR="none"
TELEMETRY_SERIES_ERROR="none"
TELEMETRY_CP_METRICS="none"
TELEMETRY_CANARY_TABLES=""
TELEMETRY_FIELD_TABLES=""
TELEMETRY_NAMES="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/config/telemetry/collector-names.json"
TELEMETRY_ALLOWLIST="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/config/telemetry/allowlist.yaml"

telemetry_add_result() {
  local name="$1" count="$2" result="$3"
  TELEMETRY_ROWS+="${name}"$'\t'"${count}"$'\t'"${result}"$'\n'
  [ "$result" = Passed ] || TELEMETRY_FAILED=true
}

telemetry_on_exit() {
  local status=$? id assignments
  trap - EXIT
  if [ "$TELEMETRY_ROLE_STARTED" = true ] && [ -z "$TELEMETRY_ROLE_ASSIGNMENT" ] &&
    [ -n "$TELEMETRY_ROLE_PRINCIPAL" ] && [ -n "$TELEMETRY_ROLE_SCOPE" ]; then
    if assignments="$(az role assignment list --scope "$TELEMETRY_ROLE_SCOPE" \
      --fill-principal-name false -o json --only-show-errors 2>/dev/null)"; then
      while IFS= read -r id; do
        [ -n "$id" ] || continue
        if ! az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1; then
          status=1
        fi
      done < <(jq -r --arg principal "$TELEMETRY_ROLE_PRINCIPAL" \
        --arg role "$TELEMETRY_ROLE_ID" '
        .[] | select((.principalId | ascii_downcase) == ($principal | ascii_downcase) and
          (.roleDefinitionId | ascii_downcase | endswith($role | ascii_downcase))) |
        .id // empty
      ' <<<"$assignments")
    else
      status=1
    fi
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
  printf '%s\n' "$status"
}

telemetry_wait_execution() {
  local job="$1" execution="$2" stop=$((SECONDS + 300)) interval status
  interval="${TELEMETRY_POLL_INTERVAL:-60}"
  [[ "$interval" =~ ^[0-9]+$ ]] || interval=60
  while true; do
    status="$(telemetry_execution_status "$job" "$execution")" || return 1
    case "$status" in
      Succeeded) return 0 ;;
      Failed|Stopped) return 1 ;;
    esac
    (( SECONDS < stop )) || return 1
    sleep "$interval"
  done
}

telemetry_node_probe() {
  local token="$1" library="$2" raw="$3" response message result remaining
  TELEMETRY_REMOTE_SCRIPT="$(mktemp)"
  chmod 600 "$TELEMETRY_REMOTE_SCRIPT"
  # The interpreter line comes first: Run Command runs a script without one with /bin/sh.
  printf '#!/usr/bin/env bash\nset -- "$arg1" "$arg2" "$arg3"\n' \
    >"$TELEMETRY_REMOTE_SCRIPT"
  cat "$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/tier-a/telemetry_canary.sh" \
    >>"$TELEMETRY_REMOTE_SCRIPT"
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 75
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$remaining" \
    cp_vm_run_command "$RG_SITE" "$(site_node_name)" telemetry-canary-probe \
    "@$TELEMETRY_REMOTE_SCRIPT" --protected-parameters \
    "arg1=$token" "arg2=$library" "arg3=$raw")" || return $?
  message="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)(?:\\n\\[stderr\\]\\n|\\z)") |
    .out | split("\n") | map(select(length > 0)) | last
  ' <<<"$response")" || return 1
  result="$(jq -ce '
    select(type == "object" and .admitted == true and .succeeded == true and
      (.raw | type == "object" and
        .traces == 200 and .logs == 200 and .metrics == 200))
  ' <<<"$message")" || return 1
  printf '%s\n' "$result"
}

telemetry_cloud_probe() {
  local token="$1" library="$2" raw="$3" name definition execution response
  name="${CP_CLOUD_NAME_PREFIX}-telemetry-canary"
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
}

telemetry_query_command() {
  local error status workspace_details=false
  if [ "${1:-}" = "--workspace-error-details" ]; then
    workspace_details=true
    shift
  fi
  error="$(mktemp)"
  chmod 600 "$error"
  if "$@" 2>"$error"; then
    rm -f "$error"
    return 0
  else
    status=$?
  fi
  python3 -c '
import json
import re
import sys

text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
if sys.argv[3] == "true":
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            data, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        error = data.get("error") if isinstance(data, dict) else None
        if not isinstance(error, dict):
            continue
        code = error.get("code")
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,63}", code):
            continue
        if "canary." in code.lower():
            continue
        details = error.get("details")
        inner_codes = []
        if isinstance(details, list):
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                inner = detail.get("innererror")
                inner_code = inner.get("code") if isinstance(inner, dict) else None
                if inner_code is None:
                    inner_code = detail.get("code")
                if (isinstance(inner_code, str)
                    and re.fullmatch(r"[A-Za-z0-9._-]{1,40}", inner_code)
                    and "canary." not in inner_code.lower()
                    and inner_code not in inner_codes):
                    inner_codes.append(inner_code)
        print(code + (": " + ", ".join(inner_codes[:3]) if inner_codes else ""), file=sys.stderr)
        sys.exit(0)
patterns = (
    r"\"code\"\s*:\s*\"([A-Za-z][A-Za-z0-9._-]{0,63})\"",
    r"ERROR:\s*\(([A-Za-z][A-Za-z0-9._-]{0,63})\)",
    r"(?i)(?:http|status(?: code)?)\s*[:= ]\s*([1-5][0-9]{2})\b",
    r"\"errorType\"\s*:\s*\"([A-Za-z][A-Za-z0-9._-]{0,63})\"",
)
for pattern in patterns:
    match = re.search(pattern, text)
    if match and "canary." not in match.group(1).lower():
        print(match.group(1), file=sys.stderr)
        break
else:
    reasons = {
        "Bad Request": 400, "Unauthorized": 401, "Forbidden": 403,
        "Not Found": 404, "Request Timeout": 408, "Conflict": 409,
        "Too Many Requests": 429, "Internal Server Error": 500,
        "Bad Gateway": 502, "Service Unavailable": 503, "Gateway Timeout": 504,
    }
    code = next((str(status) for reason, status in reasons.items()
                 if re.search(r"ERROR:\s*" + re.escape(reason) + r"(?:\s|\(|$)", text)), None)
    print(code or "CLI-" + sys.argv[2], file=sys.stderr)
' "$error" "$status" "$workspace_details"
  rm -f "$error"
  return "$status"
}

telemetry_workspace_query() {
  local query="$1" customer response
  customer="$(telemetry_query_command cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer")" || { echo "InvalidResponse" >&2; return 1; }
  TELEMETRY_BODY="$(mktemp)"
  chmod 600 "$TELEMETRY_BODY"
  jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$TELEMETRY_BODY"
  response="$(telemetry_query_command --workspace-error-details az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${customer}/query" \
    --resource https://api.loganalytics.io --body "@$TELEMETRY_BODY" \
    -o json --only-show-errors)" || {
    rm -f "$TELEMETRY_BODY"
    TELEMETRY_BODY=""
    return 1
  }
  rm -f "$TELEMETRY_BODY"
  TELEMETRY_BODY=""
  if ! jq -e 'type == "object" and .error == null' <<<"$response" >/dev/null 2>&1; then
    jq -r '
      if (.error.code | type) == "string" and
        (.error.code | test("^[A-Za-z][A-Za-z0-9._-]{0,63}$")) and
        (.error.code | ascii_downcase | contains("canary.") | not)
      then
        .error.code as $code |
        [(.error.details | if type == "array" then .[] else empty end) |
          (try (.innererror.code // .code) catch null) |
          select(type == "string" and test("^[A-Za-z0-9._-]{1,40}$") and
            (ascii_downcase | contains("canary.") | not))] |
        reduce .[] as $inner ([]; if index($inner) == null then . + [$inner] else . end) |
        .[:3] | if length > 0 then $code + ": " + join(", ") else $code end
      else "InvalidResponse" end
    ' <<<"$response" >&2 2>/dev/null || echo "InvalidResponse" >&2
    return 1
  fi
  printf '%s\n' "$response"
}

telemetry_prom_query() {
  local path="$1"
  telemetry_query_command az rest --method get --url "${TELEMETRY_PROM_ENDPOINT%/}${path}" \
    --resource https://prometheus.monitor.azure.com \
    -o json --only-show-errors
}

telemetry_named_query() {
  local name="$1" error
  shift
  error="$(mktemp)"
  chmod 600 "$error"
  if "$@" 2>"$error"; then
    rm -f "$error"
    return 0
  fi
  printf '%s query: failed (%s)\n' "$name" "$(cat "$error")" >&2
  rm -f "$error"
  return 1
}

telemetry_workspace_tables() {
  local workspace base url response next names='[]' table missing="" canary="" fields=""
  local -a candidates=(OTelLogs OTelSpans OTelEvents OTelResources ContainerLogV2
    ContainerAppConsoleLogs ContainerAppConsoleLogs_CL ContainerAppSystemLogs
    ContainerAppSystemLogs_CL AppTraces AppRequests AppDependencies AppExceptions AppMetrics)
  local canary_count=0 field_count=0 pages=0
  workspace="$(telemetry_query_command cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId)" || return 1
  workspace="$(jq -er '
    select(type == "string" and
      test("^/subscriptions/[A-Za-z0-9._-]+/resourceGroups/[A-Za-z0-9._()-]+/providers/Microsoft\\.OperationalInsights/workspaces/[A-Za-z0-9._-]+$"; "i"))
  ' <<<"$workspace" 2>/dev/null)" || { echo "InvalidResponse" >&2; return 1; }
  base="https://management.azure.com${workspace}/tables"
  url="${base}?api-version=2022-10-01"
  while [ -n "$url" ]; do
    (( pages += 1 ))
    if [ "$pages" -gt 100 ]; then
      echo "InvalidResponse" >&2
      return 1
    fi
    response="$(telemetry_query_command az rest --method get --url "$url" \
      -o json --only-show-errors)" || return 1
    if ! jq -e 'type == "object" and (.value | type == "array") and
      all(.value[]; type == "object" and (.name | type == "string")) and
      (.nextLink == null or (.nextLink | type == "string"))' \
      <<<"$response" >/dev/null 2>&1; then
      echo "InvalidResponse" >&2
      return 1
    fi
    names="$(jq -c --argjson names "$names" '$names + [.value[].name | ascii_downcase]' <<<"$response")"
    next="$(jq -r '.nextLink // empty' <<<"$response")"
    if [ -n "$next" ] && [[ "$next" != "$base"\?* || "$next" == *$'\n'* ]]; then
      echo "InvalidResponse" >&2
      return 1
    fi
    url="$next"
  done
  for table in "${candidates[@]}"; do
    if jq -e --arg table "$table" 'index($table | ascii_downcase) != null' <<<"$names" >/dev/null; then
      :
    else
      missing+="${missing:+, }${table}"
      [[ "$table" == OTelLogs || "$table" == OTelSpans ]] || continue
    fi
    canary+="${canary:+, }${table}"
    (( canary_count += 1 ))
    case "$table" in
      OTelLogs|OTelSpans|OTelEvents|OTelResources)
        fields+="${fields:+, }${table}"
        (( field_count += 1 ))
        ;;
    esac
  done
  # The field scan has its own established ordering.
  TELEMETRY_CANARY_TABLES="$canary"
  TELEMETRY_FIELD_TABLES="${fields/OTelLogs, OTelSpans/OTelSpans, OTelLogs}"
  printf 'workspace scan tables: canary=%s fields=%s; not listed: %s\n' \
    "$canary_count" "$field_count" "${missing:-none}"
}

telemetry_controls_arrived() {
  local query response prom id table count index names metric_count span_count log_count arrived
  local error metric label selector
  local -a metrics=()
  error="$(mktemp)"
  chmod 600 "$error"
  TELEMETRY_NOW_EPOCH="$(date -u +%s)"
  query="union withsource=SourceTable isfuzzy=true OTelSpans, OTelLogs
| where TimeGenerated >= datetime(${TELEMETRY_START})
| extend RunId = tostring(column_ifexists('Attributes', dynamic({}))['cp.run_id'])
| where RunId in (${TELEMETRY_RUNS_KQL})
| summarize Records = count() by SourceTable, RunId"
  if response="$(telemetry_workspace_query "$query" 2>"$error")"; then
    if jq -e '
      (.tables | type == "array") and
      all(.tables[]; (.rows | type == "array") and
        all(.rows[]; type == "array" and length == 3 and
          (.[0] | type == "string") and (.[1] | type == "string") and
          (.[2] | type == "number" and . >= 0 and floor == .)))
    ' <<<"$response" >/dev/null 2>&1; then
      TELEMETRY_WORKSPACE_STATUS="succeeded"
    else
      TELEMETRY_WORKSPACE_STATUS="failed"
      TELEMETRY_WORKSPACE_ERROR="InvalidResponse"
      response='{"tables":[]}'
    fi
  else
    TELEMETRY_WORKSPACE_STATUS="failed"
    TELEMETRY_WORKSPACE_ERROR="$(cat "$error")"
    response='{"tables":[]}'
  fi
  TELEMETRY_CP_METRICS="none"
  TELEMETRY_SERIES_STATUS="not run"
  if names="$(telemetry_prom_query "/api/v1/label/__name__/values?start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}" 2>"$error")"; then
    if jq -e '.status == "success" and (.data | type == "array")' <<<"$names" >/dev/null 2>&1; then
      TELEMETRY_NAMES_STATUS="succeeded"
      mapfile -t metrics < <(jq -r '.data[] | select(. == "cp.count" or . == "cp.count_total" or . == "cp_count" or . == "cp_count_total")' <<<"$names")
      TELEMETRY_CP_METRICS="$(jq -r --arg token "$TELEMETRY_TOKEN" '
        [.data[] | strings | select(test("^cp[a-zA-Z0-9_.:]{0,127}$")) |
          select((ascii_downcase | contains($token | ascii_downcase)) | not)] |
        unique | .[:20] | join(", ")
      ' <<<"$names")"
      [ -n "$TELEMETRY_CP_METRICS" ] || TELEMETRY_CP_METRICS="none"
    else
      TELEMETRY_NAMES_STATUS="failed"
      TELEMETRY_NAMES_ERROR="InvalidResponse"
    fi
  else
    TELEMETRY_NAMES_STATUS="failed"
    TELEMETRY_NAMES_ERROR="$(cat "$error")"
  fi
  arrived=true
  for index in 0 1 2 3; do
    id="${TELEMETRY_RUN_IDS[$index]}"
    span_count=0
    log_count=0
    for table in OTelSpans OTelLogs; do
      count="$(jq -r --arg id "$id" --arg table "$table" '
        [.tables[]?.rows[]? | select(.[0] == $table and .[1] == $id) | .[2] |
          numbers] | add // 0
      ' <<<"$response")" || return 1
      if [ "$table" = OTelSpans ]; then
        span_count="$count"
      else
        log_count="$count"
      fi
    done
    metric_count=0
    for metric in "${metrics[@]}"; do
      for label in cp.run_id cp_run_id; do
        selector="$(jq -rn --arg name "$metric" --arg id "$id" --arg label "$label" \
          '"{__name__=" + ($name | @json) + ", " + ($label | @json) + "=" + ($id | @json) + "}" | @uri')"
        [ "$TELEMETRY_SERIES_STATUS" != "not run" ] || TELEMETRY_SERIES_STATUS="succeeded"
        if prom="$(telemetry_prom_query "/api/v1/series?match%5B%5D=${selector}&start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}" 2>"$error")"; then
          if count="$(jq -er --arg name "$metric" --arg id "$id" --arg label "$label" '
            select(.status == "success" and (.data | type == "array")) |
            [.data[] | select(.__name__ == $name and .[$label] == $id)] | length
          ' <<<"$prom" 2>/dev/null)"; then
            metric_count="$count"
          else
            TELEMETRY_SERIES_STATUS="failed"
            TELEMETRY_SERIES_ERROR="InvalidResponse"
          fi
        else
          TELEMETRY_SERIES_STATUS="failed"
          TELEMETRY_SERIES_ERROR="$(cat "$error")"
        fi
        [ "$metric_count" -eq 0 ] || break 2
      done
    done
    if [ "$span_count" -gt "${TELEMETRY_CONTROL_SPAN_COUNTS[index]}" ]; then
      TELEMETRY_CONTROL_SPAN_COUNTS[index]="$span_count"
    fi
    if [ "$log_count" -gt "${TELEMETRY_CONTROL_LOG_COUNTS[index]}" ]; then
      TELEMETRY_CONTROL_LOG_COUNTS[index]="$log_count"
    fi
    if [ "$metric_count" -gt "${TELEMETRY_CONTROL_METRIC_COUNTS[index]}" ]; then
      TELEMETRY_CONTROL_METRIC_COUNTS[index]="$metric_count"
    fi
    span_count="${TELEMETRY_CONTROL_SPAN_COUNTS[index]}"
    log_count="${TELEMETRY_CONTROL_LOG_COUNTS[index]}"
    metric_count="${TELEMETRY_CONTROL_METRIC_COUNTS[index]}"
    TELEMETRY_CONTROL_COUNTS[index]="spans=${span_count} logs=${log_count} metrics=${metric_count}"
    if [ "$span_count" -lt 1 ] || [ "$log_count" -lt 1 ] || [ "$metric_count" -lt 1 ]; then
      arrived=false
    fi
  done
  rm -f "$error"
  [ "$arrived" = true ]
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
  query="union withsource=SourceTable isfuzzy=true ${TELEMETRY_CANARY_TABLES}
| where TimeGenerated >= datetime(${TELEMETRY_SCAN_START})
| where tostring(pack_all()) contains '${TELEMETRY_TOKEN}'
| summarize Matches = count()"
  response="$(telemetry_named_query "workspace scan" telemetry_workspace_query "$query")" || return 1
  count="$(jq -r '[.tables[]?.rows[]? | .[0] | numbers] | add // 0' <<<"$response")" ||
    return 1
  telemetry_add_result "canary in logs and traces" "$count" "$([ "$count" -eq 0 ] && echo Passed || echo Failed)"

  telemetry_metric_scan
}

telemetry_metric_scan() {
  local names name encoded series token_found=0 outside=0
  local allowed_keys findings="" metric_findings
  # Azure documents Microsoft.resourceid as an OpenTelemetry metric label and job and
  # instance as Prometheus target labels:
  # https://learn.microsoft.com/azure/azure-monitor/metrics/prometheus-opentelemetry-best-practices
  # https://learn.microsoft.com/azure/azure-monitor/metrics/prometheus-metrics-overview
  # Azure Monitor OTLP ingestion adds microsoft.amwresourceid and microsoft.appresourceid
  # with the resource IDs of the destination workspace and Application Insights resource.
  names="$(telemetry_named_query "metric names" telemetry_prom_query "/api/v1/label/__name__/values?start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}")" || return 1
  jq -e '.status == "success" and (.data | type == "array")' <<<"$names" >/dev/null 2>&1 || {
    echo "metric names query: failed (InvalidResponse)" >&2
    return 1
  }
  allowed_keys="$(jq -c '[.attributes | keys[] | ., gsub("\\."; "_")] | unique' "$TELEMETRY_NAMES")"
  local allowed_metric_names
  allowed_metric_names="$(jq -c '
    [.metric_names[] | ., gsub("\\."; "_") | . as $name |
      [$name, ($name + "_total"), ($name + "_sum"), ($name + "_count"),
        ($name + "_bucket")]] | flatten | unique
  ' "$TELEMETRY_NAMES")"
  if jq -e --arg token "$TELEMETRY_TOKEN" '
    any(.data[]?; ascii_downcase | contains($token | ascii_downcase))
  ' <<<"$names" >/dev/null; then
    token_found=1
  fi
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    encoded="$(jq -rn --arg name "$name" '"{__name__=" + ($name | @json) + "}" | @uri')"
    series="$(telemetry_named_query "metric series" telemetry_prom_query "/api/v1/series?match%5B%5D=${encoded}&start=${TELEMETRY_START_EPOCH}&end=${TELEMETRY_NOW_EPOCH}")" ||
      return 1
    jq -e '.status == "success" and (.data | type == "array")' <<<"$series" >/dev/null 2>&1 || {
      echo "metric series query: failed (InvalidResponse)" >&2
      return 1
    }
    jq -e --arg token "$TELEMETRY_TOKEN" \
      --argjson allowed_metrics "$allowed_metric_names" \
      --argjson allowed "$allowed_keys" '
      .status == "success" and (.data | type == "array") and
      all(.data[]; ((. as $series |
        all([($series | keys[]), ($series | to_entries[] | .value)][]; type == "string" and
          (ascii_downcase | contains($token | ascii_downcase) | not))
        and ($series.__name__ as $metric |
          ($allowed_metrics | index($metric)) != null)
        and all($series | keys[]; . as $label |
          $label == "__name__" or $label == "job" or $label == "instance" or
          $label == "le" or $label == "Microsoft.resourceid" or
          ((["microsoft.amwresourceid", "microsoft.appresourceid"] |
            index($label | ascii_downcase)) != null and
            ($series[$label] | if type == "string" then
              test("\\A/subscriptions/[^/]+/resource[Gg]roups/.+\\z")
              else false end)) or
          ($allowed | index($label)) != null)
      )))
    ' <<<"$series" >/dev/null || outside=1
    metric_findings="$(jq -c --arg token "$TELEMETRY_TOKEN" \
      --argjson allowed_metrics "$allowed_metric_names" \
      --argjson allowed "$allowed_keys" '
      def safe_name:
        if type != "string" then "<invalid name>"
        elif ($token | length) > 0 and
          (ascii_downcase | contains($token | ascii_downcase)) then "<canary>"
        elif test("\\A[A-Za-z0-9_.:/@-]{1,64}\\z") then .
        else "<invalid name>" end;
      [.data[] | . as $series | $series.__name__ as $metric |
        (if ($allowed_metrics | index($metric)) == null then
          "metric " + ($metric | safe_name)
        else empty end),
        ($series | keys[] | . as $label |
          select($label != "__name__" and $label != "job" and $label != "instance" and
            $label != "le" and $label != "Microsoft.resourceid" and
            ((["microsoft.amwresourceid", "microsoft.appresourceid"] |
              index($label | ascii_downcase)) == null or
              ($series[$label] | if type == "string" then
                test("\\A/subscriptions/[^/]+/resource[Gg]roups/.+\\z") | not
                else true end)) and
            ($allowed | index($label)) == null) |
          "label " + ($label | safe_name) + " on " + ($metric | safe_name))]
    ' <<<"$series")" || return 1
    findings+="${metric_findings}"$'\n'
    if jq -e --arg token "$TELEMETRY_TOKEN" '
      any(.data[]?; . as $series |
        any([($series | keys[]), ($series | to_entries[] | .value)][]; type == "string" and
          (ascii_downcase | contains($token | ascii_downcase))))
    ' <<<"$series" >/dev/null; then
      token_found=1
    fi
  done < <(jq -r '.data[]? | strings' <<<"$names")
  if [ "$outside" -ne 0 ]; then
    printf 'Metric finding | Count\n'
    jq -rs 'add // [] | group_by(.) | map({finding: .[0], count: length}) |
      sort_by(-.count, .finding) | .[:30][] | "\(.finding) | \(.count)"' <<<"$findings"
  fi
  telemetry_add_result "canary in metrics" "$token_found" \
    "$([ "$token_found" -eq 0 ] && echo Passed || echo Failed)"
  telemetry_add_result "metric names and labels" "$outside" \
    "$([ "$outside" -eq 0 ] && echo Passed || echo Failed)"
}

telemetry_field_scan() {
  local query response scan details
  query="union withsource=SourceTable isfuzzy=true ${TELEMETRY_FIELD_TABLES}
| where TimeGenerated >= datetime(${TELEMETRY_START})
| project SourceTable, Row = pack_all()"
  response="$(telemetry_named_query "workspace scan" telemetry_workspace_query "$query")" || return 1
  details="$(CANARY_ALLOWLIST="$TELEMETRY_NAMES" CANARY_TOKEN="$TELEMETRY_TOKEN" python3 -c '
from collections import Counter
import json
import os
import re
import sys

allow = json.load(open(os.environ["CANARY_ALLOWLIST"], encoding="utf-8"))
attributes = allow["attributes"]
violations = 0
findings = Counter()
token = os.environ["CANARY_TOKEN"].lower()

def safe_name(name):
    if not isinstance(name, str):
        return "<invalid name>"
    if token and token in name.lower():
        return "<canary>"
    if re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,64}", name) is None:
        return "<invalid name>"
    return name

columns = {
    "OTelSpans": {
        "_BilledSize", "_IsBillable", "_ResourceId", "_SubscriptionId", "Attributes",
        "ClientBrowser", "ClientCity", "ClientCountryOrRegion", "ClientIP", "ClientModel",
        "ClientOS", "ClientStateOrProvince", "ClientType", "DependencyType", "DroppedAttributesCount",
        "DroppedEventsCount", "DroppedLinksCount", "DurationMs", "EndTime", "EnrichedName", "Name",
        "EndUserId", "ItemCount", "Kind", "OperationName", "ParentSpanId", "PerformanceBucket",
        "ResourceAttributes", "ResourceAttributesId", "ResultCode", "SDKVersion",
        "RoleName", "ScopeName", "ScopeVersion", "ServiceInstanceId", "ServiceName",
        "ServiceNamespace", "SpanId", "SpanKind",
        "SourceSystem", "StartTime", "StatusCode", "StatusMessage", "Success", "TenantId",
        "TimeGenerated", "TraceId", "TraceState", "Type", "UserAccountId", "UserId",
    },
    "OTelLogs": {
        "_BilledSize", "_IsBillable", "_ResourceId", "_SubscriptionId", "Attributes",
        "Body", "ClientBrowser", "ClientCity", "ClientCountryOrRegion", "ClientIP",
        "ClientModel", "ClientOS", "ClientStateOrProvince", "ClientType",
        "DeploymentEnvironmentName", "DroppedAttributesCount",
        "EndUserId", "EventName", "ExceptionMessage", "ExceptionStackTrace", "ExceptionType", "OperationName",
        "ItemCount", "ResourceAttributes", "ResourceAttributesId", "SDKVersion",
        "RoleName", "ScopeName", "ScopeVersion", "ServiceInstanceId", "ServiceName",
        "ServiceNamespace", "SeverityLevel",
        "SeverityNumber", "SeverityText", "SpanId", "TenantId", "TimeGenerated", "TraceId",
        "SourceSystem", "Type", "UserAccountId", "UserId",
    },
    "OTelEvents": {
        "_BilledSize", "_IsBillable", "_ResourceId", "_SubscriptionId", "Attributes",
        "ClientBrowser", "ClientCity", "ClientCountryOrRegion", "ClientIP", "ClientModel",
        "ClientOS", "ClientStateOrProvince", "ClientType", "DroppedAttributesCount", "EndUserId",
        "ExceptionMessage", "ExceptionProblem", "ExceptionStackTrace", "ExceptionType",
        "ItemCount", "Name", "OperationName", "ParentId", "ReferencedItemId", "SDKVersion",
        "ResourceAttributes", "RoleName", "ScopeName", "ScopeVersion", "ServiceInstanceId",
        "ServiceName", "ServiceNamespace", "SourceSystem", "SpanId", "TenantId",
        "TimeGenerated", "TraceId", "Type", "UserAccountId", "UserId",
    },
    "OTelResources": {
        "_BilledSize", "_IsBillable", "_ResourceId", "_SubscriptionId", "Attributes", "Id",
        "OperationName", "RoleName", "ServiceInstanceId", "ServiceName", "ServiceNamespace", "TenantId",
        "SourceSystem", "TimeGenerated", "Type",
    },
}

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

def decode_object(value):
    for _ in range(2):
        if not isinstance(value, str) or not value:
            break
        try:
            value = json.loads(value)
        except ValueError:
            break
    return value

def inspect_attributes(value, key, kind, found):
    global violations
    if value in (None, "", {}, []):
        return
    value = decode_object(value)
    if value in (None, "", {}, []):
        return
    if not isinstance(value, dict):
        violations += 1
        found.add("attribute shape " + key)
        return
    for name, item in value.items():
        if item in (None, "", {}, []):
            continue
        if not permitted(name, item):
            violations += 1
            category = kind if name not in attributes else kind + " value"
            found.add(category + " " + safe_name(name))

def inspect_row(table_name, row):
    global violations
    found = set()
    row = decode_object(row)
    if table_name not in columns or not isinstance(row, dict):
        violations += 1
        findings[("row shape", safe_name(table_name))] += 1
        return
    for name, value in row.items():
        if name != "SourceTable" and name not in columns[table_name] and value not in (None, "", {}, []):
            violations += 1
            found.add("column " + safe_name(name))
        if name not in columns[table_name] or value in (None, "", {}, []):
            continue
        if name == "ItemCount":
            valid = isinstance(value, int) and not isinstance(value, bool) and value >= 1
        elif name == "Kind":
            valid = value in ("Unspecified", "Internal", "Server", "Client", "Producer", "Consumer")
        elif name in ("ClientType", "PerformanceBucket", "ResultCode", "SDKVersion"):
            valid = isinstance(value, str) and len(value) <= 128
        elif name == "DeploymentEnvironmentName":
            valid = permitted("deployment.environment.name", value)
        else:
            continue
        if not valid:
            violations += 1
            found.add("column value " + name)
    for key, kind in (("Attributes", "attribute"), ("ResourceAttributes", "resource attribute")):
        if key in row:
            inspect_attributes(row[key], key, kind, found)
    if table_name == "OTelSpans":
        if "Name" in row and row["Name"] not in (None, "", {}, []) and row["Name"] not in allow["span_names"]:
            violations += 1
            found.add("span name")
    elif table_name == "OTelEvents":
        if "Name" in row and row["Name"] not in (None, "", {}, []) and row["Name"] not in allow["event_names"]:
            violations += 1
            found.add("event name")
    elif table_name == "OTelLogs":
        if "Body" in row and row["Body"] not in (None, "", {}, []) and row["Body"] not in allow["log_bodies"]:
            violations += 1
            found.add("log body")
        if "EventName" in row and row["EventName"] not in (None, "", {}, []) and row["EventName"] not in allow["event_names"]:
            violations += 1
            found.add("event name")
    for key in ("OperationName", "EnrichedName"):
        if key not in columns[table_name] or key not in row:
            continue
        value = row[key]
        name = row.get("Name")
        if value in (None, "", {}, []):
            continue
        if isinstance(value, str) and (value in allow["span_names"] or value == name):
            continue
        violations += 1
        classification = "other"
        if isinstance(value, str) and isinstance(name, str) and name and value.startswith(name):
            classification = "extends Name"
        found.add("derived name " + key + " " + classification)
    if "StatusMessage" in row and row["StatusMessage"] not in (None, "", {}, []):
        violations += 1
        found.add("status message")
    for finding in found:
        findings[(finding, table_name)] += 1

try:
    result = json.load(sys.stdin)
    for table in result.get("tables", []):
        result_columns = [column.get("name") for column in table.get("columns", [])]
        if result_columns != ["SourceTable", "Row"]:
            violations += 1
            findings[("row shape", "<invalid name>")] += 1
        for row in table.get("rows", []):
            if not isinstance(row, list) or len(row) != 2:
                violations += 1
                findings[("row shape", "<invalid name>")] += 1
                continue
            inspect_row(row[0], row[1])
    print(violations)
    if violations:
        print("Field outside allowlist | Table | Rows")
        for (finding, table_name), count in sorted(
            findings.items(), key=lambda item: (-item[1], item[0])
        )[:60]:
            print(f"{finding} | {table_name} | {count}")
except Exception:
    print("-1")
 ' <<<"$response")" || return 1
  scan="${details%%$'\n'*}"
  [[ "$scan" =~ ^[0-9]+$ ]] || return 1
  if [ "$scan" -ne 0 ]; then
    printf '%s\n' "${details#*$'\n'}"
  fi
  telemetry_add_result "fields outside allowlist" "$scan" \
    "$([ "$scan" -eq 0 ] && echo Passed || echo Failed)"
}

check_site_kill_switch() {
  local nsg="nsg-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-nodes" access
  access="$(az network nsg rule show --resource-group "$RG_SITE" --nsg-name "$nsg" \
    --name kill-switch --query access -o tsv --only-show-errors 2>/dev/null)" || return 0
  [ "$access" = Deny ] || return 0
  printf 'A previous link-loss check left the site kill switch enabled; run ./deploy.sh site-up %s before retrying.\n' \
    "$CP_RUN_ID" >&2
  return 1
}

main() {
  if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: ./deploy.sh telemetry-canary-check <run>"
    return 1
  fi
  trap telemetry_on_exit EXIT
  trap 'exit 1' INT TERM
  local CP_CLOUD_NAME_PREFIX
  cp_init || return 1
  CP_CLOUD_NAME_PREFIX="$(cp_name_prefix cloud-zone)" || return 1
  export CP_AZ_RETRY="${CP_AZ_RETRY:-true}"
  cp_enable_az_retries
  cp_deadline 60 || return 1
  # The pipeline's federated sign-in assertion is valid for five minutes, after which no token
  # for a new audience can be obtained. Obtain both query tokens now; each remains valid for at
  # least an hour.
  az account get-access-token --resource https://api.loganalytics.io \
    -o none --only-show-errors >/dev/null || return 1
  az account get-access-token --resource https://prometheus.monitor.azure.com \
    -o none --only-show-errors >/dev/null || return 1
  CP_RUN_ID="$1"
  RUN_ID="t$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')" || return $?
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_RUN_ID CP_NAME_PREFIX RUN_ID
  SITE_STACK="cp-site-$1"

  local state configured configs customer principal_id assignment existing_assignment
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || { echo "The site run stack must have succeeded."; return 1; }
  check_site_kill_switch || return 1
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
  site_install_extensions || return 1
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
  az containerapp show --name "${CP_CLOUD_NAME_PREFIX}-telemetry-collector" \
    --resource-group "$RG_CLOUD" -o none --only-show-errors >/dev/null 2>&1 || {
    echo "The cloud telemetry collector is unavailable."
    return 1
  }
  az containerapp job show --name "${CP_CLOUD_NAME_PREFIX}-telemetry-canary" \
    --resource-group "$RG_CLOUD" -o none --only-show-errors >/dev/null 2>&1 || {
    echo "The cloud telemetry canary job is unavailable."
    return 1
  }
  customer="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  jq -e 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer" >/dev/null || { echo "The Log Analytics workspace is unavailable."; return 1; }
  TELEMETRY_WORKSPACE="$(cp_stack_output cp-platform "$RG_PLATFORM" azureMonitorWorkspaceId)" || return 1
  TELEMETRY_WORKSPACE="$(jq -er '
    select(type == "string" and
      test("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\\.Monitor/accounts/[^/]+$"))
  ' <<<"$TELEMETRY_WORKSPACE")" || {
    echo "The Azure Monitor workspace is unavailable."
    return 1
  }
  TELEMETRY_PROM_ENDPOINT="$(
    cp_stack_output cp-platform "$RG_PLATFORM" azureMonitorWorkspaceQueryEndpoint
  )" || return 1
  # The stack output is a JSON string; the queries need the URL without its quotes.
  TELEMETRY_PROM_ENDPOINT="$(jq -er 'select(type == "string" and test("^https://[A-Za-z0-9.-]+/?$"))' \
    <<<"$TELEMETRY_PROM_ENDPOINT")" || { echo "The Prometheus endpoint is unavailable."; return 1; }
  [ -f "$TELEMETRY_NAMES" ] || { echo "The telemetry allowlist names are unavailable."; return 1; }
  [ -f "$TELEMETRY_ALLOWLIST" ] || { echo "The telemetry allowlist is unavailable."; return 1; }

  principal_id="$(az account get-access-token --resource https://management.azure.com/ \
    --query accessToken -o tsv --only-show-errors |
    python3 -c '
import base64
import json
import re
import sys

try:
    parts = sys.stdin.read().strip().split(".")
    claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    oid = claims.get("oid", "")
    if not isinstance(oid, str) or re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        oid,
    ) is None:
        raise ValueError
    print(oid)
except Exception:
    raise SystemExit(1)
')" || return 1
  TELEMETRY_ROLE_SCOPE="$TELEMETRY_WORKSPACE"
  existing_assignment="$(az role assignment list --scope "$TELEMETRY_ROLE_SCOPE" \
    --fill-principal-name false -o json --only-show-errors 2>/dev/null |
    jq -r --arg principal "$principal_id" --arg role "$TELEMETRY_ROLE_ID" '
      .[] | select((.principalId | ascii_downcase) == ($principal | ascii_downcase) and
        (.roleDefinitionId | ascii_downcase | endswith($role | ascii_downcase))) |
      .id // empty
    ' | head -n 1)"
  if [ -n "$existing_assignment" ]; then
    TELEMETRY_ROLE_SCOPE=""
  else
    TELEMETRY_ROLE_PRINCIPAL="$principal_id"
    TELEMETRY_ROLE_STARTED=true
    assignment="$(CP_AZ_RETRY_NO_REPLAY=true az role assignment create \
      --description "cp-run=${CP_RUN_ID}/${RUN_ID}" --assignee-object-id "$principal_id" \
      --assignee-principal-type ServicePrincipal --role "$TELEMETRY_ROLE_ID" \
      --scope "$TELEMETRY_WORKSPACE" -o json --only-show-errors)" || return 1
    TELEMETRY_ROLE_ASSIGNMENT="$(jq -er '.id | strings | select(length > 0)' \
      <<<"$assignment")" || return 1
  fi

  TELEMETRY_TOKEN="canary.$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"
  local -a TELEMETRY_RUN_IDS=()
  local -a TELEMETRY_RUN_LABELS=("site library" "site raw" "cloud library" "cloud raw")
  local index id
  for index in 0 1 2 3; do
    TELEMETRY_CONTROL_SPAN_COUNTS[index]=0
    TELEMETRY_CONTROL_LOG_COUNTS[index]=0
    TELEMETRY_CONTROL_METRIC_COUNTS[index]=0
  done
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
  TELEMETRY_START_EPOCH="$(date -u -d "$TELEMETRY_START" +%s)"
  TELEMETRY_SCAN_START="$(date -u -d "@$((TELEMETRY_START_EPOCH - 300))" +%Y-%m-%dT%H:%M:%SZ)"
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
    echo "workspace query: ${TELEMETRY_WORKSPACE_STATUS} (last failure: ${TELEMETRY_WORKSPACE_ERROR})"
    echo "metric names query: ${TELEMETRY_NAMES_STATUS} (last failure: ${TELEMETRY_NAMES_ERROR})"
    echo "metric series query: ${TELEMETRY_SERIES_STATUS} (last failure: ${TELEMETRY_SERIES_ERROR})"
    echo "cp metric names (up to 20): ${TELEMETRY_CP_METRICS}"
    for index in 0 1 2 3; do
      telemetry_add_result "${TELEMETRY_RUN_LABELS[$index]} control" \
        "${TELEMETRY_CONTROL_COUNTS[$index]:-spans=0 logs=0 metrics=0}" Failed
    done
    telemetry_add_result "canary in logs and traces" 0 "Not run"
    telemetry_add_result "canary in metrics" 0 "Not run"
    telemetry_add_result "fields outside allowlist" 0 "Not run"
    telemetry_add_result "metric names and labels" 0 "Not run"
    echo "Positive telemetry controls did not arrive before the deadline."
    return 1
  fi
  for index in 0 1 2 3; do
    telemetry_add_result "${TELEMETRY_RUN_LABELS[$index]} control" \
      "${TELEMETRY_CONTROL_COUNTS[$index]}" Passed
  done
  sleep "${TELEMETRY_SETTLE_SECONDS:-300}"
  TELEMETRY_NOW_EPOCH="$(date -u +%s)"
  telemetry_named_query "workspace table list" telemetry_workspace_tables || return 1
  telemetry_canary_scan || return 1
  telemetry_field_scan || return 1
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@" 2>&1 | cp_sanitise
fi
