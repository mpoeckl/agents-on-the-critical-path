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
COMMITTER_STARTED=false
TOOLS_STARTED=false
CONFIGURATION_STARTED=false
CLEANUP_PARAMETERS=""
SITE_RELEASE_JSON=""
NODE_TIMEOUT=1200
NODE_PID=""
NODE_OUTPUT=""
PROBE_OUTPUT=""
FLOW_DEADLINE=0
CLEANUP_MODE=false
PARTNER_PRINCIPAL=""
KEY_VAULT_ID=""
PARTNER_GATEWAY=""
PARTITION=""
APPLICATION=""

node_script() {
  local response="" line="" read_status=0 fd pid result remaining
  if [ "$CLEANUP_MODE" = false ] && (( FLOW_DEADLINE > 0 )); then
    remaining=$((FLOW_DEADLINE - SECONDS - 1))
    (( remaining > 0 )) || return 1
    (( NODE_TIMEOUT <= remaining )) || NODE_TIMEOUT=$remaining
  fi
  coproc NODE_COMMAND {
    exec timeout -k 1 "$NODE_TIMEOUT" az vm run-command invoke --resource-group "$RG_SITE" \
      --name "$(site_node_name)" --command-id RunShellScript --scripts "$1" \
      --output json --only-show-errors 2>/dev/null
  }
  pid=$NODE_COMMAND_PID
  NODE_PID=$pid
  fd=${NODE_COMMAND[0]}
  while true; do
    line=""
    IFS= read -r -t 1 line <&"$fd" || read_status=$?
    response+="$line"
    (( ${#response} <= 131072 )) || { kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true; wait "$pid" || true; NODE_PID=""; return 1; }
    if [ "$read_status" -eq 0 ]; then
      response+=$'\n'
    elif [ "$read_status" -gt 128 ]; then
      read_status=0
      continue
    else
      break
    fi
  done
  if ! wait "$pid"; then NODE_PID=""; return 1; fi
  NODE_PID=""
  result="$(jq -er '.value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out' \
    <<<"$response")" || return 1
  NODE_OUTPUT="$result"
  printf '%s\n' "$result"
}

node_tool() {
  local tool="$1" arguments
  shift
  printf -v arguments ' %q' "$@"
  node_script "set -euo pipefail; $REMOTE_DIR/$tool$arguments"
}

probe() {
  local script encoded output
  encoded="$(base64 -w0 "$SCRIPT_ROOT/scripts/tier-a/link_loss.sh")"
  printf -v script 'printf %%s %q | base64 -d | bash -s -- probe %q %q %q' \
    "$encoded" "$RUN_ID" "$CP_SERVICE_BUS_HOST" "$SERVICE_BUS_IP"
  node_script "$script" >/dev/null || return 1
  output="$NODE_OUTPUT"
  jq -e --arg run "$RUN_ID" '.action == "probe" and .run == $run and .outcome == "ok" and
    .dns == "match" and (.ports["5671"] == "open" or .ports["5671"] == "blocked") and
    (.time | type == "string" and length > 0)' <<<"$output" >/dev/null || return 1
  PROBE_OUTPUT="$output"
}

wait_probe() {
  local wanted="$1" limit="${2:-180}" remaining output
  local deadline=$((SECONDS + limit))
  while (( SECONDS < deadline )); do
    remaining=$((deadline - SECONDS))
    NODE_TIMEOUT=$((remaining < 60 ? remaining : 60))
    probe || return 1
    output="$PROBE_OUTPUT"
    if jq -e --arg wanted "$wanted" '.ports["5671"] == $wanted' <<<"$output" >/dev/null; then
      return 0
    fi
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    sleep "$((remaining < 15 ? remaining : 15))"
  done
  return 1
}

check_cloud_images() {
  local version expected unit revision current
  node_script \
    "k3s kubectl -n release-check get configmap release-marker -o 'jsonpath={.data.version}'" >/dev/null ||
    return 1
  version="$NODE_OUTPUT"
  [[ "$version" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]] || return 1
  expected="$(cp_release_images "$version")" || return 1
  for unit in workflow-host exchange-relay notification-service partner-exchange; do
    revision="$(az containerapp show --name "cp-$unit" --resource-group "$RG_CLOUD" \
      --query properties.latestRevisionName -o tsv --only-show-errors 2>/dev/null)" || return 1
    [[ -n "$revision" && "$revision" != None ]] || return 1
    current="$(az containerapp revision show --name "cp-$unit" --resource-group "$RG_CLOUD" \
      --revision "$revision" -o json --only-show-errors 2>/dev/null)" || return 1
    jq -e --arg unit "$unit" --argjson expected "$expected" '
      [.properties.template.containers[]? | select(.name == $unit) | .image] as $images |
      ($images | length == 1) and $images[0] == $expected[$unit]' <<<"$current" >/dev/null ||
      return 1
  done
}

partner_preflight() {
  local name
  name="$(site_required_output "$SITE_STACK" "$RG_SITE" bootstrapIdentityName)" || return 1
  PARTNER_PRINCIPAL="$(az identity show --resource-group "$RG_SITE" --name "$name" \
    --query principalId -o tsv --only-show-errors 2>/dev/null)" || return 1
  [[ "$PARTNER_PRINCIPAL" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  KEY_VAULT_ID="$(site_required_output cp-platform "$RG_PLATFORM" keyVaultId)" || return 1
  PARTNER_GATEWAY="$(site_required_output cp-cloud "$RG_CLOUD" partnerGatewayHost)" || return 1
  cp_partner_directory || return 1
  PARTITION="${CP_PARTNER_PARTITIONS[0]}"
  APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"
  [[ "$PARTITION" =~ ^[A-Za-z0-9_-]{1,64}$ && "$APPLICATION" =~ ^[0-9a-fA-F-]{36}$ ]]
}

install_tools() {
  local script="set -euo pipefail; install -d -m 700 $REMOTE_DIR" path encoded
  for path in link_loss.sh user_token_keys.sh sample_commit.sh partner_message.sh; do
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
  local access="$1" destination="$2" budget="${3:-300}"
  local deadline=$((SECONDS + budget)) remaining rule attempt=0
  while (( SECONDS < deadline && attempt < 3 )); do
    attempt=$((attempt + 1))
    remaining=$((deadline - SECONDS))
    timeout -k 1 "$remaining" az network nsg rule update --resource-group "$RG_SITE" --nsg-name "$NSG" \
      --name kill-switch --access "$access" --destination-address-prefixes "$destination" \
      -o none --only-show-errors >/dev/null 2>&1 || true
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    rule="$(timeout -k 1 "$remaining" az network nsg rule show --resource-group "$RG_SITE" \
      --nsg-name "$NSG" --name kill-switch -o json --only-show-errors 2>/dev/null)" || rule='{}'
    if jq -e --arg access "$access" --arg destination "$destination" \
      '.access == $access and .destinationAddressPrefix == $destination and
       ((.destinationAddressPrefixes // []) | length == 0) and
       .provisioningState == "Succeeded"' <<<"$rule" >/dev/null; then
      return 0
    fi
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    sleep "$((remaining < 5 ? remaining : 5))"
  done
  return 1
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
  local phase="$1" budget="${2:-0}" result
  node_tool link_loss.sh start "$RUN_ID" "$phase" "$STARTED_AT" "$CLOSED_AT" \
    hello-decision "$DECISION_ID" 300 sample DC2 "$ENDED_AT" "$RECEIVED" 480 \
    "$budget" "$CORRELATION_ID" >/dev/null || return 1
  result="$NODE_OUTPUT"
  jq -e --arg run "$RUN_ID" --arg phase "$phase" \
    '.action == "start" and .run == $run and .phase == $phase and .outcome == "started"' \
    <<<"$result" >/dev/null
}

phase_wait() {
  local phase="$1" limit="$2" started=$SECONDS result state line remaining
  local previous_timeout="$NODE_TIMEOUT"
  while (( SECONDS - started < limit )); do
    remaining=$((limit - (SECONDS - started)))
    NODE_TIMEOUT=$((remaining < previous_timeout ? remaining : previous_timeout))
    node_tool link_loss.sh status "$RUN_ID" "$phase" >/dev/null || return 1
    result="$NODE_OUTPUT"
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
      printf '%s: passed\n' "$phase"
      return 0
    fi
    [ "$state" != failed ] && [ "$state" != missing ] || return 1
    remaining=$((limit - (SECONDS - started)))
    (( remaining > 0 )) || break
    sleep "$((remaining < 10 ? remaining : 10))"
  done
  echo "$phase: timed out" >&2
  return 1
}

remove_roles() {
  local id failed=0 deadline=$((SECONDS + ${1:-120})) remaining
  for id in "${ROLE_ASSIGNMENT_IDS[@]}"; do
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || return 1
    timeout -k 1 "$remaining" az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1 ||
      failed=1
  done
  return "$failed"
}

cleanup_budget() {
  local maximum="$1" reserve="$2"
  CLEANUP_BUDGET=$((CP_DEADLINE - SECONDS - reserve - 1))
  (( CLEANUP_BUDGET <= maximum )) || CLEANUP_BUDGET=$maximum
  (( CLEANUP_BUDGET > 0 ))
}

cleanup() {
  local status=$? stop remaining restore_budget start_budget quiescent=true
  trap - EXIT HUP INT TERM
  set +e
  CLEANUP_MODE=true
  if (( ${CP_DEADLINE:-0} == 0 )); then CP_DEADLINE=$((SECONDS + 1200)); fi
  if [ -n "$NODE_PID" ]; then
    kill -KILL -- "-$NODE_PID" 2>/dev/null || kill -KILL "$NODE_PID" 2>/dev/null
    wait "$NODE_PID" 2>/dev/null
    NODE_PID=""
  fi
  if [ "$FAULT_STARTED" = true ]; then
    if ! cleanup_budget 300 80 || ! rule_set Allow "$RULE_ORIGINAL" "$CLEANUP_BUDGET"; then
      echo "Failed to restore the kill-switch rule; manual restoration is required." >&2
      status=1
    else
      FAULT_STARTED=false
    fi
  fi
  if [ "$TOOLS_STARTED" = true ]; then
    if ! cleanup_budget 180 70 ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool link_loss.sh remove "$RUN_ID" >/dev/null; } ||
      ! jq -e --arg run "$RUN_ID" '.action == "remove" and .run == $run and
        .outcome == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then
      echo "Failed to stop link-loss jobs; manual recovery is required." >&2
      quiescent=false
      status=1
    fi
  fi
  if [ "$PAUSE_STARTED" = true ]; then
    if cleanup_budget 480 60 && (( CLEANUP_BUDGET > 2 )); then
      stop=$((SECONDS + CLEANUP_BUDGET))
      start_budget=$((CLEANUP_BUDGET > 46 ? 45 : CLEANUP_BUDGET - 2))
      NODE_TIMEOUT=$start_budget
      restore_budget=$((CLEANUP_BUDGET - start_budget - 1))
    else
      restore_budget=0
    fi
    if (( restore_budget > 0 )) && phase_start restore "$restore_budget"; then
      remaining=$((stop - SECONDS))
      NODE_TIMEOUT=45
      if (( remaining <= 0 )) || ! phase_wait restore "$remaining"; then
        echo "Intake or decision restoration is unconfirmed; manual recovery is required." >&2
        status=1
      fi
    else
      echo "Failed to start intake restoration; manual recovery is required." >&2
      status=1
    fi
  fi
  if [ "$PAUSE_STARTED" = true ] && [ "$quiescent" = false ]; then
    echo "Intake restoration remains unconfirmed because jobs may still be running; manual recovery is required." >&2
    status=1
  fi
  if [ "${#ROLE_ASSIGNMENT_IDS[@]}" -gt 0 ]; then
    if ! cleanup_budget 120 50 || ! remove_roles "$CLEANUP_BUDGET"; then status=1; fi
  fi
  if [ "$TOOLS_STARTED" = true ]; then
    if ! cleanup_budget 180 40 ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool link_loss.sh remove "$RUN_ID" >/dev/null; } ||
      ! jq -e --arg run "$RUN_ID" '.action == "remove" and .run == $run and
        .outcome == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then status=1; fi
    if [ "$COMMITTER_STARTED" = true ]; then
      if ! cleanup_budget 180 30 ||
        ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool sample_commit.sh remove "$RUN_ID" >/dev/null; } ||
        ! jq -e '.action == "remove" and .job == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then status=1; fi
    fi
    if [ "$KEYS_STARTED" = true ]; then
      if ! cleanup_budget 180 20 ||
        ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool user_token_keys.sh remove >/dev/null; } ||
        ! jq -e '.keys == "removed" and .restarted == true and .ready == true' \
          <<<"$NODE_OUTPUT" >/dev/null; then status=1; fi
    fi
    if ! cleanup_budget 180 10 ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_script "rm -rf -- '$REMOTE_DIR'; printf '{\"removed\":true}\\n'" >/dev/null; } ||
      ! jq -e '.removed == true' <<<"$NODE_OUTPUT" >/dev/null; then status=1; fi
  fi
  if [ "$CONFIGURATION_STARTED" = true ] && [ -n "$CLEANUP_PARAMETERS" ]; then
    if ! cleanup_budget 240 0 || ! timeout -k 1 "$CLEANUP_BUDGET" az stack group create --name "$SITE_STACK" --resource-group "$RG_SITE" \
      --template-file infra/sites/cloud/main.bicep --parameters "$CLEANUP_PARAMETERS" \
      --action-on-unmanage deleteAll --deny-settings-mode none \
      --tags project=agents-on-the-critical-path layer=site "generation=$CP_GENERATION" \
      "run=$CP_RUN_ID" "createdAt=$CP_CREATED_AT" --yes --only-show-errors -o none; then status=1; fi
  fi
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  exit "$status"
}

prepare_cleanup_parameters() {
  local subscription tenant renderer
  # The test parameter file describes the lean profile; refuse other site shapes.
  [ "$(site_required_output "$SITE_STACK" "$RG_SITE" serverAddress)" = 10.44.0.4 ] || return 1
  cp_stack_output "$SITE_STACK" "$RG_SITE" agentNodeNames |
    jq -e 'type == "array" and length == 0' >/dev/null || return 1
  [ "$CP_IDENTITY_MODE" = workload-identity ] || return 1
  renderer="${CP_FIRST_BOOT_RENDERER:-infra/sites/cloud/first-boot/render.sh}"
  [ -x "$renderer" ] || return 1
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  tenant="$(az account show --query tenantId -o tsv --only-show-errors)" || return 1
  CP_CUSTOM_DATA="$(env -i "PATH=$PATH" \
    "SITE_RUN=$CP_RUN_ID" "SITE_CLUSTER_NAME=$(site_cluster_name)" \
    "SITE_RESOURCE_GROUP=$RG_SITE" "SITE_LOCATION=$CP_LOCATION" \
    "SITE_SUBSCRIPTION_ID=$subscription" "SITE_TENANT_ID=$tenant" \
    "SITE_REGISTRY=$CP_REGISTRY_LOGIN_SERVER" "SITE_REGISTRY_TOKEN=$CP_PULL_TOKEN_NAME" \
    "SITE_KEY_VAULT_NAME=$CP_KEY_VAULT_NAME" "SITE_REGISTRY_SECRET=registry-pull-password" \
    "SITE_IDENTITY_MODE=$CP_IDENTITY_MODE" "SITE_EXCHANGE_CERTIFICATE_SECRET=" \
    "SITE_NODE_LABELS=critical-path/system=true,critical-path/app=true" \
    "SITE_NODE_ROLE=server" "SITE_SERVER_ADDRESS=10.44.0.4" \
    "SITE_NODE_SUBNET_PREFIX=10.44.0.0/24" "SITE_NODE_COUNT=1" \
    "SITE_NODE_POOL_LABELS=critical-path/system=true,critical-path/app=true" \
    "SITE_NODE_POOL_TAINTS=" "SITE_JOIN_SECRET=site-${CP_RUN_ID}-join" \
    "SITE_EGRESS_PROXY=" "SITE_EGRESS_NO_PROXY=" \
    "SITE_SQL_ENDPOINT=sql.local-data.svc.cluster.local,1433" "SITE_SQL_ADMIN_SECRET=" \
    "SITE_EXCHANGE_NAMESPACE=$CP_SERVICE_BUS_HOST" \
    "SITE_PRIVATE_ENDPOINT_PREFIX=$CP_PRIVATE_ENDPOINT_PREFIX" \
    "SITE_GATEWAY_CLIENT_ID=" "SITE_GATEWAY_TENANT_ID=" "$renderer")" || return 1
  [ -n "$CP_CUSTOM_DATA" ] || return 1
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  CP_CONFIGURE_CLUSTER=true
  CP_RELEASE_JSON="$SITE_RELEASE_JSON"
  CP_RELEASE_ARTEFACT_OVERRIDES="${CP_RELEASE_ARTEFACT_OVERRIDES:-\{\}}"
  export CP_EXTRA_NAMESPACE_VARIABLES CP_CONFIGURE_CLUSTER CP_RELEASE_JSON CP_RELEASE_ARTEFACT_OVERRIDES CP_CUSTOM_DATA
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
  local secret assignment assignment_name body response
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    assignment_name="$(python3 -c 'from uuid import uuid4; print(uuid4())')" || return 1
    ROLE_ASSIGNMENT_IDS+=("$KEY_VAULT_ID/secrets/$secret/providers/Microsoft.Authorization/roleAssignments/$assignment_name")
    assignment="$(az role assignment create --assignee-object-id "$PARTNER_PRINCIPAL" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --name "$assignment_name" \
      --scope "$KEY_VAULT_ID/secrets/$secret" -o json --only-show-errors 2>/dev/null)" || return 1
    jq -e --arg id "${ROLE_ASSIGNMENT_IDS[-1]}" \
      '(.id | ascii_downcase) == ($id | ascii_downcase)' <<<"$assignment" >/dev/null || return 1
  done
  body="$(jq -cn --arg reference "$RECORD_ID" \
    '{type:"sample-report",references:[$reference],text:"Please update the sample record."}' | base64 -w0)"
  RECEIVED=may
  node_tool partner_message.sh "${KEY_VAULT_ID##*/}" "$PARTNER_GATEWAY" "$PARTITION" \
    "$APPLICATION" "$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE" "$body" >/dev/null ||
    return 1
  response="$NODE_OUTPUT"
  jq -e '.httpStatus == 202 and (.messageId | type == "string") and
    (.status | type == "string")' <<<"$response" >/dev/null || return 1
  remove_roles || return 1
  ROLE_ASSIGNMENT_IDS=()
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
  FLOW_DEADLINE=$((CP_DEADLINE - 1200))
  CP_RUN_ID="$1"
  export CP_RUN_ID
  SITE_STACK="cp-site-$1"
  [ "$(cp_stack_state "$SITE_STACK" "$RG_SITE")" = succeeded ] || return 1
  cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied |
    jq -e '. == true or . == "true"' >/dev/null || return 1
  [ "$(cp_stack_state cp-cloud "$RG_CLOUD")" = succeeded ] || return 1
  [ "$(cp_stack_state cp-platform "$RG_PLATFORM")" = succeeded ] || return 1
  site_load_stack_settings
  site_load_platform_values
  SITE_RELEASE_JSON="$(site_read_release)"
  CP_GENERATION="$(cp_generation "$SITE_STACK" "$RG_SITE")"
  prepare_cleanup_parameters
  RUN_ID="t$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  REMOTE_DIR="/root/tier-a-link-loss-$RUN_ID"
  NSG="nsg-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-nodes"
  find_endpoint
  local rule closed result
  cp_stack_output "$SITE_STACK" "$RG_SITE" siteContract |
    jq -e --arg host "$CP_SERVICE_BUS_HOST" '.exchangeNamespace == $host' >/dev/null || return 1
  partner_preflight
  check_cloud_images
  rule="$(rule_read)"
  RULE_ORIGINAL="$(jq -er '.destinationAddressPrefix | strings | select(length > 0)' <<<"$rule")"
  jq -e --arg prefix "$CP_PRIVATE_ENDPOINT_PREFIX" \
    '.access == "Allow" and .direction == "Outbound" and .priority == 100 and
     .provisioningState == "Succeeded" and
     .destinationAddressPrefix == $prefix and ((.destinationAddressPrefixes // []) | length == 0)' \
    <<<"$rule" >/dev/null || return 1
  NODE_TIMEOUT=180
  wait_probe open || return 1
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
  COMMITTER_STARTED=true
  node_tool sample_commit.sh login "$RUN_ID" >/dev/null
  result="$NODE_OUTPUT"
  jq -e '.action == "login" and .job == "complete"' <<<"$result" >/dev/null
  node_tool sample_commit.sh prepare "$RUN_ID" >/dev/null
  result="$NODE_OUTPUT"
  jq -e '.action == "prepare" and .job == "complete" and
    (.result.outcome == "prepared" or .result.outcome == "unchanged")' <<<"$result" >/dev/null
  RECORD_ID=sample-record:R-17
  wait_probe open
  STARTED_AT="$(jq -er '.time' <<<"$PROBE_OUTPUT")"
  PAUSE_STARTED=true
  phase_start pause
  phase_wait pause 300
  phase_start idle
  phase_wait idle 300
  partner_submit
  phase_start received
  phase_wait received 1020
  [ -n "$CORRELATION_ID" ] || return 1
  FAULT_STARTED=true
  rule_set Deny "$SERVICE_BUS_IP/32"
  wait_probe blocked
  node_tool link_loss.sh close-connections "$RUN_ID" >/dev/null
  closed="$NODE_OUTPUT"
  CLOSED_AT="$(jq -er --arg run "$RUN_ID" 'select(.action == "close-connections" and
    .run == $run and .outcome == "closed" and .state == "running" and .after > .before) |
    .closedAt | strings' <<<"$closed")"
  probe
  jq -e '.ports["5671"] == "blocked"' <<<"$PROBE_OUTPUT" >/dev/null
  phase_start resume
  phase_wait resume 2400
  [ -n "$DECISION_ID" ] || return 1
  probe
  jq -e '.ports["5671"] == "blocked"' <<<"$PROBE_OUTPUT" >/dev/null
  ENDED_AT="$(jq -er '.time' <<<"$PROBE_OUTPUT")"
  rule_set Allow "$RULE_ORIGINAL"
  FAULT_STARTED=false
  wait_probe open 120
  phase_start delivery
  phase_wait delivery 1080
}

main "$@"
