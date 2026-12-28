#!/usr/bin/env bash
# Usage: ./deploy.sh link-loss-check <run>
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
CLEANUP_PARAMETER_DIR=""
SITE_RELEASE_JSON=""
NODE_TIMEOUT=1200
NODE_PID=""
NODE_OUTPUT_FILE=""
NODE_ERROR_FILE=""
NODE_OUTPUT=""
CALL_OUTPUT=""
CALL_RELEASE=false
CALL_TIER_A=false
CALL_INTERRUPT_DIR=""
PROBE_OUTPUT=""
FLOW_DEADLINE=0
CLEANUP_MODE=false
PARTNER_PRINCIPAL=""
KEY_VAULT_ID=""
PARTNER_GATEWAY=""
PARTITION=""
APPLICATION=""
STEP_NAMES=(
  "Tier A checks" "test keys" "open test cases closed" "exchange reachable before" "intake paused"
  "partner message submitted" "message received on site" "kill switch on"
  "exchange blocked" "gateway connections closed" "proposal during the fault"
  "no delivery during the fault" "fault ended" "kill switch off"
  "exchange reachable after" "delivered once"
)
STEP_OUTCOMES=()
STEP_DURATIONS=()
STEP_INDEX=0
CURRENT_STEP=""
CURRENT_STEP_STARTED=0
CURRENT_CHECKPOINT=""
CALL_ERROR=""

begin_step() {
  CURRENT_STEP="$1"
  CURRENT_STEP_STARTED=$SECONDS
  checkpoint "$1"
}

checkpoint() {
  CURRENT_CHECKPOINT="$1"
  CALL_ERROR=""
}

record_step() {
  local outcome="$1" minutes
  minutes="$(awk -v seconds="$((SECONDS - CURRENT_STEP_STARTED))" \
    'BEGIN { printf "%.2f", seconds / 60 }')"
  STEP_OUTCOMES[STEP_INDEX]="$outcome"
  STEP_DURATIONS[STEP_INDEX]="${minutes}m"
  STEP_INDEX=$((STEP_INDEX + 1))
  CURRENT_STEP=""
}

print_step_table() {
  local index
  for index in "${!STEP_NAMES[@]}"; do
    printf '%s\t%s\t%s\n' "${STEP_NAMES[index]}" \
      "${STEP_OUTCOMES[index]:-not run}" "${STEP_DURATIONS[index]:--}"
  done | cp_table "Step" "Outcome" "Duration (minutes)"
}

az() {
  timeout -k 1 "${CP_AZ_TIMEOUT:-1200}" az "$@"
}
export -f az

capture_descendants() {
  local pid="$1" child stat IFS=$' \t\n'
  for child in $(ps -o pid= --ppid "$pid"); do
    capture_descendants "$child"
    if { read -r stat <"/proc/$child/stat"; } 2>/dev/null; then
      stat="${stat##*) }"
      set -- $stat
      DESCENDANTS+=("$child:${20}")
    fi
  done
}

capture_leaves() {
  local pid="$1" child children stat IFS=$' \t\n'
  children="$(ps -o pid= --ppid "$pid" || true)"
  if [ -z "$children" ]; then
    if { read -r stat <"/proc/$pid/stat"; } 2>/dev/null; then
      stat="${stat##*) }"
      set -- $stat
      LEAVES+=("$pid:${20}")
    fi
  else
    for child in $children; do capture_leaves "$child"; done
  fi
}

kill_recorded() {
  local signal="$1" entry pid started stat IFS=$' \t\n'
  shift
  for entry in "$@"; do
    pid="${entry%%:*}"
    started="${entry#*:}"
    if { read -r stat <"/proc/$pid/stat"; } 2>/dev/null; then
      stat="${stat##*) }"
      set -- $stat
      [ "${20:-}" != "$started" ] || kill "-$signal" "$pid" 2>/dev/null || true
    fi
  done
}

recorded_alive() {
  local entry pid started stat IFS=$' \t\n'
  for entry in "$@"; do
    pid="${entry%%:*}"
    started="${entry#*:}"
    if { read -r stat <"/proc/$pid/stat"; } 2>/dev/null; then
      stat="${stat##*) }"
      set -- $stat
      if [ "${20:-}" = "$started" ] && [ "${1:-}" != Z ]; then return 0; fi
    fi
  done
  return 1
}

stop_call() {
  local child deadline entry IFS=$' \t\n'
  local -a DESCENDANTS=() LEAVES=()
  if [ -z "$NODE_PID" ]; then
    if [ -n "$NODE_OUTPUT_FILE" ]; then rm -f -- "$NODE_OUTPUT_FILE"; NODE_OUTPUT_FILE=""; fi
    if [ -n "$NODE_ERROR_FILE" ]; then rm -f -- "$NODE_ERROR_FILE"; NODE_ERROR_FILE=""; fi
    if [ -n "$CALL_INTERRUPT_DIR" ]; then rm -rf -- "$CALL_INTERRUPT_DIR"; CALL_INTERRUPT_DIR=""; fi
    return 0
  fi
  capture_descendants "$NODE_PID"
  if [ "$CALL_RELEASE" = true ]; then
    # Let the release helper unwind and deallocate a machine it started.
    for child in $(ps -o pid= --ppid "$NODE_PID"); do capture_leaves "$child"; done
    CP_INTERRUPT_FILE="$CALL_INTERRUPT_DIR/interrupted" cp_interrupt_request
    kill -TERM "$NODE_PID" 2>/dev/null || true
    kill_recorded TERM "${LEAVES[@]}"
    sleep 1
    kill_recorded KILL "${LEAVES[@]}"
  else
    for entry in "${DESCENDANTS[@]}"; do
      kill -TERM "${entry%%:*}" 2>/dev/null || true
    done
    if [ "$CALL_TIER_A" != true ]; then
      kill -TERM -- "-$NODE_PID" 2>/dev/null || true
    fi
  fi
  if [ "$CALL_RELEASE" = true ] || [ "$CALL_TIER_A" = true ]; then
    deadline=$((SECONDS + 120))
    if (( ${CP_DEADLINE:-0} > 0 && deadline > CP_DEADLINE - 120 )); then
      deadline=$((CP_DEADLINE - 120))
    fi
    if [ "$CALL_TIER_A" = true ] && (( deadline > SECONDS + 5 )); then
      deadline=$((SECONDS + 5))
    fi
    # Waiting for the group would also wait for detached, uncooperative children.
    while (( SECONDS < deadline )) &&
      { kill -0 "$NODE_PID" 2>/dev/null ||
        { [ "$CALL_RELEASE" = true ] && recorded_alive "${DESCENDANTS[@]}"; }; }; do
      sleep 0.1
    done
  fi
  capture_descendants "$NODE_PID"
  # The job may have exited while descendants still occupy its process group.
  kill -KILL -- "-$NODE_PID" 2>/dev/null || true
  kill_recorded KILL "${DESCENDANTS[@]}"
  wait "$NODE_PID" 2>/dev/null || true
  NODE_PID=""
  if [ -n "$NODE_OUTPUT_FILE" ]; then rm -f -- "$NODE_OUTPUT_FILE"; NODE_OUTPUT_FILE=""; fi
  if [ -n "$NODE_ERROR_FILE" ]; then rm -f -- "$NODE_ERROR_FILE"; NODE_ERROR_FILE=""; fi
  if [ -n "$CALL_INTERRUPT_DIR" ]; then rm -rf -- "$CALL_INTERRUPT_DIR"; CALL_INTERRUPT_DIR=""; fi
  CALL_RELEASE=false
  CALL_TIER_A=false
}

