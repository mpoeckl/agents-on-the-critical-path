#!/usr/bin/env bash
# Shared implementation for the nested Azure Local site commands.
# shellcheck shell=bash
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

# shellcheck disable=SC2034
TIER_B_SITE_STACK=""
TIER_B_SITE_CLUSTER=""
TIER_B_SITE_IMAGE=""
TIER_B_SITE_TOKEN=""
TIER_B_SITE_FAILED_STEP="preconditions"
# shellcheck disable=SC2034
TIER_B_SITE_CONTINUATION=false
TIER_B_SITE_ROWS=""

tier_b_site_stack_name() {
  printf 'cp-tierb-site-%s\n' "$1"
}

tier_b_site_cluster_name() {
  printf 'aks-tb%s\n' "${1#r}"
}

tier_b_site_image_name() {
  printf 'sql-%s\n' "${1#r}"
}

tier_b_site_bom_version() {
  local name="$1" root version
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  version="$(awk -v wanted="$name" '
    /^azureLocal:$/ { in_section = 1; next }
    in_section && /^  - name: / { in_entry = substr($0, 11) == wanted; next }
    in_entry && /^    version: / {
      sub(/^    version: /, "")
      gsub(/^'\''|'\''$/, "")
      print
      exit
    }
  ' "$root/infra/bom.yaml")"
  [ -n "$version" ] || {
    printf 'The bill of materials has no version for %s.\n' "$name"
    return 1
  }
  printf '%s\n' "$version"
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

tier_b_site_require_deployed_host() {
  local summary result remaining status_script
  status_script="$(dirname "${BASH_SOURCE[0]}")/tier-b-status.sh"
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  if ! summary="$(timeout "$remaining" bash "$status_script" "$CP_RUN_ID" 2>/dev/null)"; then
    echo "The Tier B run must report deployed; its status summary is unavailable."
    return 1
  fi
  result="$(tail -n 1 <<<"$summary")"
  [ "$result" = deployed ] || {
    [[ "$result" =~ ^(deployed|deploying|failed)$ ]] || result=unknown
    printf 'The Tier B run must report deployed; current status: %s\n' "$result"
    return 1
  }
}

tier_b_site_ensure_cli_extension() {
  local name="$1"
  if az extension show --name "$name" --only-show-errors --output none >/dev/null 2>&1; then
    return 0
  fi
  az extension add --name "$name" --yes --only-show-errors
}

tier_b_site_install_extensions() {
  cp_az_extension connectedk8s "${CP_CONNECTEDK8S_EXTENSION_VERSION:-1.11.6}" &&
    cp_az_extension k8s-configuration "${CP_K8S_CONFIGURATION_EXTENSION_VERSION:-2.3.0}" &&
    tier_b_site_ensure_cli_extension k8s-extension &&
    tier_b_site_ensure_cli_extension connectedmachine
}

tier_b_site_version_values() {
  jq -r '
    [.. | strings | select(test("^[0-9]+\\.[0-9]+\\.[0-9]+([.-][A-Za-z0-9.-]+)?$"))]
    | unique | .[]
  '
}

tier_b_site_require_version() {
  local component="$1" expected="$2" response="$3" available
  available="$(tier_b_site_version_values <<<"$response")"
  if ! grep -Fxq -- "$expected" <<<"$available"; then
    printf 'Pinned %s version %s is unavailable. Available versions:\n' "$component" "$expected"
    if [ -n "$available" ]; then
      printf '%s\n' "$available"
    else
      echo "none reported"
    fi
    return 1
  fi
}

tier_b_site_check_versions() {
  local region="$1" custom_location="$2"
  local kubernetes arc_networking sql_extension
  local kubernetes_versions arc_versions sql_versions
  kubernetes="$(tier_b_site_bom_version 'AKS on Azure Local Kubernetes')" || return 1
  arc_networking="$(tier_b_site_bom_version 'Azure Arc networking extension')" || return 1
  sql_extension="$(tier_b_site_bom_version 'WindowsAgent.SqlServer extension')" || return 1

  if ! kubernetes_versions="$(az aksarc get-versions --custom-location "$custom_location" \
    --resource-group "$RG_SITE" -o json --only-show-errors 2>&1)"; then
    echo "Could not read the Kubernetes versions offered by the custom location."
    echo "Available Kubernetes versions: none reported"
    return 1
  fi
  tier_b_site_require_version "Kubernetes" "$kubernetes" "$kubernetes_versions" || return 1

  if ! arc_versions="$(az k8s-extension extension-types list-versions-by-location \
    --location "$region" --extension-type microsoft.arcnetworking -o json \
    --only-show-errors 2>&1)"; then
    echo "Could not read the published Azure Arc networking extension versions."
    echo "Available microsoft.arcnetworking versions: none reported"
    return 1
  fi
  tier_b_site_require_version "microsoft.arcnetworking" "$arc_networking" "$arc_versions" || return 1

  if ! sql_versions="$(az connectedmachine extension image list --location "$region" \
    --publisher Microsoft.AzureData --extension-type WindowsAgent.SqlServer -o json \
    --only-show-errors 2>&1)"; then
    echo "Could not read the published WindowsAgent.SqlServer extension versions."
    echo "Available WindowsAgent.SqlServer versions: none reported"
    return 1
  fi
  tier_b_site_require_version "WindowsAgent.SqlServer" "$sql_extension" "$sql_versions"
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

tier_b_site_stack_finished() {
  state="$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" || return 1
  case "$state" in
    deploying|accepted|running|creating|updating) return 1 ;;
    *) return 0 ;;
  esac
}

