#!/usr/bin/env bash
# Usage: /azure tier-b-site-up <run> <release version>
# Deploys the Azure Local site in resumable infrastructure, staging and configuration phases.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"

TIER_B_SITE_TEMP_DIR=""
TIER_B_SITE_PROXY_PID=""
# shellcheck disable=SC2034
TIER_B_SITE_KEY_VAULT_NAME=""

tier_b_site_cleanup() {
  local status=$?
  trap - EXIT
  if [ -n "$TIER_B_SITE_PROXY_PID" ]; then
    kill "$TIER_B_SITE_PROXY_PID" >/dev/null 2>&1 || true
    wait "$TIER_B_SITE_PROXY_PID" >/dev/null 2>&1 || true
  fi
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  exit "$status"
}

tier_b_site_compile_parameters() {
  local configure="$1" suspended="$2" issuer="$3" output="$4" root="$5"
  export CP_CONFIGURE_CLUSTER="$configure"
  export CP_RELEASES_SUSPENDED="$suspended"
  export CP_OIDC_ISSUER_URL="$issuer"
  export CP_RUN_ID CP_RELEASE_JSON
  bicep build-params "$root/infra/tier-b/site.bicepparam" --stdout |
    jq -er '.parametersJson | select(type == "string" and length > 0)' >"$output"
}

tier_b_site_credentials() {
  local registry token_password_file
  registry="${TIER_B_SITE_REGISTRY_LOGIN_SERVER%%.*}"
  token_password_file="$TIER_B_SITE_TEMP_DIR/registry-password"
  chmod 600 "$token_password_file"
  az acr token credential generate --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
    --resource-group "$RG_PLATFORM" --query "credentials.passwords[0].value" -o tsv \
    --only-show-errors >"$token_password_file"
  [ -s "$token_password_file" ]
}

tier_b_site_write_password() {
  local secret_name="tierb-${CP_RUN_ID}-sql" expiry
  expiry="$(date -u -d '+30 days' +%s)" || return 1
  tier_b_write_admin_secret "$secret_name" "$expiry" "$TIER_B_SITE_TEMP_DIR/sql-admin-password"
}

tier_b_site_stage_secrets() {
  local kubeconfig="$TIER_B_SITE_TEMP_DIR/kubeconfig" proxy_log="$TIER_B_SITE_TEMP_DIR/proxy.log"
  local operator_dir="$TIER_B_SITE_TEMP_DIR/operator-ca" sql_password
  mkdir -m 700 "$operator_dir"
  tier_b_site_start_proxy "$kubeconfig" "$proxy_log"
  cp_wait "cluster-connect proxy" 120 tier_b_site_proxy_ready "$kubeconfig" || return 1

  if ! KUBECONFIG="$kubeconfig" kubectl -n cert-manager get secret operator-ca \
    --ignore-not-found -o name | grep -q '^secret/operator-ca$'; then
    openssl ecparam -name prime256v1 -genkey -noout \
      -out "$operator_dir/tls.key"
    chmod 600 "$operator_dir/tls.key"
    openssl req -x509 -new -sha256 -days 30 -key "$operator_dir/tls.key" \
      -subj "/CN=critical-path-tierb-${CP_RUN_ID}" -out "$operator_dir/tls.crt"
    chmod 600 "$operator_dir/tls.crt"
    cp "$operator_dir/tls.crt" "$operator_dir/ca.crt"
    chmod 600 "$operator_dir/ca.crt"
  else
    KUBECONFIG="$kubeconfig" kubectl -n cert-manager get secret operator-ca \
      -o jsonpath='{.data.ca\.crt}' |
      python3 -c 'import base64,sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.buffer.read(), validate=True))' \
        >"$operator_dir/ca.crt"
    chmod 600 "$operator_dir/ca.crt"
  fi

  sql_password=""
  if ! KUBECONFIG="$kubeconfig" kubectl -n local-data get secret sql-admin \
    --ignore-not-found -o name | grep -q '^secret/sql-admin$'; then
    tier_b_site_write_password || return 1
    sql_password="$TIER_B_SITE_TEMP_DIR/sql-admin-password"
  fi
  tier_b_site_credentials || return 1

  local site_secrets
  site_secrets="$(dirname "${BASH_SOURCE[0]}")/../../infra/sites/cloud/first-boot/site-secrets.sh"
  [ -x "$site_secrets" ] || return 1
  env \
    "SITE_KUBECTL=kubectl --kubeconfig $kubeconfig" \
    "SITE_OPERATOR_CA_DIR=$operator_dir" \
    "SITE_REGISTRY_PASSWORD_FILE=$TIER_B_SITE_TEMP_DIR/registry-password" \
    "SITE_SQL_ADMIN_PASSWORD_FILE=$sql_password" \
    "SITE_SQL_ADMIN_SECRET=tierb-${CP_RUN_ID}-sql" \
    "SITE_REFRESH_REGISTRY_PULL=true" \
    "SITE_REGISTRY=$TIER_B_SITE_REGISTRY_LOGIN_SERVER" \
    "SITE_REGISTRY_TOKEN=$TIER_B_SITE_TOKEN" \
    "SITE_SQL_ENDPOINT=sql-${CP_RUN_ID}.cp-tierb.internal,1433" \
    "SITE_IDENTITY_MODE=workload-identity" \
    bash "$site_secrets" "$TIER_B_SITE_TEMP_DIR/work"
}