bounded_call() {
  local limit="$1" response pid deadline result size error_size
  shift
  CALL_ERROR=""
  deadline=$((SECONDS + limit))
  if [ "$CLEANUP_MODE" = false ] && (( FLOW_DEADLINE > 0 && deadline > FLOW_DEADLINE )); then
    deadline=$FLOW_DEADLINE
  fi
  if (( deadline <= SECONDS )); then CALL_ERROR="CLI-124"; return 124; fi
  NODE_OUTPUT_FILE="$(mktemp)" || return 1
  NODE_ERROR_FILE="$(mktemp)" || { rm -f -- "$NODE_OUTPUT_FILE"; NODE_OUTPUT_FILE=""; return 1; }
  if [ "$CALL_RELEASE" = true ]; then
    CALL_INTERRUPT_DIR="$(mktemp -d)" || {
      rm -f -- "$NODE_OUTPUT_FILE" "$NODE_ERROR_FILE"
      NODE_OUTPUT_FILE=""
      NODE_ERROR_FILE=""
      return 1
    }
  fi
  set -m
  ( CP_AZ_TIMEOUT=$((deadline - SECONDS)); export CP_AZ_TIMEOUT
    if [ "$CALL_RELEASE" = true ]; then
      CP_INTERRUPT_FILE="$CALL_INTERRUPT_DIR/interrupted"; export CP_INTERRUPT_FILE
    fi
    "$@" ) \
    >"$NODE_OUTPUT_FILE" 2>"$NODE_ERROR_FILE" &
  pid=$!
  NODE_PID=$pid
  set +m
  while true; do
    size="$(wc -c <"$NODE_OUTPUT_FILE")"
    error_size="$(wc -c <"$NODE_ERROR_FILE")"
    if (( size > 131072 || error_size > 131072 || SECONDS >= deadline )); then
      stop_call
      CALL_ERROR="CLI-124"
      return 124
    fi
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done
  result=0
  wait "$pid" || result=$?
  size="$(wc -c <"$NODE_OUTPUT_FILE")"
  error_size="$(wc -c <"$NODE_ERROR_FILE")"
  if (( size > 131072 || error_size > 131072 || SECONDS >= deadline )); then
    stop_call
    CALL_ERROR="CLI-124"
    return 124
  fi
  NODE_PID=""
  if [ -n "$CALL_INTERRUPT_DIR" ]; then rm -rf -- "$CALL_INTERRUPT_DIR"; CALL_INTERRUPT_DIR=""; fi
  CALL_RELEASE=false
  CALL_TIER_A=false
  response="$(cat "$NODE_OUTPUT_FILE"; printf '.')"
  response="${response%.}"
  if (( result != 0 )); then
    CALL_ERROR="$(python3 -c '
import re
import sys

with open(sys.argv[1], encoding="utf-8", errors="replace") as error:
    text = error.read()
patterns = (
    r"\"code\"\s*:\s*\"([A-Za-z][A-Za-z0-9._-]{0,63})\"",
    r"ERROR:\s*\(([A-Za-z][A-Za-z0-9._-]{0,63})\)",
    r"(?i)(?:http|status(?: code)?)\s*[:= ]\s*([1-5][0-9]{2})\b",
    r"\"errorType\"\s*:\s*\"([A-Za-z][A-Za-z0-9._-]{0,63})\"",
)
known_codes = {
    "AnotherOperationInProgress", "AuthorizationFailed", "BadGateway", "BadRequest", "Conflict", "DeploymentFailed",
    "DeploymentStackNotFound", "DeploymentStackOperationInProgress", "Forbidden", "GatewayTimeout", "InternalServerError",
    "InvalidAuthenticationToken", "InvalidParameter", "InvalidRequestContent", "InvalidTemplate",
    "LinkedAuthorizationFailed", "MissingSubscriptionRegistration", "NotFound",
    "OperationNotAllowed", "RequestTimeout", "ResourceExists", "ResourceGroupNotFound",
    "ResourceNotFound", "ResourceNotReady", "ScopeLocked", "ServiceUnavailable",
    "SubscriptionNotFound", "TooManyRequests", "Unauthorized",
}
for pattern in patterns:
    match = re.search(pattern, text)
    if match and (match.group(1) in known_codes or re.fullmatch(r"[1-5][0-9]{2}", match.group(1))):
        print(match.group(1))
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
    print(code or "CLI-" + sys.argv[2])
' "$NODE_ERROR_FILE" "$result")" || CALL_ERROR="CLI-$result"
  fi
  rm -f -- "$NODE_OUTPUT_FILE" "$NODE_ERROR_FILE"
  NODE_OUTPUT_FILE=""
  NODE_ERROR_FILE=""
  (( result == 0 )) || return "$result"
  CALL_OUTPUT="${response%$'\n'}"
}

# Sleeps in a bounded call, so that a signal can interrupt the wait. SECONDS counts whole
# seconds of the wall clock, so a limit of the delay plus one second can run out before a sleep
# that started late in a second has been seen to end; the limit leaves five seconds of margin.
bounded_sleep() {
  bounded_call "$(($1 + 5))" sleep "$1"
}

# Run Command runs a script without an interpreter line with /bin/sh, which refuses
# `set -o pipefail`, so every script starts with the bash interpreter line.
node_script() {
  local result remaining limit="$NODE_TIMEOUT"
  if declare -F cp_remaining >/dev/null; then
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 75
    (( remaining < limit )) && limit="$remaining"
  fi
  CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$limit" bounded_call "$limit" cp_vm_run_command \
    "$RG_SITE" "$(site_node_name)" link-loss-check \
    "$(printf '#!/usr/bin/env bash\n%s' "$1")" || return $?
  result="$(jq -er '.value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out' \
    <<<"$CALL_OUTPUT")" || return 1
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
  node_script "$script" >/dev/null || return $?
  output="$NODE_OUTPUT"
  jq -e --arg run "$RUN_ID" '.action == "probe" and .run == $run and .outcome == "ok" and
    .dns == "match" and (.ports["5671"] == "open" or .ports["5671"] == "blocked") and
    (.time | type == "string" and length > 0)' <<<"$output" >/dev/null || return 1
  PROBE_OUTPUT="$output"
}

wait_probe() {
  local wanted="$1" limit="${2:-180}" remaining output NODE_TIMEOUT
  local deadline=$((SECONDS + limit))
  while (( SECONDS < deadline )); do
    remaining=$((deadline - SECONDS))
    NODE_TIMEOUT=$((remaining < 60 ? remaining : 60))
    probe || return $?
    output="$PROBE_OUTPUT"
    if jq -e --arg wanted "$wanted" '.ports["5671"] == $wanted' <<<"$output" >/dev/null; then
      return 0
    fi
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    local delay=$((remaining < 15 ? remaining : 15))
    cp_keep_signed_in
    bounded_sleep "$delay" || return $?
  done
  return 1
}

