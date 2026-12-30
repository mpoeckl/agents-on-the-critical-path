#!/usr/bin/env bash
# shellcheck source=scripts/azure-ops.d/_tier_b_site.sh
# shellcheck source=scripts/azure-ops.d/_partner.sh
# Usage: ./deploy.sh tier-b-e2e <run>
# Runs the hello-world partner message through approval, commit and ledger verification on Tier B.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_partner.sh"

RUN_ID=""
TEMP_DIR=""
BUILD_MACHINE_NAME=""
BUILD_IDENTITY=""
BUILD_MACHINE_STARTED=false
TIER_B_SITE_CONFIGURATION_STARTED=false
TOKEN_KEYS_STARTED=false
COMMITTER_STARTED=false
E2E_JOB_STARTED=false
TIER_B_SITE_PROXY_PID=""
ROLE_ASSIGNMENT_IDS=()
CURRENT_STEP=""
CURRENT_STEP_STARTED=0
STEP_TABLE_PRINTED=false
RECORD_ID="sample-record:R-17"
PARTITION=""
APPLICATION=""
KEY_VAULT_ID=""
GATEWAY=""
TIER_TEST_CONFIGURATION_STATE=""
TIER_TEST_CONFIGURATION_REASON=""
INGRESS_RUN_COMMAND_URL=""

