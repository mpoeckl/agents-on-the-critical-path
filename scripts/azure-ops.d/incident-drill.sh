#!/usr/bin/env bash
# Usage: ./deploy.sh incident-drill <run>
# Runs the content-free incident drill on the Tier A cloud site.
set -euo pipefail
# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
# shellcheck disable=SC1091
source "$(dirname "${BASH_SOURCE[0]}")/_partner.sh"

SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID=""
SITE_STACK=""
TEMP_DIR=""
REMOTE_DIR=""
REMOTE_BOOTSTRAP=""
SITE_RELEASE_JSON=""
KEY_VAULT_ID=""
PARTITION=""
APPLICATION=""
PARTNER_GATEWAY=""
PARTNER_PRINCIPAL=""
STARTED_AT=""
CASE_ID=""
DECISION_ID=""
HOLD_ID=""
SWITCH_AGENTSTEP=""
SWITCH_R3=""
SWITCH_INTAKE=""
SWITCH_SUSPENDED=""
DRILL_RECORD_JSON=""
RELEASE_COUNT=0
RELEASE_RECORD_IDS_JSON='[]'
PREVIOUS_SWITCHES_JSON='{}'
PHASE_GATE_MEASURES_JSON='{}'
SWITCH_OFF_RECORD_ID=""
SWITCH_ON_RECORD_ID=""
HOLD_SET_RECORD_ID=""
HOLD_RELEASED_RECORD_ID=""
ROLE_ASSIGNMENT_IDS=()
SITE_CONFIGURATION_STARTED=false
TOKEN_KEYS_STARTED=false
COMMITTER_STARTED=false
DRILL_JOBS_STARTED=false
PARTNER_MAY_SUBMIT=false
CLOSE_REQUIRED=false
CLEANUP_MODE=false
CURRENT_STEP=""
CURRENT_STEP_STARTED=0
STEP_TABLE_PRINTED=false
FLOW_DEADLINE=0
NODE_TIMEOUT=1200
PHASE_ERROR=""
PHASE_GATE_PASSED=false
PHASE_HOLD_RESULT=""
PHASE_SWITCH_RESULT=""
PHASE_DECISION_RESULT=""
declare -A STEP_RECORDED=()

STEP_NAMES=(
  "Tier A checks"
  "test keys"
  "open test cases closed"
  "partner message submitted"
  "record: near miss with owner and severity"
  "contain: agent step off"
  "preserve: legal hold on the case"
  "preserve: release record kept"
  "assess duties"
  "correct"
  "reinstate: gate passed"
  "reinstate: agent step on"
  "open decision"
  "legal hold"
)

