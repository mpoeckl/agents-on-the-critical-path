#!/usr/bin/env bash
# Usage: ./deploy.sh tier-b-site-up <run> <release version>
# Deploys the Azure Local site in resumable infrastructure, staging and configuration phases.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b_site.sh"
export CP_AZ_RETRY=true
cp_enable_az_retries

TIER_B_SITE_TEMP_DIR=""
# shellcheck disable=SC2034
TIER_B_SITE_PROXY_PID=""
TIER_B_SITE_KEY_VAULT_NAME=""
TIER_B_SITE_SQL_VM_NAME=""
TIER_B_SITE_SQL_VM_ID=""
# shellcheck disable=SC2034
TIER_B_SITE_SUBSCRIPTION_ID=""

tier_b_site_cleanup() {
  local status="$1"
  tier_b_site_stop_proxy || status=1
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || rm -rf -- "$TIER_B_SITE_TEMP_DIR"
  return "$status"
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
  (umask 077; : >"$token_password_file")
  chmod 600 "$token_password_file"
  # The command returns the generated passwords at the top level of its response, as
  # ./deploy.sh platform-up reads them; only password1 is regenerated.
  if ! az acr token credential generate --name "$TIER_B_SITE_TOKEN" --registry "$registry" \
    --password1 --expiration-in-days 3 \
    --resource-group "$RG_PLATFORM" --query "passwords[?name=='password1'].value | [0]" \
    -o tsv --only-show-errors >"$token_password_file" 2>"$TIER_B_SITE_TEMP_DIR/acr-token.log"; then
    echo "Could not generate the registry pull credential."
    return 1
  fi
  # The tab-separated output ends with a line break, which would otherwise become part of the
  # password in the registry credential of the cluster.
  if ! python3 -c '
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    value = source.read().rstrip("\r\n")
with open(sys.argv[1], "w", encoding="utf-8") as target:
    target.write(value)
' "$token_password_file" 2>/dev/null; then
    echo "Could not prepare the registry pull credential."
    return 1
  fi
  if [ ! -s "$token_password_file" ] || grep -qx None "$token_password_file"; then
    echo "The registry pull credential is empty."
    return 1
  fi
}

# Succeeds when the site stack deployed the requested release, compared as canonical JSON. A
# stack whose release cannot be read counts as another release, so that the configuration is
# applied again.
tier_b_site_release_deployed() {
  local deployed
  deployed="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.release.value -o json --only-show-errors 2>/dev/null)" || return 1
  [ "$(jq -cS . <<<"$deployed" 2>/dev/null)" = "$(jq -cS . <<<"$CP_RELEASE_JSON" 2>/dev/null)" ] &&
    [ -n "$(jq -c 'select(type == "object" and length > 0)' <<<"$deployed" 2>/dev/null)" ]
}

# Prints why the Flux configurations are not compliant yet, before a continuation or a failure.
tier_b_site_report_flux_progress() {
  # shellcheck disable=SC2034
  TIER_B_SITE_FLUX_REPORTED=true
  # Diagnostics still need one read after the wait has exhausted its deadline.
  if (( $(cp_remaining) <= 1 )); then
    CP_AZ_RETRY=false tier_b_site_report_flux_objects || true
  else
    tier_b_site_report_flux_objects || true
  fi
  tier_b_site_report_cluster_state || true
}

tier_b_site_write_password() {
  local secret_name="tierb-${CP_RUN_ID}-sql" expiry
  expiry="$(date -u -d '+2 days' +%s)" || return 1
  tier_b_write_admin_secret "$secret_name" "$expiry"
}