check_cloud_images() {
  local version expected unit revision current cloud_name_prefix
  cloud_name_prefix="$(cp_name_prefix cloud-zone)" || {
    echo "Could not read the cloud-zone name prefix."
    return 1
  }
  checkpoint "release marker"
  node_script \
    "k3s kubectl -n release-check get configmap release-marker -o 'jsonpath={.data.version}'" >/dev/null ||
    return $?
  version="$NODE_OUTPUT"
  checkpoint "release version"
  cp_release_version_valid "$version" || return 1
  checkpoint "release images"
  CALL_RELEASE=true
  bounded_call 1200 cp_release_images "$version" || return $?
  expected="$CALL_OUTPUT"
  for unit in workflow-host exchange-relay notification-service partner-exchange; do
    checkpoint "cloud revision"
    bounded_call 1200 az containerapp show --name "${cloud_name_prefix}-$unit" --resource-group "$RG_CLOUD" \
      --query properties.latestRevisionName -o tsv --only-show-errors 2>/dev/null || return $?
    revision="$CALL_OUTPUT"
    [[ -n "$revision" && "$revision" != None ]] || return 1
    checkpoint "cloud revision images"
    bounded_call 1200 az containerapp revision show --name "${cloud_name_prefix}-$unit" --resource-group "$RG_CLOUD" \
      --revision "$revision" -o json --only-show-errors 2>/dev/null || return $?
    current="$CALL_OUTPUT"
    checkpoint "cloud image comparison"
    jq -e --arg unit "$unit" --argjson expected "$expected" '
      [.properties.template.containers[]? | select(.name == $unit) | .image] as $images |
      ($images | length == 1) and $images[0] == $expected[$unit]' <<<"$current" >/dev/null ||
      return 1
  done
}

