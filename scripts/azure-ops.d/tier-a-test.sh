#!/usr/bin/env bash
# Usage: ./deploy.sh tier-a-test <run>
# Applies the signed Tier A test job to an existing cloud site and collects its results.
set -euo pipefail
export CP_AZ_RETRY=true
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
cp_enable_az_retries

TIER_TEST_RUN=""
TIER_RELEASE_JSON=""
TIER_CONFIGURATION_UPDATE_STARTED=false
TIER_KEEP_CONFIGURATION="${TIER_A_TEST_KEEP_CONFIGURATION:-false}"
TIER_JOB_STATE=""
TIER_LOG_LINES=""
TIER_SUMMARY=""
TIER_QUERY_BODY=""
TIER_CONFIGURATION_STATE=""
TIER_LOG_PROGRESS=0

tier_new_run_id() {
  printf 't%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

tier_configuration_terminal() {
  site_nodes_running || return $?
  local resource
  resource="$(
    {
      local error status=0
      error="$(az k8s-configuration flux show --cluster-name "$(site_cluster_name)" \
        --resource-group "$RG_SITE" --cluster-type connectedClusters \
        --name release-tier-a-tests -o json --only-show-errors 2>&1 >&3)" || status=$?
      if (( status != 0 )); then
        [ "$status" -ne 75 ] || exit 75
        site_wait_error_message "$error" >&2
        exit 2
      fi
    } 3>&1
  )" || return $?
  local state
  state="$(jq -er '(.complianceState // .properties.complianceState // "unknown") | ascii_downcase' \
    <<<"$resource")" || return 1
  [[ "$state" =~ ^[a-z-]{1,20}$ ]] || state=unknown
  TIER_CONFIGURATION_STATE="$state"
  jq -r '[((.statuses // .properties.statuses // [])[]?) |
    select(.complianceState == "Compliant")] | "compliant objects: \(length)"' <<<"$resource" ||
    return 1
  case "$state" in
    compliant)
      TIER_JOB_STATE="passed"
      return 0
      ;;
    non-compliant)
      if tier_query_logs && jq -e '.failed > 0' <<<"$TIER_SUMMARY" >/dev/null; then
        TIER_JOB_STATE="failed"
        return 0
      fi
      printf '%s\n' "$state"
      return 1
      ;;
    failed)
      TIER_JOB_STATE="failed"
      return 0
      ;;
    *)
      printf '%s\n' "$state"
      return 1
      ;;
  esac
}

# Runs a query in the platform workspace and prints the response.
tier_workspace_query() {
  local query="$1" customer_id response status=0
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer_id="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id")" || return 1
  TIER_QUERY_BODY="$(mktemp)" || return 1
  chmod 600 "$TIER_QUERY_BODY" || {
    rm -f "$TIER_QUERY_BODY"
    TIER_QUERY_BODY=""
    return 1
  }
  jq -cn --arg query "$query" '{query:$query,timespan:"P1D"}' >"$TIER_QUERY_BODY" || {
    rm -f "$TIER_QUERY_BODY"
    TIER_QUERY_BODY=""
    return 1
  }
  response="$(az rest --method post \
    --url "https://api.loganalytics.io/v1/workspaces/${customer_id}/query" \
    --resource https://api.loganalytics.io --body "@$TIER_QUERY_BODY" \
    -o json --only-show-errors 2>/dev/null)" || status=$?
  rm -f "$TIER_QUERY_BODY"
  TIER_QUERY_BODY=""
  [ "$status" -eq 0 ] || return 1
  printf '%s\n' "$response"
}

