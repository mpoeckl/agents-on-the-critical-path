#!/usr/bin/env bash
# Usage: ./deploy.sh cloud-zone-up [<release version> | --remove-apps]
# Creates or updates the cloud zone stack cp-cloud for a test session
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_partner.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_provisioning.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CP_BICEP_BIN="${CP_BICEP_BIN:-bicep}"
cloud_preflight_done=false
CLOUD_DENY_SETTINGS_EXCLUDED_ACTIONS=(
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write
  Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete
  Microsoft.Network/virtualNetworks/peer/action
  Microsoft.Authorization/roleAssignments/write
  Microsoft.Authorization/roleAssignments/delete
  Microsoft.App/jobs/start/action
  Microsoft.App/jobs/getAuthToken/action
  Microsoft.Network/virtualNetworks/subnets/join/action
  Microsoft.Network/publicIPAddresses/join/action
  Microsoft.Network/ApplicationGatewayWebApplicationFirewallPolicies/join/action
)

if [ "$#" -gt 1 ]; then
  echo "Usage: ./deploy.sh cloud-zone-up [<release version> | --remove-apps]" >&2
  exit 2
fi
version="${1:-}"
remove_apps=false
if [ "$version" = --remove-apps ]; then
  remove_apps=true
  version=""
fi
if [ -n "$version" ]; then
  cp_release_version_check "$version" || exit $?
fi
if [ -n "$version" ] && ! declare -F cp_release_images >/dev/null; then
  echo "Release image lookup is not available. Run ./deploy.sh cloud-zone-up without a version."
  exit 1
fi

required_zones=(
  privatelink.database.windows.net
  privatelink.blob.core.windows.net
  privatelink.openai.azure.com
  privatelink.cognitiveservices.azure.com
  privatelink.azure-api.net
)

platform_output() {
  local output="$1" value
  value="$(cp_stack_output cp-platform "$RG_PLATFORM" "$output")"
  jq -cer 'if type == "string" then select(length > 0) elif type == "object" then select(length > 0) | tojson else empty end' <<<"$value"
}

telemetry_collector_image() {
  python3 - infra/bom.yaml "$CP_REGISTRY_LOGIN_SERVER" <<'PY'
import re
import sys

try:
    path, registry = sys.argv[1:]
    if not re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*(?::[0-9]+)?", registry):
        raise ValueError()
    lines = open(path, encoding="utf-8").read().splitlines()
    start = lines.index("thirdParty:") + 1
    entries = []
    entry = None
    for line in lines[start:]:
        if line.lstrip().startswith("#"):
            continue
        if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]*:", line):
            break
        if line.startswith("  - name: "):
            entry = {"name": line[10:]}
            entries.append(entry)
        elif re.fullmatch(r"      - tier-[0abc]", line):
            continue
        else:
            match = re.fullmatch(r"    ([A-Za-z]+): ?(.*)", line)
            if not match or entry is None or match[1] in entry:
                raise ValueError()
            entry[match[1]] = match[2]
    matches = [
        entry
        for entry in entries
        if entry.get("mirror") == "thirdparty/opentelemetry-collector-contrib"
    ]
    if len(matches) != 1:
        raise ValueError()
    mirror, digest = matches[0]["mirror"], matches[0]["digest"]
    if not re.fullmatch(r"thirdparty/[a-z0-9][a-z0-9._/-]*", mirror):
        raise ValueError()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError()
    print(f"{registry}/{mirror}@{digest}")
except (OSError, ValueError, KeyError):
    print("Invalid telemetry collector bill of materials entry.", file=sys.stderr)
    sys.exit(1)
PY
}

deploy_stack() {
  local parameters_file="$1"
  "$CP_BICEP_BIN" build-params infra/cloud-zone/test.bicepparam --stdout |
    jq -er '.parametersJson | select(type == "string" and length > 0)' >"$parameters_file" || {
    echo "Unable to compile the cloud-zone parameter file."
    return 1
  }
  if [ "$cloud_preflight_done" = false ]; then
    cp_deployment_soft_delete_preflight "$RG_CLOUD" "$root/infra/cloud-zone/main.bicep" \
      "$parameters_file" "$CP_LOCATION" cp-cloud denyWriteAndDelete \
      "${CLOUD_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}" || {
      echo "Cloud-zone soft-delete preflight failed." >&2
      return 1
    }
    cloud_preflight_done=true
  fi
  cp_stack_up cp-cloud "$RG_CLOUD" "$root/infra/cloud-zone/main.bicep" \
    "$parameters_file" denyWriteAndDelete "${CLOUD_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}" \
    >/dev/null || return $?
}