new_run_id() {
  printf 't%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

begin_step() {
  tier_b_site_renew_proxy "$TEMP_DIR/kubeconfig" "$TEMP_DIR/proxy.log" || {
    echo "The Tier B cluster-connect proxy is unavailable."
    return 1
  }
  CURRENT_STEP="$1"
  CURRENT_STEP_STARTED=$SECONDS
}

record_step() {
  local name="$1" outcome="$2" elapsed="$3" minutes
  minutes="$(awk -v seconds="$elapsed" 'BEGIN { printf "%.2f", seconds / 60 }')"
  printf '%s\t%s\t%sm\n' "$name" "$outcome" "$minutes" >>"$TEMP_DIR/steps.tsv"
  [ "$CURRENT_STEP" != "$name" ] || CURRENT_STEP=""
}

print_step_table() {
  [ "$STEP_TABLE_PRINTED" = false ] || return 0
  STEP_TABLE_PRINTED=true
  local rows=""
  [ ! -f "$TEMP_DIR/steps.tsv" ] || rows="$(cat "$TEMP_DIR/steps.tsv")"
  printf '%s' "$rows" | cp_table "Step" "Outcome" "Duration (minutes)"
}

run_tool() {
  local tool="$1"
  shift
  CP_KUBECTL="${CP_KUBECTL:-kubectl}" CP_KUBECONFIG="$TEMP_DIR/kubeconfig" \
    CP_WORK_DIR="$TEMP_DIR/work" bash "$SCRIPT_ROOT/scripts/tier-a/$tool" "$@"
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
  local secret assignment
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    assignment="$(az role assignment create --assignee-object-id "$BUILD_IDENTITY" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --description "Tier B e2e run ${CP_RUN_ID}" \
      --scope "${KEY_VAULT_ID}/secrets/${secret}" -o json --only-show-errors)" || return 1
    assignment="$(jq -er '.id | strings | select(length > 0)' <<<"$assignment")" || return 1
    ROLE_ASSIGNMENT_IDS+=("$assignment")
  done
}

tier_b_e2e_remove_stale_run_commands() {
  local subscription api name url response
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  api="$(tier_b_site_bom_version 'Azure Arc Run Command API')" || return 1
  for name in "ingress-probe-${CP_RUN_ID}" "sql-config-${CP_RUN_ID}"; do
    url="https://management.azure.com/subscriptions/${subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.HybridCompute/machines/sql-tb${CP_RUN_ID#r}/runCommands/${name}?api-version=${api}"
    if ! response="$(az rest --method delete --url "$url" --only-show-errors \
      --output none 2>&1)"; then
      cp_is_not_found "$response" || {
        printf 'Could not remove stale run command %s.\n' "$name"
        return 1
      }
    fi
  done
}

tier_b_e2e_remove_stale_secret_assignments() {
  local secret scope assignments item description id
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    scope="${KEY_VAULT_ID}/secrets/${secret}"
    assignments="$(az role assignment list --scope "$scope" --assignee-object-id "$BUILD_IDENTITY" \
      --fill-principal-name false -o json \
      --only-show-errors 2>/dev/null)" || {
      echo "Could not list stale Key Vault role assignments."
      return 1
    }
    jq -e 'type == "array"' <<<"$assignments" >/dev/null || return 1
    while IFS= read -r item; do
      description="$(jq -r '.description // .properties.description // ""' <<<"$item")"
      id="$(jq -r '.id // ""' <<<"$item")"
      if [ "$description" = "Tier B e2e run ${CP_RUN_ID}" ]; then
        [ -n "$id" ] || return 1
        az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1 || {
          echo "Could not remove a stale Key Vault role assignment."
          return 1
        }
      elif [ -z "$description" ] && [ "$(jq -r '.principalId // .properties.principalId // ""' \
        <<<"$item")" = "$BUILD_IDENTITY" ]; then
        printf 'Unlabelled Key Vault role assignment %s: review manually.\n' \
          "$(jq -r '.name // "unknown"' <<<"$item" | sed -E 's/[^A-Za-z0-9._-]/?/g')"
      fi
    done < <(jq -c --arg id "${BUILD_IDENTITY,,}" --arg scope "${scope,,}" '
      .[] | select((.principalId // .properties.principalId // "" | ascii_downcase) == $id)
      | select((.scope // .properties.scope // "" | ascii_downcase) == $scope)
    ' <<<"$assignments")
  done
}

tier_b_e2e_build_machine_power() {
  az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    -o tsv --only-show-errors 2>/dev/null
}

tier_b_e2e_build_machine_stable() {
  local power
  power="$(tier_b_e2e_build_machine_power)" || return 1
  case "$power" in
    PowerState/running|PowerState/stopped|PowerState/deallocated) return 0 ;;
    *) return 1 ;;
  esac
}

tier_b_e2e_reconcile_previous_attempt() {
  local parameters previous_run power status
  parameters="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters -o json --only-show-errors 2>/dev/null)" || {
    echo "Could not inspect the Tier B site test run."
    return 1
  }
  previous_run="$(jq -er '
    .extraNamespaceVariables.value["tier-a-tests"].SITE_TEST_RUN // ""
    | select(type == "string")
  ' <<<"$parameters")" || return 1
  if [ -n "$previous_run" ] && [ "$previous_run" != "$RUN_ID" ]; then
    [[ "$previous_run" =~ ^t[0-9a-f]{6}$ ]] || {
      echo "The previous Tier B test run identifier is invalid."
      return 1
    }
    TIER_B_SITE_PROXY_PID=""
    tier_b_site_renew_proxy "$TEMP_DIR/kubeconfig" "$TEMP_DIR/proxy.log" || {
      echo "The Tier B cluster-connect proxy did not become ready."
      return 1
    }
    local parameters_file="$TEMP_DIR/reconcile-site-parameters.json"
    tier_b_site_set_extra_namespace_variables '{}' "$parameters_file" "$SCRIPT_ROOT" \
      "$KEY_VAULT_ID" || return 1
    if tier_b_site_wait_progress "Tier B Flux configurations to settle" \
      tier_b_site_flux_settled tier_b_site_flux_progress all; then
      :
    else
      status=$?
      case "$TIER_B_SITE_WAIT_STOP" in
        stalled) return 4 ;;
        deadline) return 75 ;;
        *) return "$status" ;;
      esac
    fi
    run_tool tier_a_e2e.sh remove "$previous_run" >/dev/null || {
      echo "Could not remove the previous Tier B end-to-end jobs."
      return 1
    }
    run_tool sample_commit.sh remove "$previous_run" >/dev/null || {
      echo "Could not remove the previous Tier B committer resources."
      return 1
    }
  fi
  tier_b_e2e_remove_stale_run_commands || return 1
  tier_b_e2e_remove_stale_secret_assignments || return 1
  power="$(tier_b_e2e_build_machine_power)" || return 1
  case "$power" in
    PowerState/running|PowerState/stopped|PowerState/deallocated|\
      PowerState/deallocating|PowerState/stopping|PowerState/starting) ;;
    *) echo "The platform build machine has an unexpected power state."; return 1 ;;
  esac
  case "$power" in
    PowerState/deallocating|PowerState/stopping|PowerState/starting)
      tier_b_site_wait_progress "platform build machine power state" \
        tier_b_e2e_build_machine_stable tier_b_e2e_build_machine_power || {
        status=$?
        case "$TIER_B_SITE_WAIT_STOP" in
          stalled) return 4 ;;
          deadline) return 75 ;;
          *) return "$status" ;;
        esac
      }
      power="$(tier_b_e2e_build_machine_power)" || return 1
      ;;
  esac
  case "$power" in
    PowerState/running|PowerState/stopped)
      az vm deallocate --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
        --only-show-errors >/dev/null 2>&1 || {
        echo "Could not deallocate the platform build machine."
        return 1
      } ;;
    PowerState/deallocated) ;;
    *) echo "The platform build machine has an unexpected power state."; return 1 ;;
  esac
}

