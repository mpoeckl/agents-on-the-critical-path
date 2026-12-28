#!/usr/bin/env bash
# Shared implementation for the cloud site commands.
# shellcheck shell=bash
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

SITE_STACK=""
SITE_CREATED=false
SITE_PHASE="initialisation"
SITE_PARAMETERS=""
SITE_CUSTOM_DATA=""
SITE_CREDENTIALS=""
CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"

site_wait_transient_error() {
  local error="$1"
  grep -Eiq 'AuthorizationFailed|Forbidden|Invalid(Input|Template|ResourceType)|BadRequest|QuotaExceeded|NotFound' <<<"$error" && return 1
  grep -Eiq 'HCRP409' <<<"$error" && return 0
  if grep -Eiq 'Conflict|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+409([^0-9]|$)' <<<"$error"; then
    grep -Eiq 'OperationInProgress|(^|:[[:space:]]*|another[[:space:]]+|an?[[:space:]]+|the[[:space:]]+)operation([[:space:]]+(on|for)[[:space:]]+(this|the|same)[[:space:]]+resource)?[[:space:]]+(is[[:space:]]+)?((already|currently)[[:space:]]+)?in[[:space:]]+progress' <<<"$error"
    return
  fi
  grep -Eiq 'TooManyRequests|Throttl(ed|ing)|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+429([^0-9]|$)|InternalServerError|ServiceUnavailable|BadGateway|GatewayTimeout|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+5[0-9]{2}([^0-9]|$)|OperationInProgress|connection (reset|aborted)|ConnectionResetError|remote end closed connection' <<<"$error"
}

site_wait_progress() {
  local CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error
  cp_wait_progress "$@"
}

site_wait_error_message() {
  local message
  message="$(cp_wait_error_message "$1")"
  if [[ "${CP_WAIT_TRANSIENT_PREDICATE:-}" == site_wait_transient_error &&
    "$message" == *"(Conflict)"* ]] &&
    site_wait_transient_error "$1" && ! site_wait_transient_error "$message"; then
    # This fixed line carries the classification into the progress wait.
    printf '%s\nERROR: (Conflict) OperationInProgress\n' "$message"
  else
    printf '%s\n' "$message"
  fi
}

site_profile_valid() {
  case "${1:-}" in
    lean|gpu|fidelity) return 0 ;;
    *) return 1 ;;
  esac
}

site_address_space_available() {
  local address="$1" vnet group peerings peering remote prefixes run response
  for vnet in "$CP_PLATFORM_VNET_ID" "$CP_CLOUD_VNET_ID"; do
    [ -n "$vnet" ] || continue
    group="${vnet#*/resourceGroups/}"
    group="${group%%/*}"
    peerings="$(az network vnet peering list --resource-group "$group" \
      --vnet-name "${vnet##*/}" -o json --only-show-errors)" || return $?
    while IFS=$'\t' read -r peering remote prefixes; do
      [ -n "$peering" ] || continue
      [[ "$peering" != *"-site-$CP_RUN_ID" ]] || continue
      run="${peering##*-site-}"
      if [[ "$peering" =~ ^peer-(platform|cloud)-to-site-r[0-9a-f]{6}$ ]] &&
        jq -e --arg run "$run" 'index($run) != null' \
          <<<"${SITE_PREFLIGHT_SWEEP_RUNS:-[]}" >/dev/null; then
        continue
      fi
      if [ "$prefixes" = "[]" ] && [ "$remote" != "-" ]; then
        if response="$(az network vnet show --ids "$remote" --query addressSpace.addressPrefixes \
          -o json --only-show-errors 2>&1)"; then
          prefixes="$response"
        elif cp_is_not_found "$response"; then
          continue
        else
          cp_wait_error_message "$response" >&2
          return 1
        fi
      fi
      if python3 - "$address" "$prefixes" <<'PY'
import ipaddress
import json
import sys

network = ipaddress.ip_network(sys.argv[1])
sys.exit(0 if any(network.overlaps(ipaddress.ip_network(prefix))
                  for prefix in json.loads(sys.argv[2])) else 1)
PY
      then
        run="${peering##*-site-}"
        printf 'Site preflight: address space %s in use by run %s (%s).\n' "$address" "$run" "$peering" >&2
        return 1
      fi
    done < <(jq -r '.[] | [.name, (.remoteVirtualNetwork.id // "-"),
      ((.remoteAddressSpace.addressPrefixes // .remoteVirtualNetworkAddressSpace.addressPrefixes // []) | tojson)] | @tsv' <<<"$peerings")
  done
}

site_preflight() {
  local parameters profile_file address image usage sizes size count skus family cores provider state machines existing
  local required='{}' total=0
  case "$CP_SITE_PROFILE" in
    fidelity) profile_file=infra/sites/cloud/fidelity.bicepparam ;;
    gpu) profile_file=infra/sites/cloud/gpu.bicepparam ;;
    *) profile_file=infra/sites/cloud/test.bicepparam ;;
  esac
  site_build_parameters false "" '{}' "$SITE_PARAMETERS" "$profile_file" || return $?
  parameters="$(jq -c '(.parameters // .) | with_entries(.value |=
    if type == "object" and has("value") then .value else . end)' "$SITE_PARAMETERS")" || return 1
  address="$(jq -er '.addressSpace' <<<"$parameters")" || return 1
  site_address_space_available "$address" || return $?
  for provider in Microsoft.Kubernetes Microsoft.KubernetesConfiguration Microsoft.ExtendedLocation; do
    state="$(az provider show --namespace "$provider" --query registrationState -o tsv --only-show-errors)" || return $?
    [ "$state" = Registered ] || {
      printf 'Site preflight: provider %s is not registered (%s).\n' "$provider" "$state" >&2
      return 1
    }
  done
  image="$(jq -er '.nodeImage | [.publisher, .offer, .sku, .version] | join(":")' <<<"$parameters")" || return 1
  az vm image show --location "$CP_LOCATION" --urn "$image" -o none --only-show-errors || {
    printf 'Site preflight: node image %s is unavailable in %s.\n' "$image" "$CP_LOCATION" >&2
    return 1
  }
  sizes="$(jq -r '[{size:.nodeSize,count:1}] + (.agentPools // []) |
    group_by(.size)[] | [.[0].size, (map(.count) | add)] | @tsv' <<<"$parameters")" || return 1
  machines="$(az vm list --resource-group "$RG_SITE" -o json --only-show-errors)" || return $?
  while IFS=$'\t' read -r size count; do
    skus="$(az vm list-skus --location "$CP_LOCATION" --size "$size" --all -o json --only-show-errors)" || return $?
    family="$(jq -er --arg size "$size" '.[] | select(.name == $size and (.restrictions | length) == 0) |
      select(any(.capabilities[]; .name == "HyperVGenerations" and (.value | contains("V2")))) |
      select(all(.capabilities[]; .name != "TrustedLaunchDisabled" or .value != "True")) | .family' <<<"$skus")" || {
      printf 'Site preflight: %s with Trusted Launch is unavailable in %s.\n' "$size" "$CP_LOCATION" >&2
      return 1
    }
    cores="$(jq -er --arg size "$size" '.[] | select(.name == $size) |
      .capabilities[] | select(.name == "vCPUs") | .value | tonumber' <<<"$skus")" || return 1
    existing="$(jq -r --arg size "$size" --arg prefix "vm-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-" '
      [.[] | select(type == "object") | select(.name | startswith($prefix)) |
        select(.hardwareProfile.vmSize == $size)] | length' <<<"$machines")" || return 1
    count=$((count - existing))
    (( count > 0 )) || count=0
    total=$((total + cores * count))
    required="$(jq -c --arg family "${family,,}" --argjson count "$((cores * count))" \
      '.[$family] = ((.[$family] // 0) + $count)' <<<"$required")" || return 1
  done <<<"$sizes"
  required="$(jq -c --argjson total "$total" '.cores = $total' <<<"$required")"
  usage="$(az vm list-usage --location "$CP_LOCATION" -o json --only-show-errors)" || return $?
  jq -e --argjson required "$required" '. as $usage | $required | to_entries |
    all(.[]; . as $need | any($usage[]; (.name.value | ascii_downcase) == $need.key and
      ((.limit | tonumber) - (.currentValue | tonumber)) >= $need.value))' <<<"$usage" >/dev/null || {
    printf 'Site preflight: insufficient regional or VM family quota in %s (%s vCPUs required).\n' "$CP_LOCATION" "$total" >&2
    return 1
  }
}

site_json_value() {
  jq -er 'if type == "string" then select(length > 0) else tostring end' <<<"$1"
}

site_string_output() {
  jq -er 'select(type == "string" and length > 0)' <<<"$1"
}

site_cluster_name() {
  printf '%s\n' "${CP_SITE_CLUSTER_NAME:-arc-${CP_NAME_PREFIX}-${CP_RUN_ID}}"
}

