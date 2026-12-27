#!/usr/bin/env bash
# Shared implementation for the nested Azure Local commands.
# shellcheck shell=bash
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

tier_b_principal_read_error() {
  if cp_wait_transient_error "$1"; then return 3; fi
  printf 'Could not read LocalBox principal data (code %s).\n' "$(cp_az_error_code "$1")" >&2
  return 1
}

# Reads only the two LocalBox machine identities and the validated host-stack history.
# shellcheck disable=SC2120
tier_b_localbox_principals() {
  local stack_json resources machine_id principal saved="" response
  [[ $# -eq 0 || ( $# -eq 1 && "$1" = --skip-stack ) ]] || return 1
  TIER_B_PRINCIPALS=()
  TIER_B_PRINCIPALS_STACK=false
  if [ "${1:-}" = --skip-stack ]; then
    :
  elif stack_json="$(az stack group show --name "$TIER_B_STACK" --resource-group "$RG_SITE" \
    -o json --only-show-errors 2>&1)"; then
    TIER_B_PRINCIPALS_STACK=true
    saved="$(jq -er 'if (.tags // {} | has("cp-localbox-principals"))
      then .tags["cp-localbox-principals"] else "" end | select(type == "string")' \
      <<<"$stack_json")" || { echo "Invalid LocalBox principal tag." >&2; return 1; }
    if [ -n "$saved" ]; then
      [[ "$saved" =~ ^[0-9a-fA-F-]+(,[0-9a-fA-F-]+)*$ ]] || {
        echo "Invalid LocalBox principal tag." >&2; return 1;
      }
      local -a saved_ids=()
      IFS=, read -r -a saved_ids <<<"$saved"
      for principal in "${saved_ids[@]}"; do
        [[ "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || {
          echo "Invalid LocalBox principal tag." >&2; return 1;
        }
        TIER_B_PRINCIPALS+=("${principal,,}")
      done
    fi
  else
    if ! cp_is_not_found "$stack_json"; then
      tier_b_principal_read_error "$stack_json"
      return $?
    fi
  fi
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors 2>&1)" || {
    tier_b_principal_read_error "$resources"; return $?;
  }
  response="$(jq -r '[if type == "array" then .[] else error("Invalid resource list") end
    | select((.type // "" | ascii_downcase) == "microsoft.hybridcompute/machines")
    | select((.name // "" | ascii_downcase) == "azlhost1" or (.name // "" | ascii_downcase) == "azlhost2")
    | .id | strings] | .[]' <<<"$resources")" || return 1
  while IFS= read -r machine_id; do
    [ -n "$machine_id" ] || continue
    principal="$(az resource show --ids "$machine_id" --query identity.principalId \
      -o tsv --only-show-errors 2>&1)" || {
      tier_b_principal_read_error "$principal"; return $?;
    }
    case "$principal" in ""|None|null) continue ;; esac
    [[ "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || {
      echo "Invalid LocalBox machine identity." >&2; return 1;
    }
    TIER_B_PRINCIPALS+=("${principal,,}")
  done <<<"$response"
  response="$(printf '%s\n' "${TIER_B_PRINCIPALS[@]}" | sed '/^$/d' | sort -u | paste -sd, -)"
  TIER_B_PRINCIPALS=()
  [ -z "$response" ] || IFS=, read -r -a TIER_B_PRINCIPALS <<<"$response"
  TIER_B_PRINCIPALS_SAVED="$saved"
}

tier_b_save_localbox_principals() {
  local value scope
  tier_b_localbox_principals || return $?
  [ "$TIER_B_PRINCIPALS_STACK" = true ] || return 0
  value="$(IFS=,; echo "${TIER_B_PRINCIPALS[*]}")"
  [ -n "$value" ] || return 0
  [ "$value" != "$TIER_B_PRINCIPALS_SAVED" ] || return 0
  [ "${#value}" -le 256 ] || { echo "LocalBox principal tag is full." >&2; return 1; }
  scope="$(az group show --name "$RG_SITE" --query id -o tsv --only-show-errors 2>&1)" || {
    tier_b_principal_read_error "$scope"; return $?;
  }
  if ! az tag update --resource-id "$scope/providers/Microsoft.Resources/deploymentStacks/$TIER_B_STACK" \
    --operation Merge --tags "cp-localbox-principals=$value" --output none --only-show-errors >/dev/null 2>&1; then
    echo "Could not save LocalBox machine identities on the host stack." >&2
    return 1
  fi
}

# Report unattributed Unknown principals without granting authority to delete them.
tier_b_unknown_role_rows() {
  local scope assignments known="${1:-[]}"
  scope="$(az group show --name "$RG_SITE" --query id -o tsv --only-show-errors)" || return 1
  assignments="$(az role assignment list --scope "$scope" --fill-principal-name false \
    -o json --only-show-errors)" || return 1
  jq -r --arg scope "${scope,,}" --argjson known "$known" '
    if type != "array" then error("Invalid role assignments") else .[] end
    | select((.scope // "" | ascii_downcase) == $scope)
    | select((.principalType // "" | ascii_downcase) == "unknown")
    | select((.principalId // "" | ascii_downcase) as $id | ($known | index($id)) == null)
    | [(.name // (.id // "" | split("/") | last) | if test("^[A-Za-z0-9-]{1,100}$") then . else "unknown" end),
       "review and remove manually"] | @tsv
  ' <<<"$assignments"
}

tier_b_timed_az() {
  local wait_for="$1"
  shift
  if (( ${CP_AZ_WAIT_DEADLINE:-0} > 0 && CP_AZ_WAIT_DEADLINE - SECONDS < wait_for )); then
    wait_for=$((CP_AZ_WAIT_DEADLINE - SECONDS))
  fi
  (( wait_for > 0 )) || return 124
  if [ "${CP_AZ_RETRY:-false}" = true ] && declare -F az >/dev/null; then
    timeout "$wait_for" bash -c 'az "$@"' -- "$@"
  else
    timeout "$wait_for" az "$@"
  fi
}

tier_b_resource_absent_id() {
  local id="$1" resources present
  if [ "$#" -gt 1 ]; then
    resources="$(tier_b_timed_az "$2" resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  else
    resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  fi
  present="$(jq -er --arg id "${id,,}" '
    if type == "array" then any(.[]; (.id // "" | ascii_downcase) == $id)
    else error("Invalid resource list") end | tostring
  ' <<<"$resources")" || return 1
  [ "$present" = false ]
}

tier_b_delete_resource() {
  local type="$1" name="$2" id="$3" wait_for="$4" not_found="${5:-false}" response status code message=""
  TIER_B_DELETE_LAST_CODE=""
  if [ "$#" -ge 5 ]; then shift 5; else set --; fi
  if [ "$#" -eq 0 ]; then
    set -- resource delete --ids "$id"
  fi
  # Deletes are never replayed by the read retry wrapper; retain the service error for masking.
  if response="$(timeout "$wait_for" "$(type -P az)" "$@" --only-show-errors 3>&1 1>/dev/null 2>&3)"; then
    return 0
  else
    status=$?
  fi
  if [ "$status" -eq 124 ]; then
    printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
    return 1
  fi
  code="$(grep -E '^ERROR: \([A-Za-z0-9]+\)' <<<"$response" | head -n 1 |
    grep -Eo '\([A-Za-z0-9]+\)' || true)"
  [ -n "$code" ] || code="$(grep -Eo '\([A-Za-z0-9]+\)' <<<"$response" | head -n 1 || true)"
  code="${code:1:${#code}-2}"
  # shellcheck disable=SC2034
  TIER_B_DELETE_LAST_CODE="$code"
  if [ "$not_found" = true ] && cp_is_not_found "$response"; then
    return 0
  fi
  if [ "${TIER_B_DELETE_ERROR_DETAIL:-false}" = true ]; then
    message="$(printf '%s\n' "$response" | cp_sanitise | python3 -c '
import re, sys
text = " ".join(sys.stdin.read().split())
text = re.sub(r"^ERROR:\s*\([^)]*\)\s*", "", text, flags=re.I)
text = re.sub(r"(?i)\b(bearer\s+|(?:password|secret|token|key|sig|authorization)\s*[=:]\s*)\S+", r"\1<redacted>", text)
text = re.sub(r"https?://\S+|\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|\b(?:\d{1,3}\.){3}\d{1,3}\b|[A-Za-z0-9_+/=-]{40,}", "<redacted>", text)
print(text[:300])
')"
  fi
  if [ -n "$code" ]; then
    printf 'Could not remove resource: %s %s [%s]%s%s\n' "$type" "$name" "$code" "${message:+ }" "$message"
  else
    printf 'Could not remove resource: %s %s%s%s\n' "$type" "$name" "${message:+ }" "$message"
  fi
  return 1
}

tier_b_orphan_locks() {
  local id="$1" remaining locks
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 1
  locks="$(tier_b_timed_az "$remaining" lock list --resource "$id" -o json --only-show-errors)" || {
    echo "Could not list management locks for the orphaned resource."
    return 1
  }
  jq -e 'type == "array"' <<<"$locks" >/dev/null || return 1
  jq -r '.[] | "Management lock: \(.name // "unknown") [\(.level // "unknown")]"' \
    <<<"$locks" | cp_sanitise
}

tier_b_orphan_lower_rank_remains() {
  local id="$2" resources="$3"
  jq -e --arg id "${id,,}" '
    def rank:
      (.type | ascii_downcase) as $type
      | if $type == "microsoft.hybridcontainerservice/provisionedclusters/agentpools" then 8
        elif $type == "microsoft.hybridcontainerservice/provisionedclusters" then 10
        elif $type == "microsoft.kubernetes/connectedclusters" then 20
        elif $type == "microsoft.hybridcompute/machines" then 25
        elif $type == "microsoft.azurestackhci/virtualmachines"
          or $type == "microsoft.azurestackhci/virtualmachineinstances" then 30
        elif $type == "microsoft.azurestackhci/networkinterfaces" then 35
        elif $type == "microsoft.azurestackhci/galleryimages" then 40
        elif $type == "microsoft.azurestackhci/storagecontainers" then 45
        elif $type == "microsoft.azurestackhci/logicalnetworks" then 55
        elif $type == "microsoft.extendedlocation/customlocations" then 60
        elif $type == "microsoft.resourceconnector/appliances" then 70
        elif $type == "microsoft.azurestackhci/clusters"
          or ($type | startswith("microsoft.azurestackhci/clusters/")) then 80
        elif $type == "microsoft.azurearcdata/sqlserverinstances" then 85
        else 75 end;
    . as $resources
    | [$resources[] | select((.id // "" | ascii_downcase) == $id)][0] as $target
    | ($target | rank) as $target_rank
    | ($target.extendedLocation.name // "" | ascii_downcase) as $location
    | any($resources[]; (.id // "" | ascii_downcase) != $id
      and ($location != "")
      and ((.extendedLocation.name // "" | ascii_downcase) == $location)
      and (. | rank) < $target_rank)
  ' <<<"$resources" >/dev/null 2>&1
}

tier_b_remove_orphan() {
  local type="$1" name="$2" id="$3" wait_for="$4" remaining
  local -a command=()
  case "${type,,}" in
    microsoft.azurestackhci/logicalnetworks) command=(stack-hci-vm network lnet delete) ;;
    microsoft.azurestackhci/storagecontainers) command=(stack-hci-vm storagepath delete) ;;
    microsoft.azurestackhci/galleryimages) command=(stack-hci-vm image delete) ;;
    microsoft.azurestackhci/networkinterfaces) command=(stack-hci-vm network nic delete) ;;
    microsoft.azurestackhci/virtualmachineinstances) command=(stack-hci-vm delete) ;;
    *) tier_b_delete_resource "$type" "$name" "$id" "$wait_for" false; return $? ;;
  esac
  # Azure Local decommission guidance uses ordinary deletes; no other supported orphan path
  # is documented. Try the resource-specific CLI and then the ARM delete, without force.
  tier_b_orphan_locks "$id" || return 1
  remaining="$(cp_remaining)"
  (( remaining < wait_for )) && wait_for="$remaining"
  (( wait_for > 0 )) || return 1
  if tier_b_delete_resource "$type" "$name" "$id" "$wait_for" false "${command[@]}" --ids "$id" --yes; then
    return 0
  fi
  tier_b_orphan_locks "$id" || return 1
  remaining="$(cp_remaining)"
  (( remaining < wait_for )) && wait_for="$remaining"
  (( wait_for > 0 )) || return 1
  tier_b_delete_resource "$type" "$name" "$id" "$wait_for" false
}

tier_b_remove_resource() {
  local type="$1" name="$2" id="$3" remaining wait_for stop
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || {
    printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
    return 1
  }
  case "${type,,}" in
    microsoft.azurestackhci/logicalnetworks|microsoft.azurestackhci/storagecontainers)
      wait_for="${TIER_B_DELETE_WAIT_SECONDS:-900}" ;;
    *) wait_for="${TIER_B_DELETE_WAIT_SECONDS:-300}" ;;
  esac
  (( wait_for <= remaining )) || wait_for="$remaining"
  stop=$((SECONDS + wait_for))
  if [ "${TIER_B_ORPHAN:-false}" = true ]; then
    tier_b_remove_orphan "$type" "$name" "$id" "$wait_for" || return 1
  else
    tier_b_delete_resource "$type" "$name" "$id" "$wait_for" false || return 1
  fi
  remaining=$((stop - SECONDS))
  if (( remaining > 0 )) && cp_wait "resource deletion" "$remaining" tier_b_resource_absent_id "$id" "$remaining"; then
    printf 'Removed resource: %s %s\n' "$type" "$name"
    return 0
  fi
  printf 'Could not remove resource before its deadline: %s %s\n' "$type" "$name"
  return 1
}

# shellcheck disable=SC2034
TIER_B_STACK=""
# shellcheck disable=SC2034
TIER_B_KEY_VAULT_ID=""
# shellcheck disable=SC2034
TIER_B_PLATFORM_VNET_ID=""
# shellcheck disable=SC2034
TIER_B_RESOLVER_IP=""
# shellcheck disable=SC2034
TIER_B_WORKSPACE_NAME=""
TIER_B_LOCALBOX_COMMIT="7d50a3e0f50800527909a725b3dcda5d1217178f"
TIER_B_LOCALBOX_SOURCE_URL="https://raw.githubusercontent.com/microsoft/azure_arc/${TIER_B_LOCALBOX_COMMIT}/azure_jumpstart_localbox/artifacts/PowerShell/Bootstrap.ps1"
# Values are consumed by Tier B command files that source this helper.
# shellcheck disable=SC2034
TIER_B_INSTANCE_REGIONS=(
  australiaeast southcentralus eastus westeurope southeastasia canadacentral japaneast centralindia
)
TIER_B_PROVIDERS=(
  Microsoft.HybridCompute
  Microsoft.GuestConfiguration
  Microsoft.HybridConnectivity
  Microsoft.AzureStackHCI
  Microsoft.Kubernetes
  Microsoft.KubernetesConfiguration
  Microsoft.ExtendedLocation
  Microsoft.ResourceConnector
  Microsoft.HybridContainerService
  Microsoft.Attestation
  Microsoft.Storage
  Microsoft.Insights
  Microsoft.EdgeMarketplace
  Microsoft.KubernetesRuntime
)

tier_b_stack_name() {
  printf 'cp-tierb-%s\n' "$1"
}

tier_b_host_stack_state() {
  local error status
  {
    if error="$(az stack group show --name "$TIER_B_STACK" --resource-group "$RG_SITE" \
      --query provisioningState -o tsv --only-show-errors 2>&1 1>&3)"; then
      :
    else
      status=$?
      if cp_is_not_found "$error"; then
        echo not-found
      else
        echo "Unable to read Tier B stack state." >&2
        return "$status"
      fi
    fi
  } 3>&1
}

tier_b_region_ok() {
  local region="$1" allowed
  for allowed in "${TIER_B_INSTANCE_REGIONS[@]}"; do
    [ "$region" != "$allowed" ] || return 0
  done
  return 1
}

tier_b_require_tools() {
  local tool
  for tool in bicep kubectl openssl ssh-keygen python3; do
    command -v "$tool" >/dev/null 2>&1 || {
      printf 'Required tool %s is unavailable.\n' "$tool"
      return 1
    }
  done
}

tier_b_require_localbox_source() {
  local url="$1"
  python3 -c '
import sys
from urllib.request import Request, urlopen

try:
    with urlopen(Request(sys.argv[1], method="HEAD"), timeout=10) as response:
        if response.status < 200 or response.status >= 300:
            raise OSError()
except Exception:
    sys.exit(1)
' "$url" || {
    echo "The pinned LocalBox bootstrap source is unreachable."
    return 1
  }
}

tier_b_vm_size_available() {
  local region="$1" vm_size="$2" skus error
  skus="$(
    {
      error="$(az vm list-skus --location "$region" --size "$vm_size" --all \
        -o json --only-show-errors 2>&1 1>&3)" || {
        printf 'Could not read VM SKU availability (code %s).\n' "$(cp_az_error_code "$error")" >&2
        return 2
      }
    } 3>&1
  )" || return 2
  jq -e 'type == "array"' <<<"$skus" >/dev/null 2>&1 || return 2
  jq -e --arg size "$vm_size" '
    any(.[]; .name == $size and ((.restrictions // []) | length == 0))
  ' <<<"$skus" >/dev/null 2>&1 && return 0
  return 1
}

tier_b_select_vm_size() {
  local region="$1" preferred="$2" candidate status
  local -a candidates=("$preferred")
  if [ -z "${TIER_B_VM_SIZE:-}" ] && [ "$preferred" = Standard_E32s_v6 ]; then
    candidates+=(Standard_E32s_v5)
  fi
  for candidate in "${candidates[@]}"; do
    status=0
    tier_b_vm_size_available "$region" "$candidate" || status=$?
    case "$status" in
      0) printf '%s\n' "$candidate"; return 0 ;;
      1) ;;
      *) printf 'The available VM sizes in %s could not be read.\n' "$region" >&2; return 1 ;;
    esac
  done
  printf 'No supported Tier B VM size is available without restrictions in %s.\n' \
    "$region" >&2
  return 1
}

tier_b_load_platform() {
  local state workspace_id
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = succeeded ] || {
    echo "The platform stack must have succeeded. Run ./deploy.sh platform-up first."
    return 1
  }
  TIER_B_PLATFORM_VNET_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" platformVnetId |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_RESOLVER_IP="$(cp_stack_output cp-platform "$RG_PLATFORM" resolverInboundIp |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_KEY_VAULT_ID="$(cp_stack_output cp-platform "$RG_PLATFORM" keyVaultId |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  workspace_id="$(cp_stack_output cp-platform "$RG_PLATFORM" logAnalyticsWorkspaceId |
    jq -er 'select(type == "string" and length > 0)')" || return 1
  TIER_B_WORKSPACE_NAME="${workspace_id##*/}"
}

tier_b_prerequisite_ids() {
  local tags
  tags="$(az group show --name "$RG_SITE" --query tags -o json --only-show-errors)" || return 1
  TIER_B_PROVIDER_OBJECT_ID="$(jq -er '.cpAzureLocalProviderObjectId |
    select(type == "string" and test("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"))' <<<"$tags")" || {
    echo "Run ./deploy.sh prepare as the subscription owner using an account with directory read access to service principals."
    return 1
  }
  # shellcheck disable=SC2034
  TIER_B_K8S_RUNTIME_OBJECT_ID="$(jq -er '.cpKubernetesRuntimeObjectId |
    select(type == "string" and test("^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"))' \
    <<<"$tags")" || {
    echo "Run ./deploy.sh prepare as the subscription owner using an account with directory read access to service principals."
    return 1
  }
}

tier_b_require_providers() {
  local provider state
  for provider in "${TIER_B_PROVIDERS[@]}"; do
    state="$(az provider show --namespace "$provider" --query registrationState -o tsv \
      --only-show-errors 2>/dev/null || true)"
    [ "${state,,}" = registered ] || {
      printf 'Resource provider %s must be registered.\n' "$provider"
      return 1
    }
  done
}

tier_b_require_free_quota() {
  local region="$1" vm_size="$2" family needed usage
  case "$vm_size" in
    Standard_E32s_v6) family=standardESv6Family ;;
    Standard_E32s_v5) family=standardESv5Family ;;
    *) echo "Unsupported Tier B VM size."; return 1 ;;
  esac
  needed=32
  usage="$(az vm list-usage --location "$region" -o json --only-show-errors)" || return 1
  # The Azure CLI reports the usage values as strings; tonumber also accepts numbers.
  local status=0
  jq -e --arg family "${family,,}" --argjson needed "$needed" '
    def free: ((.limit | tonumber) - (.currentValue | tonumber));
    any(.[]; ((.name.value // "") | ascii_downcase) == "cores" and (free >= $needed))
    and any(.[]; ((.name.value // "") | ascii_downcase) == $family and (free >= $needed))
  ' <<<"$usage" >/dev/null 2>&1 || status=$?
  if [ "$status" -gt 1 ]; then
    printf 'The vCPU usage of %s could not be read.\n' "$region"
    return 1
  fi
  if [ "$status" -ne 0 ]; then
    printf 'The %s VM size needs at least %s free regional and family vCPUs in %s.\n' \
      "$vm_size" "$needed" "$region"
    return 1
  fi
}

tier_b_require_empty_environment() {
  local stacks resources
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  if jq -e '.[] | select(.name | startswith("cp-tierb-"))' <<<"$stacks" >/dev/null; then
    echo "A Tier B stack already exists in the resource group. Remove it with ./deploy.sh tier-b-down first."
    return 1
  fi
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  if jq -e '
    .[] | select(
      ((.tags // {}).layer // "") as $layer
      | ($layer == "" or $layer == "tier-b")
    )
    | select(
      ((.type | ascii_downcase) == "microsoft.azurestackhci/clusters"
        and (.name | ascii_downcase) == "localboxcluster")
      or ((.type | ascii_downcase) == "microsoft.hybridcompute/machines"
        and ((.name | ascii_downcase) == "azlhost1" or (.name | ascii_downcase) == "azlhost2"))
      or ((.type | ascii_downcase) == "microsoft.resourceconnector/appliances"
        and (.name | ascii_downcase | test("^(localbox|jumpstart)")))
      or ((.type | ascii_downcase) == "microsoft.extendedlocation/customlocations"
        and (.name | ascii_downcase) == "jumpstart")
    )
  ' <<<"$resources" >/dev/null; then
    echo "A LocalBox Azure Local resource already exists in the resource group."
    return 1
  fi
}

tier_b_require_bootstrap_reapply_safe() {
  local run="$1" extension_state resources cluster_id settings_id response
  extension_state="$(az vm extension show --resource-group "$RG_SITE" \
    --vm-name "$(tier_b_vm_name "$run")" --name Bootstrap \
    --query provisioningState -o tsv --only-show-errors 2>&1)" || {
    echo "Could not verify the failed bootstrap extension; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  }
  if [ "${extension_state,,}" != failed ]; then
    echo "The bootstrap extension is not confirmed failed; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  fi
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors 2>&1)" || {
    echo "Could not verify LocalBox resources; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  }
  jq -e 'type == "array" and all(.[]; type == "object"
      and (.type | type) == "string" and (.name | type) == "string"
      and (.id | type) == "string")' <<<"$resources" >/dev/null 2>&1 || {
    echo "Could not verify LocalBox resources; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  }
  if jq -e 'any(.[]; (.type // "" | ascii_downcase) == "microsoft.hybridcompute/machines"
      and ((.name // "" | ascii_downcase) == "azlhost1"
        or (.name // "" | ascii_downcase) == "azlhost2"))' \
    <<<"$resources" >/dev/null; then
    echo "Azure Arc host machines exist; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  fi
  if jq -e 'any(.[]; (.type // "" | ascii_downcase) == "microsoft.azurestackhci/deploymentsettings"
      or ((.id // "" | ascii_downcase) | contains("/localboxcluster/deploymentsettings/")))' \
    <<<"$resources" >/dev/null; then
    echo "LocalBox deployment settings exist; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  fi
  cluster_id="$(jq -r '[.[] | select((.type // "" | ascii_downcase)
      == "microsoft.azurestackhci/clusters")
      | select((.name // "" | ascii_downcase) == "localboxcluster")
      | .id | strings] | first // ""' <<<"$resources")" || {
    echo "Could not verify LocalBox resources; remove the run with ./deploy.sh tier-b-down $run."
    return 1
  }
  if [ -n "$cluster_id" ]; then
    settings_id="${cluster_id%/}/deploymentSettings/default"
    if response="$(az resource show --ids "$settings_id" -o json --only-show-errors 2>&1)"; then
      echo "LocalBox deployment settings exist; remove the run with ./deploy.sh tier-b-down $run."
      return 1
    elif ! cp_is_not_found "$response"; then
      echo "Could not verify LocalBox deployment settings; remove the run with ./deploy.sh tier-b-down $run."
      return 1
    fi
  fi
}

tier_b_secret_expiry() {
  local days="${CP_TIER_B_SECRET_EXPIRY_DAYS:-2}" now
  [[ "$days" =~ ^[1-9][0-9]{0,2}$ ]] || {
    echo "CP_TIER_B_SECRET_EXPIRY_DAYS must be between 1 and 999." >&2
    return 1
  }
  now="$(date -u +%s)" || return 1
  [[ "$now" =~ ^[0-9]+$ ]] || return 1
  printf '%s\n' "$((now + days * 86400))"
}

tier_b_write_admin_secret() (
  set -o pipefail
  umask 077
  local secret_name="$1" expiry="$2" output_file="${3:-}" capture_version="${4:-false}"
  local directory version
  directory="$(mktemp -d)" || return 1
  trap 'rm -rf -- "$directory"' EXIT
  python3 - "$directory/value" <<'PY' || return 1
import secrets
import string
import sys

alphabet = string.ascii_letters + string.digits + "!#*+-_?@"
while True:
    value = "".join(secrets.choice(alphabet) for _ in range(48))
    if (any(char.islower() for char in value) and any(char.isupper() for char in value)
            and any(char.isdigit() for char in value)
            and any(not char.isalnum() for char in value)):
        break
with open(sys.argv[1], "w", encoding="ascii") as output:
    output.write(value)
PY
  if [ -n "$output_file" ]; then
    install -m 600 "$directory/value" "$output_file" || return 1
  fi
  jq -n --rawfile value "$directory/value" --argjson expiry "$expiry" \
    '{properties:{value:$value,contentType:"text/plain",attributes:{enabled:true,exp:$expiry}}}' \
    >"$directory/body" || return 1
  if [ "$capture_version" = true ]; then
    version="$(az rest --method put \
      --url "https://management.azure.com${TIER_B_KEY_VAULT_ID}/secrets/${secret_name}?api-version=2023-07-01" \
      --headers Content-Type=application/json --body "@$directory/body" \
      --output json --only-show-errors 2>/dev/null | jq -er --arg secret "$secret_name" '
        .properties.secretUriWithVersion
        | strings
        | capture("^https://[^/]+/secrets/(?<name>[A-Za-z0-9-]+)/(?<version>[A-Fa-f0-9]{32})$")
        | select(.name == $secret)
        | .version
      ')" || {
      echo "Could not capture the Tier B administrator secret version."
      return 1
    }
    printf '%s\n' "$version"
  elif ! az rest --method put \
    --url "https://management.azure.com${TIER_B_KEY_VAULT_ID}/secrets/${secret_name}?api-version=2023-07-01" \
    --headers Content-Type=application/json --body "@$directory/body" \
    --output none --only-show-errors >/dev/null 2>&1; then
    echo "Could not write the Tier B administrator secret."
    return 1
  fi
)

# Replaces the secret with a random value that is disabled. Used when the update of the existing
# secret is refused; the value is written only to mode-600 files in a temporary directory.
tier_b_overwrite_disabled_secret() {
  local url="$1" directory status=0
  directory="$(mktemp -d)" || return 1
  if ! (
    umask 077
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n' >"$directory/value" &&
      jq -n --rawfile value "$directory/value" \
        '{properties:{value:$value,contentType:"text/plain",attributes:{enabled:false}}}' \
        >"$directory/body" &&
      az rest --method put --url "$url" --headers Content-Type=application/json \
        --body "@$directory/body" --output none --only-show-errors >/dev/null 2>&1
  ); then
    status=1
  fi
  rm -rf -- "$directory"
  return "$status"
}

tier_b_disable_admin_secret() {
  local secret_name="$1" response code url
  url="https://management.azure.com${TIER_B_KEY_VAULT_ID}/secrets/${secret_name}?api-version=2023-07-01"
  if response="$(az rest --method patch --url "$url" \
    --headers Content-Type=application/json \
    --body '{"properties":{"attributes":{"enabled":false}}}' \
    --output none --only-show-errors 2>&1)"; then
    :
  elif cp_is_not_found "$response"; then
    :
  else
    code="$(grep -Eo '\([A-Za-z]+\)' <<<"$response" | head -n 1 | tr -d '()' || true)"
    [ -z "$code" ] || printf 'Key Vault secret update error code: %s\n' "$code"
    if ! tier_b_overwrite_disabled_secret "$url"; then
      echo "Could not disable the Tier B administrator secret."
      return 1
    fi
    echo "The secret update was refused; the secret was replaced with a disabled random value."
  fi
  printf 'Disabled resource: Microsoft.KeyVault/vaults/secrets %s\n' "$secret_name"
}

tier_b_require_template_deployment() {
  local enabled
  enabled="$(az keyvault show --name "${TIER_B_KEY_VAULT_ID##*/}" --resource-group "$RG_PLATFORM" \
    --query properties.enabledForTemplateDeployment -o json --only-show-errors 2>/dev/null || true)"
  [ "$enabled" = true ] || {
    echo "The platform vault must allow template deployment. Run ./deploy.sh platform-up first."
    return 1
  }
}

tier_b_parameter_file() {
  local path="$1" run="$2" instance_region="$3" vm_size="$4" secret_name="$5" secret_version="$6"
  jq -n \
    --arg run "$run" \
    --arg location "$CP_LOCATION" \
    --arg instanceRegion "$instance_region" \
    --arg vmSize "$vm_size" \
    --arg providerId "$TIER_B_PROVIDER_OBJECT_ID" \
    --arg platformVnetId "$TIER_B_PLATFORM_VNET_ID" \
    --arg resolverIp "$TIER_B_RESOLVER_IP" \
    --arg workspace "$TIER_B_WORKSPACE_NAME" \
    --arg commit "$TIER_B_LOCALBOX_COMMIT" \
    --arg bootstrapSource "$TIER_B_LOCALBOX_SOURCE_URL" \
    --arg keyVaultId "$TIER_B_KEY_VAULT_ID" \
    --arg secretName "$secret_name" \
    --arg secretVersion "$secret_version" '
    {
      "$schema":"https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#",
      contentVersion:"1.0.0.0",
      parameters:{
        run:{value:$run},
        location:{value:$location},
        azureLocalInstanceLocation:{value:$instanceRegion},
        vmSize:{value:$vmSize},
        adminUsername:{value:"cpadmin"},
        adminPassword:{reference:{keyVault:{id:$keyVaultId},secretName:$secretName,
          secretVersion:$secretVersion}},
        azureLocalProviderObjectId:{value:$providerId},
        platformVnetId:{value:$platformVnetId},
        resolverInboundIp:{value:$resolverIp},
        logAnalyticsWorkspaceName:{value:$workspace},
        localBoxCommit:{value:$commit},
        localBoxSourceUrl:{value:$bootstrapSource},
        tags:{value:{project:"agents-on-the-critical-path"}}
      }
    }' >"$path"
}

tier_b_vm_name() {
  printf 'tierb-%s\n' "$1"
}

tier_b_extension_state() {
  az vm extension show --resource-group "$RG_SITE" --vm-name "$(tier_b_vm_name "$1")" \
    --name Bootstrap --query provisioningState -o tsv --only-show-errors 2>/dev/null
}

tier_b_extension_present() {
  local extensions
  extensions="$(az vm extension list --resource-group "$RG_SITE" --vm-name "$(tier_b_vm_name "$1")" \
    -o json --only-show-errors 2>/dev/null)" || return 2
  jq -e 'any(.[]; (.name // "") == "Bootstrap")' <<<"$extensions" >/dev/null
}

tier_b_extension_code() {
  az vm extension show --resource-group "$RG_SITE" --vm-name "$(tier_b_vm_name "$1")" \
    --name Bootstrap -o json --only-show-errors 2>/dev/null |
    jq -r '[.instanceView.statuses[]?.code // empty] | first // "unavailable"'
}

tier_b_cleanup_targets() {
  local run="$1" layer="${2:-}" resources custom_id
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  custom_id="$(jq -r '
    .[] | select((.type | ascii_downcase) == "microsoft.extendedlocation/customlocations")
    | select((.name | ascii_downcase) == "jumpstart") | .id
  ' <<<"$resources" | head -n 1)"
  jq -r --arg run "$run" --arg layer "$layer" --arg custom "$custom_id" \
    --arg sql "sql-t${run#r}" --arg site_sql "sql-tb${run#r}" '
    def layer_ok:
      ((((.tags // {}).layer // "") == "" or ((.tags // {}).layer == "tier-b"))
      or (((.tags // {}).layer == "tier-b-site")
        and ((.tags // {}).run == $run)))
      and (((.tags // {}).run // $run) == $run);
    def on_custom: ($custom != "" and ((.extendedLocation.name // "") | ascii_downcase) == ($custom | ascii_downcase));
    def rank:
      (.type | ascii_downcase) as $type
      | if $type == "microsoft.hybridcontainerservice/provisionedclusters/agentpools" then 8
        elif $type == "microsoft.hybridcontainerservice/provisionedclusters" then 10
        elif $type == "microsoft.kubernetes/connectedclusters" then 20
        elif $type == "microsoft.hybridcompute/machines" then 25
        elif $type == "microsoft.azurestackhci/virtualmachines"
          or $type == "microsoft.azurestackhci/virtualmachineinstances" then 30
        elif $type == "microsoft.azurestackhci/networkinterfaces" then 35
        elif $type == "microsoft.azurestackhci/galleryimages" then 40
        elif $type == "microsoft.azurestackhci/storagecontainers" then 45
        elif $type == "microsoft.azurestackhci/logicalnetworks" then 55
        elif on_custom then 50
        elif $type == "microsoft.extendedlocation/customlocations" then 60
        elif $type == "microsoft.resourceconnector/appliances" then 70
        elif $type == "microsoft.azurestackhci/clusters"
          or ($type | startswith("microsoft.azurestackhci/clusters/")) then 80
        elif $type == "microsoft.azurearcdata/sqlserverinstances" then 85
        elif $type == "microsoft.hybridcompute/machines" then 90
        elif $type == "microsoft.keyvault/vaults"
          or ($type | startswith("microsoft.keyvault/vaults/")) then 100
        elif $type == "microsoft.storage/storageaccounts" then 110
        else 75 end;
    [
    .[] as $r
    | select($r | layer_ok)
    | select($layer != "tier-b-site" or
        ((($r.tags // {}).layer == $layer) and (($r.tags // {}).run == $run)))
    | select(
        (($r.tags // {}).run == $run)
        or (($r.type | ascii_downcase) == "microsoft.azurestackhci/clusters"
          and ($r.name | ascii_downcase) == "localboxcluster")
        or (($r.type | ascii_downcase) == "microsoft.hybridcompute/machines"
          and ((["azlhost1","azlhost2"] | index($r.name | ascii_downcase)) != null))
        or (($r.type | ascii_downcase) == "microsoft.resourceconnector/appliances"
          and ($r.name | ascii_downcase | test("^(localbox|jumpstart)")))
        or (($r.type | ascii_downcase) == "microsoft.extendedlocation/customlocations"
          and ($r.name | ascii_downcase) == "jumpstart")
        or (($r.type | ascii_downcase) == "microsoft.keyvault/vaults"
          and ($r.name | ascii_downcase | test("^localbox-kv-[a-z0-9]{5}$")))
        or (($r.type | ascii_downcase) == "microsoft.storage/storageaccounts"
          and ($r.name | ascii_downcase | test("^localboxdiagsa[a-z0-9]{5}$")))
        or (($r.type | ascii_downcase) == "microsoft.kubernetes/connectedclusters"
          and ($r.kind // "" | ascii_downcase) == "provisionedcluster")
        or (($r.type | ascii_downcase) == "microsoft.hybridcontainerservice/provisionedclusters"
          and (($r.kind // "" | ascii_downcase) == "provisionedcluster" or ($r | on_custom)))
        or (
          (($r.tags // {}).run // $run) == $run
          and (
            ((["microsoft.azurestackhci/logicalnetworks",
               "microsoft.azurestackhci/storagecontainers",
               "microsoft.azurestackhci/galleryimages",
               "microsoft.azurestackhci/networkinterfaces",
               "microsoft.azurestackhci/virtualmachineinstances"] | index($r.type | ascii_downcase)) != null
              and ($r.extendedLocation.name // "" | ascii_downcase | split("/") | last) == "jumpstart")
            or (($r.type | ascii_downcase) == "microsoft.attestation/attestationproviders"
              and ($r.name | test("^localb[0-9a-f]+$")))
            or (($r.type | ascii_downcase) == "microsoft.azurearcdata/sqlserverinstances"
              and ([$sql, $site_sql] | any(. as $prefix
                | $r.name == $prefix or ($r.name | startswith($prefix + "_")))))
          )
        )
        or ($r | on_custom)
      )
    | [$r, ($r | rank)]
    ]
    | sort_by(.[1])
    | .[][0] | [.type, .name, .id] | @tsv
  ' <<<"$resources"
}

# Prints one tab-separated row per Flux object that a Flux configuration reports as not
# compliant, from the JSON of az k8s-configuration flux list or show: configuration, object,
# compliance state and the Ready condition with any other failing condition. A configuration
# error message is a row of its own. Prints nothing for input that is not such JSON.
# Prints non-compliant Flux rows with diagnostic messages masked as in
# scripts/azure-ops.d/_site-node-flux.sh.
tier_b_flux_object_rows() {
  python3 -c '
import json
import re
import sys

# Diagnostic masking matches scripts/azure-ops.d/_site-node-flux.sh.
MASKS = [
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+){0,2}"), "<token>"),
    (re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"), "<id>"),
    (re.compile(r"([0-9]{1,3}\.){3}[0-9]{1,3}"), "<ip>"),
    (re.compile(r"[A-Za-z0-9+/=_-]{48,}"), "<data>"),
]


def mask(text):
    text = " ".join(str(text).split())
    for pattern, replacement in MASKS[:-1]:
        text = pattern.sub(replacement, text)
    return MASKS[-1][0].sub(mask_data, text)


def mask_data(match):
    value = match.group()
    if re.fullmatch(
        r"[A-Za-z]+/[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?/"
        r"[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?", value
    ) and not any(MASKS[-1][0].search(part) for part in value.split("/")):
        return value
    return "<data>"


def clean(value, limit=400):
    text = re.sub(r"[\t\r\n|`]", " ", str(value))
    return re.sub(r" {2,}", " ", text).strip()[:limit] or "-"


def reason(value):
    if value is None or value == "":
        return "-"
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,63}", value):
        return value
    return "withheld"


try:
    configurations = json.load(sys.stdin)
except ValueError:
    sys.exit(0)
if isinstance(configurations, dict):
    configurations = [configurations]
if not isinstance(configurations, list):
    sys.exit(0)
rows = []
for configuration in configurations:
    if not isinstance(configuration, dict):
        continue
    name = configuration.get("name") or "-"
    if configuration.get("errorMessage"):
        rows.append([name, "configuration", configuration.get("complianceState") or "unknown",
                     mask(configuration["errorMessage"])])
    for status in configuration.get("statuses") or []:
        if not isinstance(status, dict) or status.get("complianceState") == "Compliant":
            continue
        conditions = [item for item in status.get("statusConditions") or []
                      if isinstance(item, dict)]
        conditions.sort(key=lambda item: item.get("type") != "Ready")
        text = "; ".join(
            "{} {} {}: {}".format(item.get("type") or "-", item.get("status") or "-",
                                  reason(item.get("reason")), mask(item.get("message") or ""))
            for item in conditions
            if item.get("type") == "Ready" or item.get("status") == "False"
            or (item.get("type") == "Stalled" and item.get("status") == "True"))
        failures = (status.get("helmReleaseProperties") or {}).get("failureCount")
        if failures:
            text = "{} (Helm failures: {})".format(text or "-", failures)
        rows.append([name, "{} {}/{}".format(status.get("kind") or "-",
                                            status.get("namespace") or "-",
                                            status.get("name") or "-"),
                     status.get("complianceState") or "unknown", text])
for row in rows[:20]:
    print("\t".join(clean(value) for value in row))
'
}
