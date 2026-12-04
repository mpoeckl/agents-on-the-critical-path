#!/usr/bin/env bash
# Usage: /azure link-loss-check <run>
# Verify the Tier A exchange during and after a Service Bus link interruption.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_partner.sh"

SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN_ID=""
REMOTE_DIR=""
FAULT_STARTED=false
PAUSE_STARTED=false
RECEIVED=none
DECISION_ID=""
CORRELATION_ID=""
STARTED_AT=""
CLOSED_AT=""
ENDED_AT=""
RULE_ORIGINAL=""
NSG=""
SERVICE_BUS_IP=""
ROLE_ASSIGNMENT_IDS=()
KEYS_STARTED=false
TOOLS_STARTED=false
CONFIGURATION_STARTED=false
CLEANUP_PARAMETERS=""
SITE_RELEASE_JSON=""
NODE_TIMEOUT=1200
RESULT_LINES=""
PHASE_STATE=""

node_script() {
  local response
  response="$(timeout "$NODE_TIMEOUT" az vm run-command invoke --resource-group "$RG_SITE" \
    --name "$(site_node_name)" --command-id RunShellScript --scripts "$1" \
    --output json --only-show-errors 2>/dev/null)" || return 1
  jq -er '.value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out' \
    <<<"$response"
}

node_tool() {
  local tool="$1" arguments
  shift
  printf -v arguments ' %q' "$@"
  node_script "set -euo pipefail; $REMOTE_DIR/$tool$arguments"
}

install_tools() {
  local script="set -euo pipefail; install -d -m 700 $REMOTE_DIR" path encoded
  for path in link_loss.sh user_token_keys.sh partner_message.sh; do
    encoded="$(base64 -w0 "$SCRIPT_ROOT/scripts/tier-a/$path")"
    script+="; printf %s '$encoded' | base64 -d > $REMOTE_DIR/$path; chmod 700 $REMOTE_DIR/$path"
  done
  script+="; printf '{\"installed\":true}\\n'"
  node_script "$script" >/dev/null
}

rule_read() {
  az network nsg rule show --resource-group "$RG_SITE" --nsg-name "$NSG" \
    --name kill-switch -o json --only-show-errors 2>/dev/null
}