tier_b_site_stack_succeeded() {
  [ "$(cp_stack_state "$TIER_B_SITE_STACK" "$RG_SITE")" = succeeded ]
}

tier_b_site_stack_configure_cluster() {
  local value
  value="$(az stack group show --name "$TIER_B_SITE_STACK" --resource-group "$RG_SITE" \
    --query parameters.configureCluster.value -o tsv --only-show-errors 2>/dev/null)" ||
    return 1
  [ "$value" = true ] || [ "$value" = True ]
}

tier_b_site_sql_vm_running() {
  local vm response
  vm="$(az resource show --ids "$TIER_B_SITE_SQL_VM_ID" --api-version 2024-01-01 \
    -o json --only-show-errors 2>/dev/null)" || return 1
  response="$(jq -r '
    .properties.status.powerState // .properties.powerState // .properties.powerStateDisplayStatus
      // .properties.status // empty
  ' <<<"$vm")"
  [[ "${response,,}" = *running* ]]
}

tier_b_site_sql_arc_connected() {
  [ "$(az connectedmachine show --name "$TIER_B_SITE_SQL_VM_NAME" --resource-group "$RG_SITE" \
    --query status -o tsv --only-show-errors 2>/dev/null || true)" = Connected ]
}

tier_b_site_sql_ready() {
  tier_b_site_sql_vm_running && tier_b_site_sql_arc_connected
}

tier_b_site_record_step() {
  local name="$1" state="$2" started="$3" elapsed
  elapsed=$((SECONDS - started))
  TIER_B_SITE_ROWS+="${name}"$'\t'"${state}"$'\t'"${elapsed}s"$'\n'
}

tier_b_site_continue() {
  TIER_B_SITE_ROWS+="${TIER_B_SITE_FAILED_STEP}"$'\t'"In progress"$'\t'"ongoing"$'\n'
  if [ -n "$TIER_B_SITE_ROWS" ]; then
    printf '%s\n' "$TIER_B_SITE_ROWS" | cp_table "Step" "State" "Duration"
  fi
  printf 'Continue with /azure tier-b-site-up %s %s\n' "$1" "$2"
  # shellcheck disable=SC2034
  TIER_B_SITE_CONTINUATION=true
}