partner_preflight() {
  local name
  checkpoint "partner identity name"
  bounded_call 1200 site_required_output "$SITE_STACK" "$RG_SITE" bootstrapIdentityName || return $?
  name="$CALL_OUTPUT"
  checkpoint "partner identity"
  bounded_call 1200 az identity show --resource-group "$RG_SITE" --name "$name" \
    --query principalId -o tsv --only-show-errors 2>/dev/null || return $?
  PARTNER_PRINCIPAL="$CALL_OUTPUT"
  checkpoint "partner principal"
  [[ "$PARTNER_PRINCIPAL" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  checkpoint "partner vault"
  bounded_call 1200 site_required_output cp-platform "$RG_PLATFORM" keyVaultId || return $?
  KEY_VAULT_ID="$CALL_OUTPUT"
  checkpoint "partner gateway"
  bounded_call 1200 site_required_output cp-cloud "$RG_CLOUD" partnerGatewayHost || return $?
  PARTNER_GATEWAY="$CALL_OUTPUT"
  checkpoint "partner settings"
  cp_partner_directory || return 1
  PARTITION="${CP_PARTNER_PARTITIONS[0]}"
  APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"
  [[ "$PARTITION" =~ ^[A-Za-z0-9_-]{1,64}$ && "$APPLICATION" =~ ^[0-9a-fA-F-]{36}$ ]]
}

install_tools() {
  local script="set -euo pipefail; install -d -m 700 $REMOTE_DIR" path encoded
  for path in link_loss.sh tier_a_e2e.sh user_token_keys.sh sample_commit.sh partner_message.sh; do
    encoded="$(base64 -w0 "$SCRIPT_ROOT/scripts/tier-a/$path")" || return $?
    script+="; printf %s '$encoded' | base64 -d > $REMOTE_DIR/$path; chmod 700 $REMOTE_DIR/$path"
  done
  script+="; printf '{\"installed\":true}\\n'"
  node_script "$script" >/dev/null
}

rule_set() {
  local access="$1" destination="$2" budget="${3:-300}"
  local deadline=$((SECONDS + budget)) remaining rule attempt=0
  while (( SECONDS < deadline && attempt < 3 )); do
    attempt=$((attempt + 1))
    remaining=$((deadline - SECONDS))
    bounded_call "$remaining" az network nsg rule update --resource-group "$RG_SITE" --nsg-name "$NSG" \
      --name kill-switch --access "$access" --destination-address-prefixes "$destination" \
      -o none --only-show-errors >/dev/null 2>&1 || true
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    if bounded_call "$remaining" az network nsg rule show --resource-group "$RG_SITE" \
      --nsg-name "$NSG" --name kill-switch -o json --only-show-errors 2>/dev/null; then
      rule="$CALL_OUTPUT"
    else
      rule='{}'
    fi
    if jq -e --arg access "$access" --arg destination "$destination" \
      '.access == $access and
       ((.destinationAddressPrefix // "") == "" or .destinationAddressPrefix == $destination) and
       ((.destinationAddressPrefixes // []) == [] or .destinationAddressPrefixes == [$destination]) and
       (.destinationAddressPrefix == $destination or .destinationAddressPrefixes == [$destination]) and
       .provisioningState == "Succeeded"' <<<"$rule" >/dev/null; then
      return 0
    fi
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    local delay=$((remaining < 5 ? remaining : 5))
    cp_keep_signed_in
    bounded_sleep "$delay" || return $?
  done
  return 1
}

find_endpoint() {
  local namespace endpoints nic address prefix
  checkpoint "bus namespace"
  bounded_call 1200 site_required_output cp-platform "$RG_PLATFORM" serviceBusNamespaceId || return $?
  namespace="$CALL_OUTPUT"
  checkpoint "bus host"
  bounded_call 1200 site_required_output cp-platform "$RG_PLATFORM" serviceBusHost || return $?
  CP_SERVICE_BUS_HOST="$CALL_OUTPUT"
  checkpoint "endpoint prefix"
  bounded_call 1200 site_required_output cp-platform "$RG_PLATFORM" privateEndpointPrefix || return $?
  prefix="$CALL_OUTPUT"
  checkpoint "endpoint list"
  bounded_call 1200 az network private-endpoint list --resource-group "$RG_PLATFORM" \
    -o json --only-show-errors 2>/dev/null || return $?
  endpoints="$CALL_OUTPUT"
  checkpoint "endpoint search"
  nic="$(jq -er --arg ns "$namespace" '
    [.[] | select(any((.privateLinkServiceConnections // [])[];
      (.privateLinkServiceId | ascii_downcase) == ($ns | ascii_downcase))) |
      .networkInterfaces[]?.id] | select(length == 1) | .[0] | strings' <<<"$endpoints")" || return 1
  checkpoint "endpoint network interface"
  bounded_call 1200 az network nic show --ids "$nic" -o json --only-show-errors 2>/dev/null || return $?
  checkpoint "endpoint address"
  address="$(jq -er '[.ipConfigurations[]?.privateIPAddress] | select(length == 1) | .[0] | strings' \
    <<<"$CALL_OUTPUT")" || return 1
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
    "$budget" "$CORRELATION_ID" >/dev/null || return $?
  result="$NODE_OUTPUT"
  jq -e --arg run "$RUN_ID" --arg phase "$phase" \
    '.action == "start" and .run == $run and .phase == $phase and .outcome == "started"' \
    <<<"$result" >/dev/null
}

phase_failure() {
  local phase="$1" result="$2" code
  code="$(jq -r '
    [.lines[] | select(.outcome == "failed")] | last | .code //
    "unknown" | if IN(
      "arguments", "configuration", "trust-unavailable", "service-unavailable",
      "timestamp-invalid", "invalid-response", "intake-already-off",
      "case-opened-while-paused", "no-received", "no-case", "multiple-cases",
      "decision-count", "terminal-state", "delivered-during-fault", "no-delivery",
      "duplicate-delivery", "queue-record-invalid", "queue-before-fault",
      "record-invalid", "pagination-invalid", "case-response-invalid",
      "etag-missing", "version-invalid", "timeout", "service-error",
      "site-not-idle", "unexpected-traffic", "ambiguous", "correlation-mismatch"
    ) then . else "unknown" end' <<<"$result")"
  printf '%s failed: %s\n' "$phase" "$code"
}

phase_wait() {
  local phase="$1" limit="$2" started=$SECONDS result state line remaining
  local previous_timeout="$NODE_TIMEOUT"
  local NODE_TIMEOUT
  while (( SECONDS - started < limit )); do
    remaining=$((limit - (SECONDS - started)))
    NODE_TIMEOUT=$((remaining < previous_timeout ? remaining : previous_timeout))
    node_tool link_loss.sh status "$RUN_ID" "$phase" >/dev/null || return $?
    result="$NODE_OUTPUT"
    jq -e --arg run "$RUN_ID" --arg phase "$phase" \
      '.action == "status" and .run == $run and .phase == $phase and .outcome == "ok" and
       (.lines | type == "array")' <<<"$result" >/dev/null || return 1
    while IFS= read -r line; do
      [ -n "$line" ] || continue
      if [ "$phase" = resume ] && [ "$(jq -r '.step' <<<"$line")" = decision ] &&
        [ "$(jq -r '.outcome' <<<"$line")" = passed ]; then
        local candidate
        candidate="$(jq -r '.decisionId // empty | strings' <<<"$line")"
        cp_generated_id_ok "$candidate" || { echo "Invalid decisionId." >&2; return 1; }
        DECISION_ID="$candidate"
      fi
      if [ "$(jq -r '.step' <<<"$line")" = received ] &&
        [ "$(jq -r '.outcome' <<<"$line")" = passed ]; then
        CORRELATION_ID="$(jq -r '.correlationId // empty | strings' <<<"$line")"
        cp_generated_id_ok "$CORRELATION_ID" || { echo "Invalid correlationId." >&2; return 1; }
      fi
    done < <(jq -c '.lines[]' <<<"$result")
    if [ "$phase" = resume ] && [ "$CURRENT_STEP" = "proposal during the fault" ] &&
      jq -e --arg run "$RUN_ID" '
        any(.lines[]; .run == $run and .phase == "resume" and
          .step == "proposal" and .outcome == "passed")' <<<"$result" >/dev/null; then
      record_step passed
      begin_step "no delivery during the fault"
      checkpoint "resume wait"
    fi
    state="$(jq -r '.state' <<<"$result")"
    if [ "$state" = succeeded ]; then
      jq -e --arg run "$RUN_ID" --arg phase "$phase" '
        all(.lines[]; .run == $run and .phase == $phase) and
        ([.lines[] | select(.step == "phase" and .outcome == "passed")] | length == 1) and
        (if $phase == "restore" then
          (.lines | length == 3) and
          all(.lines[]; .outcome == "passed" and
            (.step == "intake" or .step == "decision" or .step == "phase")) and
          ([.lines[] | select(.step == "intake")] | length == 1) and
          ([.lines[] | select(.step == "intake" and .outcome == "passed" and
            .intake == true and (.changed | type == "boolean"))] | length == 1) and
          ([.lines[] | select(.step == "decision")] | length == 1) and
          ([.lines[] | select(.step == "decision" and .outcome == "passed" and
            (.result == "none" or .result == "rejected" or .result == "terminal"))] | length == 1) and
          ([.lines[] | select(.step == "phase")] | length == 1)
        elif $phase == "resume" then
          ([.lines[] | select(.step == "proposal" and .outcome == "passed")] | length == 1) and
          ([.lines[] | select(.step == "hold" and .outcome == "passed" and .count == 0)] | length == 1)
        else true end)' \
        <<<"$result" >/dev/null || { phase_failure "$phase" "$result"; return 1; }
      printf '%s: passed\n' "$phase"
      return 0
    fi
    if [ "$state" = failed ]; then
      phase_failure "$phase" "$result"
      return 1
    fi
    [ "$state" != missing ] || return 1
    remaining=$((limit - (SECONDS - started)))
    (( remaining > 0 )) || break
    local delay=$((remaining < 10 ? remaining : 10))
    cp_keep_signed_in
    bounded_sleep "$delay" || return $?
  done
  echo "$phase: timed out" >&2
  return 1
}

# Deletes each temporary role assignment and confirms that the list of assignments at its scope
# no longer contains it. The list leaves out principal names, which would need Microsoft Graph
# that the pipeline identity cannot read, and does not use --all, which the CLI refuses together
# with --scope. A deletion can take a moment to show in the list, so the read-back is repeated up
# to three times within its budget.
remove_roles() {
  local id scope failed=0 deadline=$((SECONDS + ${1:-300})) remaining count=${#ROLE_ASSIGNMENT_IDS[@]} budget read_budget
  local read_deadline absent attempt pause="${CP_ROLE_READBACK_PAUSE:-5}"
  for id in "${ROLE_ASSIGNMENT_IDS[@]}"; do
    remaining=$((deadline - SECONDS))
    if (( remaining <= 0 )); then failed=1; continue; fi
    budget=$((remaining / count))
    (( budget > 0 )) || budget=1
    read_budget=$((budget / 2))
    (( read_budget > 0 )) || read_budget=1
    bounded_call "$((budget - read_budget > 0 ? budget - read_budget : 1))" \
      az role assignment delete --ids "$id" --only-show-errors >/dev/null 2>&1 ||
      failed=1
    scope="${id%/providers/Microsoft.Authorization/roleAssignments/*}"
    read_deadline=$((SECONDS + read_budget))
    absent=false
    for attempt in 1 2 3; do
      remaining=$((read_deadline - SECONDS))
      (( remaining > 0 )) || break
      if bounded_call "$remaining" az role assignment list --scope "$scope" \
        --fill-principal-name false -o json --only-show-errors 2>/dev/null &&
        jq -e --arg id "$id" 'type == "array" and
          all(.[]; (.id | type == "string") and
            ((.id | ascii_downcase) != ($id | ascii_downcase)))' <<<"$CALL_OUTPUT" >/dev/null; then
        absent=true
        break
      fi
      remaining=$((read_deadline - SECONDS))
      (( attempt < 3 && remaining > pause )) || break
      bounded_sleep "$pause" || break
    done
    [ "$absent" = true ] || failed=1
    count=$((count - 1))
  done
  return "$failed"
}

restore_configuration() (
  local deadline=$((SECONDS + $1)) remaining parameters="" create_budget result state delay
  trap 'rm -f -- "$parameters"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [ -n "$CLEANUP_PARAMETER_DIR" ]; then
    TMPDIR="$CLEANUP_PARAMETER_DIR"
    export TMPDIR
  fi
  parameters="$(mktemp)" || { echo "not restored (stack local-error)"; return 1; }
  printf '%s\n' "$CLEANUP_PARAMETERS" >"$parameters" || {
    echo "not restored (stack local-error)"; return 1;
  }
  create_budget=$(($1 > 120 ? $1 - 120 : ($1 > 1 ? $1 / 2 : 1)))
  result=0
  bounded_call "$create_budget" az stack group create --name "$SITE_STACK" --resource-group "$RG_SITE" \
    --template-file infra/sites/cloud/main.bicep --parameters "@$parameters" \
    --action-on-unmanage deleteAll --deny-settings-mode none \
    --tags project=agents-on-the-critical-path layer=site "generation=$CP_GENERATION" \
    "run=$CP_RUN_ID" "createdAt=$CP_CREATED_AT" --yes --only-show-errors -o none || result=$?
  if (( result != 0 )); then
    case "$CALL_ERROR" in
      CLI-124|Conflict|409|OperationNotAllowed|AnotherOperationInProgress|DeploymentStackOperationInProgress) ;;
      *) echo "not restored (stack ${CALL_ERROR:-CLI-$result})"; return 1 ;;
    esac
  fi
  while true; do
    remaining=$((deadline - SECONDS))
    if (( remaining <= 0 )); then echo "not restored (time limit)"; return 1; fi
    if ! bounded_call "$((remaining < 30 ? remaining : 30))" az stack group show \
      --name "$SITE_STACK" --resource-group "$RG_SITE" \
      --query provisioningState -o tsv --only-show-errors; then
      if (( SECONDS >= deadline )); then echo "not restored (time limit)"
      else echo "not restored (stack ${CALL_ERROR:-unknown})"; fi
      return 1
    fi
    state="${CALL_OUTPUT,,}"
    case "$state" in
      succeeded) break ;;
      creating|updating|deleting|accepted|running|inprogress|validating|waiting|deploying|\
      canceling|updatingdenyassignments|deletingresources|initializing)
        remaining=$((deadline - SECONDS))
        if (( remaining <= 0 )); then echo "not restored (time limit)"; return 1; fi
        delay=$((remaining < 10 ? remaining : 10))
        sleep "$delay"
        ;;
      failed|canceled|cancelled) echo "not restored (stack $state)"; return 1 ;;
      *) echo "not restored (stack unknown)"; return 1 ;;
    esac
  done
  remaining=$((deadline - SECONDS))
  if (( remaining <= 0 )); then echo "not restored (time limit)"; return 1; fi
  if ! bounded_call "$remaining" az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors; then
    if (( SECONDS >= deadline )); then echo "not restored (time limit)"
    else echo "not restored (stack ${CALL_ERROR:-unknown})"; fi
    return 1
  fi
  if ! jq -e 'type == "array" and all(.[]; .name | type == "string")' \
    <<<"$CALL_OUTPUT" >/dev/null; then
    echo "not restored (stack invalid-readback)"; return 1
  fi
  if jq -e 'any(.[]; .name == "release-tier-a-tests")' <<<"$CALL_OUTPUT" >/dev/null; then
    echo "not restored (test configuration present)"; return 1
  fi
  echo "restored"
)

cleanup_budget() {
  local maximum="$1" reserve="$2"
  CLEANUP_BUDGET=$((CP_DEADLINE - SECONDS - reserve - 1))
  (( CLEANUP_BUDGET <= maximum )) || CLEANUP_BUDGET=$maximum
  (( CLEANUP_BUDGET > 0 ))
}

cleanup() {
  local status=$? original_status=$? stop remaining restore_budget start_budget quiescent=true
  local NODE_TIMEOUT="$NODE_TIMEOUT"
  local configuration_reserve=0
  local rule_result="not required" link_result="not required" intake_result="not required"
  local decision_result="not required"
  local roles_result="not required" committer_result="not required" keys_result="not required"
  local tools_result="not required" configuration_result="not required"
  trap - EXIT HUP INT TERM
  set +e
  if [ -n "$CURRENT_STEP" ]; then
    printf 'Step failed: %s at %s (status %s)%s\n' "$CURRENT_STEP" "$CURRENT_CHECKPOINT" \
      "$original_status" "${CALL_ERROR:+ code $CALL_ERROR}"
    record_step failed
    status=1
  fi
  CLEANUP_MODE=true
  if (( ${CP_DEADLINE:-0} == 0 )); then CP_DEADLINE=$((SECONDS + 1800)); fi
  if [ "$CONFIGURATION_STARTED" = true ]; then configuration_reserve=900; fi
  stop_call
  if [ "$FAULT_STARTED" = true ]; then
    rule_result="restored"
    if ! cleanup_budget 300 "$((80 + configuration_reserve))" || ! rule_set Allow "$RULE_ORIGINAL" "$CLEANUP_BUDGET"; then
      rule_result="not restored"
      echo "Failed to restore the kill-switch rule; manual restoration is required." >&2
      status=1
    else
      FAULT_STARTED=false
    fi
  fi
  if [ "$TOOLS_STARTED" = true ]; then
    link_result="removed"
    if ! cleanup_budget 1200 "$((70 + configuration_reserve))" ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool link_loss.sh remove "$RUN_ID" >/dev/null; } ||
      ! jq -e --arg run "$RUN_ID" '.action == "remove" and .run == $run and
        .outcome == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then
      echo "Failed to stop link-loss jobs; manual recovery is required." >&2
      quiescent=false
      link_result="not removed"
      status=1
    fi
  fi
  if [ "$PAUSE_STARTED" = true ]; then
    intake_result="restored"
    decision_result="not removed"
    if cleanup_budget 480 "$((60 + configuration_reserve))" && (( CLEANUP_BUDGET > 2 )); then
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
        intake_result="not restored"
        status=1
      elif jq -e '[.lines[] | select(.step == "decision" and .result == "none")] | length == 1' \
        <<<"$NODE_OUTPUT" >/dev/null; then
        decision_result="not required"
      else
        decision_result="removed"
      fi
    else
      echo "Failed to start intake restoration; manual recovery is required." >&2
      intake_result="not restored"
      decision_result="not removed"
      status=1
    fi
  fi
  if [ "$PAUSE_STARTED" = true ] && [ "$quiescent" = false ]; then
    echo "Intake restoration remains unconfirmed because jobs may still be running; manual recovery is required." >&2
    intake_result="not restored"
    status=1
  fi
  if [ "${#ROLE_ASSIGNMENT_IDS[@]}" -gt 0 ]; then
    roles_result="removed"
    if ! cleanup_budget 300 "$((50 + configuration_reserve))" || ! remove_roles "$CLEANUP_BUDGET"; then
      roles_result="not removed"
      status=1
    fi
  fi
  if [ "$TOOLS_STARTED" = true ]; then
    if ! cleanup_budget 1200 "$((40 + configuration_reserve))" ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool link_loss.sh remove "$RUN_ID" >/dev/null; } ||
      ! jq -e --arg run "$RUN_ID" '.action == "remove" and .run == $run and
        .outcome == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then
      link_result="not removed"
      status=1
    fi
    if [ "$COMMITTER_STARTED" = true ]; then
      committer_result="removed"
      if ! cleanup_budget 1200 "$((30 + configuration_reserve))" ||
        ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool sample_commit.sh remove "$RUN_ID" >/dev/null; } ||
        ! jq -e '.action == "remove" and .job == "removed"' <<<"$NODE_OUTPUT" >/dev/null; then
        committer_result="not removed"
        status=1
      fi
    fi
    if [ "$KEYS_STARTED" = true ]; then
      keys_result="removed"
      if ! cleanup_budget 1200 "$((20 + configuration_reserve))" ||
        ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_tool user_token_keys.sh remove >/dev/null; } ||
        ! jq -e '.keys == "removed" and .mounted == true and .ready == true' \
          <<<"$NODE_OUTPUT" >/dev/null; then
        keys_result="not removed"
        status=1
      fi
    fi
    tools_result="removed"
    if ! cleanup_budget 1200 "$((10 + configuration_reserve))" ||
      ! { NODE_TIMEOUT=$CLEANUP_BUDGET; node_script "rm -rf -- '$REMOTE_DIR'; printf '{\"removed\":true}\\n'" >/dev/null; } ||
      ! jq -e '.removed == true' <<<"$NODE_OUTPUT" >/dev/null; then
      tools_result="not removed"
      status=1
    fi
  fi
  if [ "$CONFIGURATION_STARTED" = true ]; then
    configuration_result="not restored (stack invalid-parameters)"
    if [ -z "$CLEANUP_PARAMETERS" ]; then
      status=1
    elif ! cleanup_budget 900 0; then
      configuration_result="not restored (time limit)"
      status=1
    elif ! configuration_result="$(restore_configuration "$CLEANUP_BUDGET")"; then
      configuration_result="${configuration_result:-not restored (stack unknown)}"
      status=1
    else
      configuration_result="restored"
    fi
  fi
  printf '%s\t%s\n' \
    "kill switch" "$rule_result" "link-loss jobs" "$link_result" "intake" "$intake_result" \
    "open decision" "$decision_result" \
    "role assignments" "$roles_result" "sample committer" "$committer_result" \
    "user token keys" "$keys_result" "node tools" "$tools_result" \
    "site configuration" "$configuration_result" | cp_table "Cleanup" "Outcome"
  print_step_table
  [ -z "$RUN_ID" ] || echo "Run: $RUN_ID"
  if (( original_status >= 128 )); then status=$original_status; fi
  [ -z "$CLEANUP_PARAMETER_DIR" ] || rm -rf -- "$CLEANUP_PARAMETER_DIR"
  cp_interrupt_cleanup
  exit "$status"
}