new_run_id() {
  printf 't%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

run_node_script() {
  local script="$1" response limit remaining
  limit="${NODE_TIMEOUT:-1200}"
  if [ "$CLEANUP_MODE" = false ] && (( FLOW_DEADLINE > 0 )); then
    remaining=$((FLOW_DEADLINE - SECONDS))
    (( remaining > 0 )) || return 1
    (( remaining < limit )) && limit=$remaining
  fi
  if declare -F cp_remaining >/dev/null; then
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 75
    (( remaining < limit )) && limit=$remaining
  fi
  REMOTE_BOOTSTRAP="$TEMP_DIR/run-command.sh"
  # Run Command runs a script without an interpreter line with /bin/sh, which refuses
  # `set -o pipefail`, so every script starts with the bash interpreter line.
  printf '#!/usr/bin/env bash\n%s\n' "$script" >"$REMOTE_BOOTSTRAP"
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$limit" cp_vm_run_command \
    "$RG_SITE" "$(site_node_name)" incident-drill "@$REMOTE_BOOTSTRAP")" || return $?
  jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out
  ' <<<"$response"
}

install_node_tools() {
  local path encoded script
  script="set -euo pipefail; install -d -m 700 $(printf '%q' "$REMOTE_DIR")"
  for path in incident_drill.sh tier_a_e2e.sh user_token_keys.sh sample_commit.sh partner_message.sh; do
    encoded="$(base64 -w0 "$SCRIPT_ROOT/scripts/tier-a/$path")"
    script+="; printf '%s' '$encoded' | base64 -d > $(printf '%q' "$REMOTE_DIR/$path")"
    script+="; chmod 700 $(printf '%q' "$REMOTE_DIR/$path")"
  done
  script+="; printf '{\"installed\":true}\\n'"
  run_node_script "$script" >/dev/null
}

run_node_tool() {
  local tool="$1"
  shift
  local arguments command
  printf -v arguments ' %q' "$@"
  command="set -euo pipefail; $REMOTE_DIR/$tool$arguments"
  run_node_script "$command"
}

read_release_version() {
  local output
  output="$(run_node_script \
    "set -euo pipefail; k3s kubectl -n release-check get configmap release-marker -o 'jsonpath={.data.version}'")" ||
    return 1
  cp_release_version_valid "$output" || return 1
  printf '%s\n' "$output"
}

check_cloud_images() {
  local version expected unit revision current cloud_name_prefix
  cloud_name_prefix="$(cp_name_prefix cloud-zone)" || {
    echo "Could not read the cloud-zone name prefix."
    return 1
  }
  version="$(read_release_version)" || {
    echo "The site's release marker is unavailable."
    return 1
  }
  expected="$(cp_release_images "$version")" || {
    echo "The site's release image manifest is unavailable."
    return 1
  }
  for unit in workflow-host exchange-relay notification-service partner-exchange; do
    revision="$(az containerapp show --name "${cloud_name_prefix}-$unit" --resource-group "$RG_CLOUD" \
      --query properties.latestRevisionName -o tsv --only-show-errors)" || return 1
    [[ -n "$revision" && "$revision" != None ]] || return 1
    current="$(az containerapp revision show --name "${cloud_name_prefix}-$unit" --resource-group "$RG_CLOUD" \
      --revision "$revision" -o json --only-show-errors)" || return 1
    jq -e --arg unit "$unit" --argjson expected "$expected" '
      [.properties.template.containers[]? | select(.name == $unit) | .image] as $images |
      ($images | length == 1) and $images[0] == $expected[$unit]
    ' <<<"$current" >/dev/null || {
      echo "Cloud-zone image references do not match the site's pinned release."
      return 1
    }
  done
}