tier_b_site_wait_stack() {
  local version="$1" remaining
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$version"
    return 0
  fi
  if ! cp_wait "Tier B site stack deployment" "$remaining" tier_b_site_stack_finished; then
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    return 1
  fi
  tier_b_site_stack_succeeded || {
    echo "Tier B site stack deployment did not succeed."
    return 1
  }
}

tier_b_site_apply_stack() {
  local version="$1" root="$2" parameters="$3" remaining
  TIER_B_SITE_FAILED_STEP="apply the Tier B site stack"
  CP_STACK_NO_WAIT=true cp_stack_up "$TIER_B_SITE_STACK" "$RG_SITE" \
    "$root/infra/tier-b/site.bicep" "$parameters" none || return 1
  remaining="$(cp_remaining)"
  if (( remaining <= 1 )); then
    tier_b_site_continue "$CP_RUN_ID" "$version"
    return 0
  fi
  if cp_wait "Tier B site stack deployment" "$remaining" tier_b_site_stack_finished; then
    if ! tier_b_site_stack_succeeded; then
      echo "Tier B site stack deployment did not succeed."
      return 1
    fi
  else
    remaining="$(cp_remaining)"
    if (( remaining <= 1 )); then
      tier_b_site_continue "$CP_RUN_ID" "$version"
      return 0
    fi
    return 1
  fi
}

