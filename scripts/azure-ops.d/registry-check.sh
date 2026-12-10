#!/usr/bin/env bash
# Usage: /azure registry-check
# Checks that only the build machine can reach the private registry
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cleanup_needed=0
machine=""
runner_result="failed"
machine_result="not run"
login_result="not run"
data_result="not run"
auth_result="not run"
catalogue_result="not run"
cleanup_result=""
probe_dir=""

cleanup() {
  local status=$?
  trap - EXIT
  [ -z "$probe_dir" ] || rm -rf -- "$probe_dir"
  if (( cleanup_needed )); then
    if ! timeout 120 az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine" \
      --output none --only-show-errors >/dev/null 2>&1; then
      echo "Build machine cleanup failed." >&2
      cleanup_result=$'\nbuild machine cleanup\tfailed'
      status=1
    fi
  fi
  printf 'runner\t%s\nbuild machine\t%s\nresolve-login-server\t%s\nresolve-data-endpoint\t%s\nauthenticate\t%s\ncatalogue\t%s%s\n' \
    "$runner_result" "$machine_result" "$login_result" "$data_result" "$auth_result" \
    "$catalogue_result" "$cleanup_result" | cp_table "Check" "Result"
  exit "$status"
}

run_bounded() {
  local remaining
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 124
  timeout "$remaining" "$@"
}