preconditions() {
  local state configured platform_state site_contract bus_host principal
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The site stack must have succeeded before an incident drill."
    return 1
  }
  check_site_kill_switch || return 1
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied)" || return 1
  jq -e '. == true or . == "true"' <<<"$configured" >/dev/null || {
    echo "The site has no release configuration."
    return 1
  }
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" = succeeded ] || {
    echo "The cloud-zone stack must have succeeded."
    return 1
  }
  platform_state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$platform_state" = succeeded ] || {
    echo "The platform stack must have succeeded."
    return 1
  }
  site_load_stack_settings || return 1
  SITE_RELEASE_JSON="$(site_read_release)" || return 1
  PARTNER_GATEWAY="$(site_required_output cp-cloud "$RG_CLOUD" partnerGatewayHost)" || return 1
  KEY_VAULT_ID="$(site_required_output cp-platform "$RG_PLATFORM" keyVaultId)" || return 1
  bus_host="$(site_required_output cp-platform "$RG_PLATFORM" serviceBusHost)" || return 1
  site_contract="$(cp_stack_output "$SITE_STACK" "$RG_SITE" siteContract)" || return 1
  jq -e --arg host "$bus_host" '.exchangeNamespace == $host' <<<"$site_contract" >/dev/null || {
    echo "The site's exchange namespace does not match the platform Service Bus host."
    return 1
  }
  principal="$(site_bootstrap_principal "$SITE_STACK")" || {
    echo "The site's bootstrap identity could not be read."
    return 1
  }
  PARTNER_PRINCIPAL="$principal"
  cp_partner_directory || return 1
  PARTITION="${CP_PARTNER_PARTITIONS[0]}"
  APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"
  [[ "$PARTITION" =~ ^[A-Za-z0-9_-]{1,64}$ &&
    "$APPLICATION" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  check_cloud_images
}

remove_role_assignments() {
  local id failed=0
  local -a retained=()
  for id in "${ROLE_ASSIGNMENT_IDS[@]}"; do
    if ! az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1; then
      retained+=("$id")
      failed=$((failed + 1))
    fi
  done
  ROLE_ASSIGNMENT_IDS=("${retained[@]}")
  if [ "$failed" -gt 0 ]; then
    echo "Temporary partner secret access could not be removed."
    return 1
  fi
}

grant_partner_secret_access() {
  local secret assignment
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    assignment="$(CP_AZ_RETRY_NO_REPLAY=true az role assignment create \
      --description "cp-run=${CP_RUN_ID}/${RUN_ID}" --assignee-object-id "$PARTNER_PRINCIPAL" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --scope "${KEY_VAULT_ID}/secrets/${secret}" -o json --only-show-errors)" || return 1
    assignment="$(jq -er '.id | strings | select(length > 0)' <<<"$assignment")" || return 1
    ROLE_ASSIGNMENT_IDS+=("$assignment")
  done
}

remove_site_configuration() {
  local parameters status
  [ "$SITE_CONFIGURATION_STARTED" = true ] || return 0
  # The Tier A test applied the configuration in its own process; building the site parameters
  # here needs the platform values that site_prepare loads into this process.
  site_prepare "$CP_RUN_ID" || {
    echo "The site settings for removing the test configuration could not be prepared."
    return 1
  }
  parameters="$(mktemp)"
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$SITE_RELEASE_JSON" "$parameters" &&
    CP_STACK_NO_WAIT=true cp_stack_up "$SITE_STACK" "$RG_SITE" \
      infra/sites/cloud/main.bicep "$parameters" none
  status=$?
  rm -f "$parameters" "${SITE_CUSTOM_DATA:-}"
  if [ "$status" -eq 0 ]; then SITE_CONFIGURATION_STARTED=false; fi
  return "$status"
}

begin_step() {
  CURRENT_STEP="$1"
  CURRENT_STEP_STARTED=$SECONDS
}

record_step() {
  local name="$1" outcome="$2" elapsed="$3" minutes
  [ -z "${STEP_RECORDED[$name]:-}" ] || return 0
  minutes="$(awk -v seconds="$elapsed" 'BEGIN { printf "%.2f", seconds / 60 }')"
  printf '%s\t%s\t%sm\n' "$name" "$outcome" "$minutes" >>"$TEMP_DIR/steps.tsv"
  STEP_RECORDED["$name"]=true
  [ "$CURRENT_STEP" != "$name" ] || CURRENT_STEP=""
}

record_current_failure() {
  [ -n "$CURRENT_STEP" ] || return 0
  record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
}

print_step_table() {
  [ "$STEP_TABLE_PRINTED" = false ] || return 0
  STEP_TABLE_PRINTED=true
  local name row outcome duration
  for name in "${STEP_NAMES[@]}"; do
    row=""
    [ ! -f "$TEMP_DIR/steps.tsv" ] ||
      row="$(awk -F '\t' -v name="$name" '$1 == name { value = $0 } END { print value }' \
        "$TEMP_DIR/steps.tsv")"
    if [ -z "$row" ]; then
      case "$name" in
        "open decision"|"legal hold") continue ;;
        *) row="$name"$'\t'"not run"$'\t'"-" ;;
      esac
    fi
    IFS=$'\t' read -r name outcome duration <<<"$row"
    printf '%s\t%s\t%s\n' "$name" "$outcome" "$duration"
  done | cp_table "Step" "Outcome" "Duration (minutes)"
}

