#!/usr/bin/env bash
# Usage: ./deploy.sh registry-check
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

main() {
  trap cleanup EXIT
  trap 'exit 1' INT TERM
  [ "$#" -eq 0 ] || cp_fail "Usage: ./deploy.sh registry-check"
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
  cp_build_machine_lease "$RG_PLATFORM" "$machine" || return $?
  if cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$machine" registry-check; then
    :
  else
    status=$?
    case "$status" in 4|75) return "$status" ;; esac
    cp_fail "An existing build machine Run Command did not finish."
  fi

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
  response="$(cp_vm_run_command "$RG_PLATFORM" "$machine" registry-check \
    "@$root/scripts/build/registry-check.sh" \
    --parameters "arg1=$login" "arg2=$data" "arg3=$prefix" "arg4=$client")" ||
    cp_fail "Build machine check failed."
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
    [ "$auth_result" != ok ] || [ -z "$count" ] ||
    grep -qvE '^(resolve-login-server private|resolve-data-endpoint private|authenticate ok|catalogue [0-9]{1,9} repositories)$' <<<"$guest"; then
    cp_registry_path_state "$login" "$machine" || echo "Registry path state: unavailable"
    cp_fail "Build machine checks did not all pass."
  fi
}

main "$@"