# Checks the last JSON line that a node tool printed against a jq filter. Run Command reports
# success whenever the script ran, so the tool's own result decides the step. When the
# result does not match, prints its action, job state, outcome and code, which are fixed
# values, and never other content.
site_node_result_ok() {
  local result="$1" filter="$2" line summary
  line="$(grep -E '^[[:space:]]*\{' <<<"$result" | tail -n 1 || true)"
  if [ -n "$line" ] && jq -e "$filter" <<<"$line" >/dev/null 2>&1; then
    return 0
  fi
  summary="$(jq -r '[(.action // (if has("keys") then "keys" else null end) // "unknown"),
      (.job // "-"), (.result.outcome // .outcome // .keys // "-"),
      (.result.code // .code // .error // "-")]
      + ([(.result.step // null), (.result.error // null), (.result.sql // null), (.pod // null)]
        | map(select(. != null)))
      | map(tostring) | join(", ")' \
    <<<"$line" 2>/dev/null || true)"
  if [[ "$summary" =~ ^[A-Za-z0-9\ ._:,-]{1,400}$ ]]; then
    printf 'Node tool result: %s\n' "$summary"
  else
    echo "Node tool result: unavailable"
  fi
  return 1
}

# Prints the principal ID of the site's bootstrap identity, which the node tools use. The site
# stack outputs the identity's name, so the ID is read from the identity itself.
site_bootstrap_principal() {
  local stack="$1" name principal
  name="$(cp_stack_output "$stack" "$RG_SITE" bootstrapIdentityName | jq -er 'strings')" ||
    return 1
  principal="$(az identity show --resource-group "$RG_SITE" --name "$name" \
    --query principalId -o tsv --only-show-errors)" || return 1
  [[ "$principal" =~ ^[0-9a-fA-F-]{36}$ ]] || return 1
  printf '%s\n' "$principal"
}

site_node_name() {
  printf '%s\n' "${CP_SITE_NODE_NAME:-vm-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-0}"
}

site_install_extensions() {
  cp_az_extension connectedk8s "${CP_CONNECTEDK8S_EXTENSION_VERSION:-1.11.6}" &&
    cp_az_extension k8s-configuration "${CP_K8S_CONFIGURATION_EXTENSION_VERSION:-2.3.0}" &&
    cp_az_extension k8s-extension "${CP_K8S_EXTENSION_VERSION:-1.9.5}"
}

site_required_output() {
  local stack="$1" group="$2" output="$3" value
  value="$(cp_stack_output "$stack" "$group" "$output")" || return 1
  if [ "$output" = queueIds ]; then
    jq -ec 'select(type == "object" and length > 0)' <<<"$value"
  else
    site_string_output "$value"
  fi
}

site_telemetry_output() {
  local output="$1" value
  value="$(cp_stack_output cp-platform "$RG_PLATFORM" "$output" 2>/dev/null || true)"
  if jq -e 'select(type == "string" and length > 0)' <<<"$value" >/dev/null; then
    site_string_output "$value"
  elif [ "$SITE_PHASE" = "sweep stale runs" ]; then
    echo "Platform output $output is missing. Run ./deploy.sh platform-up." >&2
    return 1
  else
    printf ''
  fi
}

site_load_platform_values() {
  local stack group state data_collection_endpoint_output
  for stack_group in "cp-platform:$RG_PLATFORM" "cp-cloud:$RG_CLOUD"; do
    IFS=: read -r stack group <<<"$stack_group"
    state="$(cp_stack_state "$stack" "$group")" || return 1
    if [ "$state" != "succeeded" ]; then
      printf 'The %s stack must have succeeded. Run its ./deploy.sh up command first.\n' "$stack"
      return 1
    fi
  done

  CP_PLATFORM_VNET_ID="$(site_required_output cp-platform "$RG_PLATFORM" platformVnetId)" || return 1
  CP_RESOLVER_INBOUND_IP="$(site_required_output cp-platform "$RG_PLATFORM" resolverInboundIp)" || return 1
  CP_PRIVATE_ENDPOINT_PREFIX="$(site_required_output cp-platform "$RG_PLATFORM" privateEndpointPrefix)" || return 1
  CP_KEY_VAULT_ID="$(site_required_output cp-platform "$RG_PLATFORM" keyVaultId)" || return 1
  CP_KEY_VAULT_NAME="$(site_required_output cp-platform "$RG_PLATFORM" keyVaultName)" || return 1
  CP_LOG_ANALYTICS_WORKSPACE_ID="$(site_required_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId)" || return 1
  data_collection_endpoint_output="$(
    cp_stack_output cp-platform "$RG_PLATFORM" telemetryDataCollectionEndpointId 2>/dev/null || true
  )"
  if jq -e 'select(type == "string" and length > 0)' \
    <<<"$data_collection_endpoint_output" >/dev/null; then
    CP_DATA_COLLECTION_ENDPOINT_ID="$(
      site_string_output "$data_collection_endpoint_output"
    )" || return 1
  elif [ "$SITE_PHASE" = "sweep stale runs" ]; then
    echo "Platform output telemetryDataCollectionEndpointId is missing. Run ./deploy.sh platform-up."
    return 1
  else
    CP_DATA_COLLECTION_ENDPOINT_ID=""
  fi
  CP_TELEMETRY_DATA_COLLECTION_RULE_ID="$(
    site_telemetry_output telemetryDataCollectionRuleId
  )" || return 1
  CP_TELEMETRY_LOGS_ENDPOINT="$(site_telemetry_output telemetryLogsEndpoint)" || return 1
  CP_TELEMETRY_TRACES_ENDPOINT="$(site_telemetry_output telemetryTracesEndpoint)" || return 1
  CP_TELEMETRY_METRICS_ENDPOINT="$(site_telemetry_output telemetryMetricsEndpoint)" || return 1
  CP_SERVICE_BUS_HOST="$(site_required_output cp-platform "$RG_PLATFORM" serviceBusHost)" || return 1
  CP_REGISTRY_DATA_HOST="$(site_required_output cp-platform "$RG_PLATFORM" registryDataHost)" || return 1
  CP_QUEUE_IDS="$(site_required_output cp-platform "$RG_PLATFORM" queueIds)" || return 1
  CP_REGISTRY_ID="$(site_required_output cp-platform "$RG_PLATFORM" registryId)" || return 1
  CP_REGISTRY_LOGIN_SERVER="$(site_required_output cp-platform "$RG_PLATFORM" registryLoginServer)" || return 1
  CP_PULL_TOKEN_NAME="$(site_required_output cp-platform "$RG_PLATFORM" pullTokenName)" || return 1
  CP_CLOUD_VNET_ID="$(site_required_output cp-cloud "$RG_CLOUD" cloudVnetId)" || return 1
  jq -e 'type == "object" and length > 0' <<<"$CP_QUEUE_IDS" >/dev/null || {
    echo "Platform output queueIds is invalid."
    return 1
  }
  export CP_PLATFORM_VNET_ID CP_RESOLVER_INBOUND_IP CP_PRIVATE_ENDPOINT_PREFIX
  export CP_KEY_VAULT_ID CP_KEY_VAULT_NAME CP_LOG_ANALYTICS_WORKSPACE_ID
  export CP_DATA_COLLECTION_ENDPOINT_ID
  export CP_TELEMETRY_DATA_COLLECTION_RULE_ID CP_TELEMETRY_LOGS_ENDPOINT
  export CP_TELEMETRY_TRACES_ENDPOINT CP_TELEMETRY_METRICS_ENDPOINT
  export CP_SERVICE_BUS_HOST CP_QUEUE_IDS CP_REGISTRY_ID CP_REGISTRY_LOGIN_SERVER
  export CP_REGISTRY_DATA_HOST CP_PULL_TOKEN_NAME CP_CLOUD_VNET_ID
  if [ "${SITE_WHATIF_PROFILE:-}" = fidelity ]; then
    local gateway proxy suffix platform_group_id
    gateway="$(cp_stack_output cp-platform "$RG_PLATFORM" vpnGatewayId | jq -er 'select(type == "string")')" || return 1
    proxy="$(cp_stack_output cp-platform "$RG_PLATFORM" explicitProxyUrl | jq -er 'select(type == "string")')" || return 1
    if [ -z "$gateway" ] && [ -z "$proxy" ]; then
      suffix="$(site_required_output cp-platform "$RG_PLATFORM" suffix)" || return 1
      [[ "$suffix" =~ ^[a-z0-9]{8}$ ]] || return 1
      platform_group_id="${CP_PLATFORM_VNET_ID%%/providers/*}"
      [ "$platform_group_id" != "$CP_PLATFORM_VNET_ID" ] || return 1
      gateway="${platform_group_id}/providers/Microsoft.Network/virtualNetworkGateways/vpngw-${CP_NAME_PREFIX}-fidelity-${suffix}"
      proxy="http://10.40.2.4:8080"
      echo "Fidelity what-if uses stand-in values for the platform edge."
    elif [ -z "$gateway" ] || [ -z "$proxy" ]; then
      echo "Platform fidelity edge outputs are incomplete."
      return 1
    fi
    export CP_PLATFORM_VPN_GATEWAY_ID="$gateway" CP_EGRESS_PROXY_URL="$proxy"
  fi
}

# Prints the names of the run's node machines that already exist, as a JSON array. Azure
# refuses to change the custom data of an existing machine, so the node module leaves it out
# for these machines and they keep the first-boot document they were created with. A machine
# list that cannot be read counts as empty, which only fails when the document has changed.
site_existing_node_names() {
  local names
  if names="$(az vm list --resource-group "$RG_SITE" \
    --query "[?starts_with(name, 'vm-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-')].name" \
    -o json --only-show-errors 2>/dev/null)" &&
    jq -ce 'select(type == "array" and all(.[]; type == "string"))' <<<"$names" 2>/dev/null; then
    return 0
  fi
  printf '[]\n'
}

site_render_custom_data() {
  local renderer subscription tenant exchange_secret server_address node_subnet node_count sql_endpoint sql_secret
  renderer="${CP_FIRST_BOOT_RENDERER:-infra/sites/cloud/first-boot/render.sh}"
  if [ ! -x "$renderer" ]; then
    printf 'First-boot renderer is unavailable at %s. Install M6-13b or set CP_FIRST_BOOT_RENDERER for tests.\n' "$renderer"
    return 1
  fi
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  tenant="$(az account show --query tenantId -o tsv --only-show-errors)" || return 1
  exchange_secret=""
  local gateway_client_id="" gateway_tenant_id=""
  if [ "$CP_IDENTITY_MODE" = "certificate" ]; then
    exchange_secret="exchange-certificate"
    gateway_client_id="$CP_GATEWAY_CLIENT_ID"
    gateway_tenant_id="$CP_GATEWAY_TENANT_ID"
  fi
  server_address=10.44.0.4
  node_subnet=10.44.0.0/24
  node_count=1
  sql_endpoint=sql.local-data.svc.cluster.local,1433
  sql_secret=""
  if [ "$CP_SITE_PROFILE" = fidelity ]; then
    server_address=10.45.0.4
    node_subnet=10.45.0.0/24
    node_count=3
    sql_endpoint=10.45.1.4,1433
    sql_secret="site-${CP_RUN_ID}-sql"
  fi
  [ -z "${SITE_CUSTOM_DATA:-}" ] || rm -f "$SITE_CUSTOM_DATA"
  SITE_CUSTOM_DATA="$(mktemp)"
  chmod 0600 "$SITE_CUSTOM_DATA"
  if ! env -i \
    "PATH=$PATH" \
    "SITE_RUN=$CP_RUN_ID" \
    "SITE_CLUSTER_NAME=$(site_cluster_name)" \
    "SITE_RESOURCE_GROUP=$RG_SITE" \
    "SITE_LOCATION=$CP_LOCATION" \
    "SITE_SUBSCRIPTION_ID=$subscription" \
    "SITE_TENANT_ID=$tenant" \
    "SITE_REGISTRY=$CP_REGISTRY_LOGIN_SERVER" \
    "SITE_REGISTRY_TOKEN=$CP_PULL_TOKEN_NAME" \
    "SITE_KEY_VAULT_NAME=$CP_KEY_VAULT_NAME" \
    "SITE_REGISTRY_SECRET=registry-pull-password" \
    "SITE_IDENTITY_MODE=$CP_IDENTITY_MODE" \
    "SITE_EXCHANGE_CERTIFICATE_SECRET=$exchange_secret" \
    "SITE_NODE_LABELS=critical-path/system=true,critical-path/app=true" \
    "SITE_NODE_ROLE=server" \
    "SITE_SERVER_ADDRESS=$server_address" \
    "SITE_NODE_SUBNET_PREFIX=$node_subnet" \
    "SITE_NODE_COUNT=$node_count" \
    "SITE_NODE_POOL_LABELS=critical-path/system=true,critical-path/app=true" \
    "SITE_NODE_POOL_TAINTS=" \
    "SITE_JOIN_SECRET=site-${CP_RUN_ID}-join" \
    "SITE_EGRESS_PROXY=" \
    "SITE_EGRESS_NO_PROXY=" \
    "SITE_SQL_ENDPOINT=$sql_endpoint" \
    "SITE_SQL_ADMIN_SECRET=$sql_secret" \
    "SITE_EXCHANGE_NAMESPACE=$CP_SERVICE_BUS_HOST" \
    "SITE_PRIVATE_ENDPOINT_PREFIX=$CP_PRIVATE_ENDPOINT_PREFIX" \
    "SITE_GATEWAY_CLIENT_ID=$gateway_client_id" \
    "SITE_GATEWAY_TENANT_ID=$gateway_tenant_id" \
    "$renderer" >"$SITE_CUSTOM_DATA"; then
    echo "The first-boot renderer failed."
    return 1
  fi
  [ -s "$SITE_CUSTOM_DATA" ] || {
    echo "The first-boot renderer returned an empty document."
    return 1
  }
  CP_CUSTOM_DATA="$(cat "$SITE_CUSTOM_DATA")"
  CP_EXISTING_NODE_NAMES="$(site_existing_node_names)"
  export CP_CUSTOM_DATA CP_EXISTING_NODE_NAMES
  if [ "$CP_EXISTING_NODE_NAMES" != "[]" ]; then
    echo "Existing node machines keep the first-boot document they were created with."
  fi
}

site_prepare() {
  local run="$1"
  CP_RUN_ID="$run"
  CP_SITE_PROFILE="${CP_SITE_PROFILE:-${SITE_WHATIF_PROFILE:-lean}}"
  site_profile_valid "$CP_SITE_PROFILE" ||
    { echo "Site profile must be lean, gpu or fidelity."; return 1; }
  CP_CREATED_AT="${CP_CREATED_AT:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
  CP_IDENTITY_MODE="${CP_IDENTITY_MODE:-workload-identity}"
  case "$CP_IDENTITY_MODE" in
    workload-identity) ;;
    certificate)
      CP_GATEWAY_PRINCIPAL_ID="${CP_GATEWAY_PRINCIPAL_ID:-}"
      CP_GATEWAY_CLIENT_ID="${CP_GATEWAY_CLIENT_ID:-}"
      CP_GATEWAY_TENANT_ID="${CP_GATEWAY_TENANT_ID:-}"
      if [ -z "$CP_GATEWAY_PRINCIPAL_ID" ] || [ -z "$CP_GATEWAY_CLIENT_ID" ] || [ -z "$CP_GATEWAY_TENANT_ID" ]; then
        echo "Certificate mode requires CP_GATEWAY_PRINCIPAL_ID, CP_GATEWAY_CLIENT_ID and CP_GATEWAY_TENANT_ID."
        return 1
      fi
      ;;
    *)
      echo "Identity mode must be workload-identity or certificate."
      return 1
      ;;
  esac
  export CP_RUN_ID CP_CREATED_AT CP_IDENTITY_MODE CP_SITE_PROFILE
  export CP_GATEWAY_PRINCIPAL_ID="${CP_GATEWAY_PRINCIPAL_ID:-}"
  export CP_GATEWAY_CLIENT_ID="${CP_GATEWAY_CLIENT_ID:-}"
  export CP_GATEWAY_TENANT_ID="${CP_GATEWAY_TENANT_ID:-}"
  export CP_NAME_PREFIX
  site_load_platform_values || return 1
  site_render_custom_data
}

