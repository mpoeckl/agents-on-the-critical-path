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

cleanup() {
  local status=$?
  trap - EXIT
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
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure registry-check"
  cp_init
  cp_deadline 20
  local outputs login data prefix client state runner status response guest count public_access
  local cli_refusal
  outputs="$(run_bounded az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs --output json --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read platform outputs."
  login="$(jq -er '.registryLoginServer.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  data="$(jq -er '.registryDataHost.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  prefix="$(jq -er '.privateEndpointPrefix.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  client="$(jq -er '.buildIdentityClientId.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" &&
  machine="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs" 2>/dev/null)" ||
    cp_fail "Required platform outputs are missing."

  if runner="$(run_bounded az acr repository list --name "${login%%.*}" \
    --output json --only-show-errors 2>&1)"; then
    cp_fail "Runner registry access was not refused."
  else
    status=$?
    cli_refusal="Looks like you don't have access to registry '$login'. To see configured firewall rules, run 'az acr show --query networkRuleSet --name ${login%%.*}'. To see if public network access is enabled, run 'az acr show --query publicNetworkAccess'.Please refer to https://aka.ms/acr/errors#connectivity_forbidden_error for more information."
    if (( status == 124 )); then
      cp_fail "Runner registry refusal could not be verified."
    elif grep -Eiq \
      'RegistryPublicNetworkAccessDenied|client with IP.{0,8}[0-9a-f:.]+.{0,8} is not allowed access' <<<"$runner"; then
      :
    elif [[ "$runner" == *"$cli_refusal"* ]]; then
      public_access="$(run_bounded az acr show --resource-group "$RG_PLATFORM" \
        --name "${login%%.*}" --query publicNetworkAccess --output tsv \
        --only-show-errors 2>/dev/null)" || cp_fail "Runner registry refusal could not be verified."
      [ "$public_access" = "Disabled" ] || cp_fail "Runner registry refusal could not be verified."
    else
      cp_fail "Runner registry refusal could not be verified."
    fi
  fi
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
  guest="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message |
    strings | capture("^(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>resolve-login-server private\\nresolve-data-endpoint private\\nauthenticate ok\\ncatalogue [0-9]+ repositories)\\n\\n?\\[stderr\\]\\n$") | .out
  ' <<<"$response" 2>/dev/null)" || cp_fail "Build machine check returned invalid output."
  if [[ ! "$guest" =~ ^$'resolve-login-server private\nresolve-data-endpoint private\nauthenticate ok\ncatalogue '([0-9]+)$' repositories' ]]; then
    cp_fail "Build machine checks did not all pass."
  fi
  count="${BASH_REMATCH[1]}"
  login_result="private"
  data_result="private"
  auth_result="ok"
  catalogue_result="$count repositories"
}

main "$@"
