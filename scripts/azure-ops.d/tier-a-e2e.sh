#!/usr/bin/env bash
# Usage: ./deploy.sh tier-a-e2e <run>
# Runs the hello-world partner message through approval, commit, read-back and ledger verification.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_partner.sh"

RUN_ID=""
TEMP_DIR=""
REMOTE_DIR=""
REMOTE_BOOTSTRAP=""
SITE_RELEASE_JSON=""
SITE_CONFIGURATION_STARTED=false
E2E_JOB_STARTED=false
COMMITTER_STARTED=false
TOKEN_KEYS_STARTED=false
ROLE_ASSIGNMENT_IDS=()
CURRENT_STEP=""
CURRENT_STEP_STARTED=0
STEP_TABLE_PRINTED=false

new_run_id() {
  printf 't%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

# Runs a script on the site node through Run Command and prints its standard output. A failure
# prints only the Azure error code or the shape of the response, never the script's output.
# Run Command runs a script without an interpreter line with /bin/sh, which refuses
# `set -o pipefail`, so every script starts with the bash interpreter line.
run_node_script() {
  local script="$1" response limit="${NODE_TIMEOUT:-1200}" remaining
  if declare -F cp_remaining >/dev/null; then
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 75
    (( remaining < limit )) && limit="$remaining"
  fi
  REMOTE_BOOTSTRAP="$TEMP_DIR/run-command.sh"
  printf '#!/usr/bin/env bash\n%s\n' "$script" >"$REMOTE_BOOTSTRAP"
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$limit" cp_vm_run_command \
    "$RG_SITE" "$(site_node_name)" tier-a-e2e "@$REMOTE_BOOTSTRAP")" || return $?
  jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out
  ' <<<"$response" || {
    printf 'Run Command on the site node returned an unexpected response (%s).\n' \
      "$(jq -r '[((.value // []) | length | tostring), ((.value // [])[0].code // "no code")]
        | join(", ")' <<<"$response" 2>/dev/null || printf 'unreadable')" >&2
    return 1
  }
}

install_node_tools() {
  local path delimiter
  delimiter="CP_$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
  {
    printf 'set -euo pipefail\nmkdir -p %q\nchmod 700 %q\n' "$REMOTE_DIR" "$REMOTE_DIR"
    for path in \
      "$SCRIPT_ROOT/scripts/tier-a/user_token_keys.sh" \
      "$SCRIPT_ROOT/scripts/tier-a/sample_commit.sh" \
      "$SCRIPT_ROOT/scripts/tier-a/tier_a_e2e.sh" \
      "$SCRIPT_ROOT/scripts/tier-a/ledger_verification.sh" \
      "$SCRIPT_ROOT/scripts/tier-a/partner_message.sh"; do
      printf 'cat >%q <<'\''%s'\''\n' "$REMOTE_DIR/$(basename "$path")" "$delimiter"
      cat "$path"
      printf '%s\n' "$delimiter"
      printf 'chmod 700 %q\n' "$REMOTE_DIR/$(basename "$path")"
    done
    printf 'printf '\''{"installed":true}\\n'\''\n'
  } >"$TEMP_DIR/install-node-tools.sh"
  run_node_script "$(cat "$TEMP_DIR/install-node-tools.sh")" >/dev/null
}

run_node_tool() {
  local tool="$1"
  shift
  local arguments command
  printf -v arguments ' %q' "$@"
  command="set -euo pipefail; $REMOTE_DIR/$tool$arguments"
  run_node_script "$command"
}

# Reads the version of the site's release marker. The node script prints the version or a
# fixed error code, never a Kubernetes message.
read_release_version() {
  local output
  output="$(run_node_script "$(cat <<'NODE'
set -uo pipefail
if marker="$(k3s kubectl -n release-check get configmap release-marker \
  -o 'jsonpath={.data.version}' 2>&1)"; then
  if [ -n "$marker" ]; then printf '%s\n' "$marker"; else printf 'error:empty\n'; fi
else
  case "$marker" in
    *"command not found"*) printf 'error:k3s-missing\n' ;;
    *NotFound*|*"not found"*) printf 'error:not-found\n' ;;
    *Forbidden*) printf 'error:forbidden\n' ;;
    *refused*) printf 'error:connection-refused\n' ;;
    *) printf 'error:other\n' ;;
  esac
fi
NODE
)")" || return 1
  output="$(printf '%s' "$output" | tr -d '[:space:]')"
  if [[ "$output" =~ ^error:([a-z0-9-]+)$ ]]; then
    printf 'Reading the release marker on the site node failed (%s).\n' "${BASH_REMATCH[1]}" >&2
    return 1
  fi
  cp_release_version_valid "$output" || {
    printf 'The release marker has an unexpected value (%s characters).\n' "${#output}" >&2
    return 1
  }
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
    printf 'Failed to remove %s temporary role assignment(s).\n' "$failed" >&2
    return 1
  fi
}

