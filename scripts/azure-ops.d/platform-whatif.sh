#!/usr/bin/env bash
# Usage: ./deploy.sh platform-whatif [fidelity]
# Shows the proposed changes to the platform layer
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_platform.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATH="$root/.tools/bin:$PATH"
export PATH

parameters_file=""
result_file=""
error_file=""
result_name=""

cleanup() {
  local status=$?
  trap - EXIT
  if [ -n "$result_name" ]; then
    az stack-whatif group delete --name "$result_name" --resource-group "$RG_PLATFORM" \
      --yes --only-show-errors >/dev/null 2>&1 || true
  fi
  [ -z "$parameters_file" ] || rm -f -- "$parameters_file"
  [ -z "$result_file" ] || rm -f -- "$result_file"
  [ -z "$error_file" ] || rm -f -- "$error_file"
  exit "$status"
}

build_parameters() {
  local generation="$1" destination="$2" parameter_file="$3"
  local bicep_bin="${CP_BICEP_BIN:-bicep}"
  if ! AZURE_LOCATION="$CP_LOCATION" CP_GENERATION="$generation" \
    "$bicep_bin" build-params "$parameter_file" --stdout 2>/dev/null |
    jq -er '.parametersJson | select(type == "string" and length > 0)' \
      >"$destination" 2>/dev/null; then
    cp_fail "Could not compile platform parameters."
  fi
}

main() {
  [ "$#" -le 1 ] || cp_fail "Usage: ./deploy.sh platform-whatif [fidelity]"
  local parameter_file="$root/infra/platform/test.bicepparam"
  if [ "$#" -eq 1 ]; then
    [ "$1" = "fidelity" ] || cp_fail "Usage: ./deploy.sh platform-whatif [fidelity]"
    parameter_file="$root/infra/platform/fidelity.bicepparam"
  fi
  cp_init
  local generation group_id stack_id rows error_code
  local -a excluded_actions
  generation="$(cp_generation cp-platform "$RG_PLATFORM")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || cp_fail "The platform generation is invalid."
  group_id="$(az group show --name "$RG_PLATFORM" --query id -o tsv --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read the platform resource group."
  [[ "$group_id" =~ ^/subscriptions/[^/]+/resourceGroups/[^/]+$ ]] ||
    cp_fail "The platform resource group ID is invalid."
  stack_id="$group_id/providers/Microsoft.Resources/deploymentStacks/cp-platform"
  parameters_file="$(mktemp)"
  trap cleanup EXIT
  result_file="$(mktemp)"
  error_file="$(mktemp)"
  build_parameters "$generation" "$parameters_file" "$parameter_file"
  excluded_actions=("${PLATFORM_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}")
  result_name="cp-platform-whatif-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
  if ! az stack-whatif group create --name "$result_name" --resource-group "$RG_PLATFORM" \
    --stack-id "$stack_id" --template-file "$root/infra/platform/main.bicep" \
    --parameters "@$parameters_file" --action-on-unmanage "$PLATFORM_ACTION_ON_UNMANAGE" \
    --deny-settings-mode "$PLATFORM_DENY_SETTINGS_MODE" \
    --deny-settings-excluded-actions "${excluded_actions[*]}" \
    --retention-interval P1D --no-pretty-print --only-show-errors -o json \
    >"$result_file" 2>"$error_file"; then
    error_code="$(jq -r '.error.code // .code // empty' "$error_file" 2>/dev/null || true)"
    if [[ ! "$error_code" =~ ^[A-Za-z][A-Za-z0-9._-]*$ ]]; then
      error_code="$(sed -nE 's/.*ERROR: \(([A-Za-z][A-Za-z0-9._-]*)\).*/\1/p' \
        "$error_file" | head -n 1)"
    fi
    [[ "$error_code" =~ ^[A-Za-z][A-Za-z0-9._-]*$ ]] || error_code="WhatIfFailed"
    cp_fail "$error_code"
  fi
  error_code="$(jq -er '
    .properties.error.code
    | select(type == "string" and test("^[A-Za-z][A-Za-z0-9._-]*$"))
  ' "$result_file" 2>/dev/null || true)"
  [ -z "$error_code" ] || cp_fail "$error_code"
  rows="$(jq -r '
    .properties.changes as $changes
    | if ($changes | type) != "object" then error("unknown result")
      elif ($changes.resourceChanges | type) != "array" then error("unknown result")
      elif $changes.denySettingsChange != null
        and (($changes.denySettingsChange | type) != "object"
          or ($changes.denySettingsChange.delta | type) != "array")
        then error("unknown result")
      else
        ($changes.resourceChanges | map(
          . as $resource
          | if type != "object"
            or (($resource.id | type) != "string" and ($resource.symbolicName | type) != "string")
            or ($resource.changeType | type) != "string"
            or (["create", "modify", "noChange", "delete", "detach", "unsupported"]
              | index($resource.changeType)) == null
          then error("unknown result")
          else
            (if ($resource.id | type) == "string" and ($resource.id | length) > 0
             then ($resource.id | split("/") | map(select(length > 0)) | last)
             else $resource.symbolicName
             end) as $name
            | (if ($resource.type | type) == "string" and ($resource.type | length) > 0
               then $resource.type
               elif ($resource.id | type) == "string" and ($resource.id | length) > 0
               then ($resource.id | split("/") as $parts
                 | [range(0; ($parts | length)) as $i
                    | select($parts[$i] | ascii_downcase == "providers") | $i] as $providers
                 | if ($providers | length) == 0 then "unresolved"
                   else
                     ($providers[-1] + 1) as $provider
                     | [$parts[$provider],
                        range($provider + 1; ($parts | length); 2) as $i | $parts[$i]]
                     | join("/")
                   end)
               else "unresolved"
               end) as $type
            | if ($name | type) != "string" or ($name | length) == 0 then error("unknown result")
              else
                (if ($name | test("[\\[\\]$]")) then "unresolved" else $name end) as $displayName
                | "\($displayName)\t\($type)\t\($resource.changeType[0:1] | ascii_upcase)\($resource.changeType[1:])"
              end
          end
        )) as $resourceRows
        | if $changes.denySettingsChange == null
          or ($changes.denySettingsChange.delta | length) == 0 then $resourceRows
          else $resourceRows + ["cp-platform deny settings\tMicrosoft.Resources/deploymentStacks\tModify"]
          end
        | .[]
      end
  ' "$result_file" 2>/dev/null)" || cp_fail "The platform stack what-if result has an unknown shape."
  printf '%s\n' "$rows" | cp_table "Resource" "Resource type" "Change"
  if jq -e '
    any(.properties.changes.resourceChanges[]?; .changeType == "unsupported")
  ' "$result_file" >/dev/null 2>&1; then
    echo "Rows marked Unsupported are role assignments whose names depend on values known only at deployment time."
  fi
}

main "$@" 2>&1 | cp_sanitise