partner_vault_probe() {
  local script
  printf -v script 'python3 - %q %q <<'"'"'PY'"'"'\n' "${KEY_VAULT_ID##*/}" "$PARTITION"
  script+=$(cat <<'PY'
import http.client
import json
import re
import sys

result = "unavailable"
try:
    vault, partition = sys.argv[1:]
    if not re.fullmatch(r"[A-Za-z0-9-]{3,24}", vault) or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,64}", partition
    ):
        raise ValueError()
    identity = http.client.HTTPConnection("169.254.169.254", timeout=10)
    identity.request(
        "GET",
        "/metadata/identity/oauth2/token?api-version=2018-02-01"
        "&resource=https%3A%2F%2Fvault.azure.net",
        headers={"Metadata": "true"},
    )
    response = identity.getresponse()
    if response.status != 200:
        raise ValueError()
    token = json.loads(response.read(65537))["access_token"]
    identity.close()
    if not isinstance(token, str) or not token or any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError()
    result = "ready"
    for secret in ("partner-test-issuer", f"partner-test-client-{partition}", "partner-gateway-tls"):
        connection = http.client.HTTPSConnection(f"{vault}.vault.azure.net", timeout=10)
        connection.request(
            "GET", f"/secrets/{secret}?api-version=7.4",
            headers={"Authorization": "Bearer " + token},
        )
        response = connection.getresponse()
        if response.status == 403:
            error = json.loads(response.read(65537))
            detail = error.get("error", {})
            result = (
                "rbac-forbidden"
                if detail.get("code") == "Forbidden"
                and detail.get("innererror", {}).get("code") == "ForbiddenByRbac"
                else "unavailable"
            )
        elif response.status != 200:
            result = "unavailable"
        connection.close()
        if result != "ready":
            break