# Prints the Azure side of the path from the build machine to the registry's private endpoint
# after a failed machine check: the state of each private endpoint connection of the registry,
# whether the private DNS record of the login server holds exactly the private endpoint's
# addresses for it, and the source and next hop type of the build machine's effective route to
# those addresses. No address, name or identifier is printed.
registry_path_state() {
  local login="$1" name registry_id connections endpoint_ids endpoint_id nic_ids nic_id nic
  local endpoint_addresses="" record_addresses build_nic routes rows=""
  name="${login%%.*}"
  registry_id="$(run_bounded az acr show --resource-group "$RG_PLATFORM" --name "$name" \
    --query id --output tsv --only-show-errors 2>/dev/null)" || registry_id=""
  [[ "$registry_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || return 1
  connections="$(run_bounded az network private-endpoint-connection list --id "$registry_id" \
    --output json --only-show-errors 2>/dev/null)" || connections='[]'
  rows+="private endpoint connections"$'\t'"$(jq -r '
    [.[]? | (.properties.privateLinkServiceConnectionState.status // "unknown") | tostring
      | gsub("[^A-Za-z]"; "")] | if length == 0 then "none" else join(" ") end
  ' <<<"$connections" 2>/dev/null || echo unavailable)"$'\n'
  endpoint_ids="$(jq -r '.[]?.properties.privateEndpoint.id // empty' <<<"$connections" \
    2>/dev/null)" || endpoint_ids=""
  while IFS= read -r endpoint_id; do
    [[ "$endpoint_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || continue
    nic_ids="$(run_bounded az network private-endpoint show --ids "$endpoint_id" \
      --query 'networkInterfaces[].id' --output tsv --only-show-errors 2>/dev/null)" || nic_ids=""
    while IFS= read -r nic_id; do
      [[ "$nic_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || continue
      nic="$(run_bounded az network nic show --ids "$nic_id" --output json \
        --only-show-errors 2>/dev/null)" || continue
      endpoint_addresses+="$(jq -r --arg login "$login" '
        .ipConfigurations[]? | select((.privateLinkConnectionProperties.fqdns // [])
          | index($login)) | .privateIPAddress // empty' <<<"$nic" 2>/dev/null)"$'\n'
    done <<<"$nic_ids"
  done <<<"$endpoint_ids"
  endpoint_addresses="$(awk 'NF' <<<"$endpoint_addresses" | sort -u)"
  record_addresses="$(run_bounded az network private-dns record-set a show \
    --resource-group "$RG_PLATFORM" --zone-name privatelink.azurecr.io --name "$name" \
    --query 'aRecords[].ipv4Address' --output tsv --only-show-errors 2>/dev/null |
    awk 'NF' | sort -u)" || record_addresses=""
  if [ -z "$record_addresses" ]; then
    rows+="private DNS record"$'\t'"missing"$'\n'
  elif [ -z "$endpoint_addresses" ]; then
    rows+="private DNS record"$'\t'"no endpoint address to compare"$'\n'
  elif [ "$record_addresses" = "$endpoint_addresses" ]; then
    rows+="private DNS record"$'\t'"matches the private endpoint"$'\n'
  else
    rows+="private DNS record"$'\t'"differs from the private endpoint"$'\n'
  fi
  build_nic="$(run_bounded az vm show --resource-group "$RG_PLATFORM" --name "$machine" \
    --query 'networkProfile.networkInterfaces[0].id' --output tsv --only-show-errors \
    2>/dev/null)" || build_nic=""
  if [[ "$build_nic" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] && [ -n "$endpoint_addresses" ]; then
    routes="$(run_bounded az network nic show-effective-route-table --ids "$build_nic" \
      --output json --only-show-errors 2>/dev/null)" || routes='{}'
    rows+="build machine route"$'\t'"$(python3 -c '
import ipaddress
import json
import sys

addresses = [ipaddress.ip_address(item) for item in sys.argv[1].split()]
try:
    document = json.loads(sys.stdin.read() or "{}")
except ValueError:
    print("unavailable")
    raise SystemExit(0)
routes = document.get("value", []) if isinstance(document, dict) else document
results = set()
for address in addresses:
    best = None
    for route in routes if isinstance(routes, list) else []:
        if str(route.get("state", "")).lower() != "active":
            continue
        for prefix in route.get("addressPrefix") or []:
            try:
                network = ipaddress.ip_network(prefix, strict=False)
            except ValueError:
                continue
            if address in network and (best is None or network.prefixlen > best[0]):
                best = (network.prefixlen, route)
    if best is None:
        results.add("none")
    else:
        source = "".join(ch for ch in str(best[1].get("source", "")) if ch.isalpha())
        hop = "".join(ch for ch in str(best[1].get("nextHopType", "")) if ch.isalpha())
        results.add((source or "unknown") + " " + (hop or "unknown"))
print(", ".join(sorted(results)) or "unavailable")
' "$endpoint_addresses" <<<"$routes" 2>/dev/null || echo unavailable)"$'\n'
  else
    rows+="build machine route"$'\t'"unavailable"$'\n'
  fi
  printf '%s' "$rows" | awk 'NF' |
    { grep -E $'^(private endpoint connections|private DNS record|build machine route)\t[A-Za-z ,]{1,80}$' || true; } |
    cp_table "Registry path" "State"
}

main() {
  trap cleanup EXIT
  trap 'exit 1' INT TERM
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure registry-check"
  cp_init
  cp_deadline 20
  local outputs login data prefix client state status response guest count public_access
  local access_token tenant
  outputs="$(run_bounded az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs --output json --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read platform outputs."
  login="$(jq -er '.registryLoginServer.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  data="$(jq -er '.registryDataHost.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  prefix="$(jq -er '.privateEndpointPrefix.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  client="$(jq -er '.buildIdentityClientId.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  machine="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" ||
    cp_fail "Required platform outputs are missing."

  # Azure CLI reports a refusal by the registry's firewall only as a warning, followed by a
  # generic authentication error, and the registry answers the anonymous challenge of /v2/
  # even when public network access is disabled. The runner check therefore reads the setting
  # in Azure Resource Manager and exchanges the runner's own Microsoft Entra token at the
  # registry, which its firewall refuses with HTTP 403.
  public_access="$(run_bounded az acr show --resource-group "$RG_PLATFORM" \
    --name "${login%%.*}" --query publicNetworkAccess --output tsv \
    --only-show-errors 2>/dev/null)" || cp_fail "Runner registry refusal could not be verified."
  [ "$public_access" = "Disabled" ] || cp_fail "Registry public network access is not disabled."
  probe_dir="$(mktemp -d)"
  chmod 700 "$probe_dir"
  access_token="$(run_bounded az account get-access-token \
    --resource https://containerregistry.azure.net --query accessToken --output tsv \
    --only-show-errors 2>/dev/null)" && [ -n "$access_token" ] &&
    tenant="$(run_bounded az account show --query tenantId --output tsv \
      --only-show-errors 2>/dev/null)" && [ -n "$tenant" ] ||
    cp_fail "Runner registry refusal could not be verified."
  (umask 077 && printf 'grant_type=access_token&service=%s&tenant=%s&access_token=%s' \
    "$login" "$tenant" "$access_token" >"$probe_dir/request")
  access_token=""
  status="$(run_bounded curl --silent --output /dev/null --write-out '%{http_code}' \
    --max-time 20 --proto '=https' --max-redirs 0 --data "@$probe_dir/request" \
    "https://$login/oauth2/exchange" 2>/dev/null)" || status="000"
  rm -rf -- "$probe_dir"
  probe_dir=""
  case "$status" in
    403) ;;
    2[0-9][0-9]) cp_fail "Runner registry access was not refused." ;;
    *) cp_fail "Runner registry refusal could not be verified." ;;
  esac
  runner_result="refused"
  machine_result="failed"
  state="$(run_bounded az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$machine" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    --output tsv --only-show-errors 2>/dev/null)" || cp_fail "Could not read build machine state."
  case "$state" in
    PowerState/deallocated)
      cleanup_needed=1
      run_bounded az vm start --resource-group "$RG_PLATFORM" --name "$machine" \
        --output none --only-show-errors >/dev/null 2>&1 || cp_fail "Could not start build machine."
      ;;
    PowerState/running) ;;
    *) cp_fail "Build machine state is unavailable." ;;
  esac
  machine_result="running"
  login_result="failed"
  data_result="failed"
  auth_result="failed"
  catalogue_result="failed"
  response="$(run_bounded az vm run-command invoke --resource-group "$RG_PLATFORM" --name "$machine" \
    --command-id RunShellScript --scripts "@$root/scripts/build/registry-check.sh" \
    --parameters "arg1=$login" "arg2=$data" "arg3=$prefix" "arg4=$client" \
    --output json --only-show-errors 2>/dev/null)" || cp_fail "Build machine check failed."
  # The guest prints one fixed line per passed check, in order, and stops at the first failure,
  # so the lines that arrived show how far the path works.
  guest="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message |
    strings | capture("^(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n*\\[stderr\\]") | .out
  ' <<<"$response" 2>/dev/null)" || guest=""
  ! grep -qx 'resolve-login-server private' <<<"$guest" || login_result="private"
  ! grep -qx 'resolve-data-endpoint private' <<<"$guest" || data_result="private"
  ! grep -qx 'authenticate ok' <<<"$guest" || auth_result="ok"
  count="$(sed -n 's/^catalogue \([0-9]\{1,9\}\) repositories$/\1/p' <<<"$guest" | head -n 1)"
  [ -z "$count" ] || catalogue_result="$count repositories"
  if [ "$login_result" != private ] || [ "$data_result" != private ] ||
    [ "$auth_result" != ok ] || [ -z "$count" ]; then
    registry_path_state "$login" || echo "Registry path state: unavailable"
    cp_fail "Build machine checks did not all pass."
  fi
}

main "$@"