# Prints a setting of the site stack as JSON: the output of its last deployment or, when that
# deployment failed and left the stack without outputs, the parameter it was given.
site_stack_setting() {
  local output="$1" parameter="${2:-$1}" value
  value="$(cp_stack_output "$SITE_STACK" "$RG_SITE" "$output" 2>/dev/null || true)"
  if [ -z "$value" ] || [ "$value" = null ]; then
    value="$(az stack group show --name "$SITE_STACK" --resource-group "$RG_SITE" \
      --query "parameters.$parameter.value" -o json --only-show-errors 2>/dev/null || true)"
  fi
  [ -n "$value" ] && [ "$value" != null ] || return 1
  printf '%s\n' "$value"
}

# Prints true when the last deployment of the site stack applied, or tried to apply, the shared
# cluster configuration.
site_stack_configured() {
  local value
  value="$(site_stack_setting clusterConfigurationApplied configureCluster)" || {
    echo false
    return 0
  }
  site_json_value "$value" 2>/dev/null || echo false
}

site_load_stack_settings() {
  local state mode issuer created_at cluster node
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" != "not-found" ] || return 0
  mode="$(site_stack_setting identityMode)" || {
    echo "The site stack reports no identity mode."
    return 1
  }
  CP_IDENTITY_MODE="$(site_json_value "$mode")" || return 1
  issuer="$(site_stack_setting oidcIssuerUrl || true)"
  CP_OIDC_ISSUER_URL="$(site_json_value "$issuer" 2>/dev/null || true)"
  created_at="$(az stack group show --name "$SITE_STACK" --resource-group "$RG_SITE" \
    --query tags.createdAt -o tsv --only-show-errors)" || return 1
  [ -z "$created_at" ] || [ "$created_at" = "None" ] || CP_CREATED_AT="$created_at"
  cluster="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterName 2>/dev/null || true)"
  node="$(cp_stack_output "$SITE_STACK" "$RG_SITE" nodeName 2>/dev/null || true)"
  CP_SITE_CLUSTER_NAME="$(site_string_output "$cluster" 2>/dev/null || printf 'arc-%s-%s' "$CP_NAME_PREFIX" "$CP_RUN_ID")"
  CP_SITE_NODE_NAME="$(site_string_output "$node" 2>/dev/null || printf 'vm-%s-site-%s-0' "$CP_NAME_PREFIX" "$CP_RUN_ID")"
  export CP_IDENTITY_MODE CP_OIDC_ISSUER_URL CP_CREATED_AT CP_SITE_CLUSTER_NAME CP_SITE_NODE_NAME
}

site_build_parameters() {
  local configure="$1" issuer="$2" release_json="$3" path="$4"
  local parameter_file="${5:-infra/sites/cloud/test.bicepparam}"
  local releases_suspended="${6:-false}"
  local profile credentials sql_file vpn_file
  CP_CONFIGURE_CLUSTER="$configure"
  CP_OIDC_ISSUER_URL="$issuer"
  CP_RELEASE_JSON="$release_json"
  case "$releases_suspended" in
    true|false) ;;
    *) echo "Release suspension must be true or false."; return 1 ;;
  esac
  CP_RELEASES_SUSPENDED="$releases_suspended"
  if [ -z "${CP_RELEASE_ARTEFACT_OVERRIDES:-}" ]; then
    CP_RELEASE_ARTEFACT_OVERRIDES='{}'
  fi
  export CP_CONFIGURE_CLUSTER CP_OIDC_ISSUER_URL CP_RELEASE_JSON CP_RELEASES_SUSPENDED
  export CP_RELEASE_ARTEFACT_OVERRIDES
  if ! bicep build-params "$parameter_file" --stdout |
    jq -er '.parametersJson | select(type == "string" and length > 0)' >"$path"; then
    echo "Unable to compile the cloud-site parameter file."
    return 1
  fi
  profile="$(jq -er '.parameters.profile.value // .profile // ""' "$path")" || return 1
  [ "$profile" = fidelity ] || return 0
  credentials="$(mktemp -d)" || return 1
  SITE_CREDENTIALS="$credentials"
  chmod 700 "$credentials"
  sql_file="$credentials/sql"
  vpn_file="$credentials/vpn"
  if [ "${SITE_WHATIF_PROFILE:-}" = fidelity ]; then
    python3 - "$sql_file" "$vpn_file" <<'PY' || { rm -rf -- "$credentials"; return 1; }
import secrets
import string
import sys

alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_+?"
while True:
    password = "".join(secrets.choice(alphabet) for _ in range(48))
    if (any(char.islower() for char in password) and any(char.isupper() for char in password)
            and any(char.isdigit() for char in password)
            and any(not char.isalnum() for char in password)):
        break
with open(sys.argv[1], "w", encoding="ascii") as output:
    output.write(password)
with open(sys.argv[2], "w", encoding="ascii") as output:
    output.write("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(48)))
PY
    if ! jq --rawfile sql "$sql_file" --rawfile vpn "$vpn_file" --arg profile "$profile" '
      if .parameters then
        .parameters.sqlAdminPassword = {value: $sql}
        | .parameters.vpnSharedKey = {value: $vpn}
      else
        .sqlAdminPassword = {value: $sql}
        | .vpnSharedKey = {value: $vpn}
      end
    ' "$path" >"$credentials/parameters"; then
      rm -rf -- "$credentials"
      return 1
    fi
  else
    # Microsoft Learn: "Create and deploy Azure deployment stacks in Bicep" accepts parameter files, and "Key Vault secret with template" documents this reference shape.
    if ! jq --arg vault "$CP_KEY_VAULT_ID" --arg run "$CP_RUN_ID" '
      def secret_ref($name): {reference: {keyVault: {id: $vault}, secretName: $name}};
      if .parameters then
        .parameters.sqlAdminPassword = secret_ref("site-" + $run + "-sql")
        | .parameters.vpnSharedKey = secret_ref("site-" + $run + "-vpn")
      else
        .sqlAdminPassword = secret_ref("site-" + $run + "-sql")
        | .vpnSharedKey = secret_ref("site-" + $run + "-vpn")
      end
    ' "$path" >"$credentials/parameters"; then
      rm -rf -- "$credentials"
      return 1
    fi
  fi
  cat "$credentials/parameters" >"$path"
  rm -rf -- "$credentials"
  SITE_CREDENTIALS=""
}

