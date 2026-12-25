#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-audit-diagnostics <run> [probe]
# Reports Kubernetes audit collection configuration, delivery and workspace capacity. The
# optional probe creates and deletes one ConfigMap in the Tier A test namespace.
set -euo pipefail
# shellcheck source=scripts/azure-ops.d/_tier_b_site.sh
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

TIER_B_SITE_TEMP_DIR=""
# shellcheck disable=SC2034
TIER_B_SITE_PROXY_PID=""
TIER_B_AUDIT_WORKSPACE_ID=""
TIER_B_AUDIT_WORKSPACE_CUSTOMER_ID=""
TIER_B_AUDIT_EXTENSION_JSON="{}"

tier_b_audit_error_code() {
  python3 -c '
import re
import sys

text = sys.stdin.read()
match = re.search(r"\(([A-Za-z][A-Za-z0-9.-]{1,80})\)|\"code\"\s*:\s*\"([A-Za-z][A-Za-z0-9.-]{1,80})\"", text)
print(next((value for value in match.groups() if value), "unavailable") if match else "unavailable")
'
}

tier_b_audit_read_settings() {
  local scope="$1" resource="$2" platform_workspace="$3" response error_file status=0 rows
  local command_type="${4:-cli}" code status_label
  error_file="$(mktemp)"
  if [ "$command_type" = rest ]; then
    response="$(az rest --method get --only-show-errors -o json \
      --url "${resource}/providers/Microsoft.Insights/diagnosticSettings?api-version=2021-05-01-preview" \
      2>"$error_file")" || status=$?
  else
    response="$(az monitor diagnostic-settings list --resource "$resource" -o json \
      --only-show-errors 2>"$error_file")" || status=$?
  fi
  if (( status != 0 )); then
    code="$(tier_b_audit_error_code <"$error_file")"
    rm -f -- "$error_file"
    status_label="unavailable"
    [ "$command_type" != rest ] || status_label="not supported (${code})"
    printf '%s\t-\t-\t-\t-\t%s\n' "$scope" "$status_label" |
      cp_table "Scope" "Diagnostic setting" "Enabled category" "Destination" \
        "Platform workspace" "Read status"
    return 0
  fi
  rm -f -- "$error_file"
  rows="$(jq -r --arg workspace "$platform_workspace" '
    def safe: tostring | if . == "-" or test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$") then . else "withheld" end;
    (if type == "array" then .[] else .value[]? end) as $setting
    | (($setting.properties // {}) + $setting) as $properties
    | (if ($properties | has("logs") | not) or ($properties.logs | type) != "array"
       then ["unknown"]
       elif ($properties.logs | length) == 0
       then ["none"]
       else
         ([
           $properties.logs[]?
           | select(.enabled == true)
           | ((.category // .categoryGroup) // "unknown")
         ] | unique) as $enabled_categories
         | ([
             $properties.logs[]?
             | select(.enabled != true and .enabled != false)
           ] | length) as $unclear_entries
         | ([
             $properties.logs[]?
             | select(.enabled == true)
             | select((.category // .categoryGroup) == null)
           ] | length) as $missing_category_entries
         | ([
             $properties.logs[]?
             | select(.enabled == false)
           ] | length) as $disabled_entries
         | ([$properties.logs[]?] | length) as $all_entries
         | (if ($enabled_categories | length) == 0
                 and $unclear_entries == 0
                 and $missing_category_entries == 0
                 and $disabled_entries == $all_entries
             then ["none"]
             else
               (($enabled_categories | map(select(. != "unknown"))) + (
                 if $unclear_entries > 0 or $missing_category_entries > 0
                 then ["unknown"] else [] end
               )) | unique
             end)
       end) as $categories
    | $categories[]
    | [($setting.name // "unknown" | safe), (. | safe),
       (if ($properties.logAnalyticsDestinationType // "") == "Dedicated" then "Dedicated"
        elif ($properties.logAnalyticsDestinationType // "") == "AzureDiagnostics" then "AzureDiagnostics"
        elif ($properties.logAnalyticsDestinationType // "") == "" then "unknown"
        else "withheld" end),
       (if ($properties.workspaceId // "") == $workspace then "yes" else "no" end)]
    | @tsv
  ' <<<"$response" 2>/dev/null)" || rows=""
  if [ -z "$rows" ]; then
    rows=$'none\t-\t-\t-\tread'
  else
    rows="$(awk -F '\t' -v scope="$scope" \
      '{ print scope "\t" $1 "\t" $2 "\t" $3 "\t" $4 "\tread" }' <<<"$rows")"
    rows="$(printf '%s\n' "$rows" | awk -F '\t' 'NF == 6 { print }')"
    printf '%s\n' "$rows" |
      cp_table "Scope" "Diagnostic setting" "Enabled category" "Destination" \
        "Platform workspace" "Read status"
    return 0
  fi
  printf '%s\t%s\n' "$scope" "$rows" |
    cp_table "Scope" "Diagnostic setting" "Enabled category" "Destination" \
      "Platform workspace" "Read status"
}

tier_b_audit_read_categories() {
  local label="$1" resource="$2" response rows
  if response="$(az monitor diagnostic-settings categories list --resource "$resource" -o json \
    --only-show-errors 2>/dev/null)"; then
    rows="$(jq -r '
      def safe: tostring | if . == "-" or test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$") then . else "withheld" end;
      (if type == "array" then .[] else .value[]? end) as $category
      | [(($category.category // $category.categoryGroup // $category.name // "unknown") | safe),
        (($category.categoryType // "unknown") | safe)] | @tsv
    ' <<<"$response" 2>/dev/null)" || rows=""
    [ -n "$rows" ] || rows=$'none\t-'
  else
    rows=$'unavailable\t-'
  fi
  printf '%s\n' "$rows" | cp_table "$label category" "Category type"
}

tier_b_audit_extension() {
  local response facts statuses
  response="$(az k8s-extension show --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters \
    --name aksarc-azuremonitor -o json --only-show-errors 2>/dev/null)" || response='{}'
  TIER_B_AUDIT_EXTENSION_JSON="$response"
  facts="$(jq -r '
    def safe: tostring | if . == "-" or . == "not pinned" or test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$") then . else "withheld" end;
    (if .autoUpgradeMinorVersion != null then .autoUpgradeMinorVersion
     else .properties.autoUpgradeMinorVersion end) as $auto_upgrade
    | [(.extensionType // "-"), (.version // .properties.version // "not pinned"),
     (.releaseTrain // .properties.releaseTrain // "-"),
     (if $auto_upgrade == true then "yes"
       elif $auto_upgrade == false then "no" else "unknown" end),
     (.provisioningState // "-")] | map(safe) | @tsv
  ' <<<"$response" 2>/dev/null)" || facts=""
  statuses="$(jq -r '
    (.statuses // .properties.statuses // [])[]?
    | .code // empty | tostring | select(test("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"))
  ' <<<"$response" 2>/dev/null)" || statuses=""
  printf '%s\n' "$facts" | cp_table "Type" "Version" "Release train" "Auto upgrade" "Provisioning state"
  printf '%s\n' "$statuses" | cp_table "Extension status code"
}

tier_b_audit_workspace_query() {
  local query="$1" timespan="$2" body response status=0
  [ -n "$TIER_B_AUDIT_WORKSPACE_CUSTOMER_ID" ] || return 1
  body="$(mktemp)" || return 1
  chmod 600 "$body"
  jq -cn --arg query "$query" --arg timespan "$timespan" \
    '{query:$query,timespan:$timespan}' >"$body" || {
    rm -f -- "$body"
    return 1
  }
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${TIER_B_AUDIT_WORKSPACE_CUSTOMER_ID}/query" \
    --resource https://api.loganalytics.io --body "@$body" -o json \
    --only-show-errors 2>/dev/null)" || status=$?
  rm -f -- "$body"
  (( status == 0 )) || return 1
  printf '%s\n' "$response"
}

tier_b_audit_workspace_tables() {
  local response
  response="$(az rest --method get --only-show-errors \
    --url "${TIER_B_AUDIT_WORKSPACE_ID}/tables?api-version=2022-10-01" \
    -o json 2>/dev/null)" || return 1
  jq -r '.value[]?.name | strings' <<<"$response" 2>/dev/null
}

tier_b_audit_report_records() {
  local tables table matched_table query response rows=""
  tables="$(tier_b_audit_workspace_tables)" || tables=""
  for table in ArcK8sAuditAdmin ArcK8sAudit ArcK8sControlPlane AzureDiagnostics; do
    if [ -z "$tables" ]; then
      rows+="${table}"$'\t'"unavailable"$'\t'"-"$'\n'
      continue
    fi
    matched_table="$(LC_ALL=C grep -Fxim 1 -- "$table" <<<"$tables" || true)"
    if [ -z "$matched_table" ]; then
      rows+="${table}"$'\t'"table absent"$'\t'"-"$'\n'
      continue
    fi
    if [ "$table" = AzureDiagnostics ]; then
      query="${matched_table}
| where TimeGenerated > ago(24h) and Category in ('kube-audit', 'kube-audit-admin')
| summarize Records = count(), Latest = max(TimeGenerated)
| project Records = tostring(Records), Latest = iff(isnull(Latest), '-', format_datetime(Latest, 'yyyy-MM-dd HH:mm:ss'))"
    else
      query="${matched_table}
| where TimeGenerated > ago(24h)
| summarize Records = count(), Latest = max(TimeGenerated)
| project Records = tostring(Records), Latest = iff(isnull(Latest), '-', format_datetime(Latest, 'yyyy-MM-dd HH:mm:ss'))"
    fi
    if response="$(tier_b_audit_workspace_query "$query" PT24H)"; then
      local result
      result="$(jq -r '
        (.tables[0].rows[0] // empty) as $row
        | [($row[0] | tostring), ($row[1] // "-" | tostring)]
        | select(.[0] | test("^[0-9]{1,12}$"))
        | select(.[1] == "-" or (.[1] | test("^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$")))
        | @tsv
      ' <<<"$response" 2>/dev/null)" || result=""
      if [ -n "$result" ]; then
        rows+="${table}"$'\t'"${result}"$'\n'
      else
        rows+="${table}"$'\t0\t-'$'\n'
      fi
    else
      rows+="${table}"$'\t'"unavailable"$'\t'"-"$'\n'
    fi
  done
  printf '%s' "$rows" | cp_table "Workspace table" "Records, last 24 hours" "Latest record (UTC)"
}

tier_b_audit_report_capacity() {
  local cap volume query response stopped
  cap="$(az resource show --ids "$TIER_B_AUDIT_WORKSPACE_ID" --api-version 2025-07-01 \
    --query properties.workspaceCapping -o json --only-show-errors 2>/dev/null)" || cap='{}'
  local row
  row="$(jq -r '
    [(.dailyQuotaGb | tostring | if test("^[0-9]+([.][0-9]+)?$") then . else "unknown" end),
     (if .dataIngestionStatus == "OverQuota" or .dataIngestionStatus == "ForceOff"
       or .dataIngestionStatus == "RespectQuota" or .dataIngestionStatus == "ForceOn"
       then .dataIngestionStatus else "unknown" end),
     (.quotaNextResetTime | tostring
       | if test("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z?$") then . else "unknown" end)] | @tsv
  ' <<<"$cap" 2>/dev/null)" || row=$'unknown\tunknown\tunknown'
  stopped="$(jq -r '
    if .dataIngestionStatus == "OverQuota" or .dataIngestionStatus == "ForceOff"
      then "yes"
    elif .dataIngestionStatus == "RespectQuota" or .dataIngestionStatus == "ForceOn"
      then "no"
    else "unknown" end
  ' <<<"$cap" 2>/dev/null)" || stopped=unknown
  printf '%s\t%s\n' "$row" "$stopped" |
    cp_table "Daily quota (GB)" "Ingestion status" "Next reset (UTC)" "Ingestion stopped today"
  query="Usage
| where TimeGenerated > ago(24h) and IsBillable == true
| summarize MB = round(sum(Quantity), 1)"
  if response="$(tier_b_audit_workspace_query "$query" PT24H)"; then
    volume="$(jq -r '.tables[0].rows[0][0] // 0 | tostring' <<<"$response" 2>/dev/null)" ||
      volume=unknown
    [[ "$volume" =~ ^[0-9]+([.][0-9]+)?$ ]] || volume=unknown
    printf '%s\tMB\n' "$volume" | cp_table "Billable volume, last 24 hours" "Volume"
  else
    echo "Billable volume, last 24 hours: unavailable"
  fi
}

tier_b_audit_report_operations() {
  local query response rows
  query="_LogOperation
| where TimeGenerated > ago(48h)
| summarize Count = count() by Category, Operation, Level
| project Count = tostring(Count), Category = tostring(Category), Operation = tostring(Operation), Level = tostring(Level)
| order by Count desc"
  if response="$(tier_b_audit_workspace_query "$query" PT48H)"; then
    jq -r '.tables[0].rows[]? | [.[0], .[1], .[2], .[3]] | map(tostring) | @tsv' \
      <<<"$response" 2>/dev/null |
      { grep -E $'^[0-9]{1,12}\t[A-Za-z0-9._-]{1,80}\t[A-Za-z0-9/._-]{1,80}\t[A-Za-z0-9._-]{1,40}$' || true; } |
      cp_table "Operation count, last 48 hours" "Category" "Operation" "Level"
  else
    echo "Operation counts, last 48 hours: unavailable"
  fi
  query="_LogOperation
| where TimeGenerated > ago(48h)
| top 3 by TimeGenerated desc
| project TimeGenerated = format_datetime(TimeGenerated, 'yyyy-MM-dd HH:mm:ss'),
    Category = tostring(Category), Operation = tostring(Operation), Level = tostring(Level), Detail = tostring(Detail)"
  if response="$(tier_b_audit_workspace_query "$query" PT48H)"; then
    rows="$(python3 -c '
import json
import re
import sys

try:
    document = json.load(sys.stdin)
    rows = document["tables"][0]["rows"]
except (ValueError, KeyError, IndexError, TypeError):
    rows = []
for row in rows[:3]:
    if len(row) != 5:
        continue
    time, category, operation, level, detail = (str(value or "-") for value in row)
    time = time if re.fullmatch(r"[0-9T: .+-]{19,35}", time) else "unknown"
    fields = [category, operation, level]
    fields = [
        value if re.fullmatch(r"[A-Za-z0-9/._-]{1,80}", value) else "withheld"
        for value in fields
    ]
    detail = " ".join(detail.split())
    for pattern, replacement in (
        (r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){0,2}", "<token>"),
        (r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", "<id>"),
        (r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", "<ip>"),
        (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<email>"),
        (r"https?://\S+", "<url>"),
        (r"\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b", "<host>"),
        (r"(?:/[A-Za-z0-9._-]+){2,}", "<path>"),
        (r"[A-Za-z0-9+/=_-]{32,}", "<value>"),
        (r"\b[A-Za-z0-9_-]*[0-9][A-Za-z0-9_-]*\b", "<id>"),
        (r"\b[A-Za-z0-9._/-]{16,}\b", "<id>"),
        (r"\b[0-9]+\b", "<n>"),
    ):
        detail = re.sub(pattern, replacement, detail)
    detail = re.sub(r"[\t\r\n|`]", " ", detail)[:120]
    print("\t".join([time, *fields, detail]))
' <<<"$response")" || rows=""
    printf '%s\n' "$rows" |
      cp_table "Latest operation details (masked)" "Time (UTC)" "Category" "Operation" "Level" "Detail"
  else
    echo "Latest operation details: unavailable"
  fi
}

tier_b_audit_report_pods() {
  local kubeconfig="${TIER_B_SITE_TEMP_DIR}/kubeconfig" extension_namespace listing pods
  extension_namespace="$(jq -r '
    .properties.scope.cluster.releaseNamespace // .properties.namespace // empty
    | strings
  ' <<<"$TIER_B_AUDIT_EXTENSION_JSON" 2>/dev/null || true)"
  [[ "$extension_namespace" =~ ^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$ ]] ||
    extension_namespace=kube-system
  listing="$(KUBECONFIG="$kubeconfig" kubectl get pods --all-namespaces -o json \
    --request-timeout=60s 2>/dev/null)" || listing='{"items":[]}'
  pods="$(python3 -c '
import json
import re
import sys

try:
    items = json.load(sys.stdin).get("items", [])
except (ValueError, AttributeError):
    items = []
namespace = sys.argv[1]
related = re.compile(r"azure.?monitor|azuremonitor|ama[-_]|audit|arc.?monitor|monitor.?arc", re.I)
dns = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
for pod in items:
    metadata = pod.get("metadata") or {}
    name = str(metadata.get("name", ""))
    ns = str(metadata.get("namespace", ""))
    labels = metadata.get("labels") or {}
    if ns not in ("kube-system", namespace) or not dns.fullmatch(name) or not dns.fullmatch(ns):
        continue
    related_values = [name, *map(str, labels.keys()), *map(str, labels.values())]
    if not any(related.search(value) for value in related_values):
        continue
    statuses = (pod.get("status") or {}).get("containerStatuses") or []
    ready = bool(statuses) and all(item.get("ready") is True for item in statuses)
    restarts = sum(item.get("restartCount", 0) for item in statuses if isinstance(item.get("restartCount", 0), int))
    phase = str((pod.get("status") or {}).get("phase", "unknown"))
    phase = phase if re.fullmatch(r"[A-Za-z-]{1,32}", phase) else "unknown"
    print(f"{ns}\t{name}\t{str(ready).lower()}\t{restarts}\t{phase}")
' "$extension_namespace" <<<"$listing")" || pods=""
  if [ -z "$pods" ]; then
    printf 'none\t-\t-\t-\t-\n' | cp_table "Audit collector pod" "Name" "Ready" "Restarts" "Phase"
    return 0
  fi
  while IFS=$'\t' read -r namespace pod ready restarts phase; do
    printf '%s\t%s\t%s\t%s\t%s\n' "$namespace" "$pod" "$ready" "$restarts" "$phase" |
      cp_table "Audit collector pod" "Name" "Ready" "Restarts" "Phase"
    local log summary
    log="$(KUBECONFIG="$kubeconfig" kubectl -n "$namespace" logs "$pod" \
      --all-containers=true --tail=200 --request-timeout=60s 2>/dev/null || true)"
    summary="$(python3 -c '
import collections
import re
import sys

lines = sys.stdin.read().splitlines()[-200:]
terms = ("error", "fail", "denied", "401", "403", "429")
counts = [sum(bool(re.search(re.escape(term), line, re.I)) for line in lines) for term in terms]

def mask(value):
    value = " ".join(value.split())
    for pattern, replacement in (
        (r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+){0,2}", "<token>"),
        (r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", "<id>"),
        (r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", "<ip>"),
        (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "<email>"),
        (r"https?://\S+", "<url>"),
        (r"\b(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b", "<host>"),
        (r"(?:/[A-Za-z0-9._-]+){2,}", "<path>"),
        (r"[A-Za-z0-9+/=_-]{32,}", "<value>"),
        (r"\b[A-Za-z0-9_-]*[0-9][A-Za-z0-9_-]*\b", "<id>"),
        (r"\b[A-Za-z0-9._/-]{16,}\b", "<id>"),
        (r"\b[0-9]+\b", "<n>"),
    ):
        value = re.sub(pattern, replacement, value)
    return re.sub(r"[\t\r\n|`]", " ", value)[:80]

patterns = collections.Counter(mask(line) for line in lines if re.search(r"error|fail|denied|401|403|429", line, re.I))
top = [f"{pattern[:68]} ({count})" for pattern, count in patterns.most_common(3)]
fields = [str(len(lines)), *map(str, counts), *(top + ["-"] * (3 - len(top)))]
print("\t".join(fields))
' <<<"$log")" || summary=$'0\t0\t0\t0\t0\t0\t0\t-\t-\t-'
    printf '%s\n' "$summary" |
      cp_table "Log summary, last 200 lines: ${namespace}/${pod}" "Lines" "Error" "Fail" "Denied" "401" "403" "429" "Pattern 1" "Pattern 2" "Pattern 3"
  done <<<"$pods"
}

tier_b_audit_probe() {
  local kubeconfig name suffix status=0
  if ! tier_b_site_cluster_connected; then
    echo "Probe not run: the connected cluster is not Connected."
    return 1
  fi
  if [ -z "$TIER_B_SITE_TEMP_DIR" ]; then
    TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
    chmod 700 "$TIER_B_SITE_TEMP_DIR"
  fi
  kubeconfig="${TIER_B_SITE_TEMP_DIR}/kubeconfig"
  if ! tier_b_site_connect_cluster; then
    echo "Probe not run: the cluster-connect proxy could not be established."
    return 1
  fi
  suffix="$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  [[ "$suffix" =~ ^[0-9a-f]{6}$ ]] || {
    echo "Probe not run: a temporary name could not be generated."
    return 1
  }
  name="audit-probe-${suffix}"
  if ! KUBECONFIG="$kubeconfig" kubectl -n tier-a-tests create configmap "$name" \
    --request-timeout=60s >/dev/null 2>&1; then
    echo "Probe ConfigMap creation failed."
    return 1
  fi
  printf 'Probe ConfigMap created at (UTC): %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  if KUBECONFIG="$kubeconfig" kubectl -n tier-a-tests delete configmap "$name" \
    --wait=true --request-timeout=60s >/dev/null 2>&1; then
    printf 'Probe ConfigMap deleted at (UTC): %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  else
    echo "Probe ConfigMap deletion failed."
    status=1
  fi
  return "$status"
}

tier_b_audit_report() {
  local cluster_id instance_id state
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != not-found ] || {
    echo "The Tier B site does not exist."
    return 1
  }
  printf 'Tier B site stack: %s\nStack state: %s\n' "$TIER_B_SITE_STACK" "$state"
  TIER_B_AUDIT_WORKSPACE_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId 2>/dev/null |
    jq -er 'select(type == "string" and test("^/subscriptions/[A-Za-z0-9/._()-]+$"))')" || {
    echo "Platform workspace: unavailable"
    return 0
  }
  TIER_B_AUDIT_WORKSPACE_CUSTOMER_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId 2>/dev/null |
    jq -er '
      select(type == "string" and test(
        "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
      ))
    ')" || {
    echo "Platform workspace query: unavailable"
    TIER_B_AUDIT_WORKSPACE_CUSTOMER_ID=""
  }
  cluster_id="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query id -o tsv --only-show-errors 2>/dev/null)" || cluster_id=""
  [[ "$cluster_id" =~ ^/subscriptions/[A-Za-z0-9/._()-]+$ ]] || {
    echo "Connected cluster resource ID: unavailable"
    return 0
  }
  instance_id="${cluster_id}/providers/Microsoft.HybridContainerService/provisionedClusterInstances/default"
  tier_b_audit_read_settings "Connected cluster" "$cluster_id" "$TIER_B_AUDIT_WORKSPACE_ID"
  tier_b_audit_read_settings "Provisioned cluster instance" "$instance_id" "$TIER_B_AUDIT_WORKSPACE_ID" rest
  tier_b_audit_read_categories "Connected cluster" "$cluster_id"
  tier_b_audit_read_categories "Provisioned cluster instance" "$instance_id"
  tier_b_audit_extension
  tier_b_audit_report_records
  tier_b_audit_report_capacity
  tier_b_audit_report_operations
  if ! tier_b_site_cluster_connected; then
    echo "The connected cluster is not Connected; Kubernetes audit collector pods cannot be read."
    return 0
  fi
  if [ -z "$TIER_B_SITE_TEMP_DIR" ]; then
    TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
    chmod 700 "$TIER_B_SITE_TEMP_DIR"
  fi
  if tier_b_site_connect_cluster; then
    tier_b_audit_report_pods
  else
    echo "The cluster-connect proxy could not be established."
  fi
}

main() {
  if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: ./deploy.sh tier-b-audit-diagnostics <run> [probe]"
    return 1
  fi
  if [ "$#" -eq 2 ] && [ "$2" != probe ]; then
    echo "Usage: ./deploy.sh tier-b-audit-diagnostics <run> [probe]"
    return 1
  fi
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 20 || return 1
  tier_b_site_install_extensions || return 1
  CP_RUN_ID="$1"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  # Used by the sourced cluster connectivity and proxy helpers.
  # shellcheck disable=SC2034
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  local state probe_status=0
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != not-found ] || {
    echo "The Tier B site does not exist."
    return 1
  }
  if [ "${2:-}" = probe ]; then
    tier_b_audit_probe || probe_status=$?
  fi
  tier_b_audit_report || return $?
  return "$probe_status"
}

tier_b_audit_run() {
  local status=0
  main "$@" || status=$?
  tier_b_site_stop_proxy || true
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  return "$status"
}

tier_b_audit_run "$@" 2>&1 | cp_sanitise