main() {
  [ "$#" -eq 2 ] || {
    echo "Usage: /azure tier-b-site-up <run> <release version>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  [[ "$2" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]] || {
    echo "Invalid release version; expected a commit hash and build number."
    return 1
  }
  cp_init
  cp_deadline 110
  CP_RUN_ID="$1"
  CP_CREATED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  export CP_RUN_ID CP_CREATED_AT
  TIER_B_STACK="$(tier_b_stack_name "$CP_RUN_ID")"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TIER_B_SITE_TEMP_DIR"
  mkdir -m 700 "$TIER_B_SITE_TEMP_DIR/work"
  trap tier_b_site_cleanup EXIT

  local state root release_json custom_location_id region sql_image_id parameters
  state="$(cp_stack_state "$TIER_B_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The Tier B host stack must have succeeded. Run /azure tier-b-up first."
    return 1
  }
  tier_b_load_platform || return 1
  tier_b_prerequisite_ids || return 1
  tier_b_site_load_platform || return 1
  region="$(cp_stack_output "$TIER_B_STACK" "$RG_SITE" azureLocalInstanceLocation |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  custom_location_id="$(az customlocation show --resource-group "$RG_SITE" --name jumpstart \
    --query id -o tsv --only-show-errors)" || return 1
  [ -n "$custom_location_id" ] && [ "$custom_location_id" != None ] || return 1

  release_json="$(cp_release_summary "$2")" || return 1
  jq -e 'type == "object" and (.platformRepository | type == "string" and length > 0) and
    (.releaseRepository | type == "string" and length > 0) and
    (.platformArtefact | type == "object") and (.releaseArtefact | type == "object") and
    (.platformPublicKey | type == "string" and length > 0) and
    (.releasePublicKey | type == "string" and length > 0)' <<<"$release_json" >/dev/null || {
    echo "The release summary is invalid."
    return 1
  }
  CP_RELEASE_JSON="$release_json"
  export CP_RELEASE_JSON
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

  if [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" = not-found ]; then
    tier_b_site_write_password || return 1
  fi
  local configured=false site_state deployed_release release_same=false
  site_state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  if [ "$site_state" != not-found ]; then
    configured="$(cp_stack_output "$TIER_B_SITE_STACK" "$RG_SITE" clusterConfigurationApplied |
      jq -r 'if . == true or . == "true" then "true" else "false" end' 2>/dev/null || echo false)"
    deployed_release="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
      --query parameters.release.value -o json --only-show-errors 2>/dev/null || echo null)"
    if jq -e --argjson expected "$release_json" '. == $expected' \
      <<<"$deployed_release" >/dev/null 2>&1; then
      release_same=true
    fi
    if [ "$configured" = true ] && [ "$release_same" = true ] && tier_b_site_flux_settled; then
      echo "Tier B site stack: $TIER_B_SITE_STACK"
      echo "Connected cluster: $TIER_B_SITE_CLUSTER"
      echo "Flux configurations: Compliant"
      return 0
    fi
  fi
  tier_b_site_prepare_acr_token || return 1
  tier_b_site_create_sql_image "$region" "$custom_location_id" || return 1
  sql_image_id="$(az stack-hci-vm image show --resource-group "$RG_SITE" \
    --name "$TIER_B_SITE_IMAGE" --query id -o tsv --only-show-errors)" || return 1

  local ssh_public_key="$TIER_B_SITE_TEMP_DIR/ssh.pub"
  ssh-keygen -q -t ed25519 -N '' -f "$TIER_B_SITE_TEMP_DIR/ssh" -C "tierb-${CP_RUN_ID}"
  chmod 600 "$TIER_B_SITE_TEMP_DIR/ssh" "$ssh_public_key"
  export AZURE_LOCATION="$CP_LOCATION"
  export CP_TIER_B_INSTANCE_LOCATION="$region"
  export CP_TIER_B_CUSTOM_LOCATION_ID="$custom_location_id"
  export CP_PLATFORM_VNET_ID="$TIER_B_PLATFORM_VNET_ID"
  export CP_PRIVATE_ENDPOINT_PREFIX="$TIER_B_SITE_PRIVATE_ENDPOINT_PREFIX"
  export CP_LOG_ANALYTICS_WORKSPACE_ID
  CP_LOG_ANALYTICS_WORKSPACE_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId |
    jq -er 'select(type == "string" and length > 0)')"
  export CP_K8S_RUNTIME_FPA_OBJECT_ID="$TIER_B_K8S_RUNTIME_OBJECT_ID"
  export CP_AZURE_LOCAL_KUBERNETES_VERSION="${CP_AZURE_LOCAL_KUBERNETES_VERSION:-1.34.4}"
  export CP_ARC_NETWORKING_EXTENSION_VERSION="${CP_ARC_NETWORKING_EXTENSION_VERSION:-1.0.0}"
  export CP_SQL_EXTENSION_VERSION="${CP_SQL_EXTENSION_VERSION:-1.1}"
  export CP_TIER_B_SQL_IMAGE_ID="$sql_image_id"
  export CP_TIER_B_SQL_IP_ADDRESS="${CP_TIER_B_SQL_IP_ADDRESS:-10.10.0.15}"
  CP_KEY_VAULT_SUBSCRIPTION_ID="$(az account show --query id -o tsv --only-show-errors)"
  export CP_KEY_VAULT_SUBSCRIPTION_ID
  export CP_KEY_VAULT_RESOURCE_GROUP="$RG_PLATFORM"
  export CP_KEY_VAULT_NAME="$TIER_B_SITE_KEY_VAULT_NAME"
  export CP_TIER_B_SQL_PASSWORD_SECRET="tierb-${CP_RUN_ID}-sql"
  export CP_REGISTRY_LOGIN_SERVER="$TIER_B_SITE_REGISTRY_LOGIN_SERVER"
  export CP_SERVICE_BUS_HOST="$TIER_B_SITE_SERVICE_BUS_HOST"
  export CP_QUEUE_IDS="$TIER_B_SITE_QUEUE_IDS"
  CP_TIER_B_SSH_PUBLIC_KEY="$(cat "$ssh_public_key")"
  export CP_TIER_B_SSH_PUBLIC_KEY
  export CP_FLUX_EXTENSION_VERSION="${CP_FLUX_EXTENSION_VERSION:-1.26.6}"
  export CP_POLICY_EXTENSION_VERSION="${CP_POLICY_EXTENSION_VERSION:-1.17.1}"
  export CP_MONITOR_EXTENSION_VERSION="${CP_MONITOR_EXTENSION_VERSION:-}"
  export CP_OIDC_ISSUER_URL=""

  parameters="$TIER_B_SITE_TEMP_DIR/site.parameters.json"
  if [ "$configured" != true ]; then
    tier_b_site_compile_parameters false true "" "$parameters" "$root" || return 1
    cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" "$root/infra/tier-b/site.bicep" \
      "$parameters" none
  fi
  local remaining
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  cp_wait "Azure Local connected cluster" "$remaining" tier_b_site_cluster_connected || return 1
  local issuer
  issuer="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
    --query oidcIssuerProfile.issuerUrl -o tsv --only-show-errors)" || return 1
  [ -n "$issuer" ] && [ "$issuer" != None ] || return 1

  tier_b_site_stage_secrets || return 1
  tier_b_site_compile_parameters true true "$issuer" "$parameters" "$root" || return 1
  cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" "$root/infra/tier-b/site.bicep" \
    "$parameters" none
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || {
    echo "Continue with /azure tier-b-site-up $CP_RUN_ID $2"
    return 0
  }
  if ! cp_wait "Tier B platform Flux configuration to become Compliant" "$remaining" \
    tier_b_site_flux_platform_settled; then
    echo "Continue with /azure tier-b-site-up $CP_RUN_ID $2"
    return 0
  fi
  tier_b_site_compile_parameters true false "$issuer" "$parameters" "$root" || return 1
  cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" "$root/infra/tier-b/site.bicep" \
    "$parameters" none
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || {
    echo "Continue with /azure tier-b-site-up $CP_RUN_ID $2"
    return 0
  }
  if ! cp_wait "Tier B Flux configurations to become Compliant" "$remaining" \
    tier_b_site_flux_settled; then
    echo "Continue with /azure tier-b-site-up $CP_RUN_ID $2"
    return 0
  fi
  printf 'Tier B site stack: %s\nConnected cluster: %s\nFlux configurations: Compliant\n' \
    "$TIER_B_SITE_STACK" "$TIER_B_SITE_CLUSTER"
}

main "$@" 2>&1 | cp_sanitise