execution_status() {
  az containerapp job execution show --name "$1" --resource-group "$RG_CLOUD" \
    --job-execution-name "$2" --query properties.status -o tsv --only-show-errors
}

execution_finished() {
  local status
  status="$(execution_status "$1" "$2")" || return 1
  [[ "$status" == Succeeded || "$status" == Failed || "$status" == Stopped ]]
}

# The worker apps and the telemetry collector; each must report a healthy latest revision.
CLOUD_APPS=(workflow-host exchange-relay notification-service partner-exchange telemetry-collector)

existing_cloud_apps() {
  local state resources unit app_name containers image
  CP_EXISTING_APPS=false
  CP_CLOUD_APP_NAMES='{}'
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" != not-found ] || return 0
  resources="$(CP_AZ_RETRY=true cp_az_retry stack group show --name cp-cloud --resource-group "$RG_CLOUD" \
    --query resources -o json --only-show-errors)" || {
    echo "Could not read cloud stack resources." >&2
    return 1
  }
  jq -e 'type == "array" and all(.[]; (.id | type) == "string")' \
    <<<"$resources" >/dev/null || {
    echo "Cloud stack resources are invalid." >&2
    return 1
  }
  for unit in "${CLOUD_APPS[@]}"; do
    app_name="$(jq -r --arg unit "$unit" '
      [.[] | .id | select(test("/providers/microsoft\\.app/containerapps/[^/]+$"; "i"))
       | split("/")[-1] | select(ascii_downcase | endswith("-" + $unit))]
      | unique | if length > 1 then error("duplicate app") else .[0] // "" end
    ' <<<"$resources")" || {
      echo "Cloud stack contains duplicate app resources." >&2
      return 1
    }
    if [ -n "$app_name" ]; then
      CP_CLOUD_APP_NAMES="$(jq -cn --argjson names "$CP_CLOUD_APP_NAMES" \
        --arg unit "$unit" --arg name "$app_name" '$names + {($unit): $name}')"
    fi
  done
  [ "$(jq -r 'length' <<<"$CP_CLOUD_APP_NAMES")" -gt 0 ] && CP_EXISTING_APPS=true
  [ "$CP_EXISTING_APPS" = true ] || return 0
  if [ -z "$version" ] && [ "$remove_apps" = false ]; then
    echo "Cloud worker apps exist. Run ./deploy.sh cloud-zone-up <version>, or use --remove-apps to remove them." >&2
    return 1
  fi
  [ "$remove_apps" = false ] || return 0
  CP_WORKER_IMAGES="$CP_CLOUD_IMAGES"
  for unit in "${CLOUD_APPS[@]}"; do
    app_name="$(jq -r --arg unit "$unit" '.[$unit] // ""' <<<"$CP_CLOUD_APP_NAMES")"
    if [ -z "$app_name" ]; then
      [ "$unit" = telemetry-collector ] ||
        CP_WORKER_IMAGES="$(jq -cn --argjson images "$CP_WORKER_IMAGES" \
          --arg unit "$unit" --argjson release "$CP_CLOUD_IMAGES" \
          '$images + {($unit): $release[$unit]}')"
      continue
    fi
    containers="$(CP_AZ_RETRY=true cp_az_retry containerapp show --name "$app_name" \
      --resource-group "$RG_CLOUD" --query properties.template.containers \
      -o json --only-show-errors)" || {
      echo "Could not read the deployed image for $app_name." >&2
      return 1
    }
    image="$(jq -er --arg unit "$unit" \
      '[.[] | select(.name == $unit) | .image | select(type == "string" and length > 0)] | select(length == 1) | .[0]' \
      <<<"$containers")" || {
      echo "The deployed image for $app_name is missing or invalid." >&2
      return 1
    }
    if [ "$unit" = telemetry-collector ]; then
      CP_TELEMETRY_COLLECTOR_IMAGE="$image"
    else
      CP_WORKER_IMAGES="$(jq -cn --argjson images "$CP_WORKER_IMAGES" \
        --arg unit "$unit" --arg image "$image" '$images + {($unit): $image}')"
    fi
  done
}