tier_b_site_report_failure() {
  local stack_state connection flux rows cluster node_pools sql_vm sql_arc
  [ -n "${CP_RUN_ID:-}" ] || return 0
  echo "Failed step: ${TIER_B_SITE_FAILED_STEP:-unknown}"
  stack_state="$(cp_stack_state "${TIER_B_SITE_STACK:-$(tier_b_site_stack_name "$CP_RUN_ID")}" \
    "$RG_SITE" 2>/dev/null || echo unavailable)"
  connection="$(az connectedk8s show --name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" --query connectivityStatus -o tsv \
    --only-show-errors 2>/dev/null || echo unavailable)"
  flux="$(az k8s-configuration flux list --cluster-name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json \
    --only-show-errors 2>/dev/null || echo '[]')"
  rows="$(jq -r '.[] | [.name, (.complianceState // "unknown")] | @tsv' \
    <<<"$flux" 2>/dev/null || true)"
  printf 'Stack state: %s\nCluster connectivity: %s\n' "$stack_state" "$connection"
  printf '%s\n' "$rows" | cp_table "Flux configuration" "Compliance"
  cluster="$(az aksarc show --name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" --query provisioningState -o tsv \
    --only-show-errors 2>/dev/null || echo unavailable)"
  node_pools="$(az aksarc nodepool list --cluster-name "$(tier_b_site_cluster_name "$CP_RUN_ID")" \
    --resource-group "$RG_SITE" -o json --only-show-errors 2>/dev/null |
    jq -r '.[] | [(.name // "unknown"), (.provisioningState // "unknown")] | @tsv' 2>/dev/null ||
    true)"
  sql_vm="$(az resource show --ids "${TIER_B_SITE_SQL_VM_ID:-}" --api-version 2024-01-01 \
    --query properties.provisioningState -o tsv --only-show-errors 2>/dev/null || echo unavailable)"
  sql_arc="$(az connectedmachine show --name "${TIER_B_SITE_SQL_VM_NAME:-}" \
    --resource-group "$RG_SITE" --query status -o tsv --only-show-errors 2>/dev/null ||
    echo unavailable)"
  printf '%s\t%s\n' "Cluster" "$cluster" |
    cp_table "Resource" "Provisioning state"
  printf '%s\n' "$node_pools" | cp_table "Node pool" "Provisioning state"
  printf '%s\t%s\n' "SQL VM" "$sql_vm" "SQL Arc machine" "$sql_arc" |
    cp_table "Resource" "State"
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
  local region="$1" custom_location="$2" disk_name disk_exists sas_file body_file
  local subscription image_id image_state remaining
  TIER_B_SITE_IMAGE="$(tier_b_site_image_name "$CP_RUN_ID")"
  disk_name="sqlimg${CP_RUN_ID#r}"
  subscription="$(az account show --query id -o tsv --only-show-errors)" || return 1
  image_id="/subscriptions/${subscription}/resourceGroups/${RG_SITE}/providers/Microsoft.AzureStackHCI/galleryImages/${TIER_B_SITE_IMAGE}"
  if az resource show --ids "$image_id" --api-version 2024-01-01 -o json \
    --only-show-errors >/dev/null 2>&1; then
    image_state="$(az resource show --ids "$image_id" --api-version 2024-01-01 \
      --query properties.provisioningState -o tsv --only-show-errors 2>/dev/null || echo unknown)"
    case "${image_state,,}" in
      succeeded)
        tier_b_site_cleanup_import_disk "$disk_name"
        return
        ;;
      accepted|creating|updating|running)
        remaining="$(cp_remaining)"
        (( remaining > 1 )) || return 2
        if ! cp_wait "SQL gallery image import" "$remaining" tier_b_site_image_succeeded "$image_id"; then
          return 2
        fi
        tier_b_site_cleanup_import_disk "$disk_name"
        return
        ;;
      failed|canceled|cancelled)
        az resource delete --ids "$image_id" --api-version 2024-01-01 \
          --only-show-errors --output none >/dev/null || return 1
        ;;
      *)
        echo "SQL gallery image state is unavailable."
        return 1
        ;;
    esac
  fi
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
  sas_file="$TIER_B_SITE_TEMP_DIR/sql-image-sas"
  body_file="$TIER_B_SITE_TEMP_DIR/sql-image-request.json"
  (umask 077; : >"$sas_file"; : >"$body_file")
  chmod 600 "$sas_file" "$body_file"
  if ! az disk grant-access --resource-group "$RG_SITE" --name "$disk_name" \
    --duration-in-seconds 86400 --query accessSas -o tsv --only-show-errors >"$sas_file"; then
    return 1
  fi
  if [ ! -s "$sas_file" ] || grep -qx None "$sas_file"; then
    return 1
  fi
  jq -n --arg location "$region" --arg customLocation "$custom_location" \
    --arg run "$CP_RUN_ID" --rawfile imagePath "$sas_file" '
      {location:$location,
       tags:{project:"agents-on-the-critical-path",layer:"tier-b-site",run:$run},
       extendedLocation:{type:"CustomLocation",name:$customLocation},
       properties:{imagePath:($imagePath | rtrimstr("\n")),osType:"Windows",hyperVGeneration:"V2"}}
    ' >"$body_file" || return 1
  az rest --method put --url "https://management.azure.com${image_id}?api-version=2024-01-01" \
    --headers Content-Type=application/json --body "@$body_file" \
    --only-show-errors --output none >"$TIER_B_SITE_TEMP_DIR/image-import.log" \
    2>&1 || {
      echo "SQL gallery image import could not be started."
      return 1
    }
  remaining="$(cp_remaining)"
  (( remaining > 1 )) || return 2
  if ! cp_wait "SQL gallery image import" "$remaining" tier_b_site_image_succeeded "$image_id"; then
    remaining="$(cp_remaining)"
    (( remaining <= 1 )) && return 2
    return 1
  fi
  tier_b_site_cleanup_import_disk "$disk_name"
}

tier_b_site_image_succeeded() {
  [ "$(az resource show --ids "$1" --api-version 2024-01-01 \
    --query properties.provisioningState -o tsv --only-show-errors 2>/dev/null || true)" = Succeeded ]
}

tier_b_site_cleanup_import_disk() {
  local disk_name="$1"
  if az disk show --resource-group "$RG_SITE" --name "$disk_name" \
    --only-show-errors --output none >/dev/null 2>&1; then
    az disk revoke-access --resource-group "$RG_SITE" --name "$disk_name" \
      --only-show-errors --output none >/dev/null 2>&1 || true
    az disk delete --resource-group "$RG_SITE" --name "$disk_name" --yes \
      --only-show-errors --output none >/dev/null || return 1
  fi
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