# Reads the release that the site's Flux configurations apply, for commands that deploy the
# site stack again. The verification keys come from the release object of the stack's last
# deployment, which site-up takes from the build's release summary: Azure does not return a
# verification key in the form that was deployed, and a key written back from the
# configuration cannot be read by Flux. Only when the stack holds no such keys are the keys of
# the configurations decoded.
site_read_release() {
  local configurations deployed
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  deployed="$(az stack group show --name "${SITE_STACK:-cp-site-${CP_RUN_ID}}" \
    --resource-group "$RG_SITE" --query parameters.release.value -o json \
    --only-show-errors 2>/dev/null || true)"
  jq -e 'type == "object"' <<<"$deployed" >/dev/null 2>&1 || deployed=null
  jq -ce --argjson deployed "$deployed" '
    def config($name):
      [.[] | select(.name == $name)] |
      if length == 1 then .[0] else error("release configuration missing") end;
    def properties: .properties // .;
    def repository: properties.ociRepository // error("OCI source missing");
    def base64text: type == "string" and test("^[A-Za-z0-9+/]+={0,2}$");
    # The Flux extension keeps each verification key base64-encoded, possibly twice; return the
    # PEM form.
    def pem:
      if type == "string" and (startswith("-----BEGIN") | not) and base64text
      then ((try @base64d catch "") as $once |
        if ($once | startswith("-----BEGIN")) then $once
        elif ($once | base64text) then ((try ($once | @base64d) catch "") as $twice |
          if ($twice | startswith("-----BEGIN")) then $twice else . end)
        else . end)
      else . end;
    def stack_key($name):
      if ($deployed | type == "object") and ($deployed[$name] | type == "string") and
        ($deployed[$name] | startswith("-----BEGIN PUBLIC KEY-----"))
      then $deployed[$name] else null end;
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
      platformPublicKey: (stack_key("platformPublicKey")
        // ($platform.verify.verificationConfig["cosign.pub"] | pem)),
      releasePublicKey: (stack_key("releasePublicKey")
        // ($release.verify.verificationConfig["cosign.pub"] | pem))
    }
    | select(
        (.platformRepository | type == "string" and startswith("oci://")) and
        (.releaseRepository | type == "string" and startswith("oci://")) and
        (.platformPublicKey | type == "string" and length > 0) and
        (.releasePublicKey | type == "string" and length > 0)
      )
  ' <<<"$configurations"
}

site_has_flux_configuration() {
  local name="$1" configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e --arg name "$name" '[.[] | select(.name == $name)] | length == 1' \
    <<<"$configurations" >/dev/null
}

site_stack_up() {
  local configure="$1" issuer="$2" release_json="$3" releases_suspended="${4:-false}"
  local parameter_file
  case "$CP_SITE_PROFILE" in
    fidelity) parameter_file="infra/sites/cloud/fidelity.bicepparam" ;;
    gpu) parameter_file="infra/sites/cloud/gpu.bicepparam" ;;
    *) parameter_file="infra/sites/cloud/test.bicepparam" ;;
  esac
  site_build_parameters "$configure" "$issuer" "$release_json" "$SITE_PARAMETERS" \
    "$parameter_file" "$releases_suspended" || return 1
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error CP_STACK_NO_WAIT=true \
    cp_stack_up "$SITE_STACK" "$RG_SITE" infra/sites/cloud/main.bicep "$SITE_PARAMETERS" \
    none
}

site_first_boot_markers() {
  grep -E '^first-boot: ([a-z-]+( (started|ok|failed))?|arc retry [0-9]{1,6}|gpu-driver gpus=[0-9]{1,6}|resolve-(servicebus|registry) (private|public))$'
}

site_cluster_connected() {
  local state serial vm status=0
  site_nodes_running || return $?
  SITE_ARC_POLLS=$((${SITE_ARC_POLLS:-0} + 1))
  if (( SITE_ARC_POLLS % 3 == 1 )); then
    vm="$(site_node_name)"
    serial="$(az vm boot-diagnostics get-boot-log --resource-group "$RG_SITE" --name "$vm" \
      --only-show-errors 2>/dev/null || true)"
    if grep -Eq '^first-boot: [a-z-]+ failed' <<<"$serial"; then
      printf 'ERROR: Azure Arc wait: node %s first-boot step failed: %s\n' "$vm" \
        "$(grep -Eo '^first-boot: [a-z-]+ failed' <<<"$serial" | tail -1)" >&2
      return 2
    fi
    SITE_FIRST_BOOT_PROGRESS="$(site_first_boot_markers <<<"$serial" | tail -1 || true)"
  fi
  printf '%s\n' "${SITE_FIRST_BOOT_PROGRESS:-first-boot: unknown}"
  state="$(
    {
      local error status=0
      error="$(az connectedk8s show --name "$(site_cluster_name)" --resource-group "$RG_SITE" \
        --query connectivityStatus -o tsv --only-show-errors 2>&1 >&3)" || status=$?
      if (( status != 0 )); then
        [ "$status" -ne 75 ] || exit 75
        if cp_is_not_found "$error"; then
          exit 10
        fi
        site_wait_error_message "$error" >&2
        exit 2
      fi
    } 3>&1
  )" || status=$?
  if (( status == 10 )); then
    echo "Arc connectivity: not-found"
    return 1
  fi
  (( status == 0 )) || return "$status"
  printf 'Arc connectivity: %s\n' "$state"
  [ "$state" = "Connected" ]
}

site_cluster_absent() {
  local clusters cluster_state
  clusters="$(az connectedk8s list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  jq -e 'type == "array"' <<<"$clusters" >/dev/null 2>&1 || {
    echo "The site connected cluster list is invalid." >&2
    return 2
  }
  cluster_state="$(jq -r --arg name "$(site_cluster_name)" --arg run "$CP_RUN_ID" \
    '.[] | select(.name == $name and .tags.run == $run) |
    (.provisioningState // .properties.provisioningState // "unknown") | ascii_downcase' \
    <<<"$clusters" | head -n 1)"
  [ -n "$cluster_state" ] || return 0
  case "$cluster_state" in
    deleting|deletingresources|running)
      # shellcheck disable=SC2034
      CP_WAIT_ACTIVE=true ;;
  esac
  printf '%s\n' "$cluster_state"
  return 1
}

site_flux_compliant() {
  local configurations
  site_nodes_running || return $?
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors)" || return 1
  site_flux_summary <<<"$configurations"
  jq -e 'length > 0 and all(.[]; .complianceState == "Compliant")' <<<"$configurations" >/dev/null
}

# Ends the Flux wait of site-up: succeeds when every Flux configuration is Compliant. A source
# that keeps failing signature verification does not recover without a new release, key or
# registry credential, so after SITE_VERIFICATION_GRACE seconds (600 by default) in which a
# reported object condition carries the reason VerificationError the wait also ends, with
# SITE_FLUX_VERIFICATION_FAILED set to true.
site_flux_settled() {
  local configurations
  site_nodes_running || return $?
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors)" || return 1
  site_flux_summary <<<"$configurations"
  site_flux_compliance_progress <<<"$configurations"
  if jq -e 'length > 0 and all(.[]; .complianceState == "Compliant")' <<<"$configurations" >/dev/null; then
    return 0
  fi
  if jq -e '[.[] | .statuses[]? | .statusConditions[]? | select(.reason == "VerificationError")]
    | length > 0' <<<"$configurations" >/dev/null; then
    SITE_VERIFICATION_SINCE="${SITE_VERIFICATION_SINCE:-$SECONDS}"
    if (( SECONDS - SITE_VERIFICATION_SINCE >= ${SITE_VERIFICATION_GRACE:-600} )); then
      # shellcheck disable=SC2034
      SITE_FLUX_VERIFICATION_FAILED=true
      return 0
    fi
  else
    SITE_VERIFICATION_SINCE=""
  fi
  return 1
}

# Ends the platform Flux wait: only the cluster-scoped platform configuration must be Compliant.
site_flux_platform_settled() {
  local configurations
  site_nodes_running || return $?
  configurations="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors)" || return 1
  site_flux_summary <<<"$configurations"
  site_flux_compliance_progress platform <<<"$configurations"
  if jq -e '[.[] | select(.name == "platform")] |
    length == 1 and .[0].complianceState == "Compliant"' <<<"$configurations" >/dev/null; then
    return 0
  fi
  if jq -e '[.[] | select(.name == "platform") | .statuses[]? |
    .statusConditions[]? | select(.reason == "VerificationError")] | length > 0' \
    <<<"$configurations" >/dev/null; then
    SITE_VERIFICATION_SINCE="${SITE_VERIFICATION_SINCE:-$SECONDS}"
    if (( SECONDS - SITE_VERIFICATION_SINCE >= ${SITE_VERIFICATION_GRACE:-600} )); then
      # shellcheck disable=SC2034
      SITE_FLUX_VERIFICATION_FAILED=true
      return 0
    fi
  else
    SITE_VERIFICATION_SINCE=""
  fi
  return 1
}

