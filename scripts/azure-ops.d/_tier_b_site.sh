#!/usr/bin/env bash
# Shared implementation for the nested Azure Local site commands.
# shellcheck shell=bash
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

# shellcheck disable=SC2034
TIER_B_SITE_STACK=""
TIER_B_SITE_CLUSTER=""
TIER_B_SITE_IMAGE=""
TIER_B_SITE_TOKEN=""

tier_b_site_stack_name() {
  printf 'cp-tierb-site-%s\n' "$1"
}

tier_b_site_cluster_name() {
  printf 'aks-tb%s\n' "${1#r}"
}

tier_b_site_image_name() {
  printf 'sql-%s\n' "${1#r}"
}

tier_b_site_load_platform() {
  tier_b_load_platform || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_PRIVATE_ENDPOINT_PREFIX="$(cp_stack_output cp-platform "$RG_PLATFORM" privateEndpointPrefix |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_SERVICE_BUS_HOST="$(cp_stack_output cp-platform "$RG_PLATFORM" serviceBusHost |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_QUEUE_IDS="$(cp_stack_output cp-platform "$RG_PLATFORM" queueIds |
    jq -ec 'select(type == "object" and length > 0)')" || return 1
  TIER_B_SITE_REGISTRY_LOGIN_SERVER="$(cp_stack_output cp-platform "$RG_PLATFORM" registryLoginServer |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_SITE_PULL_TOKEN_NAME="$(cp_stack_output cp-platform "$RG_PLATFORM" pullTokenName |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_KEY_VAULT_NAME="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultName |
    jq -er 'select(type == "string" and length > 0)')" || return 1
}

tier_b_site_cluster_connected() {
  [ "$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query connectivityStatus -o tsv --only-show-errors 2>/dev/null || true)" = Connected ]
}

tier_b_site_flux_platform_settled() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e '[.[] | select(.name == "platform")] |
    length == 1 and .[0].complianceState == "Compliant"' <<<"$configurations" >/dev/null
}

tier_b_site_flux_settled() {
  local configurations
  configurations="$(az k8s-configuration flux list --cluster-name "$TIER_B_SITE_CLUSTER" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null)" || return 1
  jq -e 'length > 0 and all(.[]; .complianceState == "Compliant")' \
    <<<"$configurations" >/dev/null
}

tier_b_site_prepare_acr_token() {
  local registry scope_map scope_map_name
  registry="${TIER_B_SITE_REGISTRY_LOGIN_SERVER%%.*}"
  scope_map="$(az acr token show --name "$TIER_B_SITE_PULL_TOKEN_NAME" --registry "$registry" \
    --resource-group "$RG_PLATFORM" --query scopeMapId -o tsv --only-show-errors)" || return 1
  scope_map_name="${scope_map##*/}"
  TIER_B_SITE_TOKEN="tierb-${CP_RUN_ID}"
  if ! az acr token show --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
    --resource-group "$RG_PLATFORM" --output none --only-show-errors >/dev/null 2>&1; then
    az acr token create --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
      --resource-group "$RG_PLATFORM" --scope-map "$scope_map_name" \
      --output none --only-show-errors >/dev/null
  fi
}

tier_b_site_create_sql_image() {
  local region="$1" custom_location="$2" disk_name disk_exists sas_file response
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  if az stack-hci-vm image show --resource-group "$RG_SITE" --name "$TIER_B_SITE_IMAGE" \
    --only-show-errors --output none >/dev/null 2>&1; then
    return 0
  fi
  disk_name="sqlimg${CP_RUN_ID#r}"
  disk_exists=false
  if az disk show --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1; then
    disk_exists=true
  fi
  if [ "$disk_exists" = false ]; then
    az disk create --resource-group "$RG_SITE" --name "$disk_name" --location "$CP_LOCATION" \
      --image-reference "MicrosoftSQLServer:sql2025-ws2025:entdev-gen2:17.0.251204" \
      --os-type Windows --hyper-v-generation V2 --only-show-errors --output none >/dev/null
  fi
  sas_file="$(mktemp)"
  chmod 600 "$sas_file"
  if ! az disk grant-access --resource-group "$RG_SITE" --name "$disk_name" \
    --duration-in-seconds 86400 --query accessSas -o tsv --only-show-errors >"$sas_file"; then
    rm -f "$sas_file"
    return 1
  fi
  response="$(cat "$sas_file")"
  if [ -z "$response" ] || [ "$response" = None ]; then
    rm -f "$sas_file"
    return 1
  fi
  az stack-hci-vm image create --subscription "$(az account show --query id -o tsv --only-show-errors)" \
    --resource-group "$RG_SITE" --custom-location "$custom_location" --location "$region" \
    --name "$TIER_B_SITE_IMAGE" --os-type Windows --image-path "$response" \
    --only-show-errors --output none >/dev/null
  unset response
  az disk revoke-access --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1 || true
  az disk delete --resource-group "$RG_SITE" --name "$disk_name" --yes \
    --only-show-errors --output none >/dev/null
  rm -f "$sas_file"
}

tier_b_site_start_proxy() {
  local kubeconfig="$1" log="$2"
  az connectedk8s proxy --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --file "$kubeconfig" --only-show-errors >"$log" 2>&1 &
  TIER_B_SITE_PROXY_PID=$!
  export TIER_B_SITE_PROXY_PID
}

tier_b_site_proxy_ready() {
  local kubeconfig="$1"
  KUBECONFIG="$kubeconfig" kubectl get --raw=/readyz >/dev/null 2>&1
}