build_machine_running() {
  local power
  power="$(az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    -o tsv --only-show-errors 2>/dev/null)" || return 1
  [ "$power" = PowerState/running ]
}

start_build_machine() {
  local power
  power="$(az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    -o tsv --only-show-errors 2>/dev/null)" || return 1
  case "$power" in
    PowerState/running) return 0 ;;
    PowerState/deallocated|PowerState/deallocating)
      BUILD_MACHINE_STARTED=true
      az vm start --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
        --no-wait --only-show-errors >/dev/null 2>&1 || return 1
      cp_wait "platform build machine" 600 build_machine_running
      ;;
    *) echo "The platform build machine is not in a usable state."; return 1 ;;
  esac
}

run_build_script() {
  local script_file="$1" response output remaining
  remaining="$(cp_remaining)"
  (( remaining > 1 )) || return 1
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$remaining" cp_vm_run_command \
    "$RG_PLATFORM" "$BUILD_MACHINE_NAME" tier-b-e2e "@$script_file")" || return $?
  output="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out
  ' <<<"$response")" || return 1
  printf '%s\n' "$output"
}

submit_partner_message() {
  local body script_file delimiter vault_name response status start
  begin_step "partner message submitted" || return 1
  body="$(jq -cn --arg reference "$RECORD_ID" \
    '{type:"sample-report",references:[$reference],text:"Please update the sample record."}' |
    base64 -w0)"
  vault_name="${KEY_VAULT_ID##*/}"
  script_file="$TEMP_DIR/build-partner-message.sh"
  delimiter="CP_$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
  {
    # shellcheck disable=SC2016
    printf '#!/usr/bin/env bash\nset -euo pipefail\nwork="$(mktemp -d)"\nchmod 700 "$work"\n'
    # shellcheck disable=SC2016
    printf 'trap '\''rm -rf -- "$work"'\'' EXIT\n'
    # shellcheck disable=SC2016
    printf 'cat >"$work/partner_message.sh" <<'\''%s'\''\n' "$delimiter"
    cat "$SCRIPT_ROOT/scripts/tier-a/partner_message.sh"
    printf '%s\n' "$delimiter"
    # shellcheck disable=SC2016
    printf 'chmod 700 "$work/partner_message.sh"\n"$work/partner_message.sh"'
    printf ' %q' "$vault_name" "$GATEWAY" "$PARTITION" "$APPLICATION" \
      "$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE" "$body"
    printf '\n'
  } >"$script_file"
  chmod 600 "$script_file"
  start_build_machine || return 1
  start=$SECONDS
  while (( SECONDS - start < 600 )); do
    response="$(run_build_script "$script_file")" || response='{}'
    status="$(jq -r '.httpStatus // 0' <<<"$response" 2>/dev/null || printf '0')"
    if [ "$status" = 202 ] &&
      jq -e '(.messageId | type == "string") and (.status | type == "string")' \
        <<<"$response" >/dev/null; then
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
  local proposal_seen=false notification_seen=false approved_seen=false handoff_seen=false closed_seen=false
  local ledger_started=false proposal_started notification_started handoff_started closure_started ledger_started_at
  local remaining interval
  started_at="$FLOW_STARTED_AT"
  proposal_started=$SECONDS
  begin_step "proposal on site" || return 1
  E2E_JOB_STARTED=true
  run_tool tier_a_e2e.sh start "$RUN_ID" "$started_at" "$RECORD_ID" >/dev/null || return 1
  loop_start=$SECONDS
  while (( SECONDS - loop_start < 4800 )) && (( $(cp_remaining) > 1500 )); do
    local logs
    if (( SECONDS - ${TIER_B_SITE_PROXY_LAST_CHECKED_AT:-0} >= 600 )); then
      tier_b_site_renew_proxy "$TEMP_DIR/kubeconfig" "$TEMP_DIR/proxy.log" || return 1
    fi
    logs="$(run_tool tier_a_e2e.sh status "$RUN_ID")" || return 1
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
            decision_id="$(jq -er '.decisionId' <<<"$line")" || return 1
            record_step "proposal on site" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            notification_started=$SECONDS
            begin_step "notification sent from site" || return 1
          fi
          ;;
        notification-sent)
          if [ "$notification_seen" = false ]; then
            [ "$proposal_seen" = true ] || return 1
            local correlation_id message_id
            correlation_id="$(jq -er '.correlationId' <<<"$line")" || return 1
            message_id="$(jq -er '.messageId' <<<"$line")" || return 1
            notification_seen=true
            record_step "notification sent from site" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "notification received in cloud" || return 1
            if ! cp_notification_received "$correlation_id" "$message_id"; then
              record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
              return 1
            fi
            record_step "notification received in cloud" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "approved" || return 1
          fi
          ;;
        approved)
          [ "$notification_seen" = true ] || return 1
          if [ "$approved_seen" = false ]; then
            approved_seen=true
            handoff_started=$SECONDS
            record_step "approved" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "handed off" || return 1
          fi
          [ -n "$decision_id" ] || decision_id="$(jq -er '.decisionId' <<<"$line")" || return 1
          ;;
        handed-off)
          if [ "$handoff_seen" = false ]; then
            handoff_seen=true
            decision_id="$(jq -er '.decisionId' <<<"$line")" || return 1
            handoff_id="$(jq -er '.handoffId' <<<"$line")" || return 1
            record_step "handed off" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "committed" || return 1
            local commit_started=$SECONDS
            run_tool sample_commit.sh commit "$RUN_ID" "$decision_id" "$handoff_id" >/dev/null ||
              return 1
            record_step "committed" passed "$((SECONDS - commit_started))"
            begin_step "closed and reconciled" || return 1
            closure_started=$SECONDS
          fi
          ;;
        closed)
          if [ "$closed_seen" = false ]; then
            closed_seen=true
            record_step "closed and reconciled" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "ledger verification run" || return 1
            ledger_started_at=$SECONDS
            local result
            result="$(run_tool ledger_verification.sh "$RUN_ID" 2>/dev/null)" || result='{}'
            if [ "$(jq -r '.job // empty' <<<"$result")" = busy ]; then
              result="$(run_tool ledger_verification.sh "$RUN_ID")" || return 1
            fi
            jq -e '.job == "complete" and .result.passed == true' \
              <<<"$result" >/dev/null || return 1
            ledger_started=true
            record_step "ledger verification run" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            begin_step "latest verification read" || return 1
          fi
          ;;
        ledger)
          if [ "$ledger_started" = true ]; then
            record_step "latest verification read" passed "$((SECONDS - CURRENT_STEP_STARTED))"
            return 0
          fi
          ;;
        summary) jq -e '.passed >= 1 and .failed == 0' <<<"$line" >/dev/null || return 1 ;;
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
    remaining="$(cp_remaining)"
    interval=10
    if (( remaining - 1500 < interval )); then
      interval=$((remaining - 1500))
    fi
    (( interval > 0 )) && cp_sleep "$interval"
  done
  if (( $(cp_remaining) <= 1500 )); then
    echo "The flow stopped to reserve time for test release removal."
  fi
  record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
  return 1
}