phase_start() {
  local phase="$1" response
  local -a settings
  settings=(
    "$STARTED_AT"
    hello-decision
    "$CASE_ID"
    "$DECISION_ID"
    "$HOLD_ID"
    "$SWITCH_AGENTSTEP"
    "$SWITCH_R3"
    "$SWITCH_INTAKE"
    "$SWITCH_SUSPENDED"
    sample
    DC2
  )
  case "$phase" in
    record) CLOSE_REQUIRED=true ;;
  esac
  DRILL_JOBS_STARTED=true
  response="$(run_node_tool incident_drill.sh start "$RUN_ID" "$phase" "${settings[@]}")" ||
    return 1
  jq -e --arg run "$RUN_ID" --arg phase "$phase" \
    '.action == "start" and .run == $run and .phase == $phase and .outcome == "started"' \
    <<<"$response" >/dev/null
}

phase_line() {
  local phase="$1" line="$2" step outcome code
  step="$(jq -r '.step // empty' <<<"$line")"
  outcome="$(jq -r '.outcome // empty' <<<"$line")"
  code="$(jq -r '.code // empty' <<<"$line")"
  if [ "$outcome" = failed ]; then
    PHASE_ERROR="${code:-phase-failed}"
    return 1
  fi
  case "$phase:$step" in
    record:record)
      CASE_ID="$(jq -r '.caseId // empty | strings' <<<"$line")"
      cp_generated_id_ok "$CASE_ID" || { echo "Invalid caseId." >&2; return 1; }
      DECISION_ID="$(jq -r '.decisionId // empty | strings' <<<"$line")"
      cp_generated_id_ok "$DECISION_ID" || { echo "Invalid decisionId." >&2; return 1; }
      jq -e '.versions | type == "object"' <<<"$line" >/dev/null || return 1
      DRILL_RECORD_JSON="$(jq -c 'del(.run,.phase,.step,.outcome)' <<<"$line")" || return 1
      ;;
    contain:switch-values)
      jq -e 'all([.agentStep,.r3,.intake,.suspended][]; type == "boolean")' \
        <<<"$line" >/dev/null || return 1
      SWITCH_AGENTSTEP="$(jq -er '.agentStep | tostring' <<<"$line")" || return 1
      SWITCH_R3="$(jq -er '.r3 | tostring' <<<"$line")" || return 1
      SWITCH_INTAKE="$(jq -er '.intake | tostring' <<<"$line")" || return 1
      SWITCH_SUSPENDED="$(jq -er '.suspended | tostring' <<<"$line")" || return 1
      PREVIOUS_SWITCHES_JSON="$(jq -c \
        '{agentStep:.agentStep,r3:.r3,intake:.intake,suspended:.suspended}' <<<"$line")" ||
        return 1
      ;;
    contain:contain)
      SWITCH_OFF_RECORD_ID="$(jq -er '.recordId | strings' <<<"$line")" || return 1
      ;;
    preserve:hold)
      HOLD_ID="$(jq -r '.holdId // empty | strings' <<<"$line")"
      cp_generated_id_ok "$HOLD_ID" || { echo "Invalid holdId." >&2; return 1; }
      CASE_ID="$(jq -r '.caseId // empty | strings' <<<"$line")"
      cp_generated_id_ok "$CASE_ID" || { echo "Invalid caseId." >&2; return 1; }
      PHASE_HOLD_RESULT="$(jq -er '.result' <<<"$line")" || return 1
      [ "$PHASE_HOLD_RESULT" = set ] || {
        PHASE_ERROR="hold-response-invalid"
        return 1
      }
      ;;
    preserve:preserve)
      jq -e '.legalHoldRecord == true' <<<"$line" >/dev/null || {
        PHASE_ERROR=legal-hold-record-missing
        return 1
      }
      PHASE_HOLD_RESULT="set"
      HOLD_SET_RECORD_ID="$(jq -er '.legalHoldRecordId | strings' <<<"$line")" || return 1
      RELEASE_COUNT="$(jq -er '.releaseRecordCount' <<<"$line")" || return 1
      RELEASE_RECORD_IDS_JSON="$(jq -ce '.releaseRecordIds | select(type == "array" and all(.[]; type == "string"))' <<<"$line")" || return 1
      ;;
    reinstate:gate)
      PHASE_GATE_PASSED="$(jq -er '.passed | tostring' <<<"$line")" || return 1
      PHASE_GATE_MEASURES_JSON="$(jq -ce '.measures | objects' <<<"$line")" || return 1
      ;;
    reinstate:reinstate)
      SWITCH_ON_RECORD_ID="$(jq -er '.recordId | strings' <<<"$line")" || return 1
      ;;
    close:hold)
      PHASE_HOLD_RESULT="$(jq -er '.result' <<<"$line")" || return 1
      HOLD_RELEASED_RECORD_ID="$(jq -er 'if .recordId == null then "" else .recordId | strings end' <<<"$line")" || return 1
      ;;
    close:switches)
      PHASE_SWITCH_RESULT="$(jq -er '.result' <<<"$line")" || return 1
      ;;
    close:decision)
      PHASE_DECISION_RESULT="$(jq -er '.result' <<<"$line")" || return 1
      ;;
  esac
  return 0
}