except Exception:
    result = "unavailable"
print(json.dumps({"status": result}, separators=(",", ":")))
PY
)
  script+=$'\nPY'
  node_script "$script" >/dev/null
}

partner_vault_preflight() {
  local deadline=$((SECONDS + 120)) remaining status attempt=0
  local NODE_TIMEOUT
  while (( SECONDS < deadline && attempt < 8 )); do
    attempt=$((attempt + 1))
    remaining=$((deadline - SECONDS))
    NODE_TIMEOUT=$((remaining < 45 ? remaining : 45))
    partner_vault_probe || return $?
    status="$(jq -er 'select(type == "object" and (keys == ["status"])) |
      .status | select(. == "ready" or . == "rbac-forbidden" or . == "unavailable")' \
      <<<"$NODE_OUTPUT")" || return 1
    [ "$status" != ready ] || return 0
    [ "$status" = rbac-forbidden ] || return 1
    remaining=$((deadline - SECONDS))
    (( remaining > 0 && attempt < 8 )) || break
    local delay=$((remaining < 10 ? remaining : 10))
    cp_keep_signed_in
    bounded_sleep "$delay" || return $?
  done
  return 1
}

partner_submit() {
  local CP_RUN_ID="${CP_RUN_ID:-unavailable}"
  local secret assignment assignment_name body response message_id
  for secret in partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls; do
    checkpoint "partner role name"
    assignment_name="$(python3 -c 'from uuid import uuid4; print(uuid4())')" || return 1
    ROLE_ASSIGNMENT_IDS+=("$KEY_VAULT_ID/secrets/$secret/providers/Microsoft.Authorization/roleAssignments/$assignment_name")
    checkpoint "partner role assignment"
    CP_AZ_RETRY_NO_REPLAY=true bounded_call 1200 az role assignment create \
      --assignee-object-id "$PARTNER_PRINCIPAL" \
      --assignee-principal-type ServicePrincipal --role "Key Vault Secrets User" \
      --name "$assignment_name" --description "cp-run=${CP_RUN_ID}/${RUN_ID}" \
      --scope "$KEY_VAULT_ID/secrets/$secret" -o json --only-show-errors 2>/dev/null || return $?
    assignment="$CALL_OUTPUT"
    checkpoint "partner role confirmation"
    jq -e --arg id "${ROLE_ASSIGNMENT_IDS[-1]}" \
      '(.id | ascii_downcase) == ($id | ascii_downcase)' <<<"$assignment" >/dev/null || return 1
  done
  checkpoint "partner message"
  body="$(jq -cn --arg reference "$RECORD_ID" \
    '{type:"sample-report",references:[$reference],text:"Please update the sample record."}' | base64 -w0)" ||
    return $?
  checkpoint "partner vault preflight"
  partner_vault_preflight || return $?
  RECEIVED=may
  checkpoint "partner message submission"
  node_tool partner_message.sh "${KEY_VAULT_ID##*/}" "$PARTNER_GATEWAY" "$PARTITION" \
    "$APPLICATION" "$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE" "$body" >/dev/null ||
    return $?
  response="$NODE_OUTPUT"
  checkpoint "partner message response"
  jq -e '.httpStatus == 202 and (.status | type == "string")' <<<"$response" >/dev/null || return 1
  message_id="$(jq -r '.messageId // empty | strings' <<<"$response")"
  cp_generated_id_ok "$message_id" || { echo "Invalid messageId." >&2; return 1; }
  checkpoint "partner role removal"
  remove_roles || return $?
  ROLE_ASSIGNMENT_IDS=()
}