tier_query_logs() {
  local query response result
  query="ContainerLogV2
| where PodNamespace == 'tier-a-tests'
| where PodName startswith 'tier-a-tests-${TIER_TEST_RUN}-'
| extend Line = tostring(LogMessage)
| where Line has '${TIER_TEST_RUN}'
| order by TimeGenerated asc
| project Line"
  response="$(tier_workspace_query "$query")" || return 1
  result="$(jq -ce --arg run "$TIER_TEST_RUN" '
    [.tables[]?.rows[]? | .[0] | select(type == "string") | fromjson? |
      select(type == "object" and .run == $run)]
  ' <<<"$response")" || return 1
  TIER_LOG_PROGRESS="$(jq '[.[] | select(
    (.check | type == "string" and test("^[a-z0-9-]+$")) and
    (.outcome == "passed" or .outcome == "failed") and
    (.code == null or (.code | type == "string" and test("^[a-z0-9-]+$")))
  )] | unique_by(.check) | length' <<<"$result")" || return 1
  local summary_count
  summary_count="$(jq '[.[] | select(.summary == "tier-a-tests")] | length' <<<"$result")" ||
    return 1
  [ "$summary_count" -eq 1 ] || return 1
  jq -e '
    [.[] | select(has("check"))] as $checks |
    [.[] | select(.summary == "tier-a-tests")] as $summaries |
    ($summaries[0].passed | type == "number" and . >= 0) and
    ($summaries[0].failed | type == "number" and . >= 0) and
    ($checks | all(
      (.check | type == "string" and test("^[a-z0-9-]+$")) and
      (.outcome == "passed" or .outcome == "failed") and
      (.code == null or (.code | type == "string" and test("^[a-z0-9-]+$")))
    )) and
    ($summaries[0].passed == ([$checks[] | select(.outcome == "passed")] | length)) and
    ($summaries[0].failed == ([$checks[] | select(.outcome == "failed")] | length))
  ' <<<"$result" >/dev/null || return 1
  TIER_LOG_LINES="$(jq -r '.[] | select(has("check")) | [.check,.outcome,(.code // "")] | @tsv' \
    <<<"$result")"
  TIER_SUMMARY="$(jq -c '.[] | select(.summary == "tier-a-tests")' <<<"$result")"
  [ -n "$TIER_SUMMARY" ]
}

tier_logs_ready() {
  site_nodes_running || return $?
  if tier_query_logs; then
    printf 'result logs ready\n'
    return 0
  fi
  printf 'result logs pending: %s checks\n' "$TIER_LOG_PROGRESS"
  return 1
}