# Runs the shared secret staging script, which prints nothing so that no secret value can
# reach a log. An ERR trap, inherited by its functions and command substitutions, records the
# line numbers and function names where it stopped, and only those are printed.
tier_b_site_run_secret_staging() {
  local site_secrets="$1" kubeconfig="$2" operator_dir="$3" trace stops
  trace="$TIER_B_SITE_TEMP_DIR/site-secrets-trace"
  (umask 077; : >"$trace")
  if env \
    "SITE_KUBECTL=kubectl --kubeconfig $kubeconfig" \
    "SITE_OPERATOR_CA_DIR=$operator_dir" \
    "SITE_REGISTRY_PASSWORD_FILE=$TIER_B_SITE_TEMP_DIR/registry-password" \
    "SITE_SQL_ADMIN_SECRET=tierb-${CP_RUN_ID}-sql" \
    "SITE_REFRESH_REGISTRY_PULL=true" \
    "SITE_REGISTRY=$TIER_B_SITE_REGISTRY_LOGIN_SERVER" \
    "SITE_REGISTRY_TOKEN=$TIER_B_SITE_TOKEN" \
    "SITE_SQL_ENDPOINT=sql-${CP_RUN_ID}.cp-tierb.internal,1433" \
    "SITE_IDENTITY_MODE=workload-identity" \
    bash -c '
      exec 3>"$1"
      shift
      set -E
      trap '\''printf "%s %s %s\n" "$LINENO" "${FUNCNAME[0]:-main}" "${BASH_LINENO[0]:-0}" >&3'\'' ERR
      # shellcheck source=/dev/null
      source "$@"
    ' tier-b-site-secrets "$trace" "$site_secrets" "$TIER_B_SITE_TEMP_DIR/work"; then
    rm -f -- "$trace"
    return 0
  fi
  stops="$(grep -E '^[0-9]+ [A-Za-z_]+ [0-9]+$' "$trace" 2>/dev/null | awk '!seen[$0]++' |
    head -n 4 | awk '{
      printf "%s", (NR > 1 ? "; " : "")
      if ($2 == "main" || $2 == "source") { printf "line %s in %s", $1, $2 }
      else { printf "line %s in %s, called from line %s", $1, $2, $3 }
    }')"
  rm -f -- "$trace"
  printf 'Secret staging stopped in infra/sites/cloud/first-boot/site-secrets.sh: %s.\n' \
    "${stops:-no line recorded}"
  return 1
}

tier_b_site_admin_progress() {
  local kubeconfig="$1" namespaces secrets
  namespaces="$(KUBECONFIG="$kubeconfig" kubectl auth can-i create namespaces 2>/dev/null)" || namespaces=unknown
  if [ "$namespaces" != yes ]; then
    echo "no unknown"
    return 1
  fi
  secrets="$(KUBECONFIG="$kubeconfig" kubectl auth can-i create secrets --all-namespaces 2>/dev/null)" || secrets=unknown
  [ "$secrets" = yes ] || secrets=no
  printf '%s %s\n' "$namespaces" "$secrets"
  [ "$namespaces" = yes ] && [ "$secrets" = yes ]
}

tier_b_site_stage_secrets() {
  local kubeconfig="$TIER_B_SITE_TEMP_DIR/kubeconfig"
  local operator_dir="$TIER_B_SITE_TEMP_DIR/operator-ca"
  local site_secrets wait_status
  mkdir -m 700 "$operator_dir" || return 1
  tier_b_site_connect_cluster || return 1
  wait_status=0
  cp_wait_progress "cluster administrator access" "${CP_CLUSTER_ACCESS_WAIT_SECONDS:-900}" \
    tier_b_site_admin_progress "$kubeconfig" || wait_status=$?
  if [ "$wait_status" -ne 0 ]; then
    echo "The deployment identity has no administrator access to the cluster yet."
    return "$wait_status"
  fi

  if ! KUBECONFIG="$kubeconfig" kubectl -n cert-manager get secret operator-ca \
    --ignore-not-found -o name | grep -q '^secret/operator-ca$'; then
    if ! { openssl ecparam -name prime256v1 -genkey -noout \
      -out "$operator_dir/tls.key" &&
      chmod 600 "$operator_dir/tls.key" &&
      openssl req -x509 -new -sha256 -days 30 -key "$operator_dir/tls.key" \
        -subj "/CN=critical-path-tierb-${CP_RUN_ID}" -out "$operator_dir/tls.crt" &&
      chmod 600 "$operator_dir/tls.crt" &&
      cp "$operator_dir/tls.crt" "$operator_dir/ca.crt" &&
      chmod 600 "$operator_dir/ca.crt"; } >/dev/null 2>&1; then
      echo "The operator CA could not be generated."
      return 1
    fi
  elif ! { KUBECONFIG="$kubeconfig" kubectl -n cert-manager get secret operator-ca \
    -o jsonpath='{.data.tls\.crt}' |
    python3 -c 'import base64,sys; sys.stdout.buffer.write(base64.b64decode(sys.stdin.buffer.read(), validate=True))' \
      >"$operator_dir/ca.crt" && [ -s "$operator_dir/ca.crt" ] &&
    chmod 600 "$operator_dir/ca.crt"; } 2>/dev/null; then
    echo "The operator CA certificate could not be read from the cluster."
    return 1
  fi

  tier_b_site_credentials || return 1

  site_secrets="$(dirname "${BASH_SOURCE[0]}")/../../infra/sites/cloud/first-boot/site-secrets.sh"
  [ -f "$site_secrets" ] || {
    echo "The secret staging script is missing."
    return 1
  }
  tier_b_site_run_secret_staging "$site_secrets" "$kubeconfig" "$operator_dir"
}