read_settings() {
  site_load_stack_settings || return 1
  site_load_platform_values || return 1
  jq -cn \
    --arg mode "$CP_IDENTITY_MODE" --arg issuer "${CP_OIDC_ISSUER_URL:-}" \
    --arg created "${CP_CREATED_AT:-}" --arg cluster "$CP_SITE_CLUSTER_NAME" \
    --arg node "$CP_SITE_NODE_NAME" --arg prefix "$CP_PRIVATE_ENDPOINT_PREFIX" \
    --arg vault_id "$CP_KEY_VAULT_ID" --arg vault_name "$CP_KEY_VAULT_NAME" \
    --arg registry "$CP_REGISTRY_LOGIN_SERVER" --arg token "$CP_PULL_TOKEN_NAME" \
    --arg bus "$CP_SERVICE_BUS_HOST" --arg platform_vnet "$CP_PLATFORM_VNET_ID" \
    --arg cloud_vnet "$CP_CLOUD_VNET_ID" --arg resolver "$CP_RESOLVER_INBOUND_IP" \
    --arg workspace "$CP_LOG_ANALYTICS_WORKSPACE_ID" --argjson queues "$CP_QUEUE_IDS" \
    --arg registry_id "$CP_REGISTRY_ID" --arg registry_data "$CP_REGISTRY_DATA_HOST" \
    '{mode:$mode,issuer:$issuer,created:$created,cluster:$cluster,node:$node,
      prefix:$prefix,vault_id:$vault_id,vault_name:$vault_name,registry:$registry,token:$token,bus:$bus,
      platform_vnet:$platform_vnet,cloud_vnet:$cloud_vnet,resolver:$resolver,workspace:$workspace,
      queues:$queues,registry_id:$registry_id,registry_data:$registry_data}'
}

read_cleanup_parameters() (
  local parameters="" SITE_CUSTOM_DATA=""
  trap 'rm -f -- "$parameters" "$SITE_CUSTOM_DATA"' EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [ -n "$CLEANUP_PARAMETER_DIR" ]; then
    TMPDIR="$CLEANUP_PARAMETER_DIR"
    export TMPDIR
  fi
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_prepare "$CP_RUN_ID" >&2 || return 1
  parameters="$(mktemp)" || return 1
  site_build_parameters true "${CP_OIDC_ISSUER_URL:-}" "$SITE_RELEASE_JSON" "$parameters" >&2 ||
    return 1
  jq -c . "$parameters"
)

