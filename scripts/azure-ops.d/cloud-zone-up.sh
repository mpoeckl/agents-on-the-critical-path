#!/usr/bin/env bash
# Usage: /azure cloud-zone-up
# Creates or updates the cloud zone stack cp-cloud for a test session
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

required_zones=(
  privatelink.database.windows.net
  privatelink.blob.core.windows.net
  privatelink.openai.azure.com
  privatelink.cognitiveservices.azure.com
)

platform_output() {
  local output="$1" value
  value="$(cp_stack_output cp-platform "$RG_PLATFORM" "$output")"
  jq -er 'if type == "string" then select(length > 0) else tostring end' <<<"$value"
}

report_failed_resources() {
  local resources
  resources="$(az resource list --resource-group "$RG_CLOUD" -o json --only-show-errors 2>/dev/null || echo '[]')"
  jq -r '.[] | select(.properties.provisioningState == "Failed") | [.type, .name] | @tsv' \
    <<<"$resources" | while IFS=$'\t' read -r type name; do
      [ -z "$type$name" ] || printf 'Failed resource: %s %s\n' "$type" "$name"
    done
  echo "Run /azure cloud-zone-up again or /azure cloud-zone-down."
}

main() {
  cp_init || return 1
  cp_deadline 75 || return 1

  local state zones generation started duration vnet subnet_prefix resources records zone rows record_name ips ip is_in_subnet parameters_file
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = "Succeeded" ] || {
    echo "The cp-platform stack must have succeeded. Run /azure platform-up first."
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

  parameters_file="$(mktemp)"
  trap 'rm -f "$parameters_file"' EXIT
  bicep build-params infra/cloud-zone/test.bicepparam --stdout |
    jq -er '.parametersJson | select(type == "string" and length > 0)' >"$parameters_file" || {
    echo "Unable to compile the cloud-zone parameter file."
    return 1
  }

  started="$SECONDS"
  cp_stack_up cp-cloud "$RG_CLOUD" infra/cloud-zone/main.bicep \
    "$parameters_file" denyWriteAndDelete \
    Microsoft.Network/virtualNetworks/virtualNetworkPeerings/write \
    Microsoft.Network/virtualNetworks/virtualNetworkPeerings/delete \
    Microsoft.Network/virtualNetworks/peer/action \
    Microsoft.Authorization/roleAssignments/write \
    Microsoft.Authorization/roleAssignments/delete \
    Microsoft.App/jobs/start/action || return 1

  duration=$((SECONDS - started))
  printf 'Generation: %s\nDuration: %ss\n' "$generation" "$duration"
  cp_section "Cloud-zone resources"
  resources="$(az resource list --resource-group "$RG_CLOUD" --tag layer=cloud-zone \
    --tag "generation=$generation" -o json --only-show-errors)" || return 1
  jq -r '.[] | [.type, .name, (.properties.provisioningState // "unknown")] | @tsv' \
    <<<"$resources" | cp_table "Type" "Name" "State"

  vnet="$(jq -er '.outputs.cloudVnetName.value' <<<"$(az stack group show \
    --name cp-cloud --resource-group "$RG_CLOUD" -o json --only-show-errors)")" || return 1
  subnet_prefix="$(az network vnet subnet show --resource-group "$RG_CLOUD" \
    --vnet-name "$vnet" --name snet-private-endpoints \
    --query addressPrefix -o tsv --only-show-errors)" || return 1
  cp_section "Private endpoint DNS records"
  rows=""
  for zone in "${required_zones[@]}"; do
    records="$(az network private-dns record-set a list --resource-group "$RG_PLATFORM" \
      --zone-name "$zone" -o json --only-show-errors)" || return 1
    while IFS=$'\t' read -r record_name ips; do
      [ -n "$record_name" ] || continue
      is_in_subnet=no
      while IFS= read -r ip; do
        [ -n "$ip" ] || continue
        if python3 -c 'import ipaddress,sys; print("yes" if ipaddress.ip_address(sys.argv[1]) in ipaddress.ip_network(sys.argv[2]) else "no")' \
          "$ip" "$subnet_prefix" | grep -q '^yes$'; then
          is_in_subnet=yes
          break
        fi
      done <<<"$(tr ',' '\n' <<<"$ips")"
      rows+="$zone"$'\t'"$record_name"$'\t'"$is_in_subnet"$'\n'
    done < <(jq -r '.[] | [.name, ([.arecords[]?.ipv4Address] | join(","))] | @tsv' <<<"$records")
  done
  printf '%s' "$rows" | cp_table "Zone" "Record" "In private subnet"
}

if main "$@" 2>&1 | cp_sanitise; then
  :
else
  report_failed_resources | cp_sanitise >&2
  exit 1
fi