grant_partner_secret_access() {
  local principal="$1" key_vault_id="$2" secret assignment
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    assignment="$(CP_AZ_RETRY_NO_REPLAY=true az role assignment create \
      --description "cp-run=${CP_RUN_ID}/${RUN_ID}" --assignee-object-id "$principal" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --scope "${key_vault_id}/secrets/${secret}" -o json --only-show-errors)" || return 1
    assignment="$(jq -er '.id | strings | select(length > 0)' <<<"$assignment")" || return 1
    ROLE_ASSIGNMENT_IDS+=("$assignment")
  done
}

remove_site_configuration() {
  local parameters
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
  local status=$?
  rm -f "$parameters" "${SITE_CUSTOM_DATA:-}"
  if [ "$status" -eq 0 ]; then SITE_CONFIGURATION_STARTED=false; fi
  return "$status"
}

cleanup() {
  local status=$?
  trap - EXIT HUP INT TERM
  set +e
  if [ -n "$CURRENT_STEP" ] && [ -n "$TEMP_DIR" ]; then
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
  fi
  remove_role_assignments || status=1
  if [ -n "$REMOTE_DIR" ]; then
    [ "$E2E_JOB_STARTED" != true ] ||
      run_node_tool tier_a_e2e.sh remove "$RUN_ID" >/dev/null 2>&1
    [ "$COMMITTER_STARTED" != true ] ||
      run_node_tool sample_commit.sh remove "$RUN_ID" >/dev/null 2>&1
    [ "$TOKEN_KEYS_STARTED" != true ] ||
      run_node_tool user_token_keys.sh remove >/dev/null 2>&1
    run_node_script "rm -rf -- '$REMOTE_DIR'; printf '{\"removed\":true}\\n'" \
      >/dev/null 2>&1 || status=1
  fi
  remove_site_configuration || status=1
  print_step_table
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  [ -z "$TEMP_DIR" ] || rm -rf -- "$TEMP_DIR"
  exit "$status"
}

begin_step() {
  CURRENT_STEP="$1"
  CURRENT_STEP_STARTED=$SECONDS
}

record_step() {
  local name="$1" outcome="$2" elapsed="$3" minutes
  minutes="$(awk -v seconds="$elapsed" 'BEGIN { printf "%.2f", seconds / 60 }')"
  printf '%s\t%s\t%sm\n' "$name" "$outcome" "$minutes" >>"$TEMP_DIR/steps.tsv"
  if [ "$CURRENT_STEP" = "$name" ]; then CURRENT_STEP=""; fi
}

print_step_table() {
  [ "$STEP_TABLE_PRINTED" = false ] || return 0
  STEP_TABLE_PRINTED=true
  local rows=""
  [ ! -f "$TEMP_DIR/steps.tsv" ] || rows="$(cat "$TEMP_DIR/steps.tsv")"
  printf '%s' "$rows" |
    cp_table "Step" "Outcome" "Duration (minutes)"
}

partner_submission() {
  local vault_name gateway body response status start message_id
  vault_name="${KEY_VAULT_ID##*/}"
  begin_step "partner message submitted"
  gateway="$(cp_stack_output cp-cloud "$RG_CLOUD" partnerGatewayHost | jq -er 'strings')" || return 1
  body="$(jq -cn --arg reference "$RECORD_ID" \
    '{type:"sample-report",references:[$reference],text:"Please update the sample record."}' |
    base64 -w0)"
  start=$SECONDS
  while (( SECONDS - start < 600 )); do
    response="$(run_node_tool partner_message.sh "$vault_name" "$gateway" "$PARTITION" \
      "$APPLICATION" "$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE" "$body")" || response='{}'
    status="$(jq -r '.httpStatus // 0' <<<"$response" 2>/dev/null || printf '0')"
    if [ "$status" = 202 ]; then
      message_id="$(jq -r '.messageId // empty | strings' <<<"$response")"
      cp_generated_id_ok "$message_id" || { echo "Invalid messageId." >&2; return 1; }
      jq -e '.status | type == "string"' <<<"$response" >/dev/null || return 1
      record_step "partner message submitted" passed "$((SECONDS - CURRENT_STEP_STARTED))"
      return 0
    fi
    cp_sleep 15
  done
  record_step "partner message submitted" failed "$((SECONDS - CURRENT_STEP_STARTED))"
  return 1
}

