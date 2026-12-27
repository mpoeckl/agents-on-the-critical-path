#!/usr/bin/env bash
# shellcheck shell=bash
# shellcheck source=scripts/azure-ops.d/lib.sh
# Usage: ./deploy.sh site-isolation-check <run>
# Checks that the cloud site's network security group drops cloud-zone connections.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

execution_status() {
  az containerapp job execution show --name "$1" --resource-group "$RG_CLOUD" \
    --job-execution-name "$2" --query properties.status -o tsv --only-show-errors
}

execution_finished() {
  local status
  status="$(execution_status "$1" "$2")" || return 1
  [[ "$status" == Succeeded || "$status" == Failed || "$status" == Stopped ]]
}

site_private_addresses() {
  local run="$1" resources machines machine_id interfaces interface_id addresses address
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors 2>/dev/null)" || {
    echo "Unable to list resources for the site run."
    return 1
  }
  machines="$(jq -er --arg run "$run" '[.[] | select((.tags // {}).run == $run
      and (.type | ascii_downcase) == "microsoft.compute/virtualmachines") | .id]
    | select(length > 0) | .[]' <<<"$resources")" || {
    echo "No site machines were found for the run."
    return 1
  }
  while IFS= read -r machine_id; do
    interfaces="$(az vm show --ids "$machine_id" --query 'networkProfile.networkInterfaces[].id' \
      -o json --only-show-errors 2>/dev/null)" || {
      echo "Unable to read a site machine network interface."
      return 1
    }
    while IFS= read -r interface_id; do
      [ -n "$interface_id" ] || continue
      addresses="$(az network nic show --ids "$interface_id" \
        --query 'ipConfigurations[].privateIPAddress' -o json --only-show-errors 2>/dev/null)" || {
        echo "Unable to read a site machine private address."
        return 1
      }
      while IFS= read -r address; do
        [ -n "$address" ] || continue
        if ! python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' \
          "$address" 2>/dev/null; then
          echo "A site machine has an invalid private address."
          return 1
        fi
        printf '%s\n' "$address"
      done < <(jq -er '.[] | strings | select(length > 0)' <<<"$addresses")
    done < <(jq -er '.[] | strings | select(length > 0)' <<<"$interfaces")
  done <<<"$machines"
}