tier_b_test_configuration_terminal() {
  local configuration state reason
  configuration="$(az k8s-configuration flux show --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters \
    --name release-tier-a-tests -o json --only-show-errors 2>/dev/null)" || return 1
  state="$(jq -r '(.complianceState // .properties.complianceState // "unknown")
    | tostring | ascii_downcase' <<<"$configuration")" || return 1
  [[ "$state" =~ ^[a-z-]{1,30}$ ]] || state=unknown
  reason="$(jq -r '
    [
      ((.statusConditions // .properties.statusConditions // [])[]?),
      ((.statuses // .properties.statuses // [])[]?.statusConditions[]?)
    ]
    | map(select(.type == "Ready"))
    | map(select((.status // "") != "True")) + map(select((.status // "") == "True"))
    | map(.reason // empty)
    | map(select(type == "string" and test("^[A-Za-z0-9._-]{1,80}$")))
    | first // "unknown"
  ' <<<"$configuration")" || reason=unknown
  TIER_TEST_CONFIGURATION_STATE="$state"
  TIER_TEST_CONFIGURATION_REASON="$reason"
  case "$state" in
    compliant|noncompliant|non-compliant|failed) return 0 ;;
    *) return 1 ;;
  esac
}

# Prints the content-free check results of the test job, from the job while it exists, otherwise
# waiting up to five minutes for them to arrive in the platform workspace.
report_test_results() {
  local rows="" waited=0
  tier_b_site_renew_proxy "$TEMP_DIR/kubeconfig" "$TEMP_DIR/proxy.log" >/dev/null 2>&1 || true
  while :; do
    rows="$(TIER_B_SITE_TEMP_DIR="$TEMP_DIR" tier_b_site_test_result_rows "$RUN_ID" \
      2>/dev/null)" && break
    rows=""
    (( waited < 300 && $(cp_remaining) > 900 )) || break
    cp_sleep 30
    waited=$((waited + 30))
  done
  if [ -n "$rows" ]; then
    printf '%s\n' "$rows" | cp_table "Tier A check" "Outcome" "Code"
  else
    echo "The Tier A check results could not be read from the job or the platform workspace."
  fi
}

# Prints the Flux objects that are not compliant and, through the cluster-connect proxy, the pods
# and Flux objects that are not ready and the latest warning events, before the test release is
# removed.
report_test_release_failure() {
  tier_b_site_report_flux_objects || true
  TIER_B_SITE_TEMP_DIR="$TEMP_DIR" tier_b_site_report_cluster_state || true
}

remove_test_release() {
  local parameters="$TEMP_DIR/remove-site-parameters.json" root
  [ "$TIER_B_SITE_CONFIGURATION_STARTED" = true ] || return 0
  root="$SCRIPT_ROOT"
  tier_b_site_set_extra_namespace_variables '{}' "$parameters" "$root" "$KEY_VAULT_ID" || return 1
  cp_wait "Tier B Flux configurations to settle" 600 tier_b_site_flux_settled || return 1
  TIER_B_SITE_CONFIGURATION_STARTED=false
}

cleanup() {
  local status=$?
  trap - EXIT HUP INT TERM
  set +e
  if [ -n "$CURRENT_STEP" ] && [ -n "$TEMP_DIR" ]; then
    record_step "$CURRENT_STEP" failed "$((SECONDS - CURRENT_STEP_STARTED))"
  fi
  if [ -n "$TEMP_DIR" ] && [ -f "$TEMP_DIR/kubeconfig" ]; then
    KUBECONFIG="$TEMP_DIR/kubeconfig" kubectl --request-timeout=10s -n tier-a-tests \
      delete job "ingress-probe-$RUN_ID" --ignore-not-found --wait=false >/dev/null 2>&1
    [ "$E2E_JOB_STARTED" != true ] ||
      run_tool tier_a_e2e.sh remove "$RUN_ID" >/dev/null 2>&1
    [ "$COMMITTER_STARTED" != true ] ||
      run_tool sample_commit.sh remove "$RUN_ID" >/dev/null 2>&1
    [ "$TOKEN_KEYS_STARTED" != true ] ||
      run_tool user_token_keys.sh remove >/dev/null 2>&1
  fi
  if [ -n "$INGRESS_RUN_COMMAND_URL" ]; then
    tier_b_timed_az 30 rest --method delete --url "$INGRESS_RUN_COMMAND_URL" \
      --only-show-errors --output none >/dev/null 2>&1 || status=1
  fi
  remove_test_release || status=1
  remove_role_assignments || status=1
  tier_b_site_stop_proxy || status=1
  if [ "$BUILD_MACHINE_STARTED" = true ]; then
    az vm deallocate --resource-group "$RG_PLATFORM" --name "$BUILD_MACHINE_NAME" \
      --only-show-errors >/dev/null 2>&1 || status=1
  fi
  print_step_table
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  [ -z "$TEMP_DIR" ] || rm -rf -- "$TEMP_DIR"
  exit "$status"
}

main() {
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh tier-b-e2e <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  CP_RUN_ID="$1"
  RUN_ID="$(new_run_id)"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  # shellcheck disable=SC2034
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  export CP_RUN_ID
  TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TEMP_DIR"
  mkdir -m 700 "$TEMP_DIR/work"
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  cp_init || return 1
  cp_deadline 110 || return 1

  local state parameters variables registry_data site_check node_result ingress_region
  local ingress_subscription ingress_api ingress_remaining
  tier_b_site_require_deployed_host || return 1
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The Tier B site stack must have succeeded."
    return 1
  }
  tier_b_site_stack_configure_cluster || {
    echo "The Tier B site stack must have its release configuration."
    return 1
  }
  state="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.releasesSuspended.value -o tsv --only-show-errors 2>/dev/null)" ||
    return 1
  if [ "$state" != false ] && [ "$state" != False ]; then
    echo "The Tier B site releases must be resumed."
    return 1
  fi
  tier_b_site_load_platform || return 1
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = succeeded ] || {
    echo "The platform stack must have succeeded."
    return 1
  }
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" = succeeded ] || {
    echo "The cloud-zone stack must have succeeded."
    return 1
  }
  if tier_b_site_any_cloud_site_configured; then
    echo "A cloud site has a release configuration; remove it with ./deploy.sh site-down <run> because the queues are shared."
    return 1
  else
    site_check=$?
    [ "$site_check" -eq 1 ] || {
      echo "Cloud site release configurations could not be checked."
      return 1
    }
  fi
  tier_b_site_cluster_connected || {
    echo "The Tier B cluster must be connected."
    return 1
  }
  KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId | jq -er 'strings')" ||
    return 1
  BUILD_MACHINE_NAME="$(cp_stack_output cp-platform "$RG_PLATFORM" buildMachineName |
    jq -er 'strings')" || return 1
  cp_build_machine_lease "$RG_PLATFORM" "$BUILD_MACHINE_NAME" || return $?
  cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$BUILD_MACHINE_NAME" tier-b-e2e ||
    return $?
  BUILD_IDENTITY="$(cp_stack_output cp-platform "$RG_PLATFORM" buildIdentityPrincipalId |
    jq -er 'strings')" || return 1
  [[ "$BUILD_IDENTITY" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  cp_partner_directory || return 1
  PARTITION="${CP_PARTNER_PARTITIONS[0]}"
  APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"
  [[ -n "$PARTITION" && "$APPLICATION" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  tier_b_e2e_reconcile_previous_attempt || return $?
  tier_b_site_flux_settled || {
    echo "Every Tier B Flux configuration must be Compliant."
    return 1
  }
  registry_data="$(cp_stack_output cp-platform "$RG_PLATFORM" registryDataHost |
    jq -er 'strings')" || return 1
  GATEWAY="$(cp_stack_output cp-cloud "$RG_CLOUD" partnerGatewayHost | jq -er 'strings')" ||
    return 1
  if [ -z "$TIER_B_SITE_PROXY_PID" ]; then
    tier_b_site_renew_proxy "$TEMP_DIR/kubeconfig" "$TEMP_DIR/proxy.log" || {
      echo "The Tier B cluster-connect proxy did not become ready."
      return 1
    }
  fi

  TIER_B_SITE_CONFIGURATION_STARTED=true
  parameters="$TEMP_DIR/site-parameters.json"
  variables="$(jq -cn --arg run "$RUN_ID" --arg registry "$registry_data" \
    '{"tier-a-tests":{"SITE_TEST_RUN":$run,"SITE_REGISTRY_DATA_HOST":$registry}}')" || return 1
  begin_step "test release" || return 1
  tier_b_site_set_extra_namespace_variables "$variables" "$parameters" "$SCRIPT_ROOT" \
    "$KEY_VAULT_ID" ||
    return 1
  if ! cp_wait "Tier B test Flux configuration" 900 tier_b_test_configuration_terminal; then
    echo "The Tier B test release did not become terminal."
    printf 'Tier B test configuration: %s (reason: %s)\n' \
      "${TIER_TEST_CONFIGURATION_STATE:-unknown}" "${TIER_TEST_CONFIGURATION_REASON:-unknown}"
    report_test_release_failure
    return 1
  fi
  printf 'Tier B test configuration: %s (reason: %s)\n' \
    "$TIER_TEST_CONFIGURATION_STATE" "$TIER_TEST_CONFIGURATION_REASON"
  report_test_results
  if [ "$TIER_TEST_CONFIGURATION_STATE" != compliant ]; then
    report_test_release_failure
    return 1
  fi
  record_step "test release" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "ingress-load-balancer-address" || return 1
  ingress_region="$(cp_stack_output "$(tier_b_stack_name "$CP_RUN_ID")" "$RG_SITE" \
    azureLocalInstanceLocation | jq -er 'strings | select(length > 0)')" || return 1
  ingress_subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  ingress_api="$(tier_b_site_bom_version 'Azure Arc Run Command API')" || return 1
  ingress_remaining="$(cp_remaining)"
  (( ingress_remaining > 180 )) || return 1
  INGRESS_RUN_COMMAND_URL="https://management.azure.com/subscriptions/${ingress_subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.HybridCompute/machines/sql-tb${CP_RUN_ID#r}/runCommands/ingress-probe-${CP_RUN_ID}?api-version=${ingress_api}"
  KUBECONFIG="$TEMP_DIR/kubeconfig" RG_SITE="$RG_SITE" \
    TIER_B_SITE_CLUSTER="$TIER_B_SITE_CLUSTER" \
    TIER_B_SITE_SUBSCRIPTION_ID="$ingress_subscription" \
    TIER_B_SITE_SQL_VM_NAME="sql-tb${CP_RUN_ID#r}" CP_INGRESS_REGION="$ingress_region" \
    CP_INGRESS_WORK="$TEMP_DIR/work" CP_INGRESS_REMAINING="$ingress_remaining" \
    timeout --signal=TERM --kill-after=5 "$((ingress_remaining - 30))" \
    python "$SCRIPT_ROOT/scripts/azure-ops.d/ingress_load_balancer.py" \
    "$SCRIPT_ROOT" "$RUN_ID" || return 1
  INGRESS_RUN_COMMAND_URL=""
  record_step "ingress-load-balancer-address" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "test keys" || return 1
  TOKEN_KEYS_STARTED=true
  COMMITTER_STARTED=true
  run_tool user_token_keys.sh create >/dev/null || return 1
  record_step "test keys" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  begin_step "committer login" || return 1
  run_tool sample_commit.sh login "$RUN_ID" >/dev/null || return 1
  record_step "committer login" passed "$((SECONDS - CURRENT_STEP_STARTED))"
  begin_step "sample record prepared" || return 1
  run_tool sample_commit.sh prepare "$RUN_ID" >/dev/null || return 1
  record_step "sample record prepared" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  begin_step "open test cases closed" || return 1
  node_result="$(run_tool tier_a_e2e.sh close "$RUN_ID" 2>/dev/null)" || node_result=''
  if ! jq -e --arg run "$RUN_ID" '
    .run == $run and .step == "cleanup" and .outcome == "passed" and
    (.closedCases | type == "number" and floor == . and . >= 0)
  ' <<<"$node_result" >/dev/null 2>&1; then
    record_step "open test cases closed" failed "$((SECONDS - CURRENT_STEP_STARTED))"
    return 1
  fi
  record_step "open test cases closed" passed "$((SECONDS - CURRENT_STEP_STARTED))"

  FLOW_STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  grant_partner_secret_access || return 1
  if ! submit_partner_message; then
    remove_role_assignments || true
    return 1
  fi
  remove_role_assignments || return 1
  run_flow || return 1
  remove_test_release
}

SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
main "$@" 2>&1 | cp_sanitise