run_flow() {
  local started_at loop_start step outcome line decision_id="" handoff_id=""
  local proposal_seen=false notification_seen=false handoff_seen=false closed_seen=false ledger_started=false
  local approved_seen=false proposal_started notification_started handoff_started closure_started ledger_started_at
  started_at="$FLOW_STARTED_AT"
  proposal_started=$SECONDS
  begin_step "proposal on site"
  E2E_JOB_STARTED=true
  site_node_result_ok "$(run_node_tool tier_a_e2e.sh start "$RUN_ID" "$started_at" "$RECORD_ID")" \
    '.action == "start" and .outcome == "started"' ||
    return 1
  loop_start=$SECONDS
  while (( SECONDS - loop_start < 4800 )); do
    local logs
    logs="$(run_node_tool tier_a_e2e.sh status "$RUN_ID")" || return 1
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      step="$(jq -r '.step // empty' <<<"$line")"
      outcome="$(jq -r '.outcome // empty' <<<"$line")"
      [ -n "$step" ] || continue
      if [ "$outcome" = failed ]; then
        cp_failed_step_message "$line"
        record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
        return 1
      fi
      case "$step" in
        proposal)
          if [ "$proposal_seen" = false ]; then
            proposal_seen=true
            decision_id="$(jq -r '.decisionId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$decision_id" || { echo "Invalid decisionId." >&2; return 1; }
            record_step "proposal on site" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            notification_started=$SECONDS
            begin_step "notification sent from site"
          fi
          ;;
        notification-sent)
          if [ "$notification_seen" = false ]; then
            [ "$proposal_seen" = true ] || return 1
            local correlation_id message_id
            correlation_id="$(jq -r '.correlationId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$correlation_id" || { echo "Invalid correlationId." >&2; return 1; }
            message_id="$(jq -r '.messageId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$message_id" || { echo "Invalid messageId." >&2; return 1; }
            notification_seen=true
            record_step "notification sent from site" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "notification received in cloud"
            if ! cp_notification_received "$correlation_id" "$message_id"; then
              record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
              return 1
            fi
            record_step "notification received in cloud" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "approved"
          fi
          ;;
        approved)
          [ "$notification_seen" = true ] || return 1
          if [ "$approved_seen" = false ]; then
            approved_seen=true
            handoff_started=$SECONDS
            record_step "approved" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "handed off"
          fi
          if [ -z "$decision_id" ]; then
            decision_id="$(jq -r '.decisionId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$decision_id" || { echo "Invalid decisionId." >&2; return 1; }
          fi
          ;;
        handed-off)
          if [ "$handoff_seen" = false ]; then
            handoff_seen=true
            decision_id="$(jq -r '.decisionId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$decision_id" || { echo "Invalid decisionId." >&2; return 1; }
            handoff_id="$(jq -r '.handoffId // empty | strings' <<<"$line")"
            cp_generated_id_ok "$handoff_id" || { echo "Invalid handoffId." >&2; return 1; }
            record_step "handed off" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "committed"
            closure_started=$SECONDS
            local commit_started=$SECONDS
            site_node_result_ok \
              "$(run_node_tool sample_commit.sh commit "$RUN_ID" "$decision_id" "$handoff_id")" \
              '.action == "commit" and .job == "complete" and .result.outcome == "committed"' ||
              return 1
            record_step "committed" passed "$((SECONDS - commit_started))"
            begin_step "closed and reconciled"
          fi
          ;;
        closed)
          if [ "$closed_seen" = false ]; then
            closed_seen=true
            record_step "closed and reconciled" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "ledger verification run"
            ledger_started_at=$SECONDS
            local ledger_result
            NODE_TIMEOUT=900
            ledger_result="$(run_node_tool ledger_verification.sh "$RUN_ID" 2>/dev/null)" ||
              ledger_result='{}'
            if [ "$(jq -r '.job // empty' <<<"$ledger_result")" = busy ]; then
              NODE_TIMEOUT=$((900 - (SECONDS - ledger_started_at)))
              (( NODE_TIMEOUT > 0 )) || return 1
              ledger_result="$(run_node_tool ledger_verification.sh "$RUN_ID")" || return 1
            fi
            NODE_TIMEOUT=1200
            jq -e '.job == "complete" and .result.passed == true' \
              <<<"$ledger_result" >/dev/null || return 1
            ledger_started=true
            record_step "ledger verification run" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "latest verification read"
          fi
          ;;
        ledger)
          if [ "$ledger_started" = true ]; then
            record_step "latest verification read" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            return 0
          fi
          ;;
        summary)
          jq -e '.passed >= 1 and .failed == 0' <<<"$line" >/dev/null || return 1
          ;;
      esac
    done <<<"$logs"
    if [ "$proposal_seen" = false ] && (( SECONDS - proposal_started >= 1800 )); then
      record_step "proposal on site" failed "$((SECONDS - proposal_started))"
      return 1
    fi
    if [ "$proposal_seen" = true ] && [ "$notification_seen" = false ] &&
      (( SECONDS - notification_started >= 360 )); then
      record_step "notification sent from site" failed "$((SECONDS - notification_started))"
      return 1
    fi
    if [ "$approved_seen" = true ] && [ "$handoff_seen" = false ] &&
      (( SECONDS - handoff_started >= 300 )); then
      record_step "handed off" failed "$((SECONDS - handoff_started))"
      return 1
    fi
    if [ "$handoff_seen" = true ] && [ "$closed_seen" = false ] &&
      (( SECONDS - closure_started >= 1200 )); then
      record_step "closed and reconciled" failed "$((SECONDS - closure_started))"
      return 1
    fi
    if [ "$closed_seen" = true ] && [ "$ledger_started" = false ] &&
      (( SECONDS - ledger_started_at >= 900 )); then
      record_step "ledger verification run" failed "$((SECONDS - ledger_started_at))"
      return 1
    fi
    cp_sleep 10
  done
  record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
  return 1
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
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-a-e2e <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TEMP_DIR"
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  cp_init || return 1
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  cp_deadline 110 || return 1
  CP_RUN_ID="$1"
  export CP_RUN_ID
  check_site_kill_switch || return 1

  local state configured principal cloud_state
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The site stack must have succeeded before a Tier A end-to-end run."
    return 1
  }
  check_site_kill_switch || return 1
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied)" || return 1
  [ "$(jq -er 'if . == true or . == "true" then "true" else "false" end' <<<"$configured")" = true ] || {
    echo "The site has no release configuration."
    return 1
  }
  cloud_state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$cloud_state" = succeeded ] || {
    echo "The cloud-zone stack must have succeeded."
    return 1
  }
  site_load_stack_settings || return 1
  SITE_RELEASE_JSON="$(site_read_release)" || return 1
  check_cloud_images || return 1

  RUN_ID="$(new_run_id)"
  REMOTE_DIR="/var/tmp/tier-a-e2e-${RUN_ID}"
  RECORD_ID=sample-record:R-17
  KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId | jq -er 'strings')" || {
    echo "The platform Key Vault ID could not be read."
    return 1
  }
  principal="$(site_bootstrap_principal "$SITE_STACK")" || {
    echo "The site's bootstrap identity could not be read."
    return 1
  }
  cp_partner_directory || {
    echo "The partner test directory could not be read."
    return 1
  }
  PARTITION="${CP_PARTNER_PARTITIONS[0]}"
  APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"
  [[ -n "$PARTITION" && "$APPLICATION" =~ ^[0-9a-fA-F-]{36}$ ]] || {
    echo "The partner test directory has no valid partition and application."
    return 1
  }
  export PARTITION APPLICATION KEY_VAULT_ID

  SITE_CONFIGURATION_STARTED=true
  begin_step "Tier A checks"
  local smoke_started=$SECONDS
  TIER_A_TEST_KEEP_CONFIGURATION=true TIER_A_TEST_RUN="$RUN_ID" \
    bash "$SCRIPT_ROOT/scripts/azure-ops.d/tier-a-test.sh" "$1"
  record_step "Tier A checks" passed "$((SECONDS - smoke_started))"

  begin_step "test keys"
  install_node_tools
  TOKEN_KEYS_STARTED=true
  COMMITTER_STARTED=true
  local node_result
  node_result="$(run_node_tool user_token_keys.sh create)" || return 1
  site_node_result_ok "$node_result" '.keys == "created" and .ready == true' || return 1
  record_step "test keys" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  begin_step "committer login"
  local committer_started=$SECONDS
  node_result="$(run_node_tool sample_commit.sh login "$RUN_ID")" || return 1
  site_node_result_ok "$node_result" '.action == "login" and .job == "complete"' || return 1
  record_step "committer login" passed "$((SECONDS - committer_started))"
  begin_step "sample record prepared"
  node_result="$(run_node_tool sample_commit.sh prepare "$RUN_ID")" || return 1
  site_node_result_ok "$node_result" '.action == "prepare" and .job == "complete" and
    (.result.outcome == "prepared" or .result.outcome == "unchanged")' || return 1
  record_step "sample record prepared" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "open test cases closed"
  node_result="$(run_node_tool tier_a_e2e.sh close "$RUN_ID")" || node_result=''
  site_node_result_ok "$node_result" \
    '.step == "cleanup" and .outcome == "passed" and
    (.closedCases | type == "number" and . >= 0)' || return 1
  record_step "open test cases closed" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  FLOW_STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  grant_partner_secret_access "$principal" "$KEY_VAULT_ID"
  RECORD_ID=sample-record:R-17
  if ! partner_submission; then
    remove_role_assignments || true
    return 1
  fi
  remove_role_assignments || return 1

  run_flow || return 1
  remove_site_configuration
}

SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RECORD_ID="sample-record:R-17"
PARTITION=""
APPLICATION=""
KEY_VAULT_ID=""
main "$@" 2>&1 | cp_sanitise