site_flux_compliance_progress() {
  jq -r --arg target "${1:-}" 'sort_by(.name)[] | select($target == "" or .name == $target) |
    [.name, ([(.statuses // [])[] | select(.complianceState == "Compliant")] | length)] | @tsv' |
    cp_mask_text
}

# Prints one line per Flux configuration as Azure reports it: the compliance state, the number of
# reported objects and, for objects that are not compliant, their kind and the reason of their
# Ready condition. Condition messages are left out, because they can carry addresses.
site_flux_summary() {
  local name state objects pending
  jq -r '.[] | [
      .name,
      (.complianceState // "" | if . == "" then "unknown" else . end),
      ((.statuses // []) | length | tostring),
      ([(.statuses // [])[] | select(.complianceState != "Compliant")
        | (.kind // "unknown") + " "
          + (first(.statusConditions[]? | select(.type == "Ready") | .reason)
            // "without Ready reason")]
        | unique | join(", "))
    ] | @tsv' |
    while IFS=$'\t' read -r name state objects pending; do
      [ -n "$name" ] || continue
      if [ -n "$pending" ]; then
        printf 'Flux %s: %s (%s objects; not compliant: %s)\n' \
          "$name" "$state" "$objects" "$pending"
      else
        printf 'Flux %s: %s (%s objects)\n' "$name" "$state" "$objects"
      fi
    done | cp_mask_text
}

site_report_failure() {
  echo "Failed phase: ${SITE_PHASE:-unknown}"
  site_report_state
}

site_node_power_states() {
  local machines vm state
  machines="$(az vm list --resource-group "$RG_SITE" -o json --only-show-errors)" || return $?
  while IFS= read -r vm; do
    [ -n "$vm" ] || continue
    state="$(
      {
        local error status=0
        error="$(az vm get-instance-view --resource-group "$RG_SITE" --name "$vm" \
          --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
          -o tsv --only-show-errors 2>&1 >&3)" || status=$?
        if (( status != 0 )); then
          [ "$status" -ne 75 ] || exit 75
          if cp_is_not_found "$error"; then
            echo not-found
          else
            site_wait_error_message "$error" >&2
            exit 2
          fi
        fi
      } 3>&1
    )" || return $?
    printf '%s\t%s\n' "$vm" "$state"
  done < <(jq -r --arg prefix "vm-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-" '
    .[] | (if type == "string" then . else .name end) | select(startswith($prefix))' <<<"$machines")
}

site_nodes_running() {
  local states vm state
  states="$(site_node_power_states)" || return $?
  while IFS=$'\t' read -r vm state; do
    case "$state" in
      PowerState/stopped|PowerState/deallocated|PowerState/stopping|PowerState/deallocating)
        printf 'ERROR: node %s is %s (stopped outside the pipeline).\n' "$vm" "$state" >&2
        return 2
        ;;
    esac
  done <<<"$states"
}

# Prints the stack and connection state, the compliance of every Flux configuration, the first
# boot lines and node diagnostics of a site run. Without a connection, reads only the
# fixed first-boot report, which does not need the cluster to exist.
site_report_state() {
  local stack_state cluster_state vm_name serial flux
  stack_state="$(cp_stack_state "$SITE_STACK" "$RG_SITE" 2>/dev/null || echo unknown)"
  cluster_state="$(az connectedk8s show --name "$(site_cluster_name)" --resource-group "$RG_SITE" \
    --query connectivityStatus -o tsv --only-show-errors 2>/dev/null || echo unknown)"
  printf 'Site stack state: %s\nConnected cluster state: %s\n' "$stack_state" "$cluster_state"
  site_node_power_states | cp_table "Node" "Power state" || true
  if [ "$cluster_state" != Connected ] && [ "${SITE_BOOT_REPORTED:-false}" != true ]; then
    site_node_boot_diagnostics || true
  fi
  flux="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors 2>/dev/null || echo '[]')"
  site_flux_summary <<<"$flux" || true
  site_monitoring_state || echo "Monitoring state: unavailable"
  vm_name="$(site_node_name)"
  serial="$(az vm boot-diagnostics get-boot-log --resource-group "$RG_SITE" --name "$vm_name" \
    --only-show-errors 2>/dev/null || true)"
  site_first_boot_markers <<<"$serial" | tail -n 20 || true
  [ "$cluster_state" != Connected ] || {
    site_nodes_running && site_node_diagnostics "$vm_name"
  }
}

# Prints the Azure side of the Container insights setup of the site cluster with
# cp_monitoring_state.
site_monitoring_state() {
  local cluster_id
  cluster_id="$(az connectedk8s show --name "$(site_cluster_name)" --resource-group "$RG_SITE" \
    --query id -o tsv --only-show-errors 2>/dev/null)" || return 1
  cp_monitoring_state "$cluster_id"
}

# Prints the output of a fixed diagnostic script that Run Command runs on a site node. The
# scripts print container states, Warning event reasons and masked error lines only.
site_node_script() {
  local vm_name="$1" script="$2" limit="${3:-300}" response operation remaining
  remaining="$(cp_remaining)"
  (( remaining >= limit )) || limit="$remaining"
  (( limit > 0 )) || return 75
  operation="$(basename "$script" .sh)"
  operation="${operation#_site-node-}"
  response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$limit" cp_vm_run_command \
    "$RG_SITE" "$vm_name" "site-node-$operation" "@$script")" || return $?
  jq -er '.value | select(type == "array" and length > 0) | .[0].message | strings
    | capture("\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out' <<<"$response"
}

# Reads only the run's tagged node machines, even when Arc has not created a cluster.
# Run Command success is not a probe result: only the fixed result lines enter the table.
site_node_boot_diagnostics() {
  local machines vm_name output remaining kind check value extra rows="" index=0 found
  local directory checks values
  SITE_BOOT_REPORTED=true
  directory="$(dirname "${BASH_SOURCE[0]}")"
  checks='^(cloud-init|first-failed-stage|k3s-installed|k3s-service|node-ready|arc-namespace|arc-deployments-ready|first-boot-exit|(registry|arc-resource-manager|arc-dataplane|arc-login|arc-identity|arc-notification|entra-login|entra-legacy|entra-sts|arc-images)-(dns|https))$'
  values='^(unknown|none|yes|no|timeout|private|public|not started|running|done|disabled|error|degraded|active|inactive|failed|activating|deactivating|reloading|True|False|Unknown|initialise|metadata-block|tools|node-config|kernel-limits|registry-credential|wait-server|gpu-driver|k3s|calico|arc|issuer|secrets|resolve|[0-9]{1,3}|[0-9]{1,6}/[0-9]{1,6})$'
  if ! machines="$(cp_bounded az vm list --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>/dev/null)"; then
    printf 'unknown\tRun Command\tunavailable\n' | cp_table "Node" "Boot check" "State"
    return 0
  fi
  while IFS= read -r vm_name; do
    [ -n "$vm_name" ] || continue
    index=$((index + 1))
    remaining="$(cp_remaining)"
    (( remaining < 300 )) || remaining=300
    found=false
    if (( remaining > 0 )) && site_nodes_running &&
      output="$(site_node_script "$vm_name" "$directory/_site-node-boot.sh" "$remaining")"; then
      while IFS=$'\t' read -r kind check value extra; do
        if [ "$kind" = boot ] && [ -z "$extra" ] &&
          [[ "$check" =~ $checks && "$value" =~ $values ]]; then
          rows+="$index"$'\t'"$check"$'\t'"$value"$'\n'
          found=true
        fi
      done <<<"$output"
    fi
    if [ "$found" = false ]; then
      rows+="$index"$'\t'"Run Command"$'\t'"unavailable"$'\n'
    fi
  done < <(jq -r --arg run "$CP_RUN_ID" --arg prefix "vm-${CP_NAME_PREFIX}-site-${CP_RUN_ID}-" '
    .[] | select(.tags.run == $run and .tags.layer == "site") | .name
    | select(startswith($prefix))
    | select(ltrimstr($prefix) | test("^(0|[a-z][a-z0-9]{0,7}-[0-9]+)$"))
    ' <<<"$machines" 2>/dev/null)
  printf '%s' "$rows" | cp_table "Node" "Boot check" "State"
}

site_node_diagnostics() {
  local vm_name="$1" directory part output script="" limit
  directory="$(dirname "${BASH_SOURCE[0]}")"
  site_nodes_running || return $?
  for part in states flux workloads verify logs monitoring agent; do
    script+="printf 'Node $part:\\n'"$'\n'
    script+="( $(cat "$directory/_site-node-$part.sh") )"$'\n'
  done
  limit="$(cp_remaining)"
  (( limit < 300 )) || limit=300
  (( limit > 0 )) || return 75
  output="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$limit" cp_vm_run_command \
    "$RG_SITE" "$vm_name" site-node-diagnostics "$script")" || {
    echo "Node diagnostics: unavailable"
    return 1
  }
  jq -er '.value[0].message | capture("\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out' <<<"$output" |
    cp_mask_text
}

site_flux_deletion_probe() {
  local response status=0 state
  response="$(
    {
      local error status=0
      error="$(az k8s-configuration flux show --name "$1" \
        --cluster-name "$(site_cluster_name)" --resource-group "$RG_SITE" \
        --cluster-type connectedClusters -o json --only-show-errors 2>&1 >&3)" || status=$?
      if (( status != 0 )); then
        [ "$status" -ne 75 ] || exit 75
        if cp_is_not_found "$error" && ! cp_is_resource_group_not_found "$error"; then
          exit 10
        fi
        site_wait_error_message "$error" >&2
        exit 2
      fi
    } 3>&1
  )" || status=$?
  (( status != 10 )) || return 0
  (( status == 0 )) || return "$status"
  state="$(jq -er 'if type == "object" then
    (.provisioningState // .properties.provisioningState // "unknown") |
    select(type == "string") | ascii_downcase
    else empty end' <<<"$response" 2>/dev/null)" || {
    echo "The site Flux configuration response is invalid." >&2
    return 2
  }
  CP_SITE_FLUX_STATE="$state"
  case "$state" in
    deleting|deletingresources|running)
      # shellcheck disable=SC2034
      CP_WAIT_ACTIVE=true ;;
    failed|canceled|cancelled)
      echo "ERROR: Site Flux configuration deletion failed." >&2
      return 2 ;;
  esac
  printf '%s\n' "$state"
  return 1
}

site_remove_cluster() {
  local cluster_name clusters cluster_id configurations extensions output name display_name state message status=0 failed=0
  local CP_SITE_FLUX_STATE=""
  cluster_name="$(site_cluster_name)"
  if clusters="$(az connectedk8s list --resource-group "$RG_SITE" -o json \
    --only-show-errors 2>&1)"; then
    :
  else
    status=$?
    [ "$status" -ne 75 ] || return 75
    if cp_is_not_found "$clusters" && ! cp_is_resource_group_not_found "$clusters"; then
      return 0
    fi
    message="$(cp_wait_error_message "$clusters")"
    printf 'Could not list the site connected cluster (code %s).\n' \
      "$(cp_az_error_code "$clusters")" >&2
    [ -z "$message" ] || printf '%s\n' "$message" >&2
    return 1
  fi
  jq -e 'type == "array"' <<<"$clusters" >/dev/null 2>&1 || {
    echo "The site connected cluster list is invalid." >&2
    return 1
  }
  cluster_id="$(jq -er --arg name "$cluster_name" --arg run "$CP_RUN_ID" \
    '.[] | select(.name == $name and (.tags.run // $run) == $run) | .id' \
    <<<"$clusters" 2>/dev/null | head -n 1 || true)"
  [ -z "$cluster_id" ] && return 0

  status=0
  configurations="$(az k8s-configuration flux list --cluster-name "$cluster_name" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>&1)" || status=$?
  if (( status != 0 )); then
    [ "$status" -ne 75 ] || return 75
    if cp_is_not_found "$configurations" && ! cp_is_resource_group_not_found "$configurations"; then
      configurations='[]'
    else
      message="$(cp_wait_error_message "$configurations")"
      printf 'Could not list site Flux configurations (code %s).\n' \
        "$(cp_az_error_code "$configurations")" >&2
      [ -z "$message" ] || printf '%s\n' "$message" >&2
      failed=1
      configurations='[]'
    fi
  fi
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    display_name="$(printf '%s' "$name" | tr '\n\r\t' '   ' | cp_mask_text | cut -c1-120)"
    state="$(jq -r --arg name "$name" '.[] | select(.name == $name) |
      (.provisioningState // .properties.provisioningState // "unknown") | ascii_downcase' \
      <<<"$configurations")"
    if [[ "$state" == deleting || "$state" == deletingresources ]]; then
      :
    elif output="$(az k8s-configuration flux delete --name "$name" \
      --cluster-name "$cluster_name" --resource-group "$RG_SITE" \
      --cluster-type connectedClusters --force --yes --no-wait --only-show-errors 2>&1)"; then
      :
    else
      status=$?
      [ "$status" -ne 75 ] || return 75
      if cp_is_not_found "$output" && ! cp_is_resource_group_not_found "$output"; then
        continue
      fi
      status=1
      if site_wait_transient_error "$output" ||
        { ! grep -Eiq 'AuthorizationFailed|Forbidden|Invalid(Input|Template|ResourceType)|BadRequest|QuotaExceeded|NotFound' <<<"$output" &&
          grep -Eiq 'Conflict|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+409([^0-9]|$)' <<<"$output"; }; then
        CP_SITE_FLUX_STATE=""
        status=0
        site_flux_deletion_probe "$name" >/dev/null 2>&1 || status=$?
        [ "$status" -ne 75 ] || return 75
        if (( status == 0 )) || { (( status == 1 )) &&
          [[ "$CP_SITE_FLUX_STATE" == deleting || "$CP_SITE_FLUX_STATE" == deletingresources ||
            "$CP_SITE_FLUX_STATE" == running ]]; }; then
          status=0
        else
          status=1
        fi
      fi
      if (( status != 0 )); then
        message="$(cp_wait_error_message "$output")"
        printf 'Could not remove site Flux configuration %s (code %s).\n' \
          "$display_name" "$(cp_az_error_code "$output")" >&2
        [ -z "$message" ] || printf '%s\n' "$message" >&2
        failed=1
        continue
      fi
    fi
    status=0
    site_wait_progress "site Flux configuration $display_name deletion" "${CP_STALL_SECONDS:-1200}" \
      site_flux_deletion_probe "$name" || status=$?
    [ "$status" -ne 75 ] || return 75
    (( status == 0 )) || failed=1
  done < <(jq -r '.[]? | .name // empty' <<<"$configurations" 2>/dev/null)

  status=0
  extensions="$(az k8s-extension list --cluster-name "$cluster_name" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>&1)" || status=$?
  if (( status != 0 )); then
    [ "$status" -ne 75 ] || return 75
    if cp_is_not_found "$extensions"; then extensions='[]'
    else
      message="$(cp_wait_error_message "$extensions")"
      printf 'Could not list site extensions (code %s).\n' \
        "$(cp_az_error_code "$extensions")" >&2
      [ -z "$message" ] || printf '%s\n' "$message" >&2
      failed=1
      extensions='[]'
    fi
  fi
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    if output="$(az k8s-extension delete --cluster-name "$cluster_name" \
      --resource-group "$RG_SITE" --cluster-type connectedClusters --name "$name" \
      --force --yes --no-wait --only-show-errors 2>&1)"; then
      :
    else
      status=$?
      [ "$status" -ne 75 ] || return 75
      cp_is_not_found "$output" && continue
      message="$(cp_wait_error_message "$output")"
      printf 'Could not remove site extension (code %s).\n' \
        "$(cp_az_error_code "$output")" >&2
      [ -z "$message" ] || printf '%s\n' "$message" >&2
      failed=1
    fi
  done < <(jq -r '.[]? | .name // empty' <<<"$extensions" 2>/dev/null)

  status=0
  output="$(az resource delete --ids "$cluster_id" --no-wait --only-show-errors 2>&1)" || status=$?
  [ "$status" -ne 75 ] || return 75
  if (( status != 0 )) && ! cp_is_not_found "$output"; then
    message="$(cp_wait_error_message "$output")"
    printf 'Could not remove the site connected cluster (code %s).\n' \
      "$(cp_az_error_code "$output")" >&2
    [ -z "$message" ] || printf '%s\n' "$message" >&2
    return 1
  fi
  site_wait_progress "connected cluster deletion" "${CP_STALL_SECONDS:-1200}" \
    site_cluster_absent || return $?
  [ "$failed" -eq 0 ]
}

site_unlabelled_unknown_role_assignments() {
  local assignments="$1" scope_root="$2"
  jq -e --arg root "$scope_root" '
    def safe_text:
      type == "string" and length > 0 and
      (contains("\t") | not) and (contains("\n") | not) and (contains("\r") | not);
    def in_group($root):
      ascii_downcase as $scope |
      ($root | ascii_downcase) as $group |
      ($scope == $group or ($scope | startswith($group + "/")));
    def assignment_id_in_group($root):
      ascii_downcase as $id |
      ($root | ascii_downcase) as $group |
      ($id | startswith($group + "/")) and
      ($id | split("/providers/microsoft.authorization/roleassignments/") as $parts |
        ($parts | length) == 2 and
        ($parts[1] | length) > 0 and
        ($parts[1] | contains("/") | not));
    type == "array" and all(.[]; type == "object") and
    all(.[]; if ((.principalType // "") | ascii_downcase) == "unknown" and
      ((.description // "") == "") then
        ((.id | safe_text) and (.scope | safe_text) and
          (if (.scope | in_group($root)) then
            (.id | assignment_id_in_group($root))
          else true end))
      else true end)
  ' <<<"$assignments" >/dev/null 2>&1 || {
    echo "Could not validate unlabelled Unknown role assignments." >&2
    return 1
  }
  jq -r --arg root "$scope_root" '
    .[] | select(((.principalType // "") | ascii_downcase) == "unknown" and
      ((.description // "") == "")) |
    select((.scope | ascii_downcase) as $scope |
      ($root | ascii_downcase) as $group |
      ($scope == $group or ($scope | startswith($group + "/")))) |
    [ .id, .scope, .principalType, "review and remove manually" ] | @tsv
  ' <<<"$assignments"
}

site_tagged_resources() {
  local resources disks disk_error identities assignments id type name run_tag peerings scope_id
  local identity row
  local -A reported_ids=()
  local -a identity_names=()
  resources="$(az resource list --resource-group "$RG_SITE" -o json \
    --only-show-errors 2>&1)" || {
    if cp_is_not_found "$resources"; then return 0; fi
    printf 'Could not verify run resources (code %s).\n' \
      "$(cp_az_error_code "$resources")" >&2
    cp_wait_error_message "$resources" >&2
    return 1
  }
  jq -e 'type == "array"' <<<"$resources" >/dev/null 2>&1 || {
    echo "Could not verify the run resource list." >&2
    return 1
  }
  while IFS=$'\t' read -r id type name run_tag; do
    [ -n "$id" ] || continue
    if [ "$run_tag" = "$CP_RUN_ID" ] ||
      { [ "$type" = Microsoft.Compute/disks ] && [[ "$name" == *"$CP_RUN_ID"* ]]; } ||
      { [ "$type" = Microsoft.Network/virtualNetworks/virtualNetworkPeerings ] &&
        [[ "$name" == *"$CP_RUN_ID"* ]]; }; then
      printf '%s\t%s\n' "$name" "$type"
      reported_ids["${id,,}"]=1
    fi
  done < <(jq -r '.[] | [(.id // ""), (.type // ""), (.name // ""),
    ((.tags // {}).run // "")] | @tsv' <<<"$resources")

  disks="$(
    {
      local disk_status=0
      disk_error="$(az disk list --resource-group "$RG_SITE" -o json \
        --only-show-errors 2>&1 >&3)" || disk_status=$?
      if (( disk_status != 0 )); then
        [ "$disk_status" -ne 75 ] || exit 75
        printf 'Could not verify site disks (code %s).\n' "$(cp_az_error_code "$disk_error")" >&2
        exit 1
      fi
    } 3>&1
  )" || return $?
  jq -e 'type == "array" and all(.[]; (.id | type == "string" and length > 0) and
    (.name | type == "string" and length > 0))' <<<"$disks" >/dev/null 2>&1 || {
    echo "Could not verify the site disk list." >&2
    return 1
  }
  while IFS=$'\t' read -r id name; do
    [ -n "$id" ] || continue
    [ -z "${reported_ids[${id,,}]:-}" ] || continue
    printf '%s\t%s\n' "$name" "Microsoft.Compute/disks"
  done < <(jq -r --arg prefix "osdisk-${CP_NAME_PREFIX:-cp}-site-${CP_RUN_ID}-" '
    .[] | select(.name | startswith($prefix)) | [.id, .name] | @tsv
  ' <<<"$disks")

  if ! identities="$(az identity list --resource-group "$RG_SITE" -o json \
    --only-show-errors 2>&1)"; then
    if ! cp_is_not_found "$identities"; then
      printf 'Could not verify run identities (code %s).\n' \
        "$(cp_az_error_code "$identities")" >&2
      cp_wait_error_message "$identities" >&2
      return 1
    fi
    identities='[]'
  fi
  jq -e 'type == "array"' <<<"$identities" >/dev/null 2>&1 || {
    echo "Could not verify the run identity list." >&2
    return 1
  }
  while IFS= read -r identity; do
    [ -n "$identity" ] || continue
    identity_names+=("$identity")
  done < <(jq -r --arg run "$CP_RUN_ID" '
    .[] | select((.tags.run // "") == $run or ((.name // "") | endswith("-" + $run)))
    | .name // ""
  ' <<<"$identities")
  for identity in "${identity_names[@]}"; do
    if ! assignments="$(az identity federated-credential list --identity-name "$identity" \
      --resource-group "$RG_SITE" -o json --only-show-errors 2>&1)"; then
      if cp_is_not_found "$assignments"; then continue; fi
      printf 'Could not verify run federated credentials (code %s).\n' \
        "$(cp_az_error_code "$assignments")" >&2
      cp_wait_error_message "$assignments" >&2
      return 1
    fi
    jq -r --arg run "$CP_RUN_ID" '
      .[]? | select((.name // "") | contains($run))
      | [.name, "Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials"] | @tsv
    ' <<<"$assignments"
  done

  scope_id="$(az account show --query id -o tsv --only-show-errors 2>/dev/null)" || {
    echo "Could not determine the resource group scope for cleanup verification." >&2
    return 1
  }
  scope_id="/subscriptions/${scope_id}/resourceGroups/${RG_SITE}"
  assignments="$(az role assignment list --all --fill-role-definition-name false \
    --fill-principal-name false -o json --only-show-errors 2>&1)" || {
    printf 'Could not verify run role assignments (code %s).\n' \
      "$(cp_az_error_code "$assignments")" >&2
    cp_wait_error_message "$assignments" >&2
    return 1
  }
  jq -e 'type == "array"' <<<"$assignments" >/dev/null 2>&1 || {
    echo "Could not verify the run role assignment list." >&2
    return 1
  }
  if [ "$SITE_PHASE" = "verify run cleanup" ]; then
    local review_assignments="" review_scope
    if review_assignments="$(site_unlabelled_unknown_role_assignments \
        "$assignments" "$scope_id")"; then
      while IFS=$'\t' read -r id review_scope _; do
        [ -n "$id" ] || continue
        printf 'Informational: unlabelled role assignment %s at %s has principalType Unknown, a possible deleted identity; review and remove manually.\n' \
          "$id" "$review_scope" >&2
      done <<<"$review_assignments"
    else
      echo "Informational: malformed unlabelled Unknown role-assignment data; review manually." >&2
    fi
  fi
  jq -r --arg prefix "$scope_id" --arg run "$CP_RUN_ID" '
    .[] |
    ((.description // "") | startswith("cp-run=" + $run + "/")) as $run_description |
    (($prefix | ascii_downcase)) as $group |
    ((.scope // "") | ascii_downcase) as $scope |
    select(($scope == $group or ($scope | startswith($group + "/"))) and $run_description)
    | [(.id // ""), "Microsoft.Authorization/roleAssignments"] | @tsv
  ' <<<"$assignments"

  while IFS=$'\t' read -r id name; do
    [ -n "$name" ] || continue
    peerings="$(az network vnet peering list --resource-group "$RG_SITE" \
      --vnet-name "$name" -o json --only-show-errors 2>&1)" || {
      printf 'Could not verify site peerings (code %s).\n' \
        "$(cp_az_error_code "$peerings")" >&2
      cp_wait_error_message "$peerings" >&2
      return 1
    }
    jq -e 'type == "array"' <<<"$peerings" >/dev/null 2>&1 || {
      echo "Could not verify the site peering list." >&2
      return 1
    }
    jq -r --arg run "$CP_RUN_ID" '
      .[]? | select(((.id // "") | contains($run)) or
        ((.properties.remoteVirtualNetwork.id // .remoteVirtualNetwork.id // "") | contains($run))) |
      [(.id // ""), "Microsoft.Network/virtualNetworks/virtualNetworkPeerings"] | @tsv
    ' <<<"$peerings"
  done < <(jq -r '.[] | select((.type // "" | ascii_downcase) == "microsoft.network/virtualnetworks"
    and ((.tags.layer // "") == "platform" or (.tags.layer // "") == "cloud"))
    | [(.id // ""), (.name // "")] | @tsv' <<<"$resources")
}

site_remove_run() {
  local leftovers state identities assignments identity
  local response name vault_id resources id type run_tag vnet_name peerings remote peering_id scope_id
  local error_message cleanup_failed=0 settle_status=0
  local -A seen_ids=()
  local -a identity_names=()
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  SITE_PHASE="wait for site stack operation"
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  if cp_stack_active_state "$state" || [ "$state" = deletingresources ]; then
    echo "Waiting for site stack operation in state $state."
  fi
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error \
    cp_stack_settle "$SITE_STACK" "$RG_SITE" || settle_status=$?
  if (( settle_status != 0 )); then
    state="$(cp_stack_state "$SITE_STACK" "$RG_SITE" 2>/dev/null || echo unknown)"
    echo "Site removal failed while waiting for site stack state $state."
    return "$settle_status"
  fi

  if ! identities="$(az identity list --resource-group "$RG_SITE" -o json \
      --only-show-errors 2>&1)"; then
    if cp_is_not_found "$identities"; then
      identities='[]'
      else
        error_message="$(cp_wait_error_message "$identities")"
        printf 'Could not list run identities (code %s)%s.\n' \
          "$(cp_az_error_code "$identities")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
        identities='[]'
    fi
  fi
  while IFS= read -r identity; do
    [ -n "$identity" ] || continue
    identity_names+=("$identity")
  done < <(jq -r --arg run "$CP_RUN_ID" '
    .[]? | select((.tags.run // "") == $run or ((.name // "") | endswith("-" + $run)))
    | .name // ""
  ' <<<"$identities")
  scope_id="$(az account show --query id -o tsv --only-show-errors 2>/dev/null)" || {
    echo "Could not determine the resource group scope for run cleanup." >&2
    cleanup_failed=1
    scope_id=""
  }
  scope_id="/subscriptions/${scope_id}/resourceGroups/${RG_SITE}"
  if assignments="$(az role assignment list --all --fill-role-definition-name false \
    --fill-principal-name false -o json --only-show-errors 2>&1)"; then
    while IFS= read -r id; do
      [ -n "$id" ] || continue
      if response="$(az role assignment delete --ids "$id" --only-show-errors 2>&1)"; then
        :
      elif ! cp_is_not_found "$response"; then
        error_message="$(cp_wait_error_message "$response")"
        printf 'Could not remove a run role assignment (code %s)%s.\n' \
          "$(cp_az_error_code "$response")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
      fi
    done < <(jq -r --arg prefix "$scope_id" --arg run "$CP_RUN_ID" '
      .[] |
      ((.description // "") | startswith("cp-run=" + $run + "/")) as $run_description |
      (($prefix | ascii_downcase)) as $group |
      ((.scope // "") | ascii_downcase) as $scope |
      select(($scope == $group or ($scope | startswith($group + "/"))) and $run_description)
      | .id // empty
    ' <<<"$assignments")
  elif ! cp_is_not_found "$assignments"; then
    error_message="$(cp_wait_error_message "$assignments")"
    printf 'Could not list run role assignments (code %s)%s.\n' \
      "$(cp_az_error_code "$assignments")" "${error_message:+: $error_message}" >&2
    cleanup_failed=1
  fi
  for identity in "${identity_names[@]}"; do
    if ! assignments="$(az identity federated-credential list --identity-name "$identity" \
      --resource-group "$RG_SITE" -o json --only-show-errors 2>&1)"; then
      cp_is_not_found "$assignments" && continue
      error_message="$(cp_wait_error_message "$assignments")"
      printf 'Could not list run federated credentials (code %s)%s.\n' \
        "$(cp_az_error_code "$assignments")" "${error_message:+: $error_message}" >&2
      cleanup_failed=1
      continue
    fi
    while IFS= read -r name; do
      [ -n "$name" ] || continue
      if response="$(az identity federated-credential delete --name "$name" \
        --identity-name "$identity" --resource-group "$RG_SITE" --only-show-errors 2>&1)"; then
        :
      elif ! cp_is_not_found "$response"; then
        error_message="$(cp_wait_error_message "$response")"
        printf 'Could not remove a run federated credential (code %s)%s.\n' \
          "$(cp_az_error_code "$response")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
      fi
    done < <(jq -r --arg run "$CP_RUN_ID" \
      '.[]? | select((.name // "") | contains($run)) | .name' <<<"$assignments")
  done

  vault_id="$(site_stack_setting keyVaultId 2>/dev/null || true)"
  vault_id="$(site_json_value "$vault_id" 2>/dev/null || true)"
  if [ -z "$vault_id" ]; then
    local vault_status=0
    resources="$(az resource list --resource-group "$RG_SITE" -o json \
      --only-show-errors 2>&1)" || vault_status=$?
    if [ "$vault_status" -eq 75 ]; then
      return 75
    elif [ "$vault_status" -ne 0 ]; then
      error_message="$(cp_wait_error_message "$resources")"
      printf 'Could not discover the site run vault (code %s)%s.\n' \
        "$(cp_az_error_code "$resources")" "${error_message:+: $error_message}" >&2
      cleanup_failed=1
    elif ! jq -e 'type == "array"' <<<"$resources" >/dev/null 2>&1; then
      echo "Could not verify the site run vault list." >&2
      cleanup_failed=1
    else
      vault_id="$(jq -r '.[] | select((.type // "" | ascii_downcase) == "microsoft.keyvault/vaults") | .id' \
        <<<"$resources" | head -n 1)"
    fi
  fi

  SITE_PHASE="delete connected cluster"
  local cluster_status=0
  site_remove_cluster || cluster_status=$?
  [ "$cluster_status" -ne 75 ] || return 75
  [ "$cluster_status" -eq 0 ] || cleanup_failed=1
  SITE_PHASE="delete site stack"
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error CP_STACK_NO_WAIT=true \
    cp_stack_down "$SITE_STACK" "$RG_SITE" || return $?

  if ! resources="$(az resource list --resource-group "$RG_SITE" -o json \
    --only-show-errors 2>&1)"; then
    if cp_is_not_found "$resources"; then
      resources='[]'
    else
      error_message="$(cp_wait_error_message "$resources")"
      printf 'Could not list residual site resources (code %s)%s.\n' \
        "$(cp_az_error_code "$resources")" "${error_message:+: $error_message}" >&2
      return 1
    fi
  fi
  while IFS=$'\t' read -r id type name run_tag; do
    [ -n "$id" ] || continue
    if [ "$run_tag" = "$CP_RUN_ID" ] ||
      { [ "$type" = Microsoft.Compute/disks ] && [[ "$name" == *"$CP_RUN_ID"* ]]; } ||
      { [ "$type" = Microsoft.Network/virtualNetworks/virtualNetworkPeerings ] &&
        [[ "$name" == *"$CP_RUN_ID"* ]]; }; then
      [ -z "${seen_ids[$id]:-}" ] || continue
      seen_ids["$id"]=1
      if response="$(az resource delete --ids "$id" --only-show-errors 2>&1)"; then
        :
      elif ! cp_is_not_found "$response"; then
        error_message="$(cp_wait_error_message "$response")"
        printf 'Could not remove a residual site resource (code %s)%s.\n' \
          "$(cp_az_error_code "$response")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
      fi
    fi
  done < <(jq -r '.[] | [(.id // ""), (.type // ""), (.name // ""),
    ((.tags // {}).run // "")] | @tsv' <<<"$resources")

  while IFS=$'\t' read -r id vnet_name; do
    [ -n "$vnet_name" ] || continue
    if ! peerings="$(az network vnet peering list --resource-group "$RG_SITE" \
      --vnet-name "$vnet_name" -o json --only-show-errors 2>&1)"; then
      error_message="$(cp_wait_error_message "$peerings")"
      printf 'Could not list hub peerings (code %s)%s.\n' \
        "$(cp_az_error_code "$peerings")" "${error_message:+: $error_message}" >&2
      cleanup_failed=1
      continue
    fi
    while IFS=$'\t' read -r peering_id name remote; do
      [ -n "$peering_id" ] || continue
      if [[ "$name" == "peer-platform-to-site-$CP_RUN_ID" ||
            "$name" == "peer-cloud-to-site-$CP_RUN_ID" ]]; then
        :
      elif [[ ! "$name" =~ ^peer-(platform|cloud)-to-site-r[0-9a-f]{6}$ ]]; then
        continue
      elif [ -z "$remote" ]; then
        continue
      elif response="$(az resource show --ids "$remote" -o json --only-show-errors 2>&1)"; then
        continue
      elif ! cp_is_not_found "$response"; then
        continue
      fi
      [ -z "${seen_ids[$peering_id]:-}" ] || continue
      seen_ids["$peering_id"]=1
      if response="$(az resource delete --ids "$peering_id" --only-show-errors 2>&1)"; then
        :
      elif ! cp_is_not_found "$response"; then
        error_message="$(cp_wait_error_message "$response")"
        printf 'Could not remove a site network peering (code %s)%s.\n' \
          "$(cp_az_error_code "$response")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
      fi
    done < <(jq -r '.[]? | [(.id // ""), (.name // ""),
      (.properties.remoteVirtualNetwork.id // .remoteVirtualNetwork.id // "")] | @tsv' <<<"$peerings")
  done < <(jq -r '.[] | select((.type // "" | ascii_downcase) == "microsoft.network/virtualnetworks"
    and ((.tags.layer // "") == "platform" or (.tags.layer // "") == "cloud"))
    | [(.id // ""), (.name // "")] | @tsv' <<<"$resources")
  if [ -n "${vault_id:-}" ] && ! jq -en --arg scope "$scope_id" --arg vault "$vault_id" '
      ($scope | ascii_downcase) as $scope |
      ($vault | ascii_downcase) as $vault |
      ($scope + "/providers/microsoft.keyvault/vaults/") as $prefix |
      ($vault | startswith($prefix)) and
      (($vault | ltrimstr($prefix)) | length > 0 and (contains("/") | not))
    ' >/dev/null; then
    echo "The site run vault is outside the resource group or has an invalid ID." >&2
    cleanup_failed=1
    vault_id=""
  fi
  if [ -n "${vault_id:-}" ]; then
    for name in "site-${CP_RUN_ID}-join" "site-${CP_RUN_ID}-sql" \
      "site-${CP_RUN_ID}-vpn"; do
      if response="$(az rest --method delete \
        --url "https://management.azure.com${vault_id}/secrets/${name}?api-version=2023-07-01" \
        --only-show-errors 2>&1)"; then
        :
      elif ! cp_is_not_found "$response"; then
        error_message="$(cp_wait_error_message "$response")"
        printf 'Could not remove site run secret (code %s)%s.\n' \
          "$(cp_az_error_code "$response")" "${error_message:+: $error_message}" >&2
        cleanup_failed=1
      fi
    done
  fi

  SITE_PHASE="verify run cleanup"
  leftovers="$(site_tagged_resources)" || return 1
  while IFS= read -r row; do
    [ -z "$row" ] || printf 'Remaining resource: %s\n' "${row//$'\t'/ }"
  done <<<"$leftovers"
  [ -z "$leftovers" ] && (( cleanup_failed == 0 ))
}

site_sweep_selection() {
  local all="$1" only_run="$2" own="$3"
  [ -z "$only_run" ] || cp_run_id_ok "$only_run" || return 1
  jq -r --arg all "$all" --arg only "$only_run" --arg own "$own" \
    --arg tier_a "${CP_SITE_SWEEP_TIER_A:-false}" "$CP_JQ_TIME"'
    .[] | select(.name | startswith("cp-site-")) |
    . as $stack |
    ($stack.tags.run // "") as $run |
    ($stack.tags.createdAt // "") as $created |
    (($stack.provisioningState // "unknown") == "deploying") as $deploying |
    (if $only != "" or $created == "" then 0 else (now - ($created | cp_epoch)) end) as $age |
    select($run | test("^r[0-9a-f]{6}$")) |
    select($run != $own) |
    select(if $only != "" then $run == $only
      else $all == "true" or ($tier_a == "true" and $stack.tags.origin == "tier-a-run")
        or $age >= 86400 or ($deploying and $age >= 7800) end) |
    [$run, (if $only != "" then "selected run" elif $all == "true" then "all"
      elif $tier_a == "true" and $stack.tags.origin == "tier-a-run" then "abandoned Tier A run"
      elif $age >= 86400 then "older than 24 hours" else "deploying over 130 minutes" end),
      ($stack.provisioningState // "unknown")] | @tsv'
}

site_sweep() {
  local SITE_STACK="${SITE_STACK:-}" CP_RUN_ID="${CP_RUN_ID:-}" CP_CREATED_AT="${CP_CREATED_AT:-}"
  local all="$1" only_run="${2:-}" own="${3:-${CP_SITE_SWEEP_EXCLUDE_RUN:-}}" stacks selected clusters active_runs run reason state
  local CP_SITE_CLUSTER_NAME="${CP_SITE_CLUSTER_NAME:-}" CP_SITE_NODE_NAME="${CP_SITE_NODE_NAME:-}"
  local rows="" result failures=0 status
  if [ "$#" -ge 4 ]; then
    selected="$4"
  else
    stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
    selected="$(site_sweep_selection "$all" "$only_run" "$own" <<<"$stacks")" || return 1
  fi
  while IFS=$'\t' read -r run reason state; do
    [ -n "$run" ] || continue
    CP_RUN_ID="$run"
    SITE_STACK="cp-site-$run"
    if (
    case "$state" in
      succeeded|failed|canceled|not-found) ;;
      *)
        echo "Waiting for site stack operation in state $state."
        CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error \
          cp_stack_settle "$SITE_STACK" "$RG_SITE" || exit $?
        ;;
    esac
    unset CP_SITE_CLUSTER_NAME CP_SITE_NODE_NAME
    site_load_stack_settings || true
    site_remove_run
    ); then
      result=removed
    else
      status=$?
      [ "$status" -ne 75 ] || return 75
      result=failed
      failures=1
    fi
    [ -z "${SITE_CUSTOM_DATA:-}" ] || rm -f "$SITE_CUSTOM_DATA"
    SITE_CUSTOM_DATA=""
    rows+="$run"$'\t'"$reason"$'\t'"$result"$'\n'
  done <<<"$selected"

  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  # The stack list exceeds the size limit of a single command-line argument; jq reads it from
  # standard input.
  active_runs="$(jq -c '[.[] | select(.name | startswith("cp-site-")) | .tags.run // empty]' \
    <<<"$stacks")"
  clusters="$(az connectedk8s list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  while IFS=$'\t' read -r run cluster; do
    [ -n "$run" ] || continue
    if ! jq -e --arg run "$run" 'index($run) != null' <<<"$active_runs" >/dev/null; then
      CP_RUN_ID="$run"
      az resource delete --ids "$cluster" --only-show-errors || return 1
      rows+="$run"$'\t'"orphaned connected cluster"$'\t'"removed"$'\n'
    fi
  done < <(jq -r --arg only "$only_run" --arg own "$own" '.[] |
    select(.tags.layer == "site" and .tags.run != null) |
    select(.tags.run != $own) |
    select($only == "" or .tags.run == $only) | [.tags.run, .id] | @tsv' <<<"$clusters")
  printf '%s' "$rows" | cp_table "Run" "Reason" "Result"
  return "$failures"
}

site_stack_terminal() {
  local state
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  case "$state" in
    succeeded|failed|canceled|not-found) return 0 ;;
    *) return 1 ;;
  esac
}

site_on_exit() {
  local status="$1"
  [ "$status" -ne 0 ] || return 0
  if [ "$status" -eq 75 ]; then
    echo "The run was retained after interruption; resume with ./deploy.sh site-up $CP_RUN_ID."
    return 0
  fi
  if [ "${SITE_CREATED:-false}" = true ]; then
    CP_DEADLINE=$((SECONDS + 1800))
    CP_MAX_END_EPOCH=$(($(date +%s) + 1800))
    export CP_DEADLINE CP_MAX_END_EPOCH
    if [ "${SITE_PHASE:-}" = "wait for Azure Arc connection" ]; then
      site_node_boot_diagnostics || true
    fi
    site_report_failure || true
    if [ "${CP_SITE_REMOVE_ON_FAILURE:-true}" != false ]; then
      site_remove_run || echo "Automatic cleanup failed; run ./deploy.sh site-down $CP_RUN_ID."
    fi
  elif [ -n "${CP_RUN_ID:-}" ]; then
    site_report_failure || true
    echo "No automatic removal was performed; remove run resources with ./deploy.sh site-down $CP_RUN_ID."
  fi
}

site_up_exit() {
  local status=$?
  site_on_exit "$status"
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}"
  rm -rf -- "${SITE_CREDENTIALS:-}"
  return "$status"
}

site_remove_temp_files() {
  local status=$?
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}"
  rm -rf -- "${SITE_CREDENTIALS:-}"
  return "$status"
}

site_remove_custom_data() {
  local status=$?
  rm -f "${SITE_CUSTOM_DATA:-}"
  return "$status"
}