rule_set() {
  local access="$1" destination="$2"
  timeout 300 az network nsg rule update --resource-group "$RG_SITE" --nsg-name "$NSG" \
    --name kill-switch --access "$access" --destination-address-prefixes "$destination" \
    -o none --only-show-errors >/dev/null 2>&1 || return 1
  local rule
  rule="$(timeout 300 az network nsg rule show --resource-group "$RG_SITE" \
    --nsg-name "$NSG" --name kill-switch -o json --only-show-errors 2>/dev/null)" || return 1
  jq -e --arg access "$access" --arg destination "$destination" \
    '.access == $access and .destinationAddressPrefix == $destination and
     ((.destinationAddressPrefixes // []) | length == 0)' <<<"$rule" >/dev/null
}

find_endpoint() {
  local namespace endpoints nic address prefix
  namespace="$(site_required_output cp-platform "$RG_PLATFORM" serviceBusNamespaceId)" || return 1
  CP_SERVICE_BUS_HOST="$(site_required_output cp-platform "$RG_PLATFORM" serviceBusHost)" || return 1
  prefix="$(site_required_output cp-platform "$RG_PLATFORM" privateEndpointPrefix)" || return 1
  endpoints="$(az network private-endpoint list --resource-group "$RG_PLATFORM" \
    -o json --only-show-errors 2>/dev/null)" || return 1
  nic="$(jq -er --arg ns "$namespace" '
    [.[] | select(any((.privateLinkServiceConnections // [])[];
      (.privateLinkServiceId | ascii_downcase) == ($ns | ascii_downcase))) |
      .networkInterfaces[]?.id] | select(length == 1) | .[0] | strings' <<<"$endpoints")" || return 1
  address="$(az network nic show --ids "$nic" -o json --only-show-errors 2>/dev/null |
    jq -er '[.ipConfigurations[]?.privateIPAddress] | select(length == 1) | .[0] | strings')" || return 1
  python3 -c 'import ipaddress,sys
address=ipaddress.ip_address(sys.argv[1])
network=ipaddress.ip_network(sys.argv[2], strict=False)
sys.exit(not (address.version == 4 and network.version == 4 and address in network))' \
    "$address" "$prefix" || return 1
  SERVICE_BUS_IP="$address"
}

phase_start() {
  local phase="$1" budget="${2:-0}"
  node_tool link_loss.sh start "$RUN_ID" "$phase" "$STARTED_AT" "$CLOSED_AT" \
    hello-decision "$DECISION_ID" 300 sample DC2 "$ENDED_AT" "$RECEIVED" 480 \
    "$budget" "$CORRELATION_ID" >/dev/null
}

phase_wait() {
  local phase="$1" limit="$2" started=$SECONDS result state line
  while (( SECONDS - started < limit )); do
    result="$(node_tool link_loss.sh status "$RUN_ID" "$phase")" || return 1
    jq -e --arg run "$RUN_ID" --arg phase "$phase" \
      '.action == "status" and .run == $run and .phase == $phase and .outcome == "ok" and
       (.lines | type == "array")' <<<"$result" >/dev/null || return 1
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      if [ "$(jq -r '.step' <<<"$line")" = decision ]; then
        local candidate
        candidate="$(jq -r '.decisionId // empty' <<<"$line")"
        [ -z "$candidate" ] || DECISION_ID="$candidate"
      fi
      if [ "$(jq -r '.step' <<<"$line")" = received ]; then
        CORRELATION_ID="$(jq -er '.correlationId' <<<"$line")" || return 1
      fi
    done < <(jq -c '.lines[]' <<<"$result")
    state="$(jq -r '.state' <<<"$result")"
    if [ "$state" = succeeded ]; then
      jq -e '[.lines[] | select(.step == "phase" and .outcome == "passed")] | length == 1' \
        <<<"$result" >/dev/null || return 1
      RESULT_LINES="$(jq -c '.lines' <<<"$result")"
      printf '%s: passed\n' "$phase"
      return 0
    fi
    [ "$state" != failed ] && [ "$state" != missing ] || return 1
    sleep 10
  done
  echo "$phase: timed out" >&2
  return 1
}

remove_roles() {
  local id failed=0
  for id in "${ROLE_ASSIGNMENT_IDS[@]}"; do
    timeout 120 az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1 ||
      failed=1
  done
  return "$failed"
}

cleanup() {
  local status=$? stop
  trap - EXIT HUP INT TERM
  set +e
  if [ "$FAULT_STARTED" = true ]; then
    if ! rule_set Allow "$RULE_ORIGINAL"; then
      echo "Failed to restore the kill-switch rule; manual restoration is required." >&2
      status=1
    else
      FAULT_STARTED=false
    fi
  fi
  if [ "$PAUSE_STARTED" = true ]; then
    stop=$((SECONDS + 480))
    NODE_TIMEOUT=120
    if phase_start restore 420; then
      NODE_TIMEOUT=90
      phase_wait restore "$((stop - SECONDS))" || status=1
    else
      echo "Failed to start intake restoration; manual recovery is required." >&2
      status=1
    fi
  fi
  if [ "$TOOLS_STARTED" = true ]; then
    NODE_TIMEOUT=180
    node_tool link_loss.sh remove "$RUN_ID" >/dev/null || status=1
    if [ "$KEYS_STARTED" = true ]; then
      node_tool user_token_keys.sh remove >/dev/null || status=1
    fi
    node_script "rm -rf -- '$REMOTE_DIR'; printf '{\"removed\":true}\\n'" >/dev/null || status=1
  fi
  remove_roles || status=1
  if [ "$CONFIGURATION_STARTED" = true ] && [ -n "$CLEANUP_PARAMETERS" ]; then
    timeout 480 az stack group create --name "$SITE_STACK" --resource-group "$RG_SITE" \
      --template-file infra/sites/cloud/main.bicep --parameters "$CLEANUP_PARAMETERS" \
      --action-on-unmanage deleteAll --deny-settings-mode none \
      --tags project=agents-on-the-critical-path layer=site "generation=$CP_GENERATION" \
      "run=$CP_RUN_ID" "createdAt=$CP_CREATED_AT" --yes --only-show-errors -o none || status=1
  fi
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  exit "$status"
}

prepare_cleanup_parameters() {
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  CP_CONFIGURE_CLUSTER=true
  CP_RELEASE_JSON="$SITE_RELEASE_JSON"
  CP_RELEASE_ARTEFACT_OVERRIDES="${CP_RELEASE_ARTEFACT_OVERRIDES:-{}}"
  export CP_EXTRA_NAMESPACE_VARIABLES CP_CONFIGURE_CLUSTER CP_RELEASE_JSON CP_RELEASE_ARTEFACT_OVERRIDES
  CLEANUP_PARAMETERS="$(bicep build-params infra/sites/cloud/test.bicepparam --stdout |
    jq -er '.parametersJson | select(type == "string" and length > 0)')" || return 1
  CLEANUP_PARAMETERS="$(jq -c --arg vault "$CP_KEY_VAULT_ID" --arg run "$CP_RUN_ID" '
    def secret_ref($name): {reference: {keyVault: {id: $vault}, secretName: $name}};
    if (.parameters.profile.value // .profile // "") == "fidelity" then
      if .parameters then .parameters.sqlAdminPassword = secret_ref("site-" + $run + "-sql") |
        .parameters.vpnSharedKey = secret_ref("site-" + $run + "-vpn")
      else .sqlAdminPassword = secret_ref("site-" + $run + "-sql") |
        .vpnSharedKey = secret_ref("site-" + $run + "-vpn") end
    else . end' <<<"$CLEANUP_PARAMETERS")"
}

partner_submit() {
  local principal vault gateway partition application secret assignment body response status started
  principal="$(site_required_output "$SITE_STACK" "$RG_SITE" bootstrapPrincipalId)" || return 1
  vault="$(site_required_output cp-platform "$RG_PLATFORM" keyVaultId)" || return 1
  gateway="$(site_required_output cp-cloud "$RG_CLOUD" partnerGatewayHost)" || return 1
  cp_partner_directory || return 1
  partition="${CP_PARTNER_PARTITIONS[0]}"
  application="${CP_PARTNER_APPLICATIONS[0]}"
  for secret in partner-test-issuer "partner-test-client-${partition}" partner-gateway-tls; do
    assignment="$(az role assignment create --assignee-object-id "$principal" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --scope "$vault/secrets/$secret" -o json --only-show-errors 2>/dev/null)" || return 1
    ROLE_ASSIGNMENT_IDS+=("$(jq -er '.id | strings | select(length > 0)' <<<"$assignment")")
  done
  body="$(jq -cn '{type:"sample-report",references:["sample-record:R-17"],text:"Please update the sample record."}' | base64 -w0)"
  started=$SECONDS
  RECEIVED=may
  while (( SECONDS - started < 600 )); do
    response="$(node_tool partner_message.sh "${vault##*/}" "$gateway" "$partition" \
      "$application" "$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE" "$body")" || response='{}'
    status="$(jq -r '.httpStatus // 0' <<<"$response" 2>/dev/null || printf 0)"
    if [ "$status" = 202 ]; then
      remove_roles || return 1
      ROLE_ASSIGNMENT_IDS=()
      return 0
    fi
    sleep 15
  done
  return 1
}

main() {
  echo "Link-loss check is incomplete and is disabled pending validation." >&2
  return 1
  [ "$#" -eq 1 ] && cp_run_id_ok "$1" || {
    echo "Usage: /azure link-loss-check <run>" >&2
    return 1
  }
  cp_init
  cp_deadline 120
  CP_RUN_ID="$1"
  export CP_RUN_ID
  SITE_STACK="cp-site-$1"
  [ "$(cp_stack_state "$SITE_STACK" "$RG_SITE")" = succeeded ] || return 1
  [ "$(cp_stack_state cp-cloud "$RG_CLOUD")" = succeeded ] || return 1
  [ "$(cp_stack_state cp-platform "$RG_PLATFORM")" = succeeded ] || return 1
  cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied |
    jq -e '. == true or . == "true"' >/dev/null || return 1
  site_load_stack_settings
  site_load_platform_values
  SITE_RELEASE_JSON="$(site_read_release)"
  CP_GENERATION="$(cp_generation "$SITE_STACK" "$RG_SITE")"
  prepare_cleanup_parameters
  RUN_ID="t$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  REMOTE_DIR="/root/tier-a-link-loss-$RUN_ID"
  NSG="nsg-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-nodes"
  find_endpoint
  local rule
  rule="$(rule_read)"
  RULE_ORIGINAL="$(jq -er '.destinationAddressPrefix | strings | select(length > 0)' <<<"$rule")"
  jq -e --arg prefix "$CP_PRIVATE_ENDPOINT_PREFIX" \
    '.access == "Allow" and .direction == "Outbound" and .priority == 100 and
     .destinationAddressPrefix == $prefix and ((.destinationAddressPrefixes // []) | length == 0)' \
    <<<"$rule" >/dev/null || return 1
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  CONFIGURATION_STARTED=true
  TIER_A_TEST_KEEP_CONFIGURATION=true TIER_A_TEST_RUN="$RUN_ID" \
    bash "$SCRIPT_ROOT/scripts/azure-ops.d/tier-a-test.sh" "$1"
  TOOLS_STARTED=true
  install_tools
  KEYS_STARTED=true
  node_tool user_token_keys.sh create >/dev/null
  STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  phase_start idle
  phase_wait idle 300
  PAUSE_STARTED=true
  phase_start pause
  phase_wait pause 300
  partner_submit
  phase_start received
  phase_wait received 1020
  [ -n "$CORRELATION_ID" ] || return 1
  FAULT_STARTED=true
  rule_set Deny "$SERVICE_BUS_IP/32"
  local closed probe
  closed="$(node_tool link_loss.sh close-connections "$RUN_ID")"
  CLOSED_AT="$(jq -er 'select(.outcome == "closed") | .closedAt | strings' <<<"$closed")"
  probe="$(node_tool link_loss.sh probe "$RUN_ID" "$CP_SERVICE_BUS_HOST" "$SERVICE_BUS_IP")"
  jq -e '.outcome == "ok" and .dns == "match" and .ports["5671"] == "blocked"' \
    <<<"$probe" >/dev/null
  phase_start resume
  phase_wait resume 2400
  [ -n "$DECISION_ID" ] || return 1
  rule_set Allow "$RULE_ORIGINAL"
  FAULT_STARTED=false
  ENDED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  probe="$(node_tool link_loss.sh probe "$RUN_ID" "$CP_SERVICE_BUS_HOST" "$SERVICE_BUS_IP")"
  jq -e '.outcome == "ok" and .dns == "match" and .ports["5671"] == "open"' \
    <<<"$probe" >/dev/null
  phase_start delivery
  phase_wait delivery 1080
}

main "$@" 2>&1 | cp_sanitise