main() {
  [ "$#" -eq 2 ] || {
    echo "Usage: ./deploy.sh tier-b-site-up <run> <release version>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_release_version_check "$2" || return $?
  cp_init || return 1
  tier_b_site_require_sql_image "$CP_LOCATION" || return 1
  cp_deadline 110 || return 1
  tier_b_site_install_extensions || return 1
  CP_RUN_ID="$1"
  CP_CREATED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  export CP_RUN_ID CP_CREATED_AT
  TIER_B_STACK="$(tier_b_stack_name "$CP_RUN_ID")"
  TIER_B_SITE_STACK="$(tier_b_site_stack_name "$CP_RUN_ID")"
  TIER_B_SITE_CLUSTER="$(tier_b_site_cluster_name "$CP_RUN_ID")"
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  TIER_B_SITE_SQL_VM_NAME="sql-tb${CP_RUN_ID#r}"
  TIER_B_SITE_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$TIER_B_SITE_TEMP_DIR"
  mkdir -m 700 "$TIER_B_SITE_TEMP_DIR/work"

  local state root release_json custom_location_id region sql_image_id parameters subscription
  local site_state configured stage_configure issuer remaining started existing_ssh
  TIER_B_SITE_FAILED_STEP="Tier B run status"
  tier_b_site_require_deployed_host || return 1
  TIER_B_SITE_FAILED_STEP="platform and cloud-zone stacks"
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = succeeded ] || {
    echo "The platform stack must have succeeded. Run ./deploy.sh platform-up first."
    return 1
  }
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" = succeeded ] || {
    echo "The cloud-zone stack must have succeeded. Run ./deploy.sh cloud-zone-up first."
    return 1
  }
  TIER_B_STACK="$(tier_b_stack_name "$CP_RUN_ID")"
  state="$(cp_stack_state "$TIER_B_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The Tier B host stack must have succeeded. Run ./deploy.sh tier-b-up first."
    return 1
  }
  tier_b_site_load_platform || return 1
  if [ "$(az keyvault show --name "$TIER_B_SITE_KEY_VAULT_NAME" --resource-group "$RG_PLATFORM" \
    --query properties.enabledForTemplateDeployment -o json --only-show-errors)" != true ]; then
    echo "The platform vault must allow template deployment. Run ./deploy.sh platform-up first."
    return 1
  fi
  tier_b_prerequisite_ids || return 1
  region="$(cp_stack_output "$TIER_B_STACK" "$RG_SITE" azureLocalInstanceLocation |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  custom_location_id="$(az resource show --resource-group "$RG_SITE" --name jumpstart \
    --resource-type Microsoft.ExtendedLocation/customLocations --query id -o tsv \
    --only-show-errors)" || return 1
  [ -n "$custom_location_id" ] && [ "$custom_location_id" != None ] || {
    echo "The LocalBox custom location is unavailable."
    return 1
  }
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  # shellcheck disable=SC2034
  TIER_B_SITE_SUBSCRIPTION_ID="$subscription"
  # shellcheck disable=SC2034
  TIER_B_SITE_SQL_VM_ID="/subscriptions/${subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.HybridCompute/machines/${TIER_B_SITE_SQL_VM_NAME}/providers/Microsoft.AzureStackHCI/virtualMachineInstances/default"

  TIER_B_SITE_FAILED_STEP="release version"
  release_json="$(cp_release_summary "$2")" || {
    echo "The requested release is unavailable."
    return 1
  }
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
  TIER_B_SITE_FAILED_STEP="pinned versions"
  tier_b_site_check_versions "$region" "$custom_location_id" || return $?
  CP_AZURE_LOCAL_KUBERNETES_VERSION="$(tier_b_site_bom_version \
    'AKS on Azure Local Kubernetes')" || return 1
  CP_ARC_NETWORKING_EXTENSION_VERSION="$(tier_b_site_bom_version \
    'Azure Arc networking extension')" || return 1
  CP_SQL_EXTENSION_VERSION="$(tier_b_site_bom_version \
    'WindowsAgent.SqlServer extension')" || return 1
  export CP_AZURE_LOCAL_KUBERNETES_VERSION CP_ARC_NETWORKING_EXTENSION_VERSION
  export CP_SQL_EXTENSION_VERSION

  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  TIER_B_SITE_FAILED_STEP="read the site stack state"
  site_state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  if [ "$site_state" = not-found ]; then
    echo "Tier B site stack was not found; preparing a new deployment."
  fi
  if ! tier_b_site_stack_state_final "$site_state"; then
    TIER_B_SITE_FAILED_STEP="resume site stack deployment"
    tier_b_site_wait_stack "$2" || return $?
    [ "$TIER_B_SITE_CONTINUATION" = false ] || return 0
    site_state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  fi
  configured=false
  stage_configure=false
  if [ "$site_state" != not-found ]; then
    if [ "$site_state" = failed ]; then
      if tier_b_site_stack_configure_cluster; then
        stage_configure=true
      fi
    else
      configured="$(cp_stack_output "$TIER_B_SITE_STACK" "$RG_SITE" clusterConfigurationApplied |
        jq -r 'if . == true or . == "true" then "true" else "false" end' 2>/dev/null ||
        echo false)"
      stage_configure="$configured"
    fi
    local releases_suspended=true release_value
    if tier_b_site_stack_releases_suspended; then
      releases_suspended=true
    else
      release_value="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
        --query parameters.releasesSuspended.value -o tsv --only-show-errors 2>/dev/null || true)"
      [[ "$release_value" = false || "$release_value" = False ]] &&
        releases_suspended=false
    fi
    if [ "$site_state" = succeeded ] && [ "$configured" = true ] &&
      [ "$releases_suspended" = false ] && tier_b_site_release_deployed; then
      tier_b_site_reset_test_namespace_variables || return $?
      TIER_B_SITE_FAILED_STEP="wait for all Flux configurations"
      remaining="$(cp_remaining)"
      if (( remaining <= 1 )); then
        tier_b_site_continue "$CP_RUN_ID" "$2"
        return 0
      fi
      started="$SECONDS"
      if ! CP_AZ_RETRY_NOT_FOUND="$TIER_B_SITE_STACK_APPLIED" tier_b_site_wait_progress \
        "Tier B Flux configurations to become Compliant" \
        tier_b_site_flux_settled tier_b_site_flux_progress all; then
        tier_b_site_report_flux_progress || true
        [ "$TIER_B_SITE_WAIT_STOP" != stalled ] || return 4
        [ "$TIER_B_SITE_WAIT_STOP" != terminal ] || return 1
        remaining="$(cp_remaining)"
        if (( remaining <= 1 )); then
          tier_b_site_continue "$CP_RUN_ID" "$2"
          return 0
        fi
        return 1
      fi
      tier_b_site_record_step "Flux configurations" Compliant "$started"
      if [ -n "$TIER_B_SITE_ROWS" ]; then
        printf '%s\n' "$TIER_B_SITE_ROWS" |
          cp_table "Step" "State" "Duration"
      fi
      printf 'Tier B site stack: %s\nConnected cluster: %s\nFlux configurations: Compliant\n' \
        "$TIER_B_SITE_STACK" "$TIER_B_SITE_CLUSTER"
      return 0
    fi
  fi

  if [ "$site_state" = not-found ]; then
    TIER_B_SITE_FAILED_STEP="write the SQL VM administrator password"
    tier_b_site_write_password || return 1
  fi
  TIER_B_SITE_FAILED_STEP="prepare registry pull token"
  tier_b_site_prepare_acr_token || return 1
  TIER_B_SITE_FAILED_STEP="import SQL gallery image"
  if tier_b_site_create_sql_image "$region" "$custom_location_id"; then
    :
  else
    state=$?
    if [ "$state" -eq 2 ]; then
      tier_b_site_continue "$CP_RUN_ID" "$2"
      return 0
    fi
    return "$state"
  fi
  sql_image_id="$(az resource show --ids \
    "/subscriptions/${subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.AzureStackHCI/galleryImages/${TIER_B_SITE_IMAGE}" \
    --api-version 2024-01-01 --query id -o tsv --only-show-errors)" || return 1

  local ssh_public_key="$TIER_B_SITE_TEMP_DIR/ssh.pub"
  existing_ssh=""
  if [ "$site_state" != not-found ]; then
    existing_ssh="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
      --query parameters.sshPublicKey.value -o tsv --only-show-errors 2>/dev/null || true)"
  fi
  if [ -n "$existing_ssh" ] && [ "$existing_ssh" != None ]; then
    printf '%s\n' "$existing_ssh" >"$ssh_public_key"
  else
    ssh-keygen -q -t ed25519 -N '' -f "$TIER_B_SITE_TEMP_DIR/ssh" -C "tierb-${CP_RUN_ID}"
  fi
  chmod 600 "$TIER_B_SITE_TEMP_DIR/ssh" "$ssh_public_key" 2>/dev/null || true
  export AZURE_LOCATION="$CP_LOCATION"
  export CP_TIER_B_INSTANCE_LOCATION="$region"
  export CP_TIER_B_CUSTOM_LOCATION_ID="$custom_location_id"
  export CP_PLATFORM_VNET_ID="$TIER_B_PLATFORM_VNET_ID"
  export CP_PRIVATE_ENDPOINT_PREFIX="$TIER_B_SITE_PRIVATE_ENDPOINT_PREFIX"
  export CP_LOG_ANALYTICS_WORKSPACE_ID
  CP_LOG_ANALYTICS_WORKSPACE_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  export CP_K8S_RUNTIME_FPA_OBJECT_ID="$TIER_B_K8S_RUNTIME_OBJECT_ID"
  export CP_TIER_B_SQL_IMAGE_ID="$sql_image_id"
  export CP_TIER_B_SQL_IP_ADDRESS="${CP_TIER_B_SQL_IP_ADDRESS:-10.10.0.15}"
  export CP_KEY_VAULT_RESOURCE_GROUP="$RG_PLATFORM"
  export CP_KEY_VAULT_SUBSCRIPTION_ID="$subscription"
  export CP_KEY_VAULT_NAME="$TIER_B_SITE_KEY_VAULT_NAME"
  export CP_TIER_B_SQL_PASSWORD_SECRET="tierb-${CP_RUN_ID}-sql"
  export CP_REGISTRY_LOGIN_SERVER="$TIER_B_SITE_REGISTRY_LOGIN_SERVER"
  export CP_SERVICE_BUS_HOST="$TIER_B_SITE_SERVICE_BUS_HOST"
  export CP_QUEUE_IDS="$TIER_B_SITE_QUEUE_IDS"
  CP_TIER_B_SSH_PUBLIC_KEY="$(cat "$ssh_public_key")"
  export CP_TIER_B_SSH_PUBLIC_KEY
  export CP_FLUX_EXTENSION_VERSION="${CP_FLUX_EXTENSION_VERSION:-1.26.6}"
  # The extension service refused the Azure Policy extension versions tried (1.17.1, 1.21.0) for
  # the nested AKS on Azure Local cluster (Kubernetes 1.33.5), so the test site omits the
  # extension and its assignment unless a version is set.
  export CP_POLICY_EXTENSION_VERSION="${CP_POLICY_EXTENSION_VERSION:-}"
  export CP_MONITOR_EXTENSION_VERSION="${CP_MONITOR_EXTENSION_VERSION:-}"
  export CP_OIDC_ISSUER_URL=""

  parameters="$TIER_B_SITE_TEMP_DIR/site.parameters.json"
  if [ "$site_state" = not-found ] ||
    { [ "$site_state" = failed ] && [ "$stage_configure" = false ]; }; then
    TIER_B_SITE_FAILED_STEP="create Azure Local infrastructure"
    started="$SECONDS"
    # A cluster from an earlier attempt can list the extension versions offered for it.
    if [ "$site_state" != not-found ] && tier_b_site_cluster_connected; then
      tier_b_site_require_cluster_extension_version microsoft.arcnetworking \
        "$CP_ARC_NETWORKING_EXTENSION_VERSION" || return 1
    fi
    tier_b_site_compile_parameters false true "" "$parameters" "$root" || return 1
    tier_b_site_extend_sql_secret_expiry "$TIER_B_KEY_VAULT_ID" \
      "tierb-${CP_RUN_ID}-sql" || return 1
    tier_b_site_apply_stack "$2" "$root" "$parameters" || return $?
    [ "$TIER_B_SITE_CONTINUATION" = false ] || return 0
    tier_b_site_record_step "Azure Local infrastructure" Succeeded "$started"
  fi

  TIER_B_SITE_FAILED_STEP="wait for the connected cluster"
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$2"
    return 0
  fi
  started="$SECONDS"
  if ! CP_AZ_RETRY_NOT_FOUND="$TIER_B_SITE_STACK_APPLIED" tier_b_site_wait_progress \
    "Azure Local connected cluster" \
    tier_b_site_cluster_connected tier_b_site_cluster_progress; then
    [ "$TIER_B_SITE_WAIT_STOP" != stalled ] || return 4
    [ "$TIER_B_SITE_WAIT_STOP" != terminal ] || return 1
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$2"
      return 0
    fi
    return 1
  fi
  tier_b_site_record_step "Arc cluster connection" Connected "$started"

  TIER_B_SITE_FAILED_STEP="wait for the SQL VM and Arc machine"
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$2"
    return 0
  fi
  started="$SECONDS"
  if ! CP_AZ_RETRY_NOT_FOUND="$TIER_B_SITE_STACK_APPLIED" tier_b_site_wait_progress \
    "SQL VM running and SQL Arc machine Connected" \
    tier_b_site_sql_ready tier_b_site_sql_progress; then
    [ "$TIER_B_SITE_WAIT_STOP" != stalled ] || return 4
    [ "$TIER_B_SITE_WAIT_STOP" != terminal ] || return 1
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$2"
      return 0
    fi
    return 1
  fi
  tier_b_site_record_step "SQL VM and Arc connection" Connected "$started"

  if [ "$configured" != true ]; then
    TIER_B_SITE_FAILED_STEP="read the workload identity issuer"
    issuer="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
      --query oidcIssuerProfile.issuerUrl -o tsv --only-show-errors)" || return 1
    [ -n "$issuer" ] && [ "$issuer" != None ] || {
      echo "The connected cluster did not report an OIDC issuer URL."
      return 1
    }
    TIER_B_SITE_FAILED_STEP="stage operator secrets"
    started="$SECONDS"
    tier_b_site_stage_secrets || return 1
    tier_b_site_record_step "Operator secrets" Succeeded "$started"
    TIER_B_SITE_FAILED_STEP="apply the platform configuration"
    started="$SECONDS"
    tier_b_site_compile_parameters true true "$issuer" "$parameters" "$root" || return 1
    tier_b_site_extend_sql_secret_expiry "$TIER_B_KEY_VAULT_ID" \
      "tierb-${CP_RUN_ID}-sql" || return 1
    tier_b_site_apply_stack "$2" "$root" "$parameters" || return $?
    [ "$TIER_B_SITE_CONTINUATION" = false ] || return 0
    tier_b_site_record_step "Platform configuration" Succeeded "$started"
  else
    TIER_B_SITE_FAILED_STEP="read the workload identity issuer"
    issuer="$(az connectedk8s show --name "$TIER_B_SITE_CLUSTER" --resource-group "$RG_SITE" \
      --query oidcIssuerProfile.issuerUrl -o tsv --only-show-errors)" || return 1
    [ -n "$issuer" ] && [ "$issuer" != None ] || {
      echo "The connected cluster did not report an OIDC issuer URL."
      return 1
    }
    # A resumed run renews the registry pull credential, which expires after three days;
    # staging keeps every other existing secret.
    TIER_B_SITE_FAILED_STEP="stage operator secrets"
    started="$SECONDS"
    tier_b_site_stage_secrets || return 1
    tier_b_site_record_step "Operator secrets" Renewed "$started"
    # A run with another release version updates the configuration of the site to that release;
    # the workload releases stay suspended until SQL Server is configured again.
    if ! tier_b_site_release_deployed; then
      TIER_B_SITE_FAILED_STEP="apply the platform configuration of the requested release"
      started="$SECONDS"
      tier_b_site_compile_parameters true true "$issuer" "$parameters" "$root" || return 1
      tier_b_site_extend_sql_secret_expiry "$TIER_B_KEY_VAULT_ID" \
        "tierb-${CP_RUN_ID}-sql" || return 1
      tier_b_site_apply_stack "$2" "$root" "$parameters" || return $?
      [ "$TIER_B_SITE_CONTINUATION" = false ] || return 0
      tier_b_site_record_step "Platform configuration" Updated "$started"
    fi
  fi
  tier_b_site_connect_cluster || return 1

  # shellcheck disable=SC2034
  TIER_B_SITE_FAILED_STEP="wait for platform Flux compliance"
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$2"
    return 0
  fi
  started="$SECONDS"
  if ! CP_AZ_RETRY_NOT_FOUND="$TIER_B_SITE_STACK_APPLIED" tier_b_site_wait_progress \
    "Tier B platform Flux configuration to become Compliant" \
    tier_b_site_flux_platform_settled tier_b_site_flux_progress platform; then
    tier_b_site_report_flux_progress || true
    [ "$TIER_B_SITE_WAIT_STOP" != stalled ] || return 4
    [ "$TIER_B_SITE_WAIT_STOP" != terminal ] || return 1
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$2"
      return 0
    fi
    return 1
  fi
  tier_b_site_record_step "Platform Flux configuration" Compliant "$started"

  TIER_B_SITE_FAILED_STEP="configure SQL Server"
  if ! tier_b_site_sql_budget_available "$2"; then
    return 0
  fi
  started="$SECONDS"
  tier_b_site_configure_sql "$region" "$root" "$TIER_B_SITE_TEMP_DIR/kubeconfig" || return 1
  tier_b_site_record_step "SQL Server configuration" Succeeded "$started"

  TIER_B_SITE_FAILED_STEP="resume workload releases"
  started="$SECONDS"
  tier_b_site_compile_parameters true false "$issuer" "$parameters" "$root" || return 1
  tier_b_site_extend_sql_secret_expiry "$TIER_B_KEY_VAULT_ID" \
    "tierb-${CP_RUN_ID}-sql" || return 1
  tier_b_site_apply_stack "$2" "$root" "$parameters" || return $?
  [ "$TIER_B_SITE_CONTINUATION" = false ] || return 0
  tier_b_site_record_step "Workload releases" Resumed "$started"

  # shellcheck disable=SC2034
  TIER_B_SITE_FAILED_STEP="wait for all Flux configurations"
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$2"
    return 0
  fi
  started="$SECONDS"
  if ! CP_AZ_RETRY_NOT_FOUND="$TIER_B_SITE_STACK_APPLIED" tier_b_site_wait_progress \
    "Tier B Flux configurations to become Compliant" \
    tier_b_site_flux_settled tier_b_site_flux_progress all; then
    tier_b_site_report_flux_progress || true
    [ "$TIER_B_SITE_WAIT_STOP" != stalled ] || return 4
    [ "$TIER_B_SITE_WAIT_STOP" != terminal ] || return 1
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$2"
      return 0
    fi
    return 1
  fi
  tier_b_site_record_step "Flux configurations" Compliant "$started"
  if [ -n "$TIER_B_SITE_ROWS" ]; then
    printf '%s\n' "$TIER_B_SITE_ROWS" |
      cp_table "Step" "State" "Duration"
  fi
  printf 'Tier B site stack: %s\nConnected cluster: %s\nFlux configurations: Compliant\n' \
    "$TIER_B_SITE_STACK" "$TIER_B_SITE_CLUSTER"
}

tier_b_site_run() {
  local status
  if main "$@"; then
    status=0
    [ "$TIER_B_SITE_CONTINUATION" = false ] || status=75
  else
    status=$?
    if [ "$TIER_B_SITE_CONTINUATION" = true ]; then
      status=75
    else
      [ "$status" -eq 75 ] || tier_b_site_report_failure
    fi
  fi
  [ -z "$TIER_B_SITE_TEMP_DIR" ] || tier_b_site_cleanup "$status"
  return "$status"
}

tier_b_site_run "$@" 2>&1 | cp_sanitise
