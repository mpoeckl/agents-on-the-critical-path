#!/usr/bin/env bash
# Usage: /azure tier-a-test <run>
# Applies the signed Tier A test job to an existing cloud site and collects its results.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

TIER_TEST_RUN=""
TIER_RELEASE_JSON=""
TIER_CONFIGURATION_UPDATE_STARTED=false
TIER_JOB_STATE=""
TIER_LOG_LINES=""
TIER_SUMMARY=""
TIER_QUERY_BODY=""

tier_new_run_id() {
  printf 't%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

tier_read_release() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -ce '
    def config($name):
      [.[] | select(.name == $name)] |
      if length == 1 then .[0] else error("release configuration missing") end;
    def properties: .properties // .;
    def repository: properties.ociRepository // error("OCI source missing");
    def artifact:
      . as $reference |
      if ($reference.digest | type == "string" and length > 0) then
        {tag: ($reference.tag // "release"), digest: $reference.digest}
      elif ($reference.tag | type == "string" and length > 0) then
        {tag: $reference.tag}
      else error("OCI reference missing") end;
    (config("platform") | repository) as $platform |
    (config("release-workflow-host") | repository) as $release |
    {
      platformRepository: $platform.url,
      releaseRepository: $release.url,
      platformArtefact: ($platform.repositoryRef | artifact),
      releaseArtefact: ($release.repositoryRef | artifact),
      platformPublicKey: $platform.verify.verificationConfig["cosign.pub"],
      releasePublicKey: $release.verify.verificationConfig["cosign.pub"]
    }
    | select(
        (.platformRepository | type == "string" and startswith("oci://")) and
        (.releaseRepository | type == "string" and startswith("oci://")) and
        (.platformPublicKey | type == "string" and length > 0) and
        (.releasePublicKey | type == "string" and length > 0)
      )
  ' <<<"$configurations"
}

tier_configuration_terminal() {
  local resource
  resource="$(az k8s-configuration flux show --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters \
    --name release-tier-a-tests -o json --only-show-errors 2>/dev/null)" || return 1
  local state
  state="$(jq -er '(.complianceState // .properties.complianceState // "unknown") | ascii_downcase' \
    <<<"$resource")" || return 1
  case "$state" in
    compliant)
      TIER_JOB_STATE="passed"
      return 0
      ;;
    non-compliant|failed)
      TIER_JOB_STATE="failed"
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}

tier_query_logs() {
  local customer_id query response result status=0
  customer_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsCustomerId)" || return 1
  customer_id="$(jq -er 'select(type == "string" and test("^[0-9a-fA-F-]{36}$"))' \
    <<<"$customer_id")" || return 1
  query="ContainerLogV2
| where PodNamespace == 'tier-a-tests'
| where PodName startswith 'tier-a-tests-${TIER_TEST_RUN}-'
| extend Line = tostring(LogMessage)
| where Line has '${TIER_TEST_RUN}'
| order by TimeGenerated asc
| project Line"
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
  result="$(jq -ce --arg run "$TIER_TEST_RUN" '
    [.tables[]?.rows[]? | .[0] | select(type == "string") | fromjson? |
      select(type == "object" and .run == $run)]
  ' <<<"$response")" || return 1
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
  tier_query_logs
}

tier_remove_configuration() {
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$TIER_RELEASE_JSON" "$SITE_PARAMETERS" ||
    return 1
  cp_stack_up "$SITE_STACK" "$RG_SITE" infra/sites/cloud/main.bicep "$SITE_PARAMETERS" none
}

tier_on_exit() {
  local status=$?
  trap - EXIT
  if [ "$TIER_CONFIGURATION_UPDATE_STARTED" = true ]; then
    if ! tier_remove_configuration; then
      echo "The Tier A Flux configuration could not be removed."
      status=1
    fi
  fi
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}" "${TIER_QUERY_BODY:-}"
  TIER_QUERY_BODY=""
  exit "$status"
}

main() {
  [ "$#" -eq 1 ] || {
    echo "Usage: /azure tier-a-test <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 30 || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_NAME_PREFIX
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  SITE_PARAMETERS="$(mktemp)"
  trap tier_on_exit EXIT

  local state configured customer_id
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
  TIER_RELEASE_JSON="$(tier_read_release)" || {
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

  TIER_TEST_RUN="$(tier_new_run_id)"
  CP_EXTRA_NAMESPACE_VARIABLES="$(jq -cn \
    --arg test_run "$TIER_TEST_RUN" \
    --arg registry_data "$CP_REGISTRY_DATA_HOST" \
    '{"tier-a-tests":{"SITE_TEST_RUN":$test_run,"SITE_REGISTRY_DATA_HOST":$registry_data}}')"
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$TIER_RELEASE_JSON" "$SITE_PARAMETERS" ||
    return 1
  TIER_CONFIGURATION_UPDATE_STARTED=true
  cp_stack_up "$SITE_STACK" "$RG_SITE" infra/sites/cloud/main.bicep "$SITE_PARAMETERS" none ||
    return 1

  cp_wait "Tier A test Job" 900 tier_configuration_terminal || return 1
  cp_wait "Tier A result logs" "$(cp_remaining)" tier_logs_ready || return 1

  printf '%s' "$TIER_LOG_LINES" | cp_table "Check" "Outcome" "Code"
  jq -r '"Passed: \(.passed)  Failed: \(.failed)"' <<<"$TIER_SUMMARY"
  [ "$TIER_JOB_STATE" = passed ] &&
    jq -e '.failed == 0' <<<"$TIER_SUMMARY" >/dev/null
}

main "$@" 2>&1 | cp_sanitise