phase_wait() {
  local phase="$1" duration="$2" deadline status state phase_done line
  deadline=$((SECONDS + duration))
  if [ "$CLEANUP_MODE" = false ] && (( FLOW_DEADLINE > 0 && deadline > FLOW_DEADLINE )); then
    deadline=$FLOW_DEADLINE
  fi
  PHASE_ERROR=""
  while (( SECONDS < deadline )); do
    status="$(run_node_tool incident_drill.sh status "$RUN_ID" "$phase")" || {
      PHASE_ERROR="status-unavailable"
      return 1
    }
    jq -e --arg run "$RUN_ID" --arg phase "$phase" \
      '.action == "status" and .run == $run and .phase == $phase and
       (.state | IN("missing","pending","running","succeeded","failed")) and
       (.lines | type == "array")' <<<"$status" >/dev/null || return 1
    mapfile -t lines < <(jq -c '.lines[]' <<<"$status")
    phase_done=false
    local line_failed=false
    for line in "${lines[@]}"; do
      if [ "$(jq -r '.step' <<<"$line")" = phase ] &&
        [ "$(jq -r '.outcome' <<<"$line")" = passed ]; then
        phase_done=true
      fi
      phase_line "$phase" "$line" || line_failed=true
    done
    [ "$line_failed" = false ] || return 1
    state="$(jq -r '.state' <<<"$status")"
    [ "$state" != failed ] || return 1
    if [ "$state" = succeeded ] && [ "$phase_done" = true ]; then return 0; fi
    local remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    cp_sleep "$((remaining < 10 ? remaining : 10))"
  done
  PHASE_ERROR=timeout
  return 1
}

run_phase() {
  local phase="$1" duration="$2"
  if ! phase_start "$phase"; then
    PHASE_ERROR=job-start-failed
    echo "Incident drill phase failed: $PHASE_ERROR"
    return 1
  fi
  if ! phase_wait "$phase" "$duration"; then
    echo "Incident drill phase failed: ${PHASE_ERROR:-phase-failed}"
    return 1
  fi
}

partner_submission() {
  local body response status start message_id
  body="$(jq -cn --arg reference "sample-record:R-17" \
    '{type:"sample-report",references:[$reference],text:"Please update the sample record."}' |
    base64 -w0)" || return 1
  start=$SECONDS
  while (( SECONDS - start < 600 )); do
    CLOSE_REQUIRED=true
    PARTNER_MAY_SUBMIT=true
    response="$(run_node_tool partner_message.sh "${KEY_VAULT_ID##*/}" "$PARTNER_GATEWAY" \
      "$PARTITION" "$APPLICATION" "$CP_PARTNER_TOKEN_ISSUER" \
      "$CP_PARTNER_TOKEN_AUDIENCE" "$body")" || response='{}'
    status="$(jq -r '.httpStatus // 0' <<<"$response" 2>/dev/null || printf '0')"
    if [ "$status" = 202 ]; then
      message_id="$(jq -r '.messageId // empty | strings' <<<"$response")"
      cp_generated_id_ok "$message_id" || { echo "Invalid messageId." >&2; return 1; }
      jq -e '.status | type == "string"' <<<"$response" >/dev/null || return 1
      return 0
    fi
    cp_sleep 15
  done
  return 1
}