main() {
  if [ "$#" -ne 1 ] || ! cp_run_id_ok "$1"; then
    echo "Usage: ./deploy.sh site-isolation-check <run>"
    return 1
  fi
  cp_init || return 1
  cp_deadline 15 || return 1

  local run="$1" state site_state resources cloud_vnet_id site_vnet peering sql_host cloud_name_prefix
  local addresses targets="" address port target_count=0 execution status job definition body
  state="$(cp_stack_state cp-cloud "$RG_CLOUD")" || return 1
  [ "$state" = succeeded ] || {
    echo "The cp-cloud stack must have succeeded."
    return 1
  }
  site_state="$(cp_stack_state "cp-site-$run" "$RG_SITE")" || return 1
  [ "$site_state" = succeeded ] || {
    echo "The site run stack must have succeeded."
    return 1
  }
  cloud_name_prefix="$(cp_name_prefix cloud-zone)" || return 1

  cloud_vnet_id="$(cp_stack_output cp-cloud "$RG_CLOUD" cloudVnetId | jq -er 'strings')" || {
    echo "The cloud network output is unavailable."
    return 1
  }
  resources="$(az resource list --resource-group "$RG_SITE" -o json --only-show-errors 2>/dev/null)" || {
    echo "Unable to list resources for the site run."
    return 1
  }
  site_vnet="$(jq -er --arg name "${CP_NAME_PREFIX:-cp}-site-$run" --arg run "$run" '
    [.[] | select((.tags // {}).run == $run
      and (.type | ascii_downcase) == "microsoft.network/virtualnetworks"
      and .name == ("vnet-" + $name)) | .name] | select(length == 1) | .[0]
  ' <<<"$resources")" || {
    echo "The site network was not found for the run."
    return 1
  }
  peering="$(az network vnet peering list --resource-group "$RG_SITE" --vnet-name "$site_vnet" \
    -o json --only-show-errors 2>/dev/null | jq -er --arg cloud "${cloud_vnet_id,,}" '
      [.[] | select((.remoteVirtualNetwork.id // "" | ascii_downcase) == $cloud)
        | .peeringState] | select(length == 1) | .[0]
    ')" || {
    echo "The cloud-to-site peering is unavailable."
    return 1
  }
  [ "$peering" = Connected ] || {
    echo "The cloud-to-site peering is not connected."
    return 1
  }

  addresses="$(site_private_addresses "$run")" || return 1
  [ -n "$addresses" ] || {
    echo "No private site machine addresses were found."
    return 1
  }
  while IFS= read -r address; do
    [ -n "$address" ] || continue
    for port in 22 443 6443 10250; do
      [ -z "$targets" ] && targets="${address}:${port}" || targets+=",${address}:${port}"
      target_count=$((target_count + 1))
    done
  done <<<"$addresses"
  sql_host="$(cp_stack_output cp-cloud "$RG_CLOUD" sqlServerFqdn |
    jq -er 'select(type == "string" and test("^[A-Za-z0-9.-]+$"))')" || {
    echo "The cloud SQL endpoint is unavailable."
    return 1
  }

  job="${cloud_name_prefix}-site-probe"
  definition="$(az containerapp job show --name "$job" --resource-group "$RG_CLOUD" \
    --query "{id: id, container: properties.template.containers[?name=='site-probe'] | [0]}" \
    -o json --only-show-errors 2>/dev/null)" || {
    echo "The site isolation probe job is unavailable."
    return 1
  }
  jq -e '(.id | type == "string" and startswith("/subscriptions/"))
    and (.container.name == "site-probe")
    and (.container.image | type == "string" and length > 0)
    and (.container.command | type == "array" and length > 0)
    and (.container.resources.cpu | type == "number")
    and (.container.resources.memory | type == "string")' <<<"$definition" >/dev/null || {
    echo "The site isolation probe job is unavailable."
    return 1
  }
  # A start request with a container replaces the job's container for that execution, so the
  # request repeats the job's image, command and resources and sets only the probe variables.
  body="$(mktemp)"
  chmod 600 "$body"
  if ! jq --arg targets "$targets" --arg control "$sql_host:1433" '
    {containers: [.container | {name, image, command}
      + (if (.args | type) == "array" and (.args | length) > 0 then {args} else {} end)
      + {resources: {cpu: .resources.cpu, memory: .resources.memory},
        env: [{name: "PROBE_TARGETS", value: $targets}, {name: "PROBE_CONTROL", value: $control}]}]}
  ' <<<"$definition" >"$body"; then
    rm -f -- "$body"
    echo "The site isolation probe request could not be prepared."
    return 1
  fi
  execution="$(az rest --method post \
    --url "https://management.azure.com$(jq -r '.id' <<<"$definition")/start?api-version=2025-01-01" \
    --headers Content-Type=application/json --body "@$body" \
    --query name -o tsv --only-show-errors 2>/dev/null)" || {
    rm -f -- "$body"
    echo "The site isolation probe did not start."
    return 1
  }
  rm -f -- "$body"
  [[ "$execution" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || {
    echo "The site isolation probe did not return an execution."
    return 1
  }
  cp_wait "site isolation probe" 900 execution_finished "$job" "$execution" || true
  status="$(execution_status "$job" "$execution" 2>/dev/null ||
    echo unknown)"
  [[ "$status" =~ ^(Succeeded|Failed|Stopped|Running|Processing|unknown)$ ]] || status=unknown
  printf 'Peering\t%s\nTargets\t%s\nExecution\t%s\n' "$peering" "$target_count" "$status" |
    cp_table "Check" "Result"
  [ "$status" = Succeeded ]
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