load_settings() {
  checkpoint "settings read"
  bounded_call 1200 read_settings || return $?
  local settings="$CALL_OUTPUT"
  checkpoint "settings identity mode"
  CP_IDENTITY_MODE="$(jq -er '.mode' <<<"$settings")" || return $?
  checkpoint "settings issuer"
  CP_OIDC_ISSUER_URL="$(jq -r '.issuer' <<<"$settings")" || return $?
  checkpoint "settings creation time"
  CP_CREATED_AT="$(jq -r '.created' <<<"$settings")" || return $?
  checkpoint "settings cluster"
  CP_SITE_CLUSTER_NAME="$(jq -er '.cluster' <<<"$settings")" || return $?
  checkpoint "settings node"
  CP_SITE_NODE_NAME="$(jq -er '.node' <<<"$settings")" || return $?
  checkpoint "settings endpoint prefix"
  CP_PRIVATE_ENDPOINT_PREFIX="$(jq -er '.prefix' <<<"$settings")" || return $?
  checkpoint "settings vault ID"
  CP_KEY_VAULT_ID="$(jq -er '.vault_id' <<<"$settings")" || return $?
  checkpoint "settings vault name"
  CP_KEY_VAULT_NAME="$(jq -er '.vault_name' <<<"$settings")" || return $?
  checkpoint "settings registry"
  CP_REGISTRY_LOGIN_SERVER="$(jq -er '.registry' <<<"$settings")" || return $?
  checkpoint "settings pull token name"
  CP_PULL_TOKEN_NAME="$(jq -er '.token' <<<"$settings")" || return $?
  checkpoint "settings bus host"
  CP_SERVICE_BUS_HOST="$(jq -er '.bus' <<<"$settings")" || return $?
  checkpoint "settings platform network"
  CP_PLATFORM_VNET_ID="$(jq -er '.platform_vnet' <<<"$settings")" || return $?
  checkpoint "settings cloud network"
  CP_CLOUD_VNET_ID="$(jq -er '.cloud_vnet' <<<"$settings")" || return $?
  checkpoint "settings resolver"
  CP_RESOLVER_INBOUND_IP="$(jq -er '.resolver' <<<"$settings")" || return $?
  checkpoint "settings workspace"
  CP_LOG_ANALYTICS_WORKSPACE_ID="$(jq -er '.workspace' <<<"$settings")" || return $?
  checkpoint "settings queues"
  CP_QUEUE_IDS="$(jq -ec '.queues' <<<"$settings")" || return $?
  checkpoint "settings registry ID"
  CP_REGISTRY_ID="$(jq -er '.registry_id' <<<"$settings")" || return $?
  checkpoint "settings registry data host"
  CP_REGISTRY_DATA_HOST="$(jq -er '.registry_data' <<<"$settings")" || return $?
  export CP_IDENTITY_MODE CP_OIDC_ISSUER_URL CP_CREATED_AT CP_SITE_CLUSTER_NAME CP_SITE_NODE_NAME
  export CP_PRIVATE_ENDPOINT_PREFIX CP_KEY_VAULT_ID CP_KEY_VAULT_NAME CP_REGISTRY_LOGIN_SERVER
  export CP_PULL_TOKEN_NAME CP_SERVICE_BUS_HOST CP_PLATFORM_VNET_ID CP_CLOUD_VNET_ID
  export CP_RESOLVER_INBOUND_IP CP_LOG_ANALYTICS_WORKSPACE_ID CP_QUEUE_IDS CP_REGISTRY_ID CP_REGISTRY_DATA_HOST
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
  [ "$#" -eq 1 ] && cp_run_id_ok "$1" || {
    echo "Usage: ./deploy.sh link-loss-check <run>" >&2
    return 1
  }
  cp_init || return 1
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  cp_deadline 110
  FLOW_DEADLINE=$((SECONDS + $(cp_remaining) - 1800))
  trap cleanup EXIT
  trap 'exit 129' HUP
  trap 'exit 130' INT
  trap 'exit 143' TERM
  begin_step "Tier A checks"
  CP_RUN_ID="$1"
  export CP_RUN_ID
  SITE_STACK="cp-site-$1"
  checkpoint "site stack"
  bounded_call 1200 cp_stack_state "$SITE_STACK" "$RG_SITE" || return $?
  [ "$CALL_OUTPUT" = succeeded ] || return 1
  check_site_kill_switch || return 1
  checkpoint "cluster configuration"
  bounded_call 1200 cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied || return $?
  jq -e '. == true or . == "true"' <<<"$CALL_OUTPUT" >/dev/null || return 1
  checkpoint "cloud stack"
  bounded_call 1200 cp_stack_state cp-cloud "$RG_CLOUD" || return $?
  [ "$CALL_OUTPUT" = succeeded ] || return 1
  checkpoint "platform stack"
  bounded_call 1200 cp_stack_state cp-platform "$RG_PLATFORM" || return $?
  [ "$CALL_OUTPUT" = succeeded ] || return 1
  load_settings || return $?
  checkpoint "site release"
  bounded_call 1200 site_read_release || return $?
  SITE_RELEASE_JSON="$CALL_OUTPUT"
  checkpoint "generation"
  bounded_call 1200 cp_generation "$SITE_STACK" "$RG_SITE" || return $?
  CP_GENERATION="$CALL_OUTPUT"
  checkpoint "site profile"
  bounded_call 1200 az stack group show --name "$SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.profile.value -o json --only-show-errors || return $?
  jq -e '. == "lean"' <<<"$CALL_OUTPUT" >/dev/null || return 1
  checkpoint "agent nodes"
  bounded_call 1200 cp_stack_output "$SITE_STACK" "$RG_SITE" agentNodeNames || return $?
  jq -e 'type == "array" and length == 0' <<<"$CALL_OUTPUT" >/dev/null || return 1
  checkpoint "cleanup parameters"
  CLEANUP_PARAMETER_DIR="$(mktemp -d)" || return 1
  bounded_call 1200 read_cleanup_parameters || return $?
  CLEANUP_PARAMETERS="$CALL_OUTPUT"
  checkpoint "run ID"
  RUN_ID="t$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')" || return $?
  REMOTE_DIR="/root/tier-a-link-loss-$RUN_ID"
  NSG="nsg-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-nodes"
  find_endpoint || return $?
  local rule closed result
  checkpoint "site contract"
  bounded_call 1200 cp_stack_output "$SITE_STACK" "$RG_SITE" siteContract || return $?
  jq -e --arg host "$CP_SERVICE_BUS_HOST" '.exchangeNamespace == $host' <<<"$CALL_OUTPUT" >/dev/null || return 1
  partner_preflight || return $?
  check_cloud_images || return $?
  checkpoint "kill switch rule"
  bounded_call 1200 az network nsg rule show --resource-group "$RG_SITE" --nsg-name "$NSG" \
    --name kill-switch -o json --only-show-errors 2>/dev/null || return $?
  rule="$CALL_OUTPUT"
  RULE_ORIGINAL="$CP_PRIVATE_ENDPOINT_PREFIX"
  if ! jq -e --arg prefix "$CP_PRIVATE_ENDPOINT_PREFIX" \
    '.access == "Allow" and .direction == "Outbound" and .priority == 100 and
     .provisioningState == "Succeeded" and
     ((.destinationAddressPrefix // "") == "" or .destinationAddressPrefix == $prefix) and
     ((.destinationAddressPrefixes // []) == [] or .destinationAddressPrefixes == [$prefix]) and
     (.destinationAddressPrefix == $prefix or .destinationAddressPrefixes == [$prefix])' \
    <<<"$rule" >/dev/null 2>&1; then
    echo 'The site kill-switch rule is not in its expected state; run ./deploy.sh site-up <run> with the same run ID before retrying.' >&2
    return 1
  fi
  checkpoint "probe before"
  wait_probe open || return $?
  CONFIGURATION_STARTED=true
  CALL_TIER_A=true
  checkpoint "tier A test"
  TIER_A_TEST_KEEP_CONFIGURATION=true TIER_A_TEST_RUN="$RUN_ID" \
    bounded_call 1800 bash "$SCRIPT_ROOT/scripts/azure-ops.d/tier-a-test.sh" "$1" || return $?
  record_step passed
  begin_step "test keys"
  TOOLS_STARTED=true
  checkpoint "install tools"
  install_tools || return $?
  KEYS_STARTED=true
  checkpoint "create keys"
  node_tool user_token_keys.sh create >/dev/null || return $?
  COMMITTER_STARTED=true
  checkpoint "committer login"
  node_tool sample_commit.sh login "$RUN_ID" >/dev/null || return $?
  result="$NODE_OUTPUT"
  jq -e '.action == "login" and .job == "complete"' <<<"$result" >/dev/null || return $?
  checkpoint "committer prepare"
  node_tool sample_commit.sh prepare "$RUN_ID" >/dev/null || return $?
  result="$NODE_OUTPUT"
  jq -e '.action == "prepare" and .job == "complete" and
    (.result.outcome == "prepared" or .result.outcome == "unchanged")' <<<"$result" >/dev/null || return $?
  RECORD_ID=sample-record:R-17
  record_step passed
  begin_step "open test cases closed"
  NODE_OUTPUT=""
  checkpoint "close test cases"
  node_tool tier_a_e2e.sh close "$RUN_ID" >/dev/null || true
  if ! jq -e --arg run "$RUN_ID" '
    .run == $run and .step == "cleanup" and .outcome == "passed" and
    (.closedCases | type == "number" and floor == . and . >= 0)
  ' <<<"$NODE_OUTPUT" >/dev/null 2>&1; then
    return 1
  fi
  record_step passed
  begin_step "exchange reachable before"
  checkpoint "probe before"
  wait_probe open || return $?
  STARTED_AT="$(jq -er '.time' <<<"$PROBE_OUTPUT")" || return $?
  record_step passed
  begin_step "intake paused"
  PAUSE_STARTED=true
  checkpoint "pause start"
  phase_start pause || return $?
  checkpoint "pause wait"
  phase_wait pause 300 || return $?
  checkpoint "idle start"
  phase_start idle || return $?
  checkpoint "idle wait"
  phase_wait idle 300 || return $?
  record_step passed
  begin_step "partner message submitted"
  checkpoint "partner submission"
  if partner_submit
  then
    record_step passed
  else
    return $?
  fi
  begin_step "message received on site"
  checkpoint "received start"
  phase_start received || return $?
  checkpoint "received wait"
  phase_wait received 1020 || return $?
  [ -n "$CORRELATION_ID" ] || return 1
  record_step passed
  begin_step "kill switch on"
  FAULT_STARTED=true
  checkpoint "deny rule"
  rule_set Deny "$SERVICE_BUS_IP/32" || return $?
  record_step passed
  begin_step "exchange blocked"
  checkpoint "blocked probe"
  wait_probe blocked || return $?
  record_step passed
  begin_step "gateway connections closed"
  checkpoint "close connections"
  node_tool link_loss.sh close-connections "$RUN_ID" >/dev/null || return $?
  closed="$NODE_OUTPUT"
  CLOSED_AT="$(jq -er --arg run "$RUN_ID" 'select(.action == "close-connections" and
    .run == $run and .outcome == "closed" and .state == "running" and .after > .before) |
    .closedAt | strings' <<<"$closed")" || return $?
  checkpoint "closed probe"
  probe || return $?
  jq -e '.ports["5671"] == "blocked"' <<<"$PROBE_OUTPUT" >/dev/null || return $?
  record_step passed
  begin_step "proposal during the fault"
  checkpoint "resume start"
  phase_start resume || return $?
  checkpoint "resume wait"
  phase_wait resume 2400 || return $?
  checkpoint "decision"
  [ -n "$DECISION_ID" ] || return 1
  record_step passed
  begin_step "fault ended"
  checkpoint "fault end probe"
  probe || return $?
  jq -e '.ports["5671"] == "blocked"' <<<"$PROBE_OUTPUT" >/dev/null || return $?
  ENDED_AT="$(jq -er '.time' <<<"$PROBE_OUTPUT")" || return $?
  record_step passed
  begin_step "kill switch off"
  checkpoint "allow rule"
  rule_set Allow "$RULE_ORIGINAL" || return $?
  FAULT_STARTED=false
  record_step passed
  begin_step "exchange reachable after"
  checkpoint "probe after"
  wait_probe open 120 || return $?
  record_step passed
  begin_step "delivered once"
  checkpoint "delivery start"
  phase_start delivery || return $?
  checkpoint "delivery wait"
  phase_wait delivery 1080 || return $?
  record_step passed
}

exec > >(cp_sanitise | sed -u -E 's/r[0-9a-f]{6}/<run>/g') 2>&1
main "$@"