cleanup_close() {
  local started=$SECONDS
  NODE_TIMEOUT=900
  PHASE_DECISION_RESULT=""
  PHASE_HOLD_RESULT=""
  PHASE_SWITCH_RESULT=""
  run_phase close 600
  local close_status=$?
  case "$PHASE_DECISION_RESULT" in
    rejected|terminal|none)
      record_step "open decision" removed "$((SECONDS - started))"
      ;;
    *)
      if [ -n "$DECISION_ID" ] || [ -n "$CASE_ID" ] || [ "$PARTNER_MAY_SUBMIT" = true ]; then
        record_step "open decision" "not removed" "$((SECONDS - started))"
        close_status=1
      fi
      ;;
  esac
  case "$PHASE_HOLD_RESULT" in
    released|none)
      record_step "legal hold" released "$((SECONDS - started))"
      ;;
    *)
      record_step "legal hold" "not released" "$((SECONDS - started))"
      close_status=1
      ;;
  esac
  case "$PHASE_SWITCH_RESULT" in
    restored|unchanged) ;;
    *) close_status=1 ;;
  esac
  [ "$close_status" -eq 0 ]
}

cleanup() {
  local status=$?
  trap - EXIT HUP INT TERM
  set +e
  CLEANUP_MODE=true
  record_current_failure
  if [ "$CLOSE_REQUIRED" = true ] && [ -n "$REMOTE_DIR" ]; then
    cleanup_close || status=1
  fi
  remove_role_assignments || status=1
  if [ -n "$REMOTE_DIR" ]; then
    [ "$DRILL_JOBS_STARTED" != true ] ||
      run_node_tool incident_drill.sh remove "$RUN_ID" >/dev/null 2>&1 || status=1
    [ "$COMMITTER_STARTED" != true ] ||
      run_node_tool sample_commit.sh remove "$RUN_ID" >/dev/null 2>&1 || status=1
    [ "$TOKEN_KEYS_STARTED" != true ] ||
      run_node_tool user_token_keys.sh remove >/dev/null 2>&1 || status=1
    run_node_script "rm -rf -- '$REMOTE_DIR'; printf '{\"removed\":true}\\n'" \
      >/dev/null 2>&1 || status=1
  fi
  remove_site_configuration || status=1
  if [ -n "$DRILL_RECORD_JSON" ]; then
    echo "Drill record:"
    jq --arg switchOff "$SWITCH_OFF_RECORD_ID" \
      --arg switchOn "$SWITCH_ON_RECORD_ID" \
      --arg holdSet "$HOLD_SET_RECORD_ID" \
      --arg holdReleased "$HOLD_RELEASED_RECORD_ID" \
      --arg holdId "$HOLD_ID" \
      --argjson releaseRecords "$RELEASE_RECORD_IDS_JSON" \
      --argjson releaseCount "$RELEASE_COUNT" \
      --argjson previousSwitches "$PREVIOUS_SWITCHES_JSON" \
      --argjson gatePassed "$PHASE_GATE_PASSED" \
      --argjson gateMeasures "$PHASE_GATE_MEASURES_JSON" '
      . + {
        holdId: (if $holdId == "" then null else $holdId end),
        previousSwitches: (if ($previousSwitches | length) == 4 then $previousSwitches else null end),
        gate: {passed: $gatePassed, measures: $gateMeasures},
        switchOffRecordId: (if $switchOff == "" then null else $switchOff end),
        switchOnRecordId: (if $switchOn == "" then null else $switchOn end),
        legalHoldSetRecordId: (if $holdSet == "" then null else $holdSet end),
        legalHoldReleasedRecordId: (if $holdReleased == "" then null else $holdReleased end),
        releaseRecordIds: $releaseRecords,
        releaseRecordCount: $releaseCount
      }' <<<"$DRILL_RECORD_JSON"
  fi
  print_step_table
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  [ -z "$TEMP_DIR" ] || rm -rf -- "$TEMP_DIR"
  exit "$status"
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
    echo "Usage: ./deploy.sh incident-drill <run>"
    return 1
  fi
  cp_init || return 1
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  cp_deadline 100 || return 1
  FLOW_DEADLINE=$((SECONDS + $(cp_remaining) - 600))
  CP_RUN_ID="$1"
  SITE_STACK="cp-site-$1"
  export CP_RUN_ID
  TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TEMP_DIR"
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  preconditions || return 1

  RUN_ID="$(new_run_id)"
  REMOTE_DIR="/var/tmp/tier-a-incident-drill-${RUN_ID}"
  SITE_CONFIGURATION_STARTED=true
  begin_step "Tier A checks"
  TIER_A_TEST_KEEP_CONFIGURATION=true TIER_A_TEST_RUN="$RUN_ID" \
    bash "$SCRIPT_ROOT/scripts/azure-ops.d/tier-a-test.sh" "$1"
  record_step "Tier A checks" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "test keys"
  install_node_tools
  TOKEN_KEYS_STARTED=true
  COMMITTER_STARTED=true
  local node_result
  node_result="$(run_node_tool user_token_keys.sh create)" || return 1
  site_node_result_ok "$node_result" '.keys == "created" and .ready == true' || return 1
  node_result="$(run_node_tool sample_commit.sh login "$RUN_ID")" || return 1
  site_node_result_ok "$node_result" '.action == "login" and .job == "complete"' || return 1
  node_result="$(run_node_tool sample_commit.sh prepare "$RUN_ID")" || return 1
  site_node_result_ok "$node_result" '.action == "prepare" and .job == "complete" and
    (.result.outcome == "prepared" or .result.outcome == "unchanged")' || return 1
  record_step "test keys" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "open test cases closed"
  node_result="$(run_node_tool tier_a_e2e.sh close "$RUN_ID")" || node_result=''
  site_node_result_ok "$node_result" \
    '.step == "cleanup" and .outcome == "passed" and
    (.closedCases | type == "number" and floor == . and . >= 0)' || return 1
  record_step "open test cases closed" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  STARTED_AT="$(run_node_script "date -u +%Y-%m-%dT%H:%M:%SZ")" || return 1
  [[ "$STARTED_AT" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]] ||
    return 1
  begin_step "partner message submitted"
  grant_partner_secret_access || return 1
  if ! partner_submission; then
    remove_role_assignments || true
    record_step "partner message submitted" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  fi
  remove_role_assignments || return 1
  record_step "partner message submitted" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "record: near miss with owner and severity"
  run_phase record 1800 || {
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  }
  record_step "record: near miss with owner and severity" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "contain: agent step off"
  run_phase contain 300 || {
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  }
  record_step "contain: agent step off" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "preserve: legal hold on the case"
  run_phase preserve 300 || {
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  }
  record_step "preserve: legal hold on the case" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  record_step "preserve: release record kept" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  record_step "assess duties" tabletop 0
  record_step "correct" tabletop 0

  begin_step "reinstate: gate passed"
  run_phase reinstate 300 || {
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  }
  [ "$PHASE_GATE_PASSED" = true ] || return 1
  record_step "reinstate: gate passed" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  record_step "reinstate: agent step on" passed "$((SECONDS - CURRENT_STEP_STARTED))"
}

exec > >(cp_sanitise | sed -u -E 's/r[0-9a-f]{6}/<run>/g') 2>&1
main "$@"