# Prints the records of the Container insights tables in the platform workspace over the last two
# hours, for the site's connected cluster (count and newest time) and for all clusters (count), the
# last phase of the Tier A test pods in the pod inventory and the number of their container log
# records. The test run ID is not printed, and no log content is read.
tier_report_workspace() {
  local cluster_id prefix query response
  cluster_id="$(az connectedk8s show --name "$(site_cluster_name)" --resource-group "$RG_SITE" \
    --query id -o tsv --only-show-errors 2>/dev/null)" || return 1
  [[ "$cluster_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || return 1
  prefix="tier-a-tests-${TIER_TEST_RUN}-"
  query="let cluster = tolower('${cluster_id}');
let since = ago(2h);
let prefix = '${prefix}';
let tables = union isfuzzy=true withsource=SourceTable
  KubePodInventory, KubeNodeInventory, KubeEvents, InsightsMetrics, ContainerLogV2;
union isfuzzy=true
  (tables
    | where TimeGenerated > since
    | summarize Records = count() by SourceTable
    | project Source = 'Table, all clusters', Item = SourceTable, Value = strcat(Records, ' records')),
  (tables
    | where TimeGenerated > since and tolower(_ResourceId) == cluster
    | summarize Records = count(), Newest = max(TimeGenerated) by SourceTable
    | project Source = 'Table', Item = SourceTable,
        Value = strcat(Records, ' records, newest ', format_datetime(Newest, 'yyyy-MM-dd HH:mm'))),
  (KubePodInventory
    | where TimeGenerated > since and tolower(_ResourceId) == cluster and Namespace == 'tier-a-tests'
    | summarize arg_max(TimeGenerated, PodStatus) by Name
    | summarize Pods = count() by Run = iff(Name startswith prefix, 'this run', 'other runs'), PodStatus
    | project Source = 'Tier A test pods', Item = Run, Value = strcat(Pods, ' ', PodStatus)),
  (ContainerLogV2
    | where TimeGenerated > since and tolower(_ResourceId) == cluster and PodNamespace == 'tier-a-tests'
    | summarize Records = count() by Run = iff(PodName startswith prefix, 'this run', 'other runs')
    | project Source = 'Tier A container log records', Item = Run, Value = tostring(Records))
| order by Source asc, Item asc"
  response="$(tier_workspace_query "$query")" || return 1
  jq -r '.tables[0].rows[]? | select(length == 3) | map(tostring) | @tsv' <<<"$response" |
    { grep -E $'^(Table|Table, all clusters|Tier A test pods|Tier A container log records)\t[A-Za-z0-9 ]{1,40}\t[A-Za-z0-9 :,-]{1,60}$' || true; } |
    cp_table "Workspace, last two hours" "Item" "Value"
}

# Prints the state that explains a failed wait: the Tier A configuration, every Flux
# configuration of the site, the workspace records, the Azure state of the monitoring extension
# and the node diagnostics.
tier_report_failure() {
  local flux
  echo "Tier A test configuration state: ${TIER_CONFIGURATION_STATE:-unknown}"
  flux="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors \
    2>/dev/null || echo '[]')"
  site_flux_summary <<<"$flux" || true
  site_node_power_states | cp_table "Node" "Power state" || true
  tier_report_workspace || echo "Workspace records: unavailable"
  site_monitoring_state || echo "Monitoring state: unavailable"
  site_node_diagnostics "$(site_node_name)"
}

tier_remove_configuration() {
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$TIER_RELEASE_JSON" "$SITE_PARAMETERS" ||
    return 1
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error CP_STACK_NO_WAIT=true \
    cp_stack_up "$SITE_STACK" "$RG_SITE" \
    infra/sites/cloud/main.bicep "$SITE_PARAMETERS" none
}

tier_deadline_expired() {
  (( $(cp_remaining) <= 0 )) ||
    { [ -n "${CP_MAX_END_EPOCH:-}" ] && (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); }
}

tier_on_exit() {
  local status=$? cleanup_deadline
  local previous_deadline="${CP_DEADLINE:-0}" previous_max_end="${CP_MAX_END_EPOCH:-}"
  trap - EXIT
  if [ "$TIER_CONFIGURATION_UPDATE_STARTED" = true ] &&
    [ "$TIER_KEEP_CONFIGURATION" != true ]; then
    if [ "$status" -eq 75 ]; then
      echo "Tier A test configuration retained; resume the test or remove the site."
    else
      cleanup_deadline=$((SECONDS + 1800))
      CP_DEADLINE="$cleanup_deadline"
      CP_MAX_END_EPOCH=$(($(date +%s) + 1800))
      export CP_DEADLINE CP_MAX_END_EPOCH
      if tier_remove_configuration 2>&1 | PYTHONUNBUFFERED=1 cp_mask_text; then
        :
      else
        if [ "$status" -eq 0 ]; then
          echo "Tier A tests passed, but the Flux configuration cleanup failed."
        else
          echo "The Tier A Flux configuration cleanup failed."
        fi
      fi
      CP_DEADLINE="$previous_deadline"
      if [ -n "$previous_max_end" ]; then
        CP_MAX_END_EPOCH="$previous_max_end"
      else
        unset CP_MAX_END_EPOCH
      fi
    fi
  fi
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}" "${TIER_QUERY_BODY:-}"
  TIER_QUERY_BODY=""
  exit "$status"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-a-test <run>"
    echo "Tier A test configuration cleanup and site-up failure reporting and cleanup use separate 1800-second budgets that can extend beyond --max-minutes."
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 30 || return 1
  if [ -n "${CP_MAX_END_EPOCH:-}" ] && [[ ! "$CP_MAX_END_EPOCH" =~ ^[0-9]{1,12}$ ]]; then
    echo "Invalid command deadline."
    return 2
  fi
  if [ -n "${CP_TIER_A_TEST_BUDGET_SECONDS:-}" ]; then
    [[ "$CP_TIER_A_TEST_BUDGET_SECONDS" =~ ^[0-9]{1,6}$ ]] || {
      echo "Invalid Tier A test budget."
      return 2
    }
    local budget_deadline=$((SECONDS + 10#$CP_TIER_A_TEST_BUDGET_SECONDS))
    local budget_epoch=$(($(date +%s) + 10#$CP_TIER_A_TEST_BUDGET_SECONDS))
    if (( CP_DEADLINE == 0 || CP_DEADLINE > budget_deadline )); then
      CP_DEADLINE="$budget_deadline"
    fi
    if [ -z "${CP_MAX_END_EPOCH:-}" ] || (( budget_epoch < 10#$CP_MAX_END_EPOCH )); then
      CP_MAX_END_EPOCH="$budget_epoch"
      export CP_MAX_END_EPOCH
    fi
  fi
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_NAME_PREFIX
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  SITE_PARAMETERS="$(mktemp)"
  trap tier_on_exit EXIT

  local state configured customer_id
  if tier_deadline_expired; then return 75; fi
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error \
    cp_stack_settle "$SITE_STACK" "$RG_SITE" || return $?
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The site stack must have succeeded before a Tier A test."
    return 1
  }
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied)" || return 1
  configured="$(jq -er 'if . == true or . == "true" then "true" else "false" end' \
    <<<"$configured")" || return 1
  [ "$configured" = true ] || {
    echo "The site has no release configuration."
    return 1
  }
  site_load_stack_settings || return 1
  TIER_RELEASE_JSON="$(site_read_release)" || {
    echo "The release configuration could not be read."
    return 1
  }
  site_prepare "$1" || return 1
  site_install_extensions || return 1
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  jq -e 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id" >/dev/null || {
    echo "The platform workspace is unavailable."
    return 1
  }

  TIER_TEST_RUN="${TIER_A_TEST_RUN:-}"
  if [ -z "$TIER_TEST_RUN" ]; then TIER_TEST_RUN="$(tier_new_run_id)"; fi
  [[ "$TIER_TEST_RUN" =~ ^t[0-9a-f]{6}$ ]] || {
    echo "Invalid Tier A test run ID."
    return 1
  }
  CP_EXTRA_NAMESPACE_VARIABLES="$(jq -cn \
    --arg test_run "$TIER_TEST_RUN" \
    --arg registry_data "$CP_REGISTRY_DATA_HOST" \
    '{"tier-a-tests":{"SITE_TEST_RUN":$test_run,"SITE_REGISTRY_DATA_HOST":$registry_data}}')"
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$TIER_RELEASE_JSON" "$SITE_PARAMETERS" ||
    return 1
  TIER_CONFIGURATION_UPDATE_STARTED=true
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error CP_STACK_NO_WAIT=true \
    cp_stack_up "$SITE_STACK" "$RG_SITE" \
    infra/sites/cloud/main.bicep "$SITE_PARAMETERS" none || return $?

  local wait_stall="${CP_STALL_SECONDS:-1200}" wait_status
  if site_wait_progress "Tier A test Job" "$wait_stall" tier_configuration_terminal; then
    :
  else
    wait_status=$?
    if [ "$wait_status" -ne 75 ] && ! tier_deadline_expired; then
      tier_report_failure || true
    fi
    case "$wait_status" in
      4|75) return "$wait_status" ;;
      *) return 1 ;;
    esac
  fi
  echo "Tier A test configuration: ${TIER_CONFIGURATION_STATE}"
  if site_wait_progress "Tier A result logs" "$wait_stall" tier_logs_ready; then
    :
  else
    wait_status=$?
    if [ "$wait_status" -ne 75 ] && ! tier_deadline_expired; then
      tier_report_failure || true
    fi
    case "$wait_status" in
      4|75) return "$wait_status" ;;
      *) return 1 ;;
    esac
  fi

  printf '%s' "$TIER_LOG_LINES" | cp_table "Check" "Outcome" "Code"
  jq -r '"Passed: \(.passed)  Failed: \(.failed)"' <<<"$TIER_SUMMARY"
  [ "$TIER_JOB_STATE" = passed ] &&
    jq -e '.failed == 0' <<<"$TIER_SUMMARY" >/dev/null
}

main "$@" 2>&1 | cp_sanitise