revision() {
  local app="$1" latest
  latest="$(az containerapp show --name "$app" --resource-group "$RG_CLOUD" \
    --query properties.latestRevisionName -o tsv --only-show-errors)" || return 1
  [ -n "$latest" ] && [ "$latest" != None ] || return 1
  az containerapp revision show --name "$app" --resource-group "$RG_CLOUD" \
    --revision "$latest" -o json --only-show-errors
}

apps_healthy() {
  local unit state
  for unit in "${CLOUD_APPS[@]}"; do
    state="$(revision "${CP_CLOUD_NAME_PREFIX}-$unit")" || return 1
    jq -e '.properties.healthState == "Healthy"' <<<"$state" >/dev/null || return 1
  done
}

report_app_states() {
  local unit state
  for unit in "${CLOUD_APPS[@]}"; do
    state="$(revision "${CP_CLOUD_NAME_PREFIX}-$unit" 2>/dev/null || printf '{}')"
    jq -r --arg name "${CP_CLOUD_NAME_PREFIX}-$unit" \
      '[$name, (.properties.provisioningState // "unknown"), (.properties.runningState // "unknown"), (.properties.healthState // "unknown")] | @tsv' \
      <<<"$state"
  done | cp_table "App" "Provisioning" "Running" "Health"
}

report_failed_resources() {
  local resources
  resources="$(az resource list --resource-group "$RG_CLOUD" -o json --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '.[] | select((.provisioningState // .properties.provisioningState) == "Failed")
    | [.type, .name] | @tsv' \
    <<<"$resources" | while IFS=$'\t' read -r type name; do
      [ -z "$type$name" ] || printf 'Failed resource: %s %s\n' "$type" "$name"
    done
  echo "Run cloud-zone-up again or cloud-zone-down."
}

main() {
  cp_deadline 75 || return 1

  cp_deployment_tool_preflight || cp_fail "Deployment tool preflight failed."
  cp_deployment_provider_preflight cloud-zone ||
    cp_fail "Resource provider preflight failed."
  CP_CLOUD_NAME_PREFIX="$(cp_name_prefix cloud-zone)" || cp_fail "Could not read the cloud-zone name prefix."
  CP_PROVISIONING_JOB="${CP_CLOUD_NAME_PREFIX}-provision-cloud"
  local state zones generation started duration vnet subnet_prefix resources records zone rows record_name ips ip is_in_subnet parameters_file
  local job execution job_status healthy provisioning_log follower wait_status group_id gateways gateway_id
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = "succeeded" ] || {
    echo "The cp-platform stack must have succeeded. Run ./deploy.sh platform-up first."
    return 1
  }

  CP_PLATFORM_VNET_ID="$(platform_output platformVnetId)" || {
    echo "Platform output platformVnetId is empty."
    return 1
  }
  CP_RESOLVER_INBOUND_IP="$(platform_output resolverInboundIp)" || {
    echo "Platform output resolverInboundIp is empty."
    return 1
  }
  CP_PRIVATE_DNS_ZONE_IDS="$(platform_output privateDnsZoneIds)" || {
    echo "Platform output privateDnsZoneIds is empty."
    return 1
  }
  CP_LOG_ANALYTICS_WORKSPACE_ID="$(platform_output logAnalyticsWorkspaceId)" || {
    echo "Platform output logAnalyticsWorkspaceId is empty."
    return 1
  }
  if ! CP_SERVICE_BUS_HOST="$(platform_output serviceBusHost)" ||
    ! CP_QUEUE_IDS="$(platform_output queueIds)" ||
    ! CP_REGISTRY_ID="$(platform_output registryId)" ||
    ! CP_REGISTRY_LOGIN_SERVER="$(platform_output registryLoginServer)"; then
    echo "The platform Service Bus and registry outputs are missing. Run ./deploy.sh platform-up first."
    return 1
  fi
  if ! CP_TELEMETRY_DATA_COLLECTION_RULE_ID="$(platform_output telemetryDataCollectionRuleId)" ||
    ! CP_TELEMETRY_TRACES_ENDPOINT="$(platform_output telemetryTracesEndpoint)" ||
    ! CP_TELEMETRY_LOGS_ENDPOINT="$(platform_output telemetryLogsEndpoint)" ||
    ! CP_TELEMETRY_METRICS_ENDPOINT="$(platform_output telemetryMetricsEndpoint)"; then
    echo "The platform telemetry outputs are missing. Run ./deploy.sh platform-up first."
    return 1
  fi
  group_id="$(az group show --name "$RG_CLOUD" --query id --output tsv --only-show-errors)" || {
    echo "Could not read the cloud resource group."
    return 1
  }
  [ -n "$group_id" ] && [ "$group_id" != None ] || {
    echo "The cloud resource group could not be read."
    return 1
  }
  cp_wait_progress "Cloud deployment stack permission" "${CP_STALL_SECONDS:-1200}" \
    cp_stack_permission_visible "$group_id" || return $?
  CP_TELEMETRY_COLLECTOR_IMAGE="$(telemetry_collector_image)" || return 1
  local desired_collector_image="$CP_TELEMETRY_COLLECTOR_IMAGE"
  jq -e 'type == "object" and length > 0 and all(.[]; type == "string" and length > 0)' \
    <<<"$CP_QUEUE_IDS" >/dev/null || {
    echo "The platform queue outputs are invalid. Run ./deploy.sh platform-up first."
    return 1
  }
  CP_QUEUE_IDS="$(jq -c . <<<"$CP_QUEUE_IDS")"
  export CP_SERVICE_BUS_HOST CP_QUEUE_IDS CP_REGISTRY_ID CP_REGISTRY_LOGIN_SERVER
  export CP_TELEMETRY_DATA_COLLECTION_RULE_ID CP_TELEMETRY_COLLECTOR_IMAGE
  export CP_TELEMETRY_TRACES_ENDPOINT CP_TELEMETRY_LOGS_ENDPOINT CP_TELEMETRY_METRICS_ENDPOINT
  export CP_PLATFORM_VNET_ID CP_RESOLVER_INBOUND_IP CP_PRIVATE_DNS_ZONE_IDS
  export CP_LOG_ANALYTICS_WORKSPACE_ID
  zones="$(jq -er 'select(type == "object")' <<<"$CP_PRIVATE_DNS_ZONE_IDS")" || {
    echo "Platform output privateDnsZoneIds is invalid."
    return 1
  }
  for zone in "${required_zones[@]}"; do
    jq -e --arg zone "$zone" '.[$zone] | select(type == "string" and length > 0)' \
      <<<"$zones" >/dev/null || {
      echo "Platform output privateDnsZoneIds is missing $zone."
      return 1
    }
  done
  export CP_PRIVATE_DNS_ZONE_IDS

  generation="$(cp_generation cp-cloud "$RG_CLOUD")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || {
    echo "The cloud-zone generation is invalid."
    return 1
  }
  export CP_GENERATION="$generation"
  # A new stack is tagged with the generation of its template, so that a repeated run after a
  # failed first deployment reuses the same resource names.
  export CP_NEW_GENERATION="${generation#g}"
  CP_KEY_VAULT_ID="$(platform_output keyVaultId)" || {
    echo "Platform output keyVaultId is empty."
    return 1
  }
  export CP_KEY_VAULT_ID
  CP_CLOUD_IMAGES='{}'
  CP_DEPLOY_APPS=false
  if [ -n "$version" ]; then
    CP_CLOUD_IMAGES="$(cp_release_images "$version")" || {
      echo "Unable to read the release images."
      return 1
    }
    CP_CLOUD_IMAGES="$(jq -ce 'select(type == "object" and length > 0)' <<<"$CP_CLOUD_IMAGES")" || {
      echo "The release image manifest is invalid."
      return 1
    }
  fi
  existing_cloud_apps || return 1
  if [ "$CP_EXISTING_APPS" = true ] && [ "$remove_apps" = false ]; then
    CP_DEPLOY_APPS=true
  else
    CP_WORKER_IMAGES="$CP_CLOUD_IMAGES"
  fi
  export CP_CLOUD_IMAGES CP_WORKER_IMAGES CP_DEPLOY_APPS CP_TELEMETRY_COLLECTOR_IMAGE

  parameters_file="$(mktemp)"
  CP_CLOUD_PARAMETERS_FILE="$parameters_file"
  CP_PARTNER_TEMP_DIR=""
  trap 'rm -f "$CP_CLOUD_PARAMETERS_FILE"; rm -rf "$CP_PARTNER_TEMP_DIR"' EXIT
  CP_PARTNER_TEMP_DIR="$(mktemp -d)"
  chmod 700 "$CP_PARTNER_TEMP_DIR"
  CP_LOCATION="$AZURE_LOCATION"
  export CP_LOCATION CP_PARTNER_TOKEN_ISSUER CP_PARTNER_TOKEN_AUDIENCE
  cp_partner_generate "$CP_PARTNER_TEMP_DIR" || {
    local status=$?
    echo "Could not prepare partner-path credentials." >&2
    return "$status"
  }
  export CP_PARTNER_GATEWAY_DNS_LABEL CP_PARTNER_GATEWAY_CERTIFICATE CP_PARTNER_CLIENT_CA
  export CP_PARTNER_CLIENT_THUMBPRINTS CP_PARTNER_ISSUER_KEY
  started="$SECONDS"
  existing_apim="$(cp_stack_output cp-cloud "$RG_CLOUD" apiManagementName 2>/dev/null || true)"
  if [ -z "$existing_apim" ] || [ "$existing_apim" = null ] || [ "$existing_apim" = '""' ]; then
    CP_APIM_PUBLIC_NETWORK_ACCESS=Enabled
    export CP_APIM_PUBLIC_NETWORK_ACCESS
    deploy_stack "$parameters_file" || return $?
  fi
  CP_APIM_PUBLIC_NETWORK_ACCESS=Disabled
  export CP_APIM_PUBLIC_NETWORK_ACCESS
  deploy_stack "$parameters_file" || return $?
  api_management_name="$(cp_stack_output cp-cloud "$RG_CLOUD" apiManagementName | jq -er 'strings')" || return 1
  public_network_access="$(az apim show --name "$api_management_name" --resource-group "$RG_CLOUD" \
    --query publicNetworkAccess -o tsv --only-show-errors)" || return 1
  printf 'API Management public network access\t%s\n' "$public_network_access" | cp_table "Check" "Result"
  [ "$public_network_access" = Disabled ] || {
    echo "API Management public network access is not disabled."
    return 1
  }
  partner_gateway_host="$(cp_stack_output cp-cloud "$RG_CLOUD" partnerGatewayHost | jq -er 'strings')" || return 1
  api_management_gateway_host="$(cp_stack_output cp-cloud "$RG_CLOUD" apiManagementGatewayHost | jq -er 'strings')" || return 1

  if [ -n "$version" ]; then
    job="$CP_PROVISIONING_JOB"
    provisioning_log="$CP_PARTNER_TEMP_DIR/provisioning.log"
    cp_provisioning_extension ||
      echo "The Container Apps CLI extension is unavailable; provisioning lines may be missing."
    wait_status=0
    execution="$(cp_provisioning_start_or_reuse "$job")" || wait_status=$?
    if [ "$wait_status" -ne 0 ]; then
      case "$wait_status" in
        4|75) return "$wait_status" ;;
        *) return 1 ;;
      esac
    fi
    # The log of the job's replica is read while it runs; it is gone soon after the replica ends.
    follower=""
    if [ -n "${CP_PROVISIONING_EXTENSION_DIR:-}" ]; then
      cp_provisioning_follow "$execution" "$provisioning_log" >/dev/null 2>&1 &
      follower=$!
    fi
    wait_status=0
    cp_provisioning_wait_execution "$job" "$execution" || wait_status=$?
    job_status="$(execution_status "$job" "$execution" 2>/dev/null || echo unknown)"
    [[ "$job_status" =~ ^(Succeeded|Failed|Stopped|Running|Processing|unknown)$ ]] || job_status=unknown
    [ -z "$follower" ] || cp_provisioning_stop "$follower" "$provisioning_log"
    printf 'Provisioning execution status: %s\n' "$job_status"
    if [ "$job_status" != Succeeded ]; then
      cp_provisioning_report "$execution" "$provisioning_log"
      case "$wait_status" in
        4|75) return "$wait_status" ;;
        *) return 1 ;;
      esac
    fi
    [ "$wait_status" -ne 75 ] || return 75
    if [ -s "$provisioning_log" ]; then
      cp_provisioning_lines <"$provisioning_log"
    fi
    CP_DEPLOY_APPS=true
    CP_WORKER_IMAGES="$CP_CLOUD_IMAGES"
    CP_TELEMETRY_COLLECTOR_IMAGE="$desired_collector_image"
    export CP_DEPLOY_APPS CP_WORKER_IMAGES CP_TELEMETRY_COLLECTOR_IMAGE
    deploy_stack "$parameters_file" || return 1
    healthy=true
    cp_wait "cloud app health" 600 apps_healthy || healthy=false
    cp_section "Cloud worker apps"
    report_app_states
    [ "$healthy" = true ] || return 1
    cp_section "Partner path checks"
    cp_partner_directory || return 1
    gateways="$(az network application-gateway list --resource-group "$RG_CLOUD" \
      --output json --only-show-errors)" || return 1
    gateway_id="$(jq -er --arg host "$api_management_gateway_host" '
      [.[] | select(any(.backendAddressPools[]?.backendAddresses[]?;
        (.fqdn // "" | ascii_downcase) == ($host | ascii_downcase))) | .id]
      | select(length == 1) | .[0] | select(type == "string" and length > 0)
    ' <<<"$gateways")" || {
      echo "Could not identify the Application Gateway for API Management." >&2
      return 1
    }
    cp_wait_progress "Application Gateway API Management backend" "${CP_STALL_SECONDS:-1200}" \
      cp_partner_backend_health "$gateway_id" || return $?
    cp_wait_progress "Partner gateway API Management readiness" "${CP_STALL_SECONDS:-1200}" \
      cp_partner_gateway_probe "$CP_PARTNER_TEMP_DIR" "$partner_gateway_host" || return $?
    if ! cp_partner_checks "$CP_PARTNER_TEMP_DIR" "$partner_gateway_host" \
      "$api_management_gateway_host" "$(cp_stack_output cp-cloud "$RG_CLOUD" appsEnvironmentDefaultDomain | jq -er 'strings')"; then
      return 1
    fi
  fi

  duration=$((SECONDS - started))
  printf 'Generation: %s\nDuration: %ss\n' "$generation" "$duration"
  cp_section "Cloud-zone resources"
  # The CLI does not combine --tag with --resource-group, so the tag filter runs in jq.
  resources="$(az resource list --resource-group "$RG_CLOUD" -o json --only-show-errors)" || return 1
  jq -r --arg generation "$generation" '.[]
    | select((.tags // {}) as $tags
      | $tags.layer == "cloud-zone" and $tags.generation == $generation)
    | [.type, .name, (.provisioningState // .properties.provisioningState // "unknown")]
    | @tsv' <<<"$resources" | cp_table "Type" "Name" "State"

  vnet="$(jq -er '.outputs.cloudVnetName.value' <<<"$(az stack group show \
    --name cp-cloud --resource-group "$RG_CLOUD" -o json --only-show-errors)")" || return 1
  subnet_prefix="$(az network vnet subnet show --resource-group "$RG_CLOUD" \
    --vnet-name "$vnet" --name snet-private-endpoints \
    --query 'addressPrefix || addressPrefixes[0]' -o tsv --only-show-errors)" || return 1
  cp_section "Private endpoint DNS records"
  rows=""
  for zone in "${required_zones[@]}"; do
    records="$(az network private-dns record-set a list --resource-group "$RG_PLATFORM" \
      --zone-name "$zone" -o json --only-show-errors)" || return 1
    while IFS=$'\t' read -r record_name ips; do
      [ -n "$record_name" ] || continue
      is_in_subnet=no
      [ -n "$ips" ] || is_in_subnet='no address'
      while IFS= read -r ip; do
        [ -n "$ip" ] || continue
        if python3 -c 'import ipaddress,sys; print("yes" if ipaddress.ip_address(sys.argv[1]) in ipaddress.ip_network(sys.argv[2]) else "no")' \
          "$ip" "$subnet_prefix" | grep -q '^yes$'; then
          is_in_subnet=yes
          break
        fi
      done <<<"$(tr ',' '\n' <<<"$ips")"
      rows+="$zone"$'\t'"$record_name"$'\t'"$is_in_subnet"$'\n'
    # Azure CLI versions name the A records aRecords, arecords or properties.aRecords.
    done < <(jq -r '.[] | [.name, ([(.aRecords // .arecords // .ARecords // .properties.aRecords // [])[]?
      | .ipv4Address | strings] | join(","))] | @tsv' <<<"$records")
  done
  printf '%s' "$rows" | cp_table "Zone" "Record" "In private subnet"
}

# main runs in a pipeline, so its settings do not reach this shell; the failure report needs them.
cp_init || exit 1
set +e
( set -e; main "$@" ) 2>&1 | cp_sanitise
command_status="${PIPESTATUS[0]}"
set -e
if [ "$command_status" -eq 4 ] || [ "$command_status" -eq 75 ]; then
  exit "$command_status"
fi
if [ "$command_status" -ne 0 ]; then
  report_failed_resources | cp_sanitise >&2
  exit 1
fi
