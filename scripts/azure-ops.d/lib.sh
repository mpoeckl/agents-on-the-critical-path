#!/usr/bin/env bash
# shellcheck shell=bash
# Variables set here are consumed by the command files that source this library.
# shellcheck disable=SC2034
case "${BASH_SOURCE[0]}" in
  */*) source "${BASH_SOURCE[0]%/*}/_providers.sh" ;;
  *) source "./_providers.sh" ;;
esac

cp_command_start() {
  local command="${1:-command}" resume="${2:-}"
  cp_interrupt_init || return $?
  CP_SIGN_IN_AT="$(date +%s)"
  export CP_SIGN_IN_AT
  CP_COMMAND_RESULT_COMMAND="${command//[^A-Za-z0-9_.-]/}"
  [ -n "$CP_COMMAND_RESULT_COMMAND" ] || CP_COMMAND_RESULT_COMMAND="command"
  CP_COMMAND_RESULT_RESUME="${resume//$'\n'/ }"
  CP_COMMAND_RESULT_RESUME="${CP_COMMAND_RESULT_RESUME//\\/\\\\}"
  CP_COMMAND_RESULT_RESUME="${CP_COMMAND_RESULT_RESUME//\"/\\\"}"
  CP_COMMAND_RESULT_OWNER="$BASHPID"
  CP_COMMAND_RESULT_EMITTED=false
  trap 'cp_command_finish "$?"' EXIT
  trap 'cp_command_interrupted' INT TERM
  CP_COMMAND_STOP_GRACE="$(cp_command_stop_grace "$command")" || return $?
  if [ "${CP_WAIT_INTERVAL+x}" = x ]; then
    [[ "$CP_WAIT_INTERVAL" =~ ^[0-9]+$ ]] || {
      echo "Invalid CP_WAIT_INTERVAL." >&2
      return 2
    }
    CP_WAIT_INTERVAL="${CP_WAIT_INTERVAL#"${CP_WAIT_INTERVAL%%[!0]*}"}"
    CP_WAIT_INTERVAL="${CP_WAIT_INTERVAL:-0}"
    export CP_WAIT_INTERVAL
  fi
  cp_max_init || return $?
}

cp_command_usage() {
  awk '
    /^# Usage: / {
      sub(/^# Usage: /, "")
      usage = $0
      if (getline > 0) {
        sub(/^# /, "")
        purpose = $0
      }
      print usage
      print purpose
      exit
    }
  ' "$1"
}

cp_command_stop_grace() {
  local command="${1:-}" grace="${CP_STOP_GRACE_SECONDS:-}"
  if [ -z "$grace" ]; then
    case "$command" in
      tier-a-run) grace=150 ;;
      *) grace=2 ;;
    esac
  fi
  [[ "$grace" =~ ^[0-9]{1,6}$ ]] || {
    echo "Invalid CP_STOP_GRACE_SECONDS." >&2
    return 2
  }
  printf '%s\n' "$((10#$grace))"
}

cp_command_finish() {
  local exit_code="${1:-1}" status
  [ "${CP_COMMAND_RESULT_OWNER:-}" = "$BASHPID" ] || return 0
  [ "${CP_COMMAND_RESULT_EMITTED:-false}" = false ] || return 0
  CP_COMMAND_RESULT_EMITTED=true
  if (( exit_code != 0 && exit_code != 2 && exit_code != 3 )) &&
    [[ "${CP_MAX_END_EPOCH:-}" =~ ^[0-9]+$ ]] &&
    (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
    exit_code=75
  fi
  case "$exit_code" in
    0) status=ok ;;
    2) status=usage ;;
    3) status=preflight ;;
    4) status=stalled ;;
    75) status=incomplete ;;
    *) status=failed ;;
  esac
  printf 'RESULT command=%s status=%s exit=%s' \
    "${CP_COMMAND_RESULT_COMMAND:-command}" "$status" "$exit_code"
  if [ "$exit_code" -eq 75 ]; then
    printf ' resume="%s"' "${CP_COMMAND_RESULT_RESUME:-}"
  fi
  printf '\n'
  cp_interrupt_cleanup
  exit "$exit_code"
}

cp_interrupt_init() {
  if [ -z "${CP_INTERRUPT_FILE:-}" ]; then
    CP_INTERRUPT_DIR="$(mktemp -d)" || return 1
    CP_INTERRUPT_OWNER="$BASHPID"
    CP_INTERRUPT_FILE="$CP_INTERRUPT_DIR/interrupted"
    export CP_INTERRUPT_FILE
  fi
}

cp_interrupt_cleanup() {
  if [ "${CP_INTERRUPT_OWNER:-}" = "$BASHPID" ]; then
    rm -rf -- "$CP_INTERRUPT_DIR"
  fi
}

cp_interrupt_request() {
  [ -z "${CP_INTERRUPT_FILE:-}" ] || : >"$CP_INTERRUPT_FILE"
}

cp_interrupted() {
  [ -n "${CP_INTERRUPT_FILE:-}" ] && [ -f "$CP_INTERRUPT_FILE" ]
}

cp_command_interrupted() {
  trap - INT TERM
  cp_interrupt_request
  if [ -n "${CP_COMMAND_CHILD_PID:-}" ]; then
    local child="$CP_COMMAND_CHILD_PID" watchdog
    if [ "${CP_COMMAND_CHILD_GROUP:-false}" = true ]; then
      if [ "${CP_COMMAND_RESULT_COMMAND:-}" = tier-a-run ]; then
        kill -TERM "$child" 2>/dev/null || true
      else
        kill -TERM -- "-$child" 2>/dev/null || kill -TERM "$child" 2>/dev/null || true
      fi
      (sleep "${CP_COMMAND_STOP_GRACE:-2}"; kill -KILL -- "-$child" 2>/dev/null || true) >/dev/null 2>&1 &
    else
      if [ "${CP_COMMAND_RESULT_COMMAND:-}" != tier-a-run ] &&
        command -v pkill >/dev/null 2>&1; then
        pkill -TERM -P "$child" 2>/dev/null || true
      fi
      kill -TERM "$child" 2>/dev/null || true
      (
        sleep "${CP_COMMAND_STOP_GRACE:-2}"
        if command -v pkill >/dev/null 2>&1; then
          pkill -KILL -P "$child" 2>/dev/null || true
        fi
        kill -KILL "$child" 2>/dev/null || true
      ) >/dev/null 2>&1 &
    fi
    watchdog=$!
    wait "$child" 2>/dev/null || true
    if [ "${CP_COMMAND_CHILD_GROUP:-false}" = true ]; then
      while kill -0 -- "-$child" 2>/dev/null && kill -0 "$watchdog" 2>/dev/null; do
        sleep 0.1
      done
    fi
    kill "$watchdog" 2>/dev/null || true
    wait "$watchdog" 2>/dev/null || true
  fi
  exit 75
}

cp_validate_mirror_credentials() {
  if [[ -v CP_DOCKERHUB_USERNAME || -v CP_DOCKERHUB_TOKEN ]] &&
    [[ -z "${CP_DOCKERHUB_USERNAME:-}" || -z "${CP_DOCKERHUB_TOKEN:-}" ]]; then
    echo "Set both Docker Hub environment variables to non-empty values, or unset both." >&2
    return 1
  fi
}

cp_capture_output() {
  local error_file status=0
  error_file="$(mktemp)" || return 1
  "$@" 2>"$error_file" || status=$?
  if [ "$status" -ne 0 ]; then
    cat "$error_file"
  elif [ -s "$error_file" ]; then
    cat "$error_file" >&2
  fi
  rm -f "$error_file"
  return "$status"
}

cp_deployment_tool_preflight() {
  local tool version arguments
  for tool in "${CP_BICEP_BIN:-bicep}" python3 openssl timeout; do
    command -v "$tool" >/dev/null 2>&1 || {
      printf 'Required deployment tool is missing: %s.\n' "$tool" >&2
      return 1
    }
    arguments=--version
    [ "$tool" != openssl ] || arguments=version
    version="$("$tool" "$arguments" 2>&1)" || {
      printf 'Could not read the %s version.\n' "$tool" >&2
      return 1
    }
    [ -n "$version" ] || {
      printf 'Could not read the %s version.\n' "$tool" >&2
      return 1
    }
  done
  command -v az >/dev/null 2>&1 || {
    echo "Required deployment tool is missing: az." >&2
    return 1
  }
  version="$(cp_capture_output az version --output json --only-show-errors)" || {
    echo "Could not read the Azure CLI version." >&2
    return 1
  }
  jq -e '."azure-cli" | strings | test("^[0-9]+\\.[0-9]+\\.[0-9]+")' \
    <<<"$version" >/dev/null || {
    echo "Could not read the Azure CLI version." >&2
    return 1
  }
  az stack group --help >/dev/null 2>&1 || {
    echo "The Azure CLI does not provide deployment stack commands." >&2
    return 1
  }
}

cp_deployment_provider_preflight() {
  local layer="$1" providers namespace state missing="" inventory optional
  providers="$(cp_provider_names required "$layer")" || {
    echo "Could not read the required resource providers." >&2
    return 1
  }
  optional="$(cp_provider_names optional "$layer")" || return 1
  inventory="$(cp_capture_output az provider list --output json --only-show-errors)" || {
    echo "Could not read resource provider registration states." >&2
    return 1
  }
  jq -e 'type == "array" and all(.[]; (.namespace | type) == "string" and
    (.registrationState | type) == "string")' <<<"$inventory" >/dev/null || {
    echo "Could not read resource provider registration states." >&2
    return 1
  }
  while IFS= read -r namespace; do
    [ -n "$namespace" ] || continue
    state="$(jq -r --arg namespace "$namespace" \
      '[.[] | select((.namespace | ascii_downcase) == ($namespace | ascii_downcase))][0].registrationState // ""' \
      <<<"$inventory")"
    [ "${state,,}" = registered ] || missing+="$namespace"$'\n'
  done <<<"$providers"
  while IFS= read -r namespace; do
    [ -n "$namespace" ] || continue
    state="$(jq -r --arg namespace "$namespace" \
      '[.[] | select((.namespace | ascii_downcase) == ($namespace | ascii_downcase))][0].registrationState // ""' \
      <<<"$inventory")"
    [ "${state,,}" = registered ] || cp_optional_provider_message "$namespace"
  done <<<"$optional"
  if [ -n "$missing" ]; then
    printf 'Required resource providers are not registered:\n%s' "$missing" >&2
    return 1
  fi
}

cp_provider_show_preflight() {
  local layer="$1" provider state missing=0
  while IFS= read -r provider; do
    [ -n "$provider" ] || continue
    state="$(az provider show --namespace "$provider" --query registrationState -o tsv \
      --only-show-errors 2>/dev/null)" || state=""
    if [ "${state,,}" != registered ]; then
      printf 'Resource provider %s must be registered.\n' "$provider"
      missing=1
    fi
  done < <(cp_provider_names required "$layer")
  while IFS= read -r provider; do
    [ -n "$provider" ] || continue
    state="$(az provider show --namespace "$provider" --query registrationState -o tsv \
      --only-show-errors 2>/dev/null)" || state=""
    [ "${state,,}" = registered ] || cp_optional_provider_message "$provider"
  done < <(cp_provider_names optional "$layer")
  [ "$missing" -eq 0 ]
}

cp_stack_permission_visible() {
  local group_id="$1" response error_file status
  error_file="$(mktemp)" || return 2
  if response="$(az rest --method get \
    --url "https://management.azure.com${group_id}/providers/Microsoft.Authorization/permissions?api-version=2022-04-01" \
    --output json --only-show-errors 2>"$error_file")"; then
    rm -f "$error_file"
  else
    status=$?
    if [ -s "$error_file" ]; then
      cat "$error_file" >&2
    else
      echo "ERROR: (PermissionsReadFailed) Could not read effective deployment permissions." >&2
    fi
    rm -f "$error_file"
    return "$status"
  fi
  python3 -c '
import fnmatch
import json
import sys

try:
    permissions = json.load(sys.stdin)["value"]
    if not isinstance(permissions, list):
        raise ValueError()
    action = "microsoft.resources/deploymentstacks/managedenysetting/action"
    allowed = False
    count = 0
    for permission in permissions:
        actions, excluded = permission["actions"], permission.get("notActions", [])
        if not isinstance(actions, list) or not isinstance(excluded, list):
            raise ValueError()
        if not all(isinstance(item, str) for item in actions + excluded):
            raise ValueError()
        count += len(actions)
        matches = lambda patterns: any(fnmatch.fnmatchcase(action, item.lower()) for item in patterns)
        allowed |= matches(actions) and not matches(excluded)
    print(f"permissions:{count}")
    sys.exit(0 if allowed else 1)
except (KeyError, TypeError, ValueError):
    print("ERROR: (InvalidPermissions) Could not read effective deployment permissions.", file=sys.stderr)
    sys.exit(2)
' <<<"$response"
}

cp_subscription_purge_preflight() {
  local subscription principal account user_type account_name assignments
  local -a assignment_args=()
  subscription="/subscriptions/${AZURE_SUBSCRIPTION_ID}"
  account="$(az account show -o json --only-show-errors 2>/dev/null)" || {
    echo "Could not identify the signed-in Azure principal; refusing to purge." >&2
    return 2
  }
  user_type="$(jq -er '.user.type | select(. == "user" or . == "servicePrincipal")' \
    <<<"$account")" || {
    echo "Could not identify the signed-in Azure principal; refusing to purge." >&2
    return 2
  }
  if [ -n "${CP_DEPLOYER_OBJECT_ID:-}" ]; then
    principal="$CP_DEPLOYER_OBJECT_ID"
  else
    case "$user_type" in
      user)
        principal="$(az ad signed-in-user show --query id -o tsv --only-show-errors 2>/dev/null)" || {
          echo "Could not read the signed-in user object ID; refusing to purge." >&2
          return 2
        }
        ;;
      servicePrincipal)
        account_name="$(jq -er '.user.name | select(type == "string" and length > 0)' \
          <<<"$account")" || {
          echo "Could not read the signed-in service principal ID; refusing to purge." >&2
          return 2
        }
        principal="$(az ad sp show --id "$account_name" --query id -o tsv \
          --only-show-errors 2>/dev/null)" || {
          echo "Could not read the signed-in service principal object ID; refusing to purge." >&2
          return 2
        }
        ;;
    esac
  fi
  [[ "$principal" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] || {
    echo "The signed-in Azure principal object ID is invalid; refusing to purge." >&2
    return 2
  }
  assignment_args=(role assignment list --assignee-object-id "$principal" \
    --fill-principal-name false --include-inherited --scope "$subscription")
  if [ "$user_type" = user ]; then assignment_args+=(--include-groups); fi
  assignment_args+=(--subscription "$AZURE_SUBSCRIPTION_ID" --output json --only-show-errors)
  assignments="$(az "${assignment_args[@]}" 2>/dev/null)" || {
    echo "Could not read inherited subscription role assignments; refusing to purge." >&2
    return 2
  }
  jq -e 'type == "array" and all(.[];
    type == "object" and (.scope | type == "string") and
    (.roleDefinitionName | type == "string") and
    ((.condition // "") | type == "string"))' <<<"$assignments" >/dev/null || {
    echo "The inherited subscription role assignment inventory is malformed; refusing to purge." >&2
    return 2
  }
  if jq -e --arg scope "${subscription,,}" '
    any(.[];
      ((.condition // "") == "") and
      ((.roleDefinitionName == "Owner" or .roleDefinitionName == "Contributor")) and
      (((.scope | ascii_downcase) == $scope) or
       ((.scope | ascii_downcase) == "/") or
       ((.scope | ascii_downcase) | startswith("/providers/microsoft.management/managementgroups/")))
    )
  ' <<<"$assignments" >/dev/null; then
    return 0
  fi
  if ! jq -e --arg role "Critical Path Soft-Deleted Resource Purger" \
    --arg scope "${subscription,,}" '
      any(.[];
        .roleDefinitionName == $role and
        ((.scope | ascii_downcase) == $scope) and
        ((.condition // "") == "")
      )
    ' <<<"$assignments" >/dev/null; then
    echo "Missing purge permission. Assign Critical Path Soft-Deleted Resource Purger, subscription Contributor, or inherited Owner." >&2
    return 1
  fi
  local definition
  definition="$(az role definition list --name "Critical Path Soft-Deleted Resource Purger" \
    --scope "$subscription" --subscription "$AZURE_SUBSCRIPTION_ID" --output json \
    --only-show-errors 2>/dev/null)" || {
    echo "Could not verify the subscription purge role definition; refusing to purge." >&2
    return 2
  }
  jq -e --arg name "Critical Path Soft-Deleted Resource Purger" \
    --arg scope "${subscription,,}" '
      [.[] | select((.roleName // .Name) == $name)] as $matches
      | ($matches | length) == 1 and
        ($matches[0] | (.isCustom == true or .IsCustom == true or .roleType == "CustomRole")) and
        ($matches[0] | ((.assignableScopes // .AssignableScopes) | map(ascii_downcase)) == [$scope]) and
        ($matches[0] | ((.permissions[0].actions // .Actions // []) | map(ascii_downcase) | sort) == [
          "microsoft.apimanagement/locations/deletedservices/delete",
          "microsoft.cognitiveservices/locations/resourcegroups/deletedaccounts/delete",
          "microsoft.keyvault/locations/deletedvaults/purge/action"
        ]) and
        ($matches[0] | ((.permissions[0].notActions // .NotActions // []) | length) == 0)
    ' <<<"$definition" >/dev/null || {
      echo "The subscription purge role definition is missing or does not grant the required purge actions; refusing to purge." >&2
      return 2
    }
  return 0
}

cp_deployment_name_available() {
  local subscription="$1" type="$2" name="$3" namespace api action body response field error_file
  case "${type,,}" in
    microsoft.keyvault/vaults) type=Microsoft.KeyVault/vaults; namespace=Microsoft.KeyVault; api=2024-11-01 ;;
    microsoft.containerregistry/registries) type=Microsoft.ContainerRegistry/registries; namespace=Microsoft.ContainerRegistry; api=2023-07-01 ;;
    microsoft.storage/storageaccounts) type=Microsoft.Storage/storageAccounts; namespace=Microsoft.Storage; api=2023-05-01 ;;
    microsoft.apimanagement/service) type=Microsoft.ApiManagement/service; namespace=Microsoft.ApiManagement; api=2024-05-01 ;;
    microsoft.cognitiveservices/accounts) type=Microsoft.CognitiveServices/accounts; namespace=Microsoft.CognitiveServices; api=2024-10-01 ;;
    *) return 1 ;;
  esac
  action=checkNameAvailability
  field=nameAvailable
  if [ "$namespace" = Microsoft.CognitiveServices ]; then
    action=checkDomainAvailability
    field=isSubdomainAvailable
    body="$(jq -cn --arg name "$name" --arg type "$type" '{subdomainName:$name,type:$type}')"
  else
    body="$(jq -cn --arg name "$name" --arg type "$type" '{name:$name,type:$type}')"
  fi
  error_file="$(mktemp)" || return 1
  if response="$(az rest --method post \
    --url "https://management.azure.com/subscriptions/$subscription/providers/$namespace/$action?api-version=$api" \
    --body "$body" --output json --only-show-errors 2>"$error_file")"; then
    rm -f "$error_file"
  else
    response="$(cat "$error_file")"
    rm -f "$error_file"
    # Reader at the subscription scope does not include every availability action, for example
    # Microsoft.CognitiveServices/checkDomainAvailability/action. A refused check leaves the
    # name unverified instead of stopping the deployment; a name in use still fails it.
    if grep -Eq 'AuthorizationFailed|(^|[^[:alnum:]])Forbidden([^[:alnum:]]|$)' <<<"$response"; then
      printf 'Availability of %s was not verified: the signed-in identity may not call %s/%s at the subscription scope.\n' \
        "$name" "$namespace" "$action" >&2
      return 0
    fi
    printf 'Could not check availability of %s: %s\n' "$name" \
      "$(cp_wait_error_message "$response")" >&2
    return 1
  fi
  if jq -e --arg field "$field" '.[$field] == true' <<<"$response" >/dev/null; then
    return 0
  fi
  if jq -e --arg field "$field" '.[$field] == false' <<<"$response" >/dev/null; then
    printf 'Computed name %s is unavailable: %s\n' "$name" \
      "$(jq -r '[.reason, .message] | map(select(type == "string" and length > 0)) | join(": ")' <<<"$response" | cp_mask_text)" >&2
  else
    printf 'Could not read availability of %s.\n' "$name" >&2
  fi
  return 1
}

cp_preflight_error_message() {
  printf '%s\n' "$1" | awk '
    /^[[:space:]]*ERROR([[:space:]:]|$)/ { print; found = 1; exit }
    !first && /[^[:space:]]/ { first = $0 }
    END { if (!found && first) print first }
  ' | cp_mask_text | tr '\t' ' '
}

cp_deployment_soft_delete_preflight() {
  local resource_group="$1" template="$2" parameters="$3" location="$4" stack="$5" deny_mode="$6"
  shift 6
  local changes name type result candidates subscription check_deleted state group_id preview error status=0
  local managed='[]'
  local -a excluded=("$@")
  state="$(cp_stack_state "$stack" "$resource_group")" || return 1
  if [ "$state" = not-found ]; then
    changes="$(cp_capture_output az deployment group what-if --resource-group "$resource_group" \
      --name cp-read-only-preflight --template-file "$template" \
      --parameters "@$parameters" --result-format ResourceIdOnly \
      --no-pretty-print --output json --only-show-errors)" || status=$?
  else
    group_id="$(cp_capture_output az group show --name "$resource_group" --query id -o tsv \
      --only-show-errors)" || {
      echo "Could not read the resource group for the soft-delete preflight." >&2
      return 1
    }
    [[ "$group_id" =~ ^/subscriptions/[^/]+/resourceGroups/[^/]+$ ]] || {
      echo "Could not read the resource group for the soft-delete preflight." >&2
      return 1
    }
    preview="cp-preflight-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n')"
    local -a args=(stack-whatif group create --name "$preview" --resource-group "$resource_group"
      --stack-id "$group_id/providers/Microsoft.Resources/deploymentStacks/$stack"
      --template-file "$template" --parameters "@$parameters" --action-on-unmanage deleteAll
      --deny-settings-mode "$deny_mode")
    [ "${#excluded[@]}" -eq 0 ] || args+=(--deny-settings-excluded-actions "${excluded[*]}")
    changes="$(cp_capture_output az "${args[@]}" --retention-interval P1D \
      --no-pretty-print --output json --only-show-errors)" || status=$?
    az stack-whatif group delete --name "$preview" --resource-group "$resource_group" \
      --yes --only-show-errors >/dev/null 2>&1 || true
    if [ "$status" -eq 0 ]; then
      error="$(jq -r '
        .properties.error // empty |
        [.code, .message] | map(select(type == "string" and length > 0)) | join(": ")
      ' <<<"$changes" 2>/dev/null || true)"
      if [ -n "$error" ]; then
        printf 'Could not calculate deployment resource names for the soft-delete preflight.\n%s\n' \
          "$(cp_preflight_error_message "$error")" >&2
        return 1
      fi
      changes="$(jq -ce '
        if .properties.error != null or (.properties.changes.resourceChanges | type) != "array"
        then error("unknown result")
        else [.properties.changes.resourceChanges[] | . as $resource |
          if type != "object" or (.changeType | type) != "string"
            or (["create", "modify", "noChange", "delete", "detach", "unsupported"]
              | index($resource.changeType)) == null
            or (.changeType == "create" and
              ((.id | type) != "string" or
                (.id | test("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/[^/]+/[^/]+/[^/]+"; "i") | not)))
            or (.changeType == "unsupported" and
              ((.type // .id // "") as $target |
                ($target | type) != "string" or
                ($target | test("Microsoft\\.[^/]+/[^/]+"; "i") | not) or
                ($target | test("Microsoft\\.(KeyVault/vaults|CognitiveServices/accounts|ApiManagement/service|ContainerRegistry/registries|Storage/storageAccounts)(/|$)"; "i"))))
            or (.changeType == "create" and
              (.id | test("Microsoft\\.(KeyVault/vaults|CognitiveServices/accounts|ApiManagement/service|ContainerRegistry/registries|Storage/storageAccounts)/[^/]*[\\[\\]$]"; "i")))
          then error("unknown result")
          else {changeType: (if .changeType == "create" then "Create" else .changeType end),
                resourceId: .id} end] | {changes: .} end
      ' <<<"$changes" 2>/dev/null)" || {
        echo "Could not read computed resource names from the deployment preflight." >&2
        return 1
      }
      managed="$(cp_capture_output az stack group show --name "$stack" \
        --resource-group "$resource_group" --query 'resources[].id' -o json \
        --only-show-errors)" || {
        echo "Could not read managed resource names for the soft-delete preflight." >&2
        return 1
      }
      jq -se 'length == 1 and (.[0] | type == "array" and all(.[]; type == "string"))' \
        <<<"$managed" >/dev/null || {
        echo "Could not read managed resource names for the soft-delete preflight." >&2
        return 1
      }
    fi
  fi
  if [ "$status" -ne 0 ]; then
    printf 'Could not calculate deployment resource names for the soft-delete preflight.\n%s\n' \
      "$(cp_preflight_error_message "$changes")" >&2
    return 1
  fi
  jq -se 'length == 1 and (.[0] | type == "object" and (.changes | type) == "array")' \
    <<<"$changes" >/dev/null || {
    echo "Could not read computed resource names from the deployment preflight." >&2
    return 1
  }
  candidates="$(jq -r --argjson managed "$managed" '
    [.changes[] | select(.changeType == "Create")
    | (.resourceId // "") as $id
    | select(($id | ascii_downcase) as $lower |
        all($managed[]; ascii_downcase != $lower))
    | select($id | test("^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\\.(KeyVault/vaults|CognitiveServices/accounts|ApiManagement/service|ContainerRegistry/registries|Storage/storageAccounts)/[^/]+$"; "i"))
    | ($id | capture("^/subscriptions/(?<subscription>[^/]+)/resourceGroups/[^/]+/providers/(?<type>Microsoft\\.[^/]+/[^/]+)/(?<name>[^/]+)$"; "i"))
    | [.subscription, .type, .name] | @tsv] | .[]
  ' <<<"$changes")" || {
    echo "Could not read computed resource names from the deployment preflight." >&2
    return 1
  }
  while IFS=$'\t' read -r subscription type name; do
    [ -n "$name" ] || continue
    check_deleted=true
    case "${type,,}" in
      microsoft.keyvault/vaults)
        result="$(az keyvault show-deleted --name "$name" --location "$location" \
          --output json --only-show-errors 2>&1)" && {
          printf 'Computed Key Vault name %s is soft-deleted and blocks deployment.\n' "$name" >&2
          return 1
        }
        ;;
      microsoft.cognitiveservices/accounts)
        result="$(az cognitiveservices account show-deleted --name "$name" --location "$location" \
          --output json --only-show-errors 2>&1)" && {
          printf 'Computed Azure AI account name %s is soft-deleted and blocks deployment.\n' "$name" >&2
          return 1
        }
        ;;
      microsoft.apimanagement/service)
        result="$(az apim deletedservice show --location "$location" --service-name "$name" \
          --output json --only-show-errors 2>&1)" && {
          printf 'Computed API Management name %s is soft-deleted and blocks deployment.\n' "$name" >&2
          return 1
        }
        ;;
      *) check_deleted=false ;;
    esac
    if [ "$check_deleted" = true ] && ! cp_is_not_found "$result"; then
      printf 'Could not check soft-deleted name %s: %s\n' "$name" \
        "$(cp_wait_error_message "$result")" >&2
      return 1
    fi
    cp_deployment_name_available "$subscription" "$type" "$name" || return 1
  done <<<"$candidates"
}

cp_init() {
  set -euo pipefail
  RG_PLATFORM="${PLATFORM_RESOURCE_GROUP:-${AZURE_RESOURCE_GROUP:-}}"
  RG_CLOUD="${CLOUD_RESOURCE_GROUP:-${AZURE_RESOURCE_GROUP:-}}"
  RG_SITE="${SITE_RESOURCE_GROUP:-${AZURE_RESOURCE_GROUP:-}}"
  CP_LOCATION="${AZURE_LOCATION:-}"
  for variable in RG_PLATFORM RG_CLOUD RG_SITE CP_LOCATION; do
    if [ -z "${!variable}" ]; then
      echo "Required Azure environment setting is missing: $variable"
      return 1
    fi
  done
}

cp_name_prefix() {
  local layer="$1" root prefix bicep="${CP_BICEP_BIN:-bicep}" temporary_directory status
  case "$layer" in platform|cloud-zone) ;; *) return 1 ;; esac
  command -v "$bicep" >/dev/null 2>&1 || {
    echo "Required deployment tool is missing: bicep. Run ./deploy.sh check." >&2
    return 1
  }
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)" || return 1
  temporary_directory="$(mktemp -d)" || return 1
  if TMPDIR="$temporary_directory" "$bicep" build-params \
    "$root/infra/$layer/test.bicepparam" --outfile "$temporary_directory/parameters.json" >&2 &&
    prefix="$(jq -er '.parameters.namePrefix.value |
      select(type == "string" and test("^[a-z0-9][a-z0-9-]*$"))' \
      "$temporary_directory/parameters.json")"; then
    rm -rf -- "$temporary_directory" || return 1
  else
    status=$?
    rm -rf -- "$temporary_directory"
    return "$status"
  fi
  printf '%s\n' "$prefix"
}

# jq definition: cp_epoch converts a time as Azure returns it (ISO 8601 with optional fractional
# seconds and Z or a numeric offset, such as 2026-12-02T20:50:30.812101+00:00) to seconds since
# the epoch; the built-in fromdateiso8601 accepts only whole seconds with Z.
# shellcheck disable=SC2034
CP_JQ_TIME='def cp_epoch:
  (capture("^(?<base>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(\\.[0-9]+)?(?<zone>Z|[+-][0-9]{2}:?[0-9]{2})$")
    // error("unsupported time")) as $t
  | ((($t.base + "Z") | fromdateiso8601)
    - (if $t.zone == "Z" then 0
       else ($t.zone | sub(":"; "")) as $z
         | (if ($z | .[0:1]) == "-" then -1 else 1 end)
           * ((($z | .[1:3]) | tonumber) * 3600 + (($z | .[3:5]) | tonumber) * 60)
       end));'

cp_sanitise() {
  if [ "${CP_MASK_IDENTIFIERS:-true}" = false ]; then
    cat
  else
    sed -u -E 's/[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}/<id>/g'
  fi
}

cp_run_id_ok() {
  [[ "${1:-}" =~ ^r[0-9a-f]{6}$ ]]
}

cp_generated_id_ok() {
  [[ "${1:-}" =~ ^[a-z]{2,8}-[0-9A-HJKMNP-TV-Z]{26}$ ]]
}

cp_release_artefact_tag() {
  local version="$1"
  case "$2" in
    platform|release) printf '%s\n' "$version" ;;
    invalid) printf '%s-invalid\n' "$version" ;;
    admission-image) printf '%s-admission-image\n' "$version" ;;
    admission-policy) printf '%s-admission-policy\n' "$version" ;;
    *) return 2 ;;
  esac
}

cp_new_run_id() {
  printf 'r%s\n' "$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
}

cp_new_id() {
  local prefix="${1:-}" random value
  [[ "$prefix" =~ ^[a-z]{2,8}$ ]] || return 2
  random="$(od -An -N16 -tx1 /dev/urandom 2>/dev/null | tr -d ' \n')" || random=""
  [[ "$random" =~ ^[0-9a-f]{32}$ ]] || random=""
  value="$(python3 -c '
import os
import sys

alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
number = int(sys.argv[1], 16) if sys.argv[1] else int.from_bytes(os.urandom(16), "big")
print("".join(alphabet[(number >> shift) & 31] for shift in range(125, -1, -5)))
' "$random")" || return 1
  [[ "$value" =~ ^[0-9A-HJKMNP-TV-Z]{26}$ ]] || return 1
  printf '%s-%s\n' "$prefix" "$value"
}

# Accepts raw Azure CLI errors and the sanitised retry wrapper output.
cp_is_not_found() {
  grep -Eiq 'NotFound|not[[:space:]]+found|could[[:space:]]+not[[:space:]]+be[[:space:]]+found|(status( code)?|http(/[0-9]+(\.[0-9]+)?)?( error)?|error|response)[^0-9]{0,20}404([^0-9]|$)|\(404\)' <<<"$1"
}

# Reports a well-formed service code, never arbitrary text from an Azure response.
cp_az_error_code() {
  local code
  code="$(sed -nE 's/^[[:space:]]*(ERROR:[[:space:]]*)?\(([A-Za-z][A-Za-z0-9_.-]{0,63})\).*/\2/p' \
    <<<"$1" | head -n 1)"
  [[ "$code" =~ ^[A-Za-z][A-Za-z0-9_.-]{0,63}$ ]] && printf '%s\n' "$code" || echo Unknown
}

cp_generation() {
  local stack="$1" resource_group="$2" known_only="${3:-false}" generation response
  if response="$(cp_capture_output az stack group show --name "$stack" --resource-group "$resource_group" \
    --query tags.generation -o tsv --only-show-errors)"; then
    generation="$response"
  elif cp_is_not_found "$response"; then
    generation=""
  else
    printf 'Unable to read deployment stack generation (code %s).\n' \
      "$(cp_az_error_code "$response")" >&2
    return 1
  fi
  if [ -n "$generation" ] && [ "$generation" != "None" ]; then
    printf '%s\n' "$generation"
  elif [ "$known_only" = true ] && [ -z "${CP_NEW_GENERATION:-}" ]; then
    printf '\n'
  else
    printf 'g%s\n' "${CP_NEW_GENERATION:-$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')}"
  fi
}

cp_max_init() {
  [ -n "${CP_MAX_MINUTES:-}" ] || return 0
  [[ "$CP_MAX_MINUTES" =~ ^[0-9]{1,6}$ ]] || {
    echo "Maximum run time must be a number of minutes." >&2
    return 2
  }
  if [ -z "${CP_MAX_END_EPOCH:-}" ]; then
    CP_MAX_END_EPOCH=$(($(date +%s) + 10#$CP_MAX_MINUTES * 60))
    export CP_MAX_END_EPOCH
  fi
}

cp_deadline() {
  [[ "${1:-}" =~ ^[0-9]+$ ]] || { echo "Deadline must be a number of minutes."; return 1; }
  cp_max_init || return $?
  local remaining
  CP_DEADLINE=0
  if [ -n "${CP_MAX_MINUTES:-}" ]; then
    [[ "${CP_MAX_END_EPOCH:-}" =~ ^[0-9]+$ ]] || return 2
    remaining=$((10#$CP_MAX_END_EPOCH - $(date +%s)))
    (( remaining > 0 )) || remaining=0
    CP_DEADLINE=$((SECONDS + remaining))
  fi
}

cp_remaining() {
  local deadline="${CP_DEADLINE:-0}"
  if (( deadline == 0 )); then
    if [ -n "${CP_MAX_MINUTES:-}" ] && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
      (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
      printf '0\n'
    else
      printf '999999999\n'
    fi
    return 0
  fi
  local remaining=$((deadline - SECONDS))
  (( remaining > 0 )) || remaining=0
  printf '%s\n' "$remaining"
}

# Tier B opts in with CP_AZ_RETRY=true and cp_enable_az_retries.
# CP_AZ_RETRY_NOT_FOUND=true is reserved for reads immediately after a create.
cp_az_retry_delay() {
  local attempt="${1:-}" delay deadline
  case "$attempt" in
    1) delay=30 ;;
    2) delay=60 ;;
    3) delay=120 ;;
    *) return 1 ;;
  esac
  for deadline in "${CP_DEADLINE:-0}" "${CP_AZ_WAIT_DEADLINE:-0}"; do
    if (( deadline > 0 && deadline - SECONDS <= delay )); then
      return 124
    fi
  done
  sleep "$delay"
}

cp_az_retry() {
  if [ "${CP_AZ_RETRY:-false}" != true ]; then
    command az "$@"
    return $?
  fi

  local executable budget=-1 max_limited=false
  executable="$(type -P az)" || { echo "AzureCliUnavailable attempt 1" >&2; return 127; }
  if [ -n "${CP_MAX_END_EPOCH:-}" ]; then
    budget=$((10#$CP_MAX_END_EPOCH - $(date +%s)))
    if (( budget <= 0 )); then
      printf '%s: maximum run time reached\n' "${CP_COMMAND_RESULT_COMMAND:-az}" >&2
      return 75
    fi
    max_limited=true
  fi
  if (( ${CP_AZ_WAIT_DEADLINE:-0} > 0 )); then
    local wait_budget=$((CP_AZ_WAIT_DEADLINE - SECONDS))
    (( wait_budget > 0 )) || return 124
    if (( budget < 0 || wait_budget < budget )); then
      budget=$wait_budget
      max_limited=false
    fi
  fi

  local retry_status=0
  CP_AZ_RETRY_BUDGET="$budget" CP_AZ_RETRY_MAX_LIMITED="$max_limited" python3 -c '
import os
import re
import select
import subprocess
import sys
import time

executable, *args = sys.argv[1:]
budget = int(os.environ["CP_AZ_RETRY_BUDGET"])
deadline = time.monotonic() + budget if budget >= 0 else None
max_limited = os.environ["CP_AZ_RETRY_MAX_LIMITED"] == "true"
positionals = []
for arg in args:
    if arg.startswith("-"):
        break
    positionals.append(arg.lower())
read = bool(positionals) and (
    positionals[-1] in {"show", "list", "list-skus", "get-upgrades", "get-versions",
                        "get-instance-view", "show-effective-route-table"}
)
methods = []
for i, arg in enumerate(args):
    if arg.lower().startswith("--method="):
        methods.append(arg.split("=", 1)[1].lower())
    elif arg.lower() == "--method" and i + 1 < len(args):
        methods.append(args[i + 1].lower())
read = read or (positionals == ["rest"] and methods == ["get"])
write = (positionals in (["stack", "group", "create"], ["resource", "create"],
                         ["resource", "update"])
         or (positionals == ["rest"] and methods == ["put"]))
safe = read or write
no_replay = os.environ.get("CP_AZ_RETRY_NO_REPLAY") == "true"
transient_exit = os.environ.get("CP_AZ_RETRY_TRANSIENT_EXIT") == "true"
not_found_retry = read and os.environ.get("CP_AZ_RETRY_NOT_FOUND") == "true"
expected_not_found = read and os.environ.get("CP_AZ_EXPECT_NOT_FOUND") == "true"
try:
    retry_delays = [
        int(delay) for delay in os.environ.get("CP_AZ_RETRY_DELAYS", "30 60 120").split()
    ]
except ValueError:
    print("CP_AZ_RETRY_DELAYS must contain three non-negative integers", file=sys.stderr)
    sys.exit(1)
if len(retry_delays) != 3 or any(delay < 0 for delay in retry_delays):
    print("CP_AZ_RETRY_DELAYS must contain three non-negative integers", file=sys.stderr)
    sys.exit(1)

def code_for(error):
    codes = re.findall(r"(?im)^\s*ERROR:\s*\(([A-Za-z][A-Za-z0-9_.-]{0,63})\)", error)
    codes += re.findall(r"\"code\"\s*:\s*\"([A-Za-z][A-Za-z0-9_.-]{0,63})\"", error, re.I)
    code = codes[0] if codes else None
    # A nested validation or authorisation error overrides an enclosing transient status.
    for candidate in codes:
        if re.search(r"invalid|validation|authoriz|forbidden|badrequest|bad_request|quota",
                     candidate, re.I):
            return candidate, False
    if re.search(r"\binvalid (?:input|template|parameter|request)\b", error, re.I):
        return code or ("HCRP409" if re.search(r"HCRP409", error, re.I) else "InvalidInput"), False
    in_progress = bool(re.search(
        r"operation.{0,100}in[\s_-]*progress|in[\s_-]*progress.{0,100}operation",
        error, re.I | re.S
    ))
    if re.search(r"NotFound|not\s+found|could\s+not\s+be\s+found"
                 r"|(?:status(?: code)?|http(?:/\d+(?:\.\d+)?)?(?: error)?|error|response)"
                 r"[^0-9\r\n]{0,20}404(?![0-9])|\(404\)", error, re.I):
        return "ResourceNotFound", not_found_retry
    if re.search(r"HCRP409", error, re.I):
        return "HCRP409", True
    if in_progress:
        return code or "OperationInProgress", True
    if re.search(r"connection (?:reset|aborted)|connectionreseterror|remote end closed connection",
                 error, re.I):
        return code or "ConnectionReset", True
    if re.search(
        r"TooManyRequests|Too\s+Many\s+Requests|Throttl(?:ed|ing)"
        r"|(?:http(?:/\d+(?:\.\d+)?)?(?:\s+(?:status(?:\s+code)?|error))?"
        r"|status(?:\s+code)?|error|response)\s*[:=]?\s*429(?![0-9])",
        error, re.I
    ):
        return code or "429", True
    if re.search(r"InternalServerError|ServiceUnavailable|BadGateway|GatewayTimeout", error, re.I):
        return code or "5xx", True
    if re.search(r"(?:status(?: code)?|http(?: error)?|error|response)[^0-9\r\n]{0,20}5[0-9]{2}(?![0-9])"
                 r"|\(5[0-9]{2}\)|(?<![0-9])5[0-9]{2} server error", error, re.I):
        return code or "5xx", True
    return code or "Unknown", False

def notice(code, attempt, informational=False):
    code = safe_code(code)
    level = "INFO" if informational else "ERROR"
    message = f"{level}: ({code}) attempt {attempt}\n".encode()
    try:
        os.write(int(os.environ["CP_AZ_RETRY_NOTICE_FD"]), message)
    except (KeyError, ValueError, OSError):
        sys.stderr.buffer.write(message)

def safe_code(code):
    allowed = (
        "Unknown", "404", "429", "5xx", "ConnectionReset", "HCRP409",
        "OperationInProgress", "AnotherOperationInProgress", "Conflict",
        "ResourceNotFound", "DeploymentStackNotFound", "ExtensionNotFound",
        "PolicyAssignmentNotFound", "SecretNotFound", "RecordSetNotFound", "NotFound",
        "TooManyRequests", "Throttled", "Throttling", "InternalServerError",
        "ServiceUnavailable", "BadGateway", "GatewayTimeout", "AuthorizationFailed",
        "Forbidden", "BadRequest", "InvalidInput", "InvalidTemplate", "InvalidResourceType",
        "InvalidTemplateDeployment", "ValidationFailed", "QuotaExceeded",
        "DeploymentFailed",
    )
    known = next((item for item in allowed if item.lower() == code.lower()), None)
    if known:
        return known
    return code if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]{0,63}", code) else "Unknown"

def safe_message(error):
    lines = error.splitlines()
    message = next((line for line in lines if re.match(r"^\s*ERROR(?:[ \t:]|$)", line)),
                   next((line for line in lines if line.strip()), ""))
    message = re.sub(r"eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)*", "<token>", message)
    message = re.sub(r"[A-Za-z0-9+/=_-]{40,}", "<redacted>", message)
    message = re.sub(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", "<id>", message
    )
    message = re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", message)
    message = re.sub(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", "<ip>", message)
    return re.sub(r"[\x00-\x1f\x7f]", " ", message)[:240]

def report_failure(code, attempt, error, expected_not_found=False):
    if expected_not_found and code == "ResourceNotFound":
        print("ResourceNotFound", file=sys.stderr)
    else:
        print(f"ERROR: ({safe_code(code)}) attempt {attempt}", file=sys.stderr)
        message = safe_message(error)
        if message:
            print(message, file=sys.stderr)

for attempt in range(1, 5):
    remaining = None if deadline is None else deadline - time.monotonic()
    if remaining is not None and remaining <= 0:
        if not max_limited:
            print(f"DeadlineExceeded attempt {attempt}", file=sys.stderr)
        sys.exit(124)
    try:
        call_timeout = min(remaining, 86400) if remaining is not None else 86400
        result = subprocess.run([executable, *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, timeout=call_timeout, check=False)
    except subprocess.TimeoutExpired:
        if not max_limited:
            print(f"DeadlineExceeded attempt {attempt}", file=sys.stderr)
        sys.exit(124)
    except OSError:
        print(f"AzureCliUnavailable attempt {attempt}", file=sys.stderr)
        sys.exit(127)
    if result.returncode == 0:
        sys.stdout.buffer.write(result.stdout)
        sys.exit(0)
    code, transient = code_for(result.stderr.decode("utf-8", errors="replace"))
    if not safe or not transient or no_replay or attempt == 4:
        report_failure(code, attempt, result.stderr.decode("utf-8", errors="replace"),
                       expected_not_found)
        if transient_exit and safe and transient:
            sys.exit(75)
        if transient_exit and result.returncode == 75:
            sys.exit(1)
        sys.exit(result.returncode if result.returncode > 0 else 1)
    delay = retry_delays[attempt - 1]
    if deadline is not None and time.monotonic() + delay >= deadline:
        if max_limited:
            select.select([], [], [], max(0, deadline - time.monotonic()))
            sys.exit(124)
        report_failure(code, attempt, result.stderr.decode("utf-8", errors="replace"),
                       expected_not_found)
        sys.exit(result.returncode if result.returncode > 0 else 1)
    notice(code, attempt, informational=expected_not_found and code == "ResourceNotFound")
    time.sleep(delay)
' "$executable" "$@" || retry_status=$?
  if (( retry_status == 124 )) && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
    (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
    retry_status=75
  fi
  if (( retry_status == 75 )) && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
    (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
    printf '%s: maximum run time reached\n' "${CP_COMMAND_RESULT_COMMAND:-az}" >&2
  fi
  return "$retry_status"
}

cp_enable_az_retries() {
  [ "${CP_AZ_RETRY:-false}" = true ] || return 0
  exec {CP_AZ_RETRY_NOTICE_FD}>&2
  export CP_AZ_RETRY_NOTICE_FD
  export -f cp_az_retry
}

# A caller-provided command can renew the Azure sign-in for long-running operations.
CP_SIGN_IN_AT="${CP_SIGN_IN_AT:-$(date +%s)}"
export CP_SIGN_IN_AT

cp_keep_signed_in() {
  [ -n "${CP_REAUTH_COMMAND:-}" ] || return 0
  [ "${CP_REAUTH_ACTIVE:-false}" != true ] || return 0
  local renew="${CP_SIGN_IN_RENEW_SECONDS:-2700}" now output status=0 message
  [[ "$renew" =~ ^[0-9]+$ ]] || renew=2700
  now="$(date +%s)" || return 0
  [[ "${CP_SIGN_IN_AT:-}" =~ ^[0-9]+$ ]] || CP_SIGN_IN_AT="$now"
  (( now - CP_SIGN_IN_AT >= renew )) || return 0
  CP_SIGN_IN_AT="$now"
  export CP_SIGN_IN_AT
  output="$(CP_REAUTH_ACTIVE=true timeout --kill-after=5 "${CP_REAUTH_TIMEOUT:-120}" \
    bash -c "$CP_REAUTH_COMMAND" 2>&1)" || status=$?
  if (( status != 0 )); then
    printf 'Azure sign-in renewal failed (exit %s).\n' "$status" >&2
    message="$(cp_wait_error_message "$output")"
    [ -z "$message" ] || printf '%s\n' "$message" >&2
  else
    CP_SIGN_IN_AT="$(date +%s)"
    export CP_SIGN_IN_AT
  fi
  return 0
}

if [ "${CP_AZ_RETRY:-false}" = true ] || ! declare -F az >/dev/null; then
az() {
  cp_keep_signed_in
  cp_max_init || return $?
  local max_remaining=0
  if [ -n "${CP_MAX_END_EPOCH:-}" ]; then
    max_remaining=$((10#$CP_MAX_END_EPOCH - $(date +%s)))
    if (( max_remaining <= 0 )); then
      printf '%s: maximum run time reached\n' "${CP_COMMAND_RESULT_COMMAND:-az}" >&2
      return 75
    fi
  fi
  if [ "${CP_AZ_RETRY:-false}" = true ]; then
    cp_az_retry "$@"
    return $?
  fi
  local executable timeout_seconds remaining deadline status=0
  executable="$(type -P az)" || { echo "AzureCliUnavailable" >&2; return 127; }
  timeout_seconds="${CP_AZ_CALL_TIMEOUT:-86400}"
  [[ "$timeout_seconds" =~ ^[0-9]+$ ]] || timeout_seconds=86400
  if [ -n "${CP_MAX_END_EPOCH:-}" ] && (( max_remaining < timeout_seconds )); then
    timeout_seconds=$max_remaining
  fi
  if ! command -v timeout >/dev/null 2>&1; then
    "$executable" "$@" || status=$?
    if (( status != 0 )) && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
      (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
      printf '%s: maximum run time reached\n' "${CP_COMMAND_RESULT_COMMAND:-az}" >&2
      return 75
    fi
    return "$status"
  fi
  deadline="${CP_AZ_WAIT_DEADLINE:-0}"
  if (( deadline > 0 )); then
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || return 124
    (( remaining < timeout_seconds )) && timeout_seconds=$remaining
  fi
  timeout --kill-after=5 "$timeout_seconds" "$executable" "$@" || status=$?
  if (( status == 124 )) && [ -n "${CP_MAX_END_EPOCH:-}" ] &&
    (( $(date +%s) >= 10#$CP_MAX_END_EPOCH )); then
    printf '%s: maximum run time reached\n' "${CP_COMMAND_RESULT_COMMAND:-az}" >&2
    return 75
  fi
  return "$status"
}
export -f az
fi
export -f cp_max_init cp_keep_signed_in

# Sleeps for a poll interval of a long command, renewing the sign-in first when it is due.
cp_sleep() {
  local remaining="${1:-}" slice
  [[ "$remaining" =~ ^-?[0-9]+$ ]] || {
    echo "Invalid sleep interval." >&2
    return 2
  }
  [[ "$remaining" != -* ]] || return 0
  remaining="${remaining#"${remaining%%[!0]*}"}"
  remaining="${remaining:-0}"
  [ "$remaining" != 0 ] || return 0
  cp_interrupted && return 75
  cp_keep_signed_in
  while (( remaining > 0 )); do
    slice=$remaining
    (( slice <= 5 )) || slice=5
    sleep "$slice" || return $?
    cp_interrupted && return 75
    remaining=$((remaining - slice))
  done
}

cp_wait_transient_error() {
  local error="$1"
  grep -Eiq 'AuthorizationFailed|Unauthorized|Forbidden|Invalid(Input|Template|ResourceType|Parameter)|ValidationFailed|BadRequest|QuotaExceeded' <<<"$error" &&
    return 1
  cp_is_not_found "$error" && return 1
  grep -Eiq 'HCRP409|OperationInProgress|operation.{0,100}in[ _-]*progress|in[ _-]*progress.{0,100}operation|operation.{0,100}running|running.{0,100}operation' <<<"$error" &&
    return 0
  if grep -Eiq 'Conflict|(^|[^0-9])409([^0-9]|$)' <<<"$error"; then
    [ "${CP_WAIT_ACTIVE:-false}" = true ]
    return $?
  fi
  grep -Eiq 'TooManyRequests|Throttl(ed|ing)|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+429([^0-9]|$)|InternalServerError|ServiceUnavailable|BadGateway|GatewayTimeout|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+5[0-9]{2}([^0-9]|$)|connection (reset|aborted)|ConnectionResetError|remote end closed connection' <<<"$error"
}

cp_mask_text() {
  python3 -c '
import os
import re
import sys

sys.stdin.reconfigure(newline="")
secrets = [os.environ.get(name, "") for name in ("CP_DOCKERHUB_USERNAME", "CP_DOCKERHUB_TOKEN")]
secrets = sorted((value for value in secrets if value), key=len, reverse=True)
secret_pattern = re.compile("|".join(re.escape(value) for value in secrets)) if secrets else None
long_value = re.compile(r"[A-Za-z0-9+/=_-]{40,}")
token = re.compile(r"eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*")
guid = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ip = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}")

for line in sys.stdin:
    if secret_pattern:
        line = secret_pattern.sub(lambda _: "<redacted>", line)
    if re.fullmatch(r"PUBLIC_KEY_SPKI (platform|release)=[A-Za-z0-9+/]{40,1400}={0,2}\n?", line):
        sys.stdout.write(line)
        continue
    def mask_long(match):
        start, end = match.span()
        prefix_start = start - len("sha256:")
        if (match.group().isascii() and re.fullmatch(r"[0-9a-f]{64}", match.group())
                and prefix_start >= 0 and line[start - len("sha256:"):start] == "sha256:"
                and (prefix_start == 0 or line[prefix_start - 1] in " =@")
                and (end == len(line.rstrip("\n")) or line[end] in " ,")):
            return match.group()
        return "<redacted>"

    line = token.sub("<token>", line)
    line = long_value.sub(mask_long, line)
    line = guid.sub("<id>", line)
    line = email.sub("<email>", line)
    line = ip.sub("<ip>", line)
    line = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", line)
    sys.stdout.write(line)
'
}

cp_release_version_valid() {
  local version="${1:-}" masked
  [[ "$version" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,38}$ ]] || return 1
  [[ ! "$version" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || return 1
  masked="$(printf '%s' "$version" | cp_mask_text)" || return 1
  [[ "$masked" == "$version" ]]
}

cp_release_version_check() {
  cp_release_version_valid "${1:-}" && return 0
  printf 'Invalid release version.\n' >&2
  return 3
}

cp_release_source() {
  local root="$1" commit repository
  commit="${CP_SOURCE_COMMIT:-$(git -C "$root" rev-parse HEAD 2>/dev/null || true)}"
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || {
    echo "Invalid source commit." >&2
    return 3
  }
  repository="${CP_SOURCE_REPOSITORY:-$(git -C "$root" remote get-url origin 2>/dev/null || true)}"
  if [[ "$repository" =~ ^git@([A-Za-z0-9.-]+):([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$ ]]; then
    repository="https://${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
  fi
  [[ "$repository" =~ ^https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || {
    echo "Invalid source repository." >&2
    return 3
  }
  [[ "$repository" == *.git ]] || repository="$repository.git"
  CP_SOURCE_COMMIT="$commit"
  CP_SOURCE_REPOSITORY="$repository"
  export CP_SOURCE_COMMIT CP_SOURCE_REPOSITORY
}

cp_release_default_version() {
  local version
  if [ "${CP_RELEASE_NUMBER+x}" ]; then
    version="$CP_RELEASE_NUMBER"
  else
    [[ "${CP_SOURCE_COMMIT:-}" =~ ^[0-9a-f]{40}$ ]] || {
      echo "Invalid source commit." >&2
      return 3
    }
    version="${CP_SOURCE_COMMIT:0:7}-$(date -u +%Y%m%d%H%M)"
  fi
  cp_release_version_check "$version" || return $?
  printf '%s\n' "$version"
}

cp_up_state_read() {
  local data
  data="$(az group show --name "$AZURE_RESOURCE_GROUP" -o json --only-show-errors 2>/dev/null)" || {
    echo "Could not read deployment state from the resource group." >&2
    return 1
  }
  jq -e 'type == "object" and ((.tags // {}) | type == "object")' <<<"$data" >/dev/null || {
    echo "Resource group deployment state is malformed." >&2
    return 1
  }
  CP_UP_STORED_VERSION="$(jq -r '.tags.cpUpReleaseVersion // ""' <<<"$data")"
  CP_UP_STORED_RUN="$(jq -r '.tags.cpUpRunId // ""' <<<"$data")"
  CP_UP_STORED_COMMIT="$(jq -r '.tags.cpUpSourceCommit // ""' <<<"$data")"
  CP_UP_STORED_STATUS="$(jq -r '.tags.cpUpStatus // ""' <<<"$data")"
  if [ -n "$CP_UP_STORED_VERSION$CP_UP_STORED_RUN$CP_UP_STORED_COMMIT$CP_UP_STORED_STATUS" ]; then
    if ! { cp_release_version_check "$CP_UP_STORED_VERSION" &&
      cp_run_id_ok "$CP_UP_STORED_RUN" &&
      [[ "$CP_UP_STORED_COMMIT" =~ ^[0-9a-f]{40}$ ]] &&
      [[ "$CP_UP_STORED_STATUS" = incomplete || "$CP_UP_STORED_STATUS" = completed ]]; }; then
      echo "Resource group deployment state is malformed." >&2
      return 1
    fi
  fi
}

cp_up_state_write() {
  local status="$1" resource_id
  resource_id="/subscriptions/$AZURE_SUBSCRIPTION_ID/resourceGroups/$AZURE_RESOURCE_GROUP"
  az tag update --resource-id "$resource_id" --operation Merge --tags \
    "cpUpReleaseVersion=$CP_RELEASE_NUMBER" "cpUpRunId=$CP_RUN_ID" \
    "cpUpSourceCommit=$CP_SOURCE_COMMIT" "cpUpStatus=$status" \
    --only-show-errors -o none 2>/dev/null || {
      echo "Could not update deployment state in the resource group." >&2
      return 1
    }
}

cp_up_state_clear() {
  local resource_id
  resource_id="/subscriptions/$AZURE_SUBSCRIPTION_ID/resourceGroups/$AZURE_RESOURCE_GROUP"
  az tag update --resource-id "$resource_id" --operation Delete --tags \
    cpUpReleaseVersion cpUpRunId cpUpSourceCommit cpUpStatus \
    --only-show-errors -o none 2>/dev/null || {
      echo "Could not clear deployment state in the resource group." >&2
      return 1
    }
}

cp_release_preflight() {
  local root="$1" commit="$CP_SOURCE_COMMIT" repository_url="$CP_SOURCE_REPOSITORY"
  local changes refs remote_commit _remote_ref remote_match=false error_file attempt remaining
  changes="$(git -C "$root" status --porcelain 2>/dev/null)" &&
    [ -z "$changes" ] || {
    echo "Source tree is not clean." >&2
    return 3
  }
  (( $(cp_remaining) > 0 )) || return 75
  error_file="$(mktemp)" || return 1
  for attempt in 1 2 3 4; do
    remaining="$(cp_remaining)"
    if refs="$(GIT_TERMINAL_PROMPT=0 timeout "$remaining" git ls-remote "$repository_url" 2>"$error_file")"; then
      break
    fi
    if (( $(cp_remaining) <= 0 )); then rm -f "$error_file"; return 75; fi
    if (( attempt == 4 )) || ! cp_wait_transient_error "$(<"$error_file")"; then
      rm -f "$error_file"
      echo "The source remote could not be read." >&2
      return 1
    fi
    cp_az_retry_delay "$attempt" || {
      rm -f "$error_file"
      (( $(cp_remaining) > 0 )) && return 1 || return 75
    }
  done
  rm -f "$error_file"
  while read -r remote_commit _remote_ref; do
    [[ "$remote_commit" =~ ^[0-9a-f]{40}$ ]] || continue
    if [ "$remote_commit" = "$commit" ] ||
      git -C "$root" merge-base --is-ancestor "$commit" "$remote_commit" 2>/dev/null; then
      remote_match=true
      break
    fi
  done <<<"$refs"
  if [ "$remote_match" != true ]; then
    echo "Source commit is not available on the remote. Push it, or fetch the remote and run the command again." >&2
    return 3
  fi
}

cp_release_parse_markers() {
  if [ "$#" -ne 1 ] || [[ "$1" != site && "$1" != images ]]; then
    echo "Invalid release marker kind." >&2
    return 2
  fi
  python3 -c '
import re
import sys

read_kind = sys.argv[1]
field = r"[A-Za-z0-9._:+-]{1,39}"
digest = r"sha256:[0-9a-f]{64}"
patterns = {
    "RELEASE_FIELD": re.compile(rf"(version|image\.({field})\.path)=({field})"),
    "RELEASE_DIGEST": re.compile(
        rf"(platform|release|invalid-release|admission-image|admission-policy|image\.{field})=({digest})"
    ),
    "PUBLIC_KEY_SPKI": re.compile(r"(platform|release)=([A-Za-z0-9+/]{40,1400}={0,2})"),
    "CHECK": re.compile(r"(tags|repositories|images)=(ok|mismatch)"),
}
items = []
seen = set()
unsafe = re.compile(
    r"eyJ[A-Za-z0-9_-]{8,}|"
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|"
    r"([0-9]{1,3}\.){3}[0-9]{1,3}"
)
def fail(reason):
    print(f"Invalid release markers: {reason}.", file=sys.stderr)
    sys.exit(1)

try:
    for line in sys.stdin:
        line = line.removesuffix("\n")
        kind, separator, content = line.partition(" ")
        if not separator or kind not in patterns:
            fail("unexpected line type")
        key = content.partition("=")[0]
        safe_key = (
            re.fullmatch(r"[A-Za-z0-9._:+-]{1,39}", key)
            and not unsafe.search(key)
        )
        label = f"{kind} {key}" if safe_key else kind
        allowed = {
            "RELEASE_FIELD": r"(?:version|image\." + field + r"\.path)",
            "RELEASE_DIGEST": r"(?:platform|release|invalid-release|admission-image|"
                              r"admission-policy|image\." + field + r")",
            "PUBLIC_KEY_SPKI": r"(?:platform|release)",
            "CHECK": r"(?:tags|repositories|images)",
        }
        if not re.fullmatch(allowed[kind], key):
            fail(f"unexpected {label}")
        match = patterns[kind].fullmatch(content)
        if match is None:
            fail(f"malformed {label}")
        key, value = content.split("=", 1)
        name = f"{kind}.{key}"
        if name in seen:
            fail(f"duplicate {label}")
        if kind == "CHECK" and value != "ok":
            fail(f"mismatch {label}")
        if kind == "RELEASE_FIELD":
            if unsafe.search(content):
                fail(f"malformed {label}")
            if key == "version" and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,38}", value):
                fail(f"malformed {label}")
        if key.startswith("image.") and (
            unsafe.search(key) or re.search(r"[A-Za-z0-9+/=_-]{40,}", line.split("sha256:")[0])
        ):
            fail(f"malformed {label}")
        if read_kind == "site" and (key.startswith("image.") or name == "CHECK.images"):
            fail(f"unexpected {label}")
        seen.add(name)
        items.append(f"{name}={value}")
except UnicodeError:
    fail("invalid encoding")
required = [
    "RELEASE_FIELD.version", "CHECK.tags", "CHECK.repositories",
    "RELEASE_DIGEST.platform", "RELEASE_DIGEST.release",
    "PUBLIC_KEY_SPKI.platform", "PUBLIC_KEY_SPKI.release",
]
if read_kind == "images":
    required.append("CHECK.images")
for name in required:
    if name not in seen:
        fail(f"missing {name.replace(chr(46), chr(32), 1)}")
if read_kind == "images":
    digests = {name[len("RELEASE_DIGEST.image."):] for name in seen
               if name.startswith("RELEASE_DIGEST.image.")}
    paths = {name[len("RELEASE_FIELD.image."):-len(".path")] for name in seen
             if name.startswith("RELEASE_FIELD.image.") and name.endswith(".path")}
    for key in sorted(digests - paths):
        fail(f"missing RELEASE_FIELD image.{key}.path")
    for key in sorted(paths - digests):
        fail(f"missing RELEASE_DIGEST image.{key}")
    if not digests:
        fail("missing RELEASE_DIGEST image")
print("\n".join(items))
' "$1"
}

cp_release_public_key_pem() {
  python3 -c '
import base64
import binascii
import hashlib
import re
import subprocess
import sys

name = sys.argv[1] if len(sys.argv) == 2 else ""
label = name if name in ("platform", "release") else "unknown"
try:
    if label == "unknown":
        raise ValueError()
    value = sys.stdin.read().removesuffix("\n")
    if not re.fullmatch(r"[A-Za-z0-9+/]{40,1400}={0,2}", value):
        raise ValueError()
    der = base64.b64decode(value, validate=True)
    if base64.b64encode(der).decode("ascii") != value:
        raise ValueError()
    def openssl(*options):
        return subprocess.run(
            ["openssl", "pkey", "-pubin", "-inform", "DER", *options],
            input=der, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout
    details = openssl("-text", "-noout")
    if not re.search(rb"(?m)^ASN1 OID: prime256v1$", details):
        raise ValueError()
    if openssl("-pubout", "-outform", "DER") != der:
        raise ValueError()
    pem = openssl("-pubout")
except (binascii.Error, OSError, UnicodeError, ValueError, subprocess.SubprocessError):
    print(f"Invalid release public key: {label}.", file=sys.stderr)
    sys.exit(1)
print(f"{label} sha256:{hashlib.sha256(der).hexdigest()}", file=sys.stderr)
sys.stdout.buffer.write(pem)
' "$@"
}

cp_release_summary_from_markers() {
  local kind="${1:-}" registry="${2:-}" platform_repository="${3:-}" release_repository="${4:-}"
  local parsed version platform_key release_key invalid_tag image_tag policy_tag
  [[ "$kind" == site || "$kind" == images ]] || return 2
  [[ "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ ]] || return 1
  parsed="$(jq -Rn '
    reduce inputs as $line ({};
      ($line | index("=")) as $i |
      if $i == null or has($line[:$i]) then error("invalid markers")
      else .[$line[:$i]] = $line[($i + 1):] end)
  ')" || return 1
  version="$(jq -er '.["RELEASE_FIELD.version"]' <<<"$parsed")" || return 1
  cp_release_version_valid "$version" || return 1
  platform_key="$(jq -er '.["PUBLIC_KEY_SPKI.platform"]' <<<"$parsed" |
    cp_release_public_key_pem platform)" || return 1
  release_key="$(jq -er '.["PUBLIC_KEY_SPKI.release"]' <<<"$parsed" |
    cp_release_public_key_pem release)" || return 1
  invalid_tag="$(cp_release_artefact_tag "$version" invalid)" || return 1
  image_tag="$(cp_release_artefact_tag "$version" admission-image)" || return 1
  policy_tag="$(cp_release_artefact_tag "$version" admission-policy)" || return 1
  jq -cn --argjson markers "$parsed" --arg kind "$kind" --arg version "$version" \
    --arg registry "$registry" --arg platformRepository "$platform_repository" \
    --arg releaseRepository "$release_repository" --arg platformKey "$platform_key" \
    --arg releaseKey "$release_key" --arg invalidTag "$invalid_tag" \
    --arg imageTag "$image_tag" --arg policyTag "$policy_tag" '
      def artefact($key; $tag):
        if $markers["RELEASE_DIGEST." + $key] == null then null
        else {tag: $tag, digest: $markers["RELEASE_DIGEST." + $key]} end;
      if $kind == "images" then
        {version: $version, images: (
          reduce ($markers | keys[] | select(startswith("RELEASE_DIGEST.image."))) as $name
            ({}; ($name | ltrimstr("RELEASE_DIGEST.image.")) as $key |
              .[$key] = ($registry + "/" + $markers["RELEASE_FIELD.image." + $key + ".path"] +
                "@" + $markers[$name])))}
      else
        (artefact("admission-image"; $imageTag)) as $image |
        (artefact("admission-policy"; $policyTag)) as $policy |
        {version: $version, platformRepository: $platformRepository,
         releaseRepository: $releaseRepository,
         platformArtefact: artefact("platform"; $version),
         releaseArtefact: artefact("release"; $version),
         invalidReleaseArtefact: artefact("invalid-release"; $invalidTag),
         admissionProbeArtefacts:
           (if $image == null and $policy == null then null
            else ({} + (if $image == null then {} else {image: $image} end)
                     + (if $policy == null then {} else {policy: $policy} end)) end),
         platformPublicKey: ($platformKey + "\n"), releasePublicKey: ($releaseKey + "\n")}
      end'
}

cp_wait_error_message() {
  printf '%s\n' "$1" | awk '
    /^[[:space:]]*ERROR([[:space:]:]|$)/ { print; found = 1; exit }
    !first && /[^[:space:]]/ { first = $0 }
    END { if (!found && first) print first }
  ' | cp_mask_text | tr '\t' ' ' | cut -c1-240
}

# A probe prints its progress token and returns 0 when complete or 1 while pending.
# It sets CP_WAIT_ACTIVE=true when an Azure operation it read is still non-terminal.
cp_wait_progress() {
  local description="$1" stall="$2"
  shift 2
  cp_max_init || return $?
  local interval="${CP_WAIT_INTERVAL:-15}" progress_interval="${CP_PROGRESS_SECONDS:-60}"
  local directory token previous="" signal="waiting for first observation" error="" last_error=""
  local last_progress="$SECONDS" next_progress="$SECONDS" status now remaining delay
  local operation_observed=false current_active
  [[ "$stall" =~ ^[1-9][0-9]*$ && "$interval" =~ ^[0-9]+$ &&
     "$progress_interval" =~ ^[1-9][0-9]*$ &&
     ( -z "${CP_MAX_END_EPOCH:-}" || "${CP_MAX_END_EPOCH}" =~ ^[0-9]+$ ) ]] || {
    echo "Invalid progress wait interval." >&2
    return 2
  }
  directory="$(mktemp -d)" || return 1
  while true; do
    if cp_interrupted; then
      rm -rf -- "$directory"
      return 75
    fi
    now="$(date +%s)"
    if [ -n "${CP_MAX_END_EPOCH:-}" ] && (( now >= 10#$CP_MAX_END_EPOCH )); then
      rm -rf -- "$directory"
      return 75
    fi
    if (( ${CP_WAIT_LIMIT_END:-0} > 0 && SECONDS >= CP_WAIT_LIMIT_END )); then
      printf '%s\n' "Run Command did not finish within the execution time limit." >&2
      rm -rf -- "$directory"
      return 1
    fi
    CP_WAIT_ACTIVE=false
    status=0
    "$@" >"$directory/token" 2>"$directory/error" || status=$?
    if cp_interrupted; then
      rm -rf -- "$directory"
      return 75
    fi
    if (( status >= 128 )); then
      rm -rf -- "$directory"
      return "$status"
    fi
    if [[ "${CP_WAIT_PRESERVE_STATUS:-}" == "$status" ]]; then
      rm -rf -- "$directory"
      return "$status"
    fi
    error="$(<"$directory/error")"
    now="$(date +%s)"
    if [ -n "${CP_MAX_END_EPOCH:-}" ] && (( now >= 10#$CP_MAX_END_EPOCH )); then
      rm -rf -- "$directory"
      return 75
    fi
    if (( ${CP_WAIT_LIMIT_END:-0} > 0 && SECONDS >= CP_WAIT_LIMIT_END )); then
      printf '%s\n' "Run Command did not finish within the execution time limit." >&2
      rm -rf -- "$directory"
      return 1
    fi
    if (( status <= 1 )) && ! grep -Eq '^[[:space:]]*ERROR([[:space:]:]|$)' <<<"$error"; then
      error=""
    fi
    current_active="$CP_WAIT_ACTIVE"
    [ "$current_active" = true ] && operation_observed=true
    if (( status == 0 )) && [ -z "$error" ]; then
      rm -rf -- "$directory"
      return 0
    fi
    if [ -n "$error" ]; then
      last_error="$error"
    fi
    if [ -n "$error" ]; then
      [ "$operation_observed" = true ] && CP_WAIT_ACTIVE=true
    fi
    if { (( status != 1 )) || [ -n "$error" ]; } &&
      ! { [ -n "$error" ] && "${CP_WAIT_TRANSIENT_PREDICATE:-cp_wait_transient_error}" "$error"; }; then
      CP_WAIT_ACTIVE="$current_active"
      printf '%s: probe failed (code %s).\n' "$description" \
        "$(cp_az_error_code "$error")" >&2
      [ -z "$error" ] || cp_wait_error_message "$error" >&2
      rm -rf -- "$directory"
      case "$status" in
        4|75) return "$status" ;;
        *) return 1 ;;
      esac
    fi
    CP_WAIT_ACTIVE="$current_active"
    if [ -z "$error" ]; then
      token="$(<"$directory/token")"
      if [ "$token" != "$previous" ]; then
        previous="$token"
        last_progress=$SECONDS
        signal="progress token changed"
      fi
      if [ "$CP_WAIT_ACTIVE" = true ]; then
        last_progress=$SECONDS
        signal="operation running"
      fi
    fi
    now="$(date +%s)"
    if [ -n "${CP_MAX_END_EPOCH:-}" ] && (( now >= 10#$CP_MAX_END_EPOCH )); then
      rm -rf -- "$directory"
      return 75
    fi
    if [ "$CP_WAIT_ACTIVE" = true ]; then
      last_progress=$SECONDS
      signal="operation running"
    elif (( SECONDS - last_progress >= stall )); then
      printf '%s: stalled (last signal: %s, age %ss).\n' \
        "$description" "$signal" "$((SECONDS - last_progress))" >&2
      if [ -n "$last_error" ]; then
        printf 'Last probe error (code %s):\n' "$(cp_az_error_code "$last_error")" >&2
        cp_wait_error_message "$last_error" >&2
      fi
      rm -rf -- "$directory"
      return 4
    fi
    if (( SECONDS >= next_progress )); then
      printf '%s %s: waiting; last signal: %s, age %ss.\n' \
        "$(date -u +%H:%M:%SZ)" "$description" "$signal" "$((SECONDS - last_progress))"
      next_progress=$((SECONDS + progress_interval))
    fi
    delay=$interval
    remaining=$((stall - (SECONDS - last_progress)))
    (( delay <= remaining )) || delay=$remaining
    remaining=$((next_progress - SECONDS))
    (( delay <= remaining )) || delay=$remaining
    if [ -n "${CP_MAX_END_EPOCH:-}" ]; then
      remaining=$((10#$CP_MAX_END_EPOCH - now))
      (( delay <= remaining )) || delay=$remaining
    fi
    if (( ${CP_WAIT_LIMIT_END:-0} > 0 )); then
      remaining=$((CP_WAIT_LIMIT_END - SECONDS))
      (( delay <= remaining )) || delay=$remaining
    fi
    cp_sleep "$delay" || {
      status=$?
      rm -rf -- "$directory"
      return "$status"
    }
  done
}

cp_vm_run_command_read() {
  az vm run-command show --resource-group "$CP_VM_RUN_COMMAND_RESOURCE_GROUP" \
    --vm-name "$CP_VM_RUN_COMMAND_VM" --run-command-name "$CP_VM_RUN_COMMAND_NAME" \
    --expand instanceView -o json --only-show-errors
}

cp_vm_run_command_status() {
  jq -cse '
    def field($name):
      (try .properties.instanceView[$name] catch null) //
      (try .instanceView[$name] catch null);
    def state: if type == "string" and length > 0 then . else empty end;
    select(length == 1) | .[0] | select(type == "object") |
    (((try .properties.provisioningState catch null) | state) //
      ((try .provisioningState catch null) | state) // "") as $provisioning |
    (((try .properties.instanceView.executionState catch null) | state) //
      ((try .instanceView.executionState catch null) | state) // "") as $execution |
    select($provisioning != "" or $execution != "") |
    {provisioningState: $provisioning,
     instanceView: {executionState: $execution, exitCode: field("exitCode"),
       output: field("output"), error: field("error"), startTime: field("startTime"),
       endTime: field("endTime")},
     tags: (.tags // (try .properties.tags catch null) // {})}
  ' <<<"$1" 2>/dev/null
}

cp_build_machine_lease() {
  local resource_group="$1" vm="$2" lease_dir lease_key
  [[ "$resource_group" =~ ^[A-Za-z0-9_.()-]{1,90}$ &&
     "$vm" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,63}$ ]] || {
    echo "Build machine lease received an invalid resource group or VM name." >&2
    return 1
  }
  command -v flock >/dev/null 2>&1 || {
    echo "Required build machine lease tool is missing: flock. Run ./deploy.sh check." >&2
    return 1
  }
  lease_dir="${CP_BUILD_MACHINE_LEASE_DIR:-${HOME:-}/.cache/agents-on-critical-path}"
  [ -n "$lease_dir" ] || {
    echo "Build machine lease directory is unavailable." >&2
    return 1
  }
  (umask 077 && mkdir -p "$lease_dir") || {
    echo "Build machine lease directory could not be created." >&2
    return 1
  }
  lease_key="$(printf '%s\0%s' "${resource_group,,}" "${vm,,}" |
    sha256sum | cut -d ' ' -f 1)" || return 1
  if [ -n "${CP_BUILD_MACHINE_LEASE_KEY:-}" ]; then
    [ "$CP_BUILD_MACHINE_LEASE_KEY" = "$lease_key" ] || {
      echo "This command already holds a lease for another build machine." >&2
      return 1
    }
    return 0
  fi
  exec {CP_BUILD_MACHINE_LEASE_FD}>"$lease_dir/build-machine-$lease_key.lock" || {
    echo "Build machine lease could not be opened." >&2
    return 1
  }
  if ! flock -n "$CP_BUILD_MACHINE_LEASE_FD"; then
    echo "Build machine is already leased by another local command; retry when it finishes." >&2
    return 75
  fi
  CP_BUILD_MACHINE_LEASE_KEY="$lease_key"
  export CP_BUILD_MACHINE_LEASE_KEY
}

cp_build_machine_wait_for_run_commands() {
  local resource_group="$1" vm="$2" current_name="${3:-inventory}"
  local quiet_unrecognised="${4:-false}"
  local resources names name resource status state provisioning
  local original_group="${CP_VM_RUN_COMMAND_RESOURCE_GROUP:-}"
  local original_vm="${CP_VM_RUN_COMMAND_VM:-}"
  local original_name="${CP_VM_RUN_COMMAND_NAME:-}"
  [[ "$resource_group" == "${RG_PLATFORM:-}" ]] || return 0
  CP_VM_RUN_COMMAND_RESOURCE_GROUP="$resource_group"
  CP_VM_RUN_COMMAND_VM="$vm"
  CP_VM_RUN_COMMAND_NAME="$current_name"
  if resources="$(cp_capture_output az resource list --resource-group "$resource_group" \
    --resource-type Microsoft.Compute/virtualMachines/runCommands \
    --output json --only-show-errors)"; then
    :
  else
    status=$?
    if cp_is_not_found "$resources"; then
      CP_VM_RUN_COMMAND_RESOURCE_GROUP="$original_group"
      CP_VM_RUN_COMMAND_VM="$original_vm"
      CP_VM_RUN_COMMAND_NAME="$original_name"
      return 0
    fi
    cp_vm_run_command_failure "$resources"
    return 1
  fi
  jq -e 'type == "array"' <<<"$resources" >/dev/null 2>&1 || {
    cp_vm_run_command_failure "ERROR: (InvalidRunCommandInventory) malformed resource list"
    return 1
  }
  names="$(jq -r --arg vm "${vm,,}" '
    [ .[] | select(((.id // "") | ascii_downcase |
      contains("/virtualmachines/" + $vm + "/runcommands/"))) |
      ((.name // "") | split("/") | last) ] | unique | .[]
  ' <<<"$resources")" || return 1
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    [[ "$name" =~ ^[A-Za-z0-9_.-]{1,80}$ ]] || {
      CP_VM_RUN_COMMAND_NAME="$current_name"
      cp_vm_run_command_failure "ERROR: (InvalidRunCommandName) invalid resource name"
      return 1
    }
    CP_VM_RUN_COMMAND_NAME="$name"
    if resource="$(cp_capture_output cp_vm_run_command_read)"; then
      :
    else
      status=$?
      if cp_is_not_found "$resource"; then
        continue
      fi
      cp_vm_run_command_failure "$resource"
      case "$status" in 4|75) return "$status" ;; esac
      return 1
    fi
    if ! resource="$(cp_vm_run_command_status "$resource")"; then
      cp_vm_run_command_failure "ERROR: (InvalidRunCommandState) status response is malformed"
      return 1
    fi
    state="$(jq -r '.instanceView.executionState' <<<"$resource")" || return 1
    provisioning="$(jq -r '.provisioningState' <<<"$resource")" || return 1
    case "${provisioning,,}:${state,,}" in
      creating:*|updating:*|deleting:*|accepted:*|*:running|*:pending)
        printf 'Waiting for existing VM Run Command %s before starting %s.\n' \
          "$name" "$current_name" >&2
        cp_vm_run_command_wait || return $? ;;
      *:succeeded|*:failed|*:canceled|*:cancelled|*:timedout|*:timed_out|*:completed)
        ;;
      *)
        if [ "$quiet_unrecognised" != true ]; then
          printf 'VM Run Command %s has unrecognised state; proceeding without waiting.\n' \
            "$name" >&2
        fi
        ;;
    esac
  done <<<"$names"
  CP_VM_RUN_COMMAND_RESOURCE_GROUP="$original_group"
  CP_VM_RUN_COMMAND_VM="$original_vm"
  CP_VM_RUN_COMMAND_NAME="$original_name"
}

cp_vm_run_command_probe() {
  local state provisioning resource
  CP_VM_RUN_COMMAND_RESOURCE="$(cp_vm_run_command_read)" || return $?
  if ! resource="$(cp_vm_run_command_status "$CP_VM_RUN_COMMAND_RESOURCE")"; then
    if jq -e 'true' <<<"$CP_VM_RUN_COMMAND_RESOURCE" >/dev/null 2>&1; then
      CP_VM_RUN_COMMAND_PROBE_ERROR="The run command response holds no status."
    else
      CP_VM_RUN_COMMAND_PROBE_ERROR="The run command response is not JSON."
    fi
    return 5
  fi
  state="$(jq -r '.instanceView.executionState' <<<"$resource")" || return 1
  provisioning="$(jq -r '.provisioningState' <<<"$resource")" || return 1
  printf '%s\n' "$(jq -r '[.provisioningState, .instanceView.executionState,
    .instanceView.exitCode // "", .instanceView.startTime // "",
    .instanceView.endTime // ""] | @tsv' <<<"$resource")"
  case "${provisioning,,}" in
    creating|updating|deleting|accepted) return 1 ;;
    failed) return 0 ;;
  esac
  case "${state,,}" in
    succeeded|failed|canceled|cancelled|timedout|timed_out|completed) return 0 ;;
    running) CP_WAIT_ACTIVE=true ;;
  esac
  return 1
}

cp_vm_run_command_mask() {
  local text="$1" parameter secret
  shift
  for parameter in "$@"; do
    secret="${parameter#*=}"
    [ -z "$secret" ] || text="${text//"$secret"/<redacted>}"
  done
  printf '%s\n' "$text" | cp_mask_text
}

cp_vm_run_command_failure() {
  local error="$1" code message
  shift
  code="$(cp_az_error_code "$error")"
  if [[ "$error" == $'ERROR: ('*' attempt '[0-9]*$'\n'* ]]; then
    error="${error#*$'\n'}"
  fi
  message="$(cp_wait_error_message "$(cp_vm_run_command_mask "$error" "$@")")"
  if [ "$code" != Unknown ] || [ -n "$message" ]; then
    printf 'Run Command %s failed (code %s).\n' "$CP_VM_RUN_COMMAND_NAME" "$code" >&2
  fi
  [ -z "$message" ] || printf '%s\n' "$message" >&2
}

cp_vm_run_command_delete() {
  local resource_group="$1" vm="$2" name="$3" response status=0
  shift 3
  response="$(az vm run-command delete --resource-group "$resource_group" --vm-name "$vm" \
    --run-command-name "$name" --yes --only-show-errors -o none 2>&1)" || status=$?
  if (( status == 0 )) || cp_is_not_found "$response"; then
    return 0
  fi
  if (( status != 4 && status != 75 )); then
    cp_vm_run_command_failure "$response" "$@"
    status=1
  fi
  return "$status"
}

cp_vm_run_command_wait() {
  local CP_WAIT_PRESERVE_STATUS=5
  local CP_AZ_WAIT_DEADLINE="${CP_AZ_WAIT_DEADLINE:-0}"
  local CP_WAIT_LIMIT_END="${CP_WAIT_LIMIT_END:-0}"
  local status=0
  if (( CP_WAIT_LIMIT_END > 0 )) &&
    (( CP_AZ_WAIT_DEADLINE == 0 || CP_WAIT_LIMIT_END < CP_AZ_WAIT_DEADLINE )); then
    CP_AZ_WAIT_DEADLINE=$CP_WAIT_LIMIT_END
  fi
  cp_wait_progress "VM run command $CP_VM_RUN_COMMAND_NAME" \
    "${CP_VM_RUN_COMMAND_STALL_SECONDS:-1200}" cp_vm_run_command_probe >&2 || status=$?
  if (( status == 5 )); then
    if [ "${CP_VM_RUN_COMMAND_CAPTURE_DIAGNOSTIC:-false}" = true ]; then
      printf '%s\n' "$CP_VM_RUN_COMMAND_PROBE_ERROR"
    else
      printf '%s\n' "$CP_VM_RUN_COMMAND_PROBE_ERROR" >&2
    fi
    return 1
  fi
  (( status == 0 )) && return 0
  return "$status"
}

cp_vm_run_command() {
  [ "$#" -ge 4 ] || {
    echo "cp_vm_run_command requires a resource group, VM, operation, and script." >&2
    return 2
  }
  local resource_group="$1" vm="$2" operation="$3" script="$4"
  shift 4
  local run_command hash resource existing_hash state wait_status=0 response status=0 reuse=false
  local output error exit_code location provisioning message
  local command_id="RunShellScript"
  local timeout="${CP_VM_RUN_COMMAND_TIMEOUT_SECONDS:-86400}"
  local CP_VM_RUN_COMMAND_RESOURCE="" CP_VM_RUN_COMMAND_PROBE_ERROR=""
  local CP_WAIT_LIMIT_END=0
  local -a parameters=() protected_parameters=() create_args hash_input
  while (($#)); do
    case "$1" in
      --parameters)
        shift
        while (($#)) && [[ "$1" != --* ]]; do
          parameters+=("$1")
          shift
        done
        ;;
      --protected-parameters)
        shift
        while (($#)) && [[ "$1" != --* ]]; do
          protected_parameters+=("$1")
          shift
        done
        ;;
      --command-id)
        shift
        (($#)) || {
          echo "cp_vm_run_command requires a command ID." >&2
          return 2
        }
        command_id="$1"
        shift
        ;;
      *)
        echo "cp_vm_run_command received an invalid parameter option." >&2
        return 2
        ;;
    esac
  done
  [[ "$resource_group" =~ ^[A-Za-z0-9_.()-]{1,90}$ &&
     "$vm" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,63}$ &&
     "$operation" =~ ^[a-z0-9][a-z0-9-]{0,56}$ && -n "$script" ]] || {
    echo "cp_vm_run_command received an invalid resource group, VM, operation, or script." >&2
    return 2
  }
  location="${AZURE_LOCATION:-${CP_LOCATION:-}}"
  [[ "$location" =~ ^[a-z0-9]{3,30}$ ]] || {
    echo "cp_vm_run_command requires a valid Azure location." >&2
    return 2
  }
  [[ "$timeout" =~ ^[1-9][0-9]{0,8}$ ]] || {
    echo "cp_vm_run_command requires a positive execution timeout." >&2
    return 2
  }
  if (( timeout < 86400 )); then
    CP_WAIT_LIMIT_END=$((SECONDS + timeout + 120))
  fi
  if [[ "$script" == @* ]]; then
    [ -f "${script#@}" ] || {
      echo "cp_vm_run_command script file is unavailable." >&2
      return 1
    }
    script="$(<"${script#@}")"
  fi
  for parameter in "${parameters[@]}" "${protected_parameters[@]}"; do
    [[ "$parameter" =~ ^[A-Za-z][A-Za-z0-9_]*= ]] || {
      echo "cp_vm_run_command parameters must be named." >&2
      return 2
    }
  done
  [[ "$command_id" =~ ^Run(Shell|PowerShell)Script$ ]] || {
    echo "cp_vm_run_command received an invalid command ID." >&2
    return 2
  }
  if [ "$command_id" = RunShellScript ]; then
    hash_input=("$script" "${parameters[@]}")
  else
    hash_input=("$script" "command-id=$command_id" "${parameters[@]}")
  fi
  hash="$(printf '%s\0' "${hash_input[@]}" |
    python3 -c 'import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())')" ||
    return 1
  run_command="cp-$operation"
  CP_VM_RUN_COMMAND_RESOURCE_GROUP="$resource_group"
  CP_VM_RUN_COMMAND_VM="$vm"
  CP_VM_RUN_COMMAND_NAME="$run_command"
  if [ "$resource_group" = "${RG_PLATFORM:-}" ]; then
    cp_build_machine_lease "$resource_group" "$vm" || return $?
  fi
  cp_build_machine_wait_for_run_commands "$resource_group" "$vm" "$run_command" true || return $?
  if resource="$(cp_capture_output cp_vm_run_command_read)"; then
    if ! resource="$(cp_vm_run_command_status "$resource")"; then
      cp_vm_run_command_failure "ERROR: (InvalidRunCommandState) status response is malformed" \
        "${protected_parameters[@]}"
      return 1
    fi
    existing_hash="$(jq -r '.tags["cp-script-hash"] // empty' <<<"$resource")" || return 1
    state="$(jq -r '.instanceView.executionState' <<<"$resource")" || return 1
    provisioning="$(jq -r '.provisioningState' <<<"$resource")" || return 1
    case "${provisioning,,}" in
      creating|updating|deleting|accepted) state=unknown ;;
      failed) state=failed ;;
    esac
    case "${state,,}" in
      running|pending|unknown|"")
        if [ "$existing_hash" = "$hash" ]; then
          reuse=true
        else
          cp_vm_run_command_wait || wait_status=$?
          [ "$wait_status" -eq 0 ] || return "$wait_status"
          cp_vm_run_command_delete "$resource_group" "$vm" "$run_command" \
            "${protected_parameters[@]}" || return $?
        fi
        ;;
      succeeded|failed|canceled|cancelled|timedout|timed_out|completed)
        cp_vm_run_command_delete "$resource_group" "$vm" "$run_command" \
          "${protected_parameters[@]}" || return $?
        ;;
      *)
        cp_vm_run_command_failure "ERROR: (InvalidRunCommandState) $state" \
          "${protected_parameters[@]}"
        return 1
        ;;
    esac
  else
    status=$?
    (( status < 128 )) || return "$status"
    if ! cp_is_not_found "$resource"; then
      cp_vm_run_command_failure "$resource" "${protected_parameters[@]}"
      return 1
    fi
    status=0
  fi

  if [ "$reuse" = false ]; then
    create_args=(vm run-command create --resource-group "$resource_group" --vm-name "$vm"
      --run-command-name "$run_command" --location "$location" --async-execution true
      --timeout-in-seconds "$timeout"
      --script "$script" --tags "cp-script-hash=$hash" --only-show-errors -o none)
    [ "$command_id" = RunShellScript ] || create_args+=(--command-id "$command_id")
    [ "${#parameters[@]}" -eq 0 ] || create_args+=(--parameters "${parameters[@]}")
    [ "${#protected_parameters[@]}" -eq 0 ] ||
      create_args+=(--protected-parameters "${protected_parameters[@]}")
    if response="$(az "${create_args[@]}" 2>&1)"; then
      state=""
    else
      status=$?
      (( status < 128 )) || return "$status"
      [ "$status" -eq 4 ] || [ "$status" -eq 75 ] ||
        cp_vm_run_command_failure "$response" "${protected_parameters[@]}"
      [ "$status" -eq 4 ] || [ "$status" -eq 75 ] || status=1
      return "$status"
    fi
  fi

  cp_vm_run_command_wait || return $?
  if ! response="$(cp_vm_run_command_status "$CP_VM_RUN_COMMAND_RESOURCE")"; then
    cp_vm_run_command_failure "ERROR: (InvalidRunCommandState) status response is malformed" \
      "${protected_parameters[@]}"
    return 1
  fi
  state="$(jq -r '.instanceView.executionState' <<<"$response")" || return 1
  provisioning="$(jq -r '.provisioningState' <<<"$response")" || return 1
  [ "${provisioning,,}" != failed ] || state=failed
  exit_code="$(jq -r '(.instanceView.exitCode // "unknown")
    | tostring' <<<"$response")" || return 1
  output="$(jq -r '.instanceView.output // "" | strings' \
    <<<"$response")" || return 1
  error="$(jq -r '.instanceView.error // "" | strings' \
    <<<"$response")" || return 1
  output="$(cp_vm_run_command_mask "$output" "${protected_parameters[@]}")"
  error="$(cp_vm_run_command_mask "$error" "${protected_parameters[@]}")"
  if [[ "${state,,}" != succeeded || "$exit_code" != 0 ]]; then
    [ -n "$error" ] || error="$output"
    if [ "${CP_VM_RUN_COMMAND_CAPTURE_DIAGNOSTIC:-false}" != true ]; then
      cp_vm_run_command_failure "$error" "${protected_parameters[@]}"
    fi
    return 1
  fi
  printf -v message 'Enable succeeded: \n[stdout]\n%s\n\n[stderr]\n%s' "$output" "$error"
  jq -cn --arg message "$message" \
    '{value:[{code:"ProvisioningState/succeeded",message:$message}]}'
}

cp_wait() {
  local description="$1" timeout="$2"
  shift 2
  local started="$SECONDS" stop=$((SECONDS + timeout)) next_progress=60 elapsed remaining
  local CP_AZ_WAIT_DEADLINE=$stop
  local interval="${CP_WAIT_INTERVAL:-15}"
  while true; do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    elapsed=$((SECONDS - started))
    if (( SECONDS >= stop )) || { [ "${CP_DEADLINE:-0}" -gt 0 ] && [ "$SECONDS" -ge "$CP_DEADLINE" ]; }; then
      echo "Timed out waiting for $description after ${elapsed}s."
      return 1
    fi
    if (( elapsed >= next_progress )); then
      echo "Waiting for $description (${elapsed}s elapsed)."
      next_progress=$((next_progress + 60))
    fi
    cp_keep_signed_in
    remaining=$((stop - SECONDS))
    if [ "${CP_DEADLINE:-0}" -gt 0 ] && (( CP_DEADLINE - SECONDS < remaining )); then
      remaining=$((CP_DEADLINE - SECONDS))
    fi
    (( remaining > interval )) || { sleep "$remaining"; continue; }
    sleep "$interval"
  done
}

cp_is_resource_group_not_found() {
  grep -Eiq 'ResourceGroupNotFound|resource[[:space:]]+group[^[:cntrl:]]*(not found|could not be found)' \
    <<<"$1"
}

cp_stack_active_state() {
  case "${1,,}" in
    initializing|validating|waiting|deploying|creating|deleting|deletingresources|canceling|cancelling|locking|running|accepted|inprogress) return 0 ;;
    *) return 1 ;;
  esac
}

cp_stack_settle_probe() {
  local name="$1" resource_group="$2" baseline="${3-}" stack_json state deployment_id deployment operations
  local resource_count operation_token
  if ! stack_json="$(cp_capture_output az stack group show --name "$name" --resource-group "$resource_group" \
    -o json --only-show-errors)"; then
    if cp_is_resource_group_not_found "$stack_json"; then
      printf 'ERROR: (ResourceGroupNotFound) Resource group %s was not found.\n' "$resource_group" >&2
      return 2
    fi
    if cp_is_not_found "$stack_json"; then
      CP_STACK_SETTLED_STATE=not-found
      printf 'not-found\n'
      [ "$baseline" != "not-found" ] || return 1
      return 0
    fi
    printf 'Unable to read deployment stack state (code %s).\n' \
      "$(cp_az_error_code "$stack_json")" >&2
    printf '%s\n' "$stack_json" >&2
    return 1
  fi
  state="$(jq -er '(.properties.provisioningState // .provisioningState // "unknown")
    | ascii_downcase' <<<"$stack_json")" || return 1
  resource_count="$(jq -er '(.properties.resources // .resources // []) | length' \
    <<<"$stack_json")" || return 1
  deployment_id="$(jq -r '.properties.deploymentId // .deploymentId // empty' \
    <<<"$stack_json")" || return 1
  if ! cp_stack_active_state "$state"; then
    CP_STACK_SETTLED_STATE="$state"
    printf '%s|%s\n' "$state" "$resource_count"
    [ -z "$baseline" ] || {
      [ "$baseline" != "id:$deployment_id" ] &&
        [ "$baseline" != "id:$deployment_id|state:$state" ]
    } || return 1
    return 0
  fi
  deployment="${deployment_id##*/}"
  operations='[]'
  if [ -n "$deployment" ]; then
    if ! operations="$(cp_capture_output az deployment operation group list --resource-group "$resource_group" \
      --name "$deployment" -o json --only-show-errors)"; then
      if cp_is_resource_group_not_found "$operations"; then
        printf 'ERROR: (ResourceGroupNotFound) Resource group %s was not found.\n' "$resource_group" >&2
        return 2
      fi
      if ! cp_is_not_found "$operations"; then
        printf '%s\n' "$operations" >&2
        return 1
      fi
      operations='[]'
    fi
  fi
  if jq -e 'any(.[]?; ((.properties.provisioningState // .status // "") | ascii_downcase) as $state
    | ["initializing", "validating", "waiting", "running", "accepted", "inprogress",
       "deploying", "creating", "deleting"] | index($state) != null
  )' <<<"$operations" >/dev/null 2>&1; then
    CP_WAIT_ACTIVE=true
  fi
  operation_token="$(jq -c '[.[]? | [
    (.properties.provisioningState // .status // ""),
    (.properties.timestamp // .properties.startTime // ""),
    (.properties.targetResource.id // "")
  ]]' <<<"$operations")" || return 1
  printf '%s|%s|%s\n' "$state" "$resource_count" "$operation_token"
  return 1
}

cp_stack_settle() {
  local name="$1" resource_group="$2" baseline="${3-}" state
  CP_STACK_SETTLED_STATE=""
  if [ -n "$baseline" ]; then
    cp_wait_progress "deployment stack $name after submission" \
      "${CP_STALL_SECONDS:-1200}" cp_stack_settle_probe "$name" "$resource_group" "$baseline"
    return $?
  fi
  state="$(cp_stack_state "$name" "$resource_group")" || return $?
  if cp_stack_active_state "$state"; then
    cp_wait_progress "deployment stack $name in state $state" \
      "${CP_STALL_SECONDS:-1200}" cp_stack_settle_probe "$name" "$resource_group"
  else
    return 0
  fi
}

cp_stack_deployment_marker() {
  local name="$1" resource_group="$2" result
  if result="$(cp_capture_output az stack group show --name "$name" --resource-group "$resource_group" \
    --query deploymentId -o tsv --only-show-errors)"; then
    [ "$result" != None ] || result=""
    printf 'id:%s\n' "$result"
  elif cp_is_resource_group_not_found "$result"; then
    printf 'Resource group %s was not found.\n' "$resource_group" >&2
    return 1
  elif cp_is_not_found "$result"; then
    printf 'not-found\n'
  else
    printf 'Unable to read deployment stack deployment (code %s).\n' \
      "$(cp_az_error_code "$result")" >&2
    return 1
  fi
}

cp_stack_up() {
  [ "$#" -ge 5 ] || { echo "cp_stack_up requires a name, group, template, parameters file and deny mode."; return 1; }
  local name="$1" resource_group="$2" template="$3" parameter_file="$4" deny_mode="$5"
  shift 5
  cp_keep_signed_in
  local generation layer marker status existing_state settled_state settled_generation
  local settled_profile settled_tags settled_tag_error settled_tags_error_file
  local resume_active=false
  local -a excluded=() overrides=() tags args
  case "$name" in
    cp-platform) layer=platform ;;
    cp-cloud) layer=cloud-zone ;;
    cp-site-r[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) layer=site ;;
    cp-tierb-r[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) layer=tier-b ;;
    cp-tierb-site-r[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) layer=tier-b-site ;;
    *)
      echo "Unsupported deployment stack name." >&2
      return 1
      ;;
  esac
  if [ "${CP_STACK_RESUME_ACTIVE:-false}" = true ]; then
    generation="$(cp_generation "$name" "$resource_group")" || return $?
    existing_state="$(cp_stack_state "$name" "$resource_group")" || return $?
    cp_stack_active_state "$existing_state" && resume_active=true
  fi
  status=0
  cp_stack_settle "$name" "$resource_group" || status=$?
  if (( status != 0 )); then
    if (( status != 75 )); then
      cp_report_stack_failure "$name" "$resource_group" >&2
    fi
    return "$status"
  fi
  if [ "${CP_STACK_RESUME_ACTIVE:-false}" != true ]; then
    generation="$(cp_generation "$name" "$resource_group")" || return $?
  fi
  if [ "$resume_active" = true ]; then
    settled_state="$(cp_stack_state "$name" "$resource_group")" || return $?
    case "$settled_state" in
      succeeded)
        settled_tags_error_file="$(mktemp)" || return 1
        if ! settled_tags="$(cp_az_retry stack group show --name "$name" \
          --resource-group "$resource_group" --query tags -o json --only-show-errors \
          2>"$settled_tags_error_file")"; then
          settled_tag_error="$(<"$settled_tags_error_file")"
          rm -f -- "$settled_tags_error_file"
          printf 'Could not read settled tags for deployment stack %s: %s\n' "$name" \
            "$(cp_wait_error_message "$settled_tag_error")" >&2
          return 1
        fi
        rm -f -- "$settled_tags_error_file"
        if ! settled_tags="$(jq -er '
          (if type == "null" then {} else . end) |
          if type == "object" and ((.generation // "") | type == "string") and
            ((.platformProfile // "") | type == "string")
          then [(.generation // ""), (.platformProfile // "")] | @tsv
          else error("invalid tags")
          end
        ' <<<"$settled_tags" 2>/dev/null)"; then
          printf 'Could not read settled tags for deployment stack %s: invalid tag data.\n' \
            "$name" >&2
          return 1
        fi
        IFS=$'\t' read -r settled_generation settled_profile <<<"$settled_tags"
        if [ "$settled_generation" = "$generation" ] && [ "$settled_profile" = fidelity ]; then
          return 0
        fi
        ;;
      failed|canceled)
        printf 'The in-flight deployment stack %s ended in state %s; retrying the update.\n' \
          "$name" "$settled_state" >&2
        if ! cp_report_stack_failure "$name" "$resource_group" >&2; then
          printf 'Could not report the failed operation for deployment stack %s; continuing the update.\n' \
            "$name" >&2
        fi
        ;;
    esac
  fi
  while [ "$#" -gt 0 ]; do
    if [ "$1" = "--" ]; then
      shift
      overrides=("$@")
      break
    fi
    excluded+=("$1")
    shift
  done
  tags=(project=agents-on-the-critical-path "layer=$layer" "generation=$generation")
  if [ "$layer" = platform ]; then
    local platform_profile="${CP_PLATFORM_PROFILE:-test}"
    [[ "$platform_profile" == test || "$platform_profile" == fidelity ]] || {
      echo "Invalid platform profile tag."
      return 1
    }
    tags+=("platformProfile=$platform_profile")
  fi
  if [ "$layer" = tier-b ]; then
    local host_stack_json host_principals host_secret_version host_tag_key host_tag_value
    host_secret_version="${CP_TIER_B_ADMIN_SECRET_VERSION:-}"
    if [ -n "$host_secret_version" ] &&
      [[ ! "$host_secret_version" =~ ^[A-Fa-f0-9]{32}$ ]]; then
      echo "Invalid Tier B administrator secret version tag." >&2
      return 1
    fi
    if host_stack_json="$(cp_capture_output az stack group show --name "$name" --resource-group "$resource_group" \
      -o json --only-show-errors)"; then
      jq -e '(.tags // {}) | type == "object" and all(.[]; type == "string")' \
        <<<"$host_stack_json" >/dev/null || {
        echo "Could not read the host stack tags." >&2
        return 1
      }
      host_principals="$(jq -er 'if (.tags // {} | has("cp-localbox-principals"))
        then .tags["cp-localbox-principals"] else "" end | select(type == "string")' \
        <<<"$host_stack_json")" || return 1
      if [ -n "$host_principals" ]; then
        [[ ${#host_principals} -le 256 && "$host_principals" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(,[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})*$ ]] || {
          echo "Invalid LocalBox principal tag." >&2; return 1;
        }
        tags+=("cp-localbox-principals=$host_principals")
      fi
      local saved_secret_version
      saved_secret_version="$(jq -er 'if (.tags // {} | has("cp-admin-secret-version"))
        then .tags["cp-admin-secret-version"] else "" end | select(type == "string")' \
        <<<"$host_stack_json")" || return 1
      if [ -n "$saved_secret_version" ]; then
        [[ "$saved_secret_version" =~ ^[A-Fa-f0-9]{32}$ ]] || {
          echo "Invalid Tier B administrator secret version tag." >&2
          return 1
        }
        if [ -n "$host_secret_version" ] && [ "$host_secret_version" != "$saved_secret_version" ]; then
          echo "Tier B administrator secret version does not match the host stack tag." >&2
          return 1
        fi
        host_secret_version="$saved_secret_version"
      fi
      while IFS= read -r -d '' host_tag_key && IFS= read -r -d '' host_tag_value; do
        tags+=("$host_tag_key=$host_tag_value")
      done < <(jq -jr '
        (.tags // {}) | to_entries[]
        | select((.key | ascii_downcase) as $key
            | ["project", "layer", "generation", "run", "createdat",
               "cp-localbox-principals", "cp-admin-secret-version"]
            | index($key) == null)
        | .key, "\u0000", .value, "\u0000"
      ' <<<"$host_stack_json")
    elif ! cp_is_not_found "$host_stack_json"; then
      echo "Could not read the host stack principal tag." >&2
      return 1
    fi
    [ -z "$host_secret_version" ] ||
      tags+=("cp-admin-secret-version=$host_secret_version")
  fi
  if [ -n "${CP_RUN_ID:-}" ]; then
    cp_run_id_ok "$CP_RUN_ID" || { echo "Invalid CP_RUN_ID."; return 1; }
    tags+=("run=$CP_RUN_ID")
  fi
  [ -z "${CP_CREATED_AT:-}" ] || tags+=("createdAt=$CP_CREATED_AT")
  if [ "$layer" = site ] && [ "${CP_SITE_ORIGIN:-}" = tier-a-run ]; then
    tags+=("origin=tier-a-run")
  fi
  args=(stack group create --name "$name" --resource-group "$resource_group"
    --template-file "$template" --parameters "@$parameter_file"
    --action-on-unmanage deleteAll --deny-settings-mode "$deny_mode")
  if [ "${#excluded[@]}" -gt 0 ]; then
    # The CLI takes the excluded actions as one value separated by spaces.
    args+=(--deny-settings-excluded-actions "${excluded[*]}")
  fi
  # The stack JSON is not printed: callers read outputs with cp_stack_output, and the
  # result comment has a size limit that the failure diagnostics need.
  args+=(--tags "${tags[@]}" --yes --only-show-errors --output none)
  if [ "${CP_STACK_NO_WAIT:-false}" = true ]; then
    marker="$(cp_stack_deployment_marker "$name" "$resource_group")" || return $?
    args+=(--no-wait)
  fi
  args+=("${overrides[@]}")
  status=0
  if [ "${CP_STACK_EXTERNAL_RETRY:-false}" = true ]; then
    CP_AZ_RETRY_NO_REPLAY=true CP_AZ_RETRY_TRANSIENT_EXIT=true az "${args[@]}" || status=$?
  else
    az "${args[@]}" || status=$?
  fi
  if (( status != 0 )); then
    if (( status != 75 )); then
      cp_report_stack_failure "$name" "$resource_group" >&2
    fi
    return "$status"
  fi
  if [ "${CP_STACK_NO_WAIT:-false}" = true ]; then
    status=0
    cp_stack_settle "$name" "$resource_group" "$marker" || status=$?
    if (( status != 0 )); then
      if (( status != 75 )); then
        cp_report_stack_failure "$name" "$resource_group" >&2
      fi
      return "$status"
    fi
    if [ "$CP_STACK_SETTLED_STATE" != succeeded ]; then
      printf 'Deployment stack %s ended in state %s.\n' "$name" "$CP_STACK_SETTLED_STATE" >&2
      cp_report_stack_failure "$name" "$resource_group" >&2
      return 1
    fi
  fi
}

cp_stack_down() {
  local name="$1" resource_group="$2" state marker status=0
  local -a args=(stack group delete --name "$name" --resource-group "$resource_group"
    --action-on-unmanage deleteAll --yes --only-show-errors)
  cp_stack_settle "$name" "$resource_group" || status=$?
  if (( status != 0 )); then
    if (( status != 75 )); then
      cp_report_stack_failure "$name" "$resource_group" >&2
    fi
    return "$status"
  fi
  state="$(cp_stack_state "$name" "$resource_group")" || return $?
  [[ "$state" != "not-found" ]] || return 0
  if [ "${CP_STACK_NO_WAIT:-false}" = true ]; then
    marker="$(cp_stack_deployment_marker "$name" "$resource_group")" || return $?
    marker="$marker|state:$state"
    args+=(--no-wait)
  fi
  az "${args[@]}" || status=$?
  if (( status != 0 )); then
    if (( status != 75 )); then
      cp_report_stack_failure "$name" "$resource_group" >&2
    fi
    return "$status"
  fi
  if [ "${CP_STACK_NO_WAIT:-false}" = true ]; then
    status=0
    cp_stack_settle "$name" "$resource_group" "$marker" || status=$?
    if (( status != 0 )); then
      if (( status != 75 )); then
        cp_report_stack_failure "$name" "$resource_group" >&2
      fi
      return "$status"
    fi
    if [ "$CP_STACK_SETTLED_STATE" != not-found ]; then
      printf 'Deployment stack %s ended in state %s.\n' "$name" "$CP_STACK_SETTLED_STATE" >&2
      cp_report_stack_failure "$name" "$resource_group" >&2
      return 1
    fi
  fi
}

cp_stack_output() {
  az stack group show --name "$1" --resource-group "$2" \
    --query "outputs.$3.value" -o json --only-show-errors
}

# Prints the provisioning state of a deployment stack in lower case (Azure returns, for example,
# succeeded, failed or deploying), not-found when the stack does not exist.
cp_stack_state() {
  local state
  if state="$(cp_capture_output az stack group show --name "$1" --resource-group "$2" \
    --query provisioningState -o tsv --only-show-errors)"; then
    state="${state:-unknown}"
    printf '%s\n' "${state,,}"
  elif cp_is_not_found "$state"; then
    if cp_is_resource_group_not_found "$state"; then
      printf 'Resource group %s was not found.\n' "$2" >&2
      return 1
    fi
    printf 'not-found\n'
  else
    printf 'Unable to read deployment stack state (code %s).\n' \
      "$(cp_az_error_code "$state")" >&2
    return 1
  fi
}

# Lists resources not managed by a remaining stack and role assignments with unknown principals.
cp_verify_empty_group() {
  local group="$1" group_data identity resources stacks managed assignments rows
  local name type principal_ids directory_objects directory_ids assignment principal role
  local vnets vnet_name peerings remote_id peer_state remote_result
  local group_id status=0
  if group_data="$(cp_capture_output az group show --name "$group" -o json --only-show-errors)"; then
    :
  elif cp_is_not_found "$group_data"; then
    printf 'Resource group %s is empty.\n' "$group"
    return 0
  else
    printf 'Could not read resource group %s: %s\n' "$group" \
      "$(cp_wait_error_message "$group_data")" >&2
    return 1
  fi
  identity="$(jq -er '.tags.cpPipelineIdentityName // "id-critical-path-github" |
    strings | select(test("^[A-Za-z0-9][A-Za-z0-9_-]{2,127}$"))' <<<"$group_data")" || {
    echo "The pipeline identity tag is invalid." >&2
    return 1
  }
  group_id="$(jq -er '.id | strings | select(length > 0)' <<<"$group_data")" || {
    echo "The resource group ID is missing." >&2
    return 1
  }
  resources="$(az resource list --resource-group "$group" -o json --only-show-errors)" || return 1
  stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)" || return 1
  jq -e 'type == "array" and all(.[]; (.id | type) == "string")' <<<"$stacks" >/dev/null || {
    echo "The deployment stack inventory is malformed." >&2
    return 1
  }
  jq -e 'type == "array" and all(.[]; (.id | type) == "string" and
    (.name | type) == "string" and (.type | type) == "string")' <<<"$resources" >/dev/null || {
    echo "The resource inventory is malformed." >&2
    return 1
  }
  managed="$(jq -c '[.[] | .resources[]?.id | strings | ascii_downcase]' <<<"$stacks")" || return 1
  rows="$(jq -r --argjson managed "$managed" --arg identity "${identity,,}" '
    ([$managed[] as $id | select($id | contains("/providers/microsoft.insights/components/")) | $id]) as $components |
    ([ $components[] | split("/") | last ]) as $component_names |
    .[] as $resource |
    if (($resource.type | ascii_downcase) == "microsoft.managedidentity/userassignedidentities"
        and ($resource.name | ascii_downcase) == $identity) then
      empty
    elif (($resource.type | ascii_downcase) ==
        "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials"
        and ($resource.name | ascii_downcase | startswith($identity + "/"))) then
      empty
    elif (($resource.type | ascii_downcase) == "microsoft.sql/servers/databases"
        and ($resource.name | ascii_downcase | endswith("/master") or . == "master")) then
      empty
    elif (($resource.type | ascii_downcase) == "microsoft.insights/actiongroups"
        and ($resource.name | ascii_downcase) == "application insights smart detection"
        and ($component_names | length) > 0) then
      empty
    elif (($resource.type | ascii_downcase) == "microsoft.alertsmanagement/smartdetectoralertrules"
        and any($component_names[]; ($resource.name | ascii_downcase) ==
          ("failure anomalies - " + ascii_downcase))) then
      empty
    elif (($resource.type | ascii_downcase) == "microsoft.compute/disks"
        and (($resource.managedBy // "" | ascii_downcase) as $owner
          | ($owner != "" and any($managed[]; . == $owner)))) then
      empty
    elif (($resource.type | ascii_downcase) == "microsoft.network/networkinterfaces"
        and ($resource.name | ascii_downcase | test("\\.nic\\.[0-9a-f-]{36}$"))
        and (($resource.name | ascii_downcase | sub("\\.nic\\.[0-9a-f-]{36}$"; "")) as $endpoint
          | $managed | any(endswith("/providers/microsoft.network/privateendpoints/" + $endpoint)))) then
      empty
    elif (($managed | index($resource.id | ascii_downcase)) == null) then
      [$resource.name, $resource.type] | @tsv
    else empty end' <<<"$resources")" || return 1
  if [ -n "$rows" ]; then
    status=1
    while IFS=$'\t' read -r name type; do
      printf 'Unmanaged resource: %s %s\n' "$type" "$name"
    done <<<"$rows"
  fi
  assignments="$(az role assignment list --scope "$group_id" --fill-principal-name false \
    -o json --only-show-errors)" || return 1
  principal_ids="$(jq -c --arg scope "${group_id,,}" '
    if type != "array" then error("Invalid role assignments") else
      [.[] | select((.scope // "" | ascii_downcase) == $scope)
        | .principalId // empty | strings | ascii_downcase
        | select(test("^[0-9a-f-]{36}$"))] | unique
    end' <<<"$assignments")" || return 1
  if [ "$(jq 'length' <<<"$principal_ids")" -gt 0 ]; then
    if directory_objects="$(az rest --method post \
      --url "https://graph.microsoft.com/v1.0/directoryObjects/getByIds" \
      --headers Content-Type=application/json --body "{\"ids\":$principal_ids}" \
      --only-show-errors 2>/dev/null)" &&
      jq -e 'type == "object" and (.value | type == "array")' \
        <<<"$directory_objects" >/dev/null 2>&1; then
      directory_ids="$(jq -c '[.value[] | .id | strings | ascii_downcase]' \
        <<<"$directory_objects")" || directory_ids='[]'
      rows="$(jq -r --arg scope "${group_id,,}" --argjson existing "$directory_ids" '
        .[] | select((.scope // "" | ascii_downcase) == $scope)
        | select((.principalId // "" | ascii_downcase) as $id
          | ($existing | index($id)) == null)
        | [(.roleDefinitionName // "unknown"), (.principalId // "unknown"),
           (.name // (.id // "" | split("/") | last) |
             if test("^[A-Za-z0-9-]{1,100}$") then . else "unknown" end)] | @tsv' \
        <<<"$assignments")" || return 1
      if [ -n "$rows" ]; then
        status=1
        while IFS=$'\t' read -r role principal assignment; do
          printf 'Orphaned role assignment: %s principal %s assignment %s\n' \
            "$role" "$principal" "$assignment"
        done <<<"$rows"
      fi
    else
      echo "Orphaned role assignments were not verified because directory object lookup was denied or unavailable."
    fi
  fi
  vnets="$(az network vnet list --resource-group "$group" -o json --only-show-errors)" || return 1
  jq -e 'type == "array" and all(.[]; (.name | type) == "string")' <<<"$vnets" >/dev/null || {
    echo "Virtual network inventory is malformed." >&2
    return 1
  }
  while IFS= read -r vnet_name; do
    [ -n "$vnet_name" ] || continue
    peerings="$(az network vnet peering list --resource-group "$group" --vnet-name "$vnet_name" \
      -o json --only-show-errors)" || return 1
    jq -e 'type == "array"' <<<"$peerings" >/dev/null || {
      printf 'Peering inventory for virtual network %s is malformed.\n' "$vnet_name" >&2
      return 1
    }
    while IFS=$'\t' read -r name remote_id peer_state; do
      [ -n "$name" ] || continue
      if [ "${peer_state,,}" = disconnected ]; then
        printf 'Disconnected virtual network peering: %s/%s remote %s\n' \
          "$vnet_name" "$name" "${remote_id:-unknown}"
        status=1
      elif [ -n "$remote_id" ]; then
        if remote_result="$(az network vnet show --ids "$remote_id" -o json \
          --only-show-errors 2>&1)"; then
          :
        elif cp_is_not_found "$remote_result"; then
          printf 'Virtual network peering has a missing remote network: %s/%s remote %s\n' \
            "$vnet_name" "$name" "$remote_id"
          status=1
        else
          printf 'Could not verify the remote network for peering %s/%s.\n' \
            "$vnet_name" "$name" >&2
          status=1
        fi
      fi
    done < <(jq -r '.[] | [(.name // ""), (.remoteVirtualNetwork.id // ""),
      (.peeringState // "")] | @tsv' <<<"$peerings")
  done < <(jq -r '.[].name' <<<"$vnets")
  if [ "$status" -eq 0 ]; then
    printf 'Resource group %s has no unmanaged resources or orphaned role assignments.\n' "$group"
  fi
  return "$status"
}

# Prints one tab-separated row per failed operation of a deployment and of the module
# deployments below it, at most four levels deep: resource type, name, status code, error code
# and the start of the error message.
cp_failed_operations() {
  local resource_group="$1" deployment="$2" depth="${3:-0}" messages="${4:-true}"
  local operations nested_group nested_name row_type row_name row_status row_code row_message
  (( depth < 4 )) || return 0
  operations="$(az deployment operation group list --resource-group "$resource_group" \
    --name "$deployment" -o json --only-show-errors 2>/dev/null)" || return 0
  jq -r --arg messages "$messages" '
    def inner_failure_code:
      . as $error
      | if ($error.code // "") == "ResourceDeploymentFailure" then
          ([$error.details[]? | inner_failure_code | select(. != "-")][0] // $error.code)
        else $error.code // "-"
        end;
    .[]? | select(.properties.provisioningState == "Failed")
    | select(.properties.targetResource.resourceType != "Microsoft.Resources/deployments")
    | [(.properties.targetResource.resourceType // "-"),
      (.properties.targetResource.resourceName // "-"),
      (.properties.statusCode // "-" | tostring),
      (.properties.statusMessage.error | inner_failure_code | tostring)] +
      (if $messages == "true" then
        [((.properties.statusMessage.error.message // "") | tostring
          | gsub("[\t\r\n|`]"; " "))]
       else [] end) | @tsv' <<<"$operations" 2>/dev/null |
    while IFS=$'\t' read -r row_type row_name row_status row_code row_message; do
      if [ "$messages" = true ]; then
        row_message="$(cp_wait_error_message "$row_message" | tr '|`' '  ')"
        printf '%s\t%s\t%s\t%s\t%s\n' "$row_type" "$row_name" "$row_status" "$row_code" "$row_message"
      else
        printf '%s\t%s\t%s\t%s\n' "$row_type" "$row_name" "$row_status" "$row_code"
      fi
    done || true
  while IFS=$'\t' read -r nested_group nested_name; do
    [ -n "$nested_name" ] || continue
    cp_failed_operations "$nested_group" "$nested_name" "$((depth + 1))" "$messages"
  done < <(jq -r '.[]? | select(.properties.provisioningState == "Failed"
      and .properties.targetResource.resourceType == "Microsoft.Resources/deployments")
    | (.properties.targetResource.id // "") | split("/") | select(length >= 9)
    | [.[4], .[8]] | @tsv' <<<"$operations" 2>/dev/null || true)
}

# Lists the failed resource operations of a stack's last deployment, at most 20 rows.
cp_report_stack_failure() {
  local stack="$1" resource_group="$2" deployment_id deployment_group deployment_name rows
  local messages="${3:-true}"
  deployment_id="$(az stack group show --name "$stack" --resource-group "$resource_group" \
    --query deploymentId -o tsv --only-show-errors 2>/dev/null)" || deployment_id=""
  if [[ "$deployment_id" =~ ^/subscriptions/[^/]+/resourceGroups/([^/]+)/providers/Microsoft\.Resources/deployments/([^/]+)$ ]]; then
    deployment_group="${BASH_REMATCH[1]}"
    deployment_name="${BASH_REMATCH[2]}"
  else
    echo "The deployment of the stack could not be read."
    return 0
  fi
  rows="$(cp_failed_operations "$deployment_group" "$deployment_name" 0 "$messages" | head -n 20)" || true
  if [ -z "$rows" ]; then
    echo "No failed deployment operations were found."
    return 0
  fi
  if [ "$messages" = true ]; then
    printf '%s\n' "$rows" | cp_table "Resource type" "Name" "Status" "Code" "Message"
  else
    printf '%s\n' "$rows" | cp_table "Resource type" "Name" "Status" "Code"
  fi
}

cp_az_extension() {
  local name="$1" version="$2" installed
  installed="$(az extension show --name "$name" --query version -o tsv --only-show-errors 2>/dev/null || true)"
  [ "$installed" = "$version" ] && return 0
  [ -z "$installed" ] || az extension remove --name "$name" --only-show-errors
  az extension add --name "$name" --version "$version" --yes --only-show-errors
}

# Prints the step and code of a failed step line of a test job. The node tools pass only fixed
# step names and codes of lower-case letters, digits and hyphens; any other value is withheld.
cp_failed_step_message() {
  local step code
  step="$(jq -r '.step // empty' <<<"$1" 2>/dev/null || true)"
  code="$(jq -r '.code // empty' <<<"$1" 2>/dev/null || true)"
  [[ "$step" =~ ^[a-z-]{1,32}$ ]] || step=withheld
  if [ -n "$code" ] && [[ ! "$code" =~ ^[a-z0-9-]{1,64}$ ]]; then code=withheld; fi
  printf 'The test job reported the step %s as failed (%s).\n' "$step" "${code:-no code}"
}

cp_section() {
  printf '\n## %s\n\n' "$1"
}

cp_table() {
  local -a headers=("$@")
  local index data row
  data="$(cat)"
  printf '|'
  for index in "${!headers[@]}"; do printf ' %s |' "${headers[index]}"; done
  printf '\n|'
  for _ in "${headers[@]}"; do printf ' --- |'; done
  printf '\n'
  if [ -z "$data" ]; then
    printf '| none |'
    for ((index = 1; index < ${#headers[@]}; index++)); do printf '  |'; done
    printf '\n'
    return
  fi
  while IFS= read -r row; do
    printf '| %s |\n' "${row//$'\t'/ | }"
  done <<< "$data"
}

cp_fail() {
  echo "$1"
  exit 1
}

cp_release_read() (
  set -euo pipefail
  local version="${1:-}" kind="${2:-}" outputs registry client_id machine state response summary
  local marker_output parsed platform_repository release_repository
  local started_machine="" status
  cp_release_version_valid "$version" || {
    echo "Invalid release version." >&2
    return 1
  }
  [[ "$kind" == site || "$kind" == images ]] || return 1
  cp_init || return 1
  cp_interrupt_init || return $?
  if [ "${CP_DEADLINE:-0}" -eq 0 ]; then
    cp_deadline 20
  fi
  cleanup() {
    status=$?
    trap - EXIT
    if [ -n "$started_machine" ]; then
      local remaining
      remaining="$(cp_remaining)"
      if (( remaining > 0 )); then
        cp_bounded az vm "$started_machine" --resource-group "$RG_PLATFORM" --name "$machine" \
          --output none --only-show-errors >/dev/null 2>&1 || status=1
      else
        status=1
      fi
    fi
    cp_interrupt_cleanup
    exit "$status"
  }
  run_bounded() {
    local remaining
    remaining="$(cp_remaining)"
    (( remaining > 0 )) || return 124
    cp_bounded "$@"
  }
  trap cleanup EXIT
  trap 'cp_interrupt_request; exit 75' TERM INT

  outputs="$(run_bounded az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs --output json --only-show-errors 2>/dev/null)" || {
    echo "Could not read platform outputs for the release." >&2
    return 1
  }
  registry="$(jq -er '.registryLoginServer.value | strings | select(length > 0)' <<<"$outputs")" &&
    client_id="$(jq -er '.buildIdentityClientId.value | strings | select(length > 0)' <<<"$outputs")" &&
    machine="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs")" || {
    echo "Required release platform outputs are missing." >&2
    return 1
  }
  [[ "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ &&
    "$client_id" =~ ^[0-9a-fA-F-]{36}$ ]] || {
    echo "Required release platform outputs are invalid." >&2
    return 1
  }
  cp_build_machine_lease "$RG_PLATFORM" "$machine" || return $?
  cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$machine" "release-summary-$kind" ||
    return $?
  platform_repository="oci://$registry/releases/platform"
  release_repository="oci://$registry/releases/local-zone"
  release_machine_state() {
    local output
    if ! state="$(cp_capture_output run_bounded az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$machine" \
      --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
      --output tsv --only-show-errors)"; then
      output="$state"
      if cp_wait_transient_error "$output"; then
        echo 'ERROR: (ServiceUnavailable)' >&2
      else
        echo 'ERROR: build machine state unavailable' >&2
      fi
      return 2
    fi
    case "$state" in
      PowerState/running|PowerState/stopped|PowerState/deallocated) printf '%s\n' "$state"; return 0 ;;
      PowerState/starting|PowerState/stopping|PowerState/deallocating) printf '%s\n' "$state"; return 1 ;;
      *) return 0 ;;
    esac
  }
  cp_wait_progress "build machine power state" "${CP_STALL_SECONDS:-1200}" \
    release_machine_state >&2 || return $?
  case "$state" in
    PowerState/deallocated|PowerState/stopped)
      if [ "$state" = PowerState/stopped ]; then started_machine=stop; else started_machine=deallocate; fi
      run_bounded az vm start --resource-group "$RG_PLATFORM" --name "$machine" \
        --output none --only-show-errors >/dev/null 2>&1 || {
        echo "Could not start build machine." >&2
        return 1
      }
      ;;
    PowerState/running) ;;
    *)
      echo "Build machine state is unavailable." >&2
      return 1
      ;;
  esac

  # A build machine that has just started can fail the first read (for example while its
  # managed identity endpoint is not ready yet), so a failed or invalid read is repeated up to
  # CP_RELEASE_READ_ATTEMPTS times, CP_RELEASE_READ_PAUSE seconds apart, within the deadline.
  local root attempt=1 problem read_status remaining probe_shape=""
  local attempts="${CP_RELEASE_READ_ATTEMPTS:-3}" pause="${CP_RELEASE_READ_PAUSE:-30}"
  [[ "$attempts" =~ ^[1-9][0-9]*$ ]] || attempts=3
  [[ "$pause" =~ ^[0-9]+$ ]] || pause=30
  # Tier B must not replay a run-command invocation.
  [ "${CP_AZ_RETRY:-false}" != true ] || attempts=1
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  while :; do
    summary=""
    probe_shape=""
    remaining="$(cp_remaining)"
    if (( remaining > 86400 )); then remaining=86400; fi
    if (( remaining > 0 )) &&
      response="$(CP_VM_RUN_COMMAND_TIMEOUT_SECONDS="$remaining" \
        CP_VM_RUN_COMMAND_CAPTURE_DIAGNOSTIC=true cp_vm_run_command \
        "$RG_PLATFORM" "$machine" "release-summary-$kind" \
        "@$root/scripts/build/read-summary.sh" \
        --parameters "arg1=$registry" "arg2=$version" "arg3=$client_id" "arg4=$kind" \
        "arg5=$platform_repository" "arg6=$release_repository")"; then
      marker_output="$(jq -er '
        .value | select(type == "array" and length == 1) | .[0] |
        select(.code == "ProvisioningState/succeeded") | .message | strings |
        capture("(?s)^(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>.*)\\n\\n?\\[stderr\\]\\n$") | .out
      ' <<<"$response" 2>/dev/null)" || marker_output=""
      parsed="$(printf '%s\n' "$marker_output" |
        cp_release_parse_markers "$kind" 2>/dev/null)" || parsed=""
      if [ -n "$parsed" ]; then
        summary="$(printf '%s\n' "$parsed" |
          cp_release_summary_from_markers "$kind" "$registry" \
            "$platform_repository" "$release_repository" 2>/dev/null)" || summary=""
      else
        summary=""
      fi
      [ -z "$summary" ] || break
      problem="The build machine returned an invalid release summary."
    else
      read_status=$?
      case "$response" in
        "The run command response is not JSON." | \
          "The run command response holds no status.")
          probe_shape="$response"
          response=""
          problem="The build machine returned an invalid release summary."
          ;;
        *)
          response=""
          probe_shape=""
          problem="The release summary could not be read on the build machine."
          ;;
      esac
      (( remaining > 0 )) || read_status=75
      if (( read_status == 75 )); then
        if (( attempt > 1 )); then
          echo "$problem" >&2
          printf 'Release summary read attempts: %s.\n' "$attempt" >&2
        fi
        return 75
      fi
      if (( read_status >= 128 )); then
        echo "$problem" >&2
        if (( attempt > 1 )); then
          printf 'Release summary read attempts: %s.\n' "$attempt" >&2
        fi
        return "$read_status"
      fi
    fi
    if (( attempt >= attempts )) || (( $(cp_remaining) <= pause )); then
      echo "$problem" >&2
      if [ -n "$probe_shape" ]; then
        printf '%s\n' "$probe_shape" >&2
      elif [ -n "$response" ]; then
        cp_release_read_shape "$response" >&2
        cp_release_read_errors "$response" "$registry" >&2
      fi
      if (( attempt > 1 )); then
        printf 'Release summary read attempts: %s.\n' "$attempt" >&2
      fi
      return 1
    fi
    attempt=$((attempt + 1))
    cp_sleep "$pause" || return $?
  done
  printf '%s\n' "$summary"
)

# Describes the shape of a run command response that held no valid release summary: the status
# code and the number of non-empty standard output and standard error lines. It never prints
# the standard output itself.
cp_release_read_shape() {
  jq -r '
    def lines_in: split("\n") | map(select(length > 0)) | length;
    (.value? // null) as $value
    | if ($value | type) != "array" or ($value | length) == 0 then
        "The run command response holds no status."
      else
        ($value[0].code // "unknown" | tostring | gsub("[^A-Za-z0-9/._-]"; "")) as $code
        | ($value[0].message // "" | tostring) as $message
        | ($message | index("[stdout]")) as $out
        | ($message | index("[stderr]")) as $err
        | (if $out != null and $err != null and $err > $out
            then $message[($out + 8):$err] else "" end) as $stdout
        | (if $err != null then $message[($err + 8):] else "" end) as $stderr
        | "Run command status: \($code); output lines: \($stdout | lines_in); "
          + "error output lines: \($stderr | lines_in)."
      end
  ' <<<"$1" 2>/dev/null || echo "The run command response is not JSON."
}

# Prints the last five non-empty standard error lines of a run command response that held no
# valid release summary, shortened and masked like the build step diagnostics: anything that
# looks like a token, a long encoded value or an identifier, and the registry name, are replaced.
cp_release_read_errors() {
  local registry="${2:-}" name
  name="${registry%%.*}"
  jq -r '
    ((try .value[0].message catch null) // "") | tostring
    | (try capture("(?s)(?:^|\\n)\\[stdout\\]\\n(?<body>.*)").body catch "")
    | if startswith("[stderr]\n") then .[9:]
      else (rindex("\n[stderr]\n")) as $err
        | if $err == null then "" else .[($err + 10):] end
      end
  ' <<<"$1" 2>/dev/null | sed '/^[[:space:]]*$/d' | tail -n 5 |
    sed -E 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)*/<token>/g;
      s/[A-Za-z0-9+\/=_-]{40,}/<redacted>/g;
      s/[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}/<id>/g' |
    if [[ "$name" =~ ^[a-z0-9-]+$ ]]; then sed "s/$name/<registry>/g"; else cat; fi |
    cut -c1-240 |
    sed 's/^/Build machine error: /' || true
}

# Prints the Azure side of the Container insights setup of a connected cluster: the provisioning
# state and installed version of the Azure Monitor extension, the names of its configuration
# settings, the code and level of each of its statuses, and the data collection rule associations
# of the cluster with the name of their rule. Setting values and status messages are not printed.
cp_monitoring_state() {
  local cluster_id="${1:-}" extension associations
  [[ "$cluster_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || return 1
  extension="$(az rest --method get --only-show-errors \
    --url "${cluster_id}/providers/Microsoft.KubernetesConfiguration/extensions/azuremonitor-containers?api-version=2025-03-01" \
    -o json 2>/dev/null || echo '{}')"
  associations="$(az rest --method get --only-show-errors \
    --url "${cluster_id}/providers/Microsoft.Insights/dataCollectionRuleAssociations?api-version=2024-03-11" \
    -o json 2>/dev/null || echo '{}')"
  {
    jq -r '["extension", "azuremonitor-containers",
        ((.properties.provisioningState // "absent") + ", "
          + (.properties.currentVersion // "no installed version"))] | @tsv' <<<"$extension"
    jq -r '["extension settings", "keys",
        ((.properties.configurationSettings // {}) | keys | join(" ")
          | if . == "" then "none" else . end)] | @tsv' <<<"$extension"
    jq -r '(.properties.statuses // [])[] |
        ["extension status", (.code // "unknown"), (.level // "unknown")] | @tsv' <<<"$extension"
    jq -r '(.value // [])[] | ["association", (.name // "unknown"),
        ((.properties.dataCollectionRuleId // "") | split("/") | last
          | if . == null or . == "" then "no rule" else . end)] | @tsv' <<<"$associations"
  } | { grep -E $'^(extension|extension settings|extension status|association)\t[A-Za-z0-9 ._:/-]{1,80}\t[A-Za-z0-9 ._,:-]{1,160}$' || true; } |
    cp_table "Monitoring" "Item" "Value"
}

# Runs a command with the remaining time of the command's deadline as its time limit.
cp_bounded() {
  local remaining
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 124
  if (( ${CP_DEADLINE:-0} == 0 )); then
    "$@"
    return $?
  fi
  if [ "${1:-}" = az ] && [ "${CP_AZ_RETRY:-false}" = true ] &&
    declare -F az >/dev/null; then
    shift
    timeout "$remaining" bash -c 'az "$@"' -- "$@"
    return $?
  fi
  timeout "$remaining" "$@"
}

# Prints the Azure side of the path from the build machine to the registry's private endpoint
# after a failed registry login or machine check: the state of each private endpoint connection of the registry,
# whether the private DNS record of the login server holds exactly the private endpoint's
# addresses for it, and the source and next hop type of the build machine's effective route to
# those addresses. No address, name or identifier is printed.
cp_registry_path_state() {
  local login="$1" machine="$2" name registry_id connections endpoint_ids endpoint_id nic_ids nic_id nic
  local endpoint_addresses="" record_addresses build_nic routes rows=""
  name="${login%%.*}"
  [[ "$login" =~ ^[a-z0-9-]+\.azurecr\.io$ && -n "$machine" ]] || return 1
  registry_id="$(cp_bounded az acr show --resource-group "$RG_PLATFORM" --name "$name" \
    --query id --output tsv --only-show-errors 2>/dev/null)" || registry_id=""
  [[ "$registry_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || return 1
  connections="$(cp_bounded az network private-endpoint-connection list --id "$registry_id" \
    --output json --only-show-errors 2>/dev/null)" || connections='unavailable'
  rows+="private endpoint connections"$'\t'"$(jq -r '
    [.[]? | (.properties.privateLinkServiceConnectionState.status // "unknown") | tostring
      | gsub("[^A-Za-z]"; "")] | if length == 0 then "none" else join(" ") end
  ' <<<"$connections" 2>/dev/null || echo unavailable)"$'\n'
  endpoint_ids="$(jq -r '.[]?.properties.privateEndpoint.id // empty' <<<"$connections" \
    2>/dev/null)" || endpoint_ids=""
  while IFS= read -r endpoint_id; do
    [[ "$endpoint_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || continue
    nic_ids="$(cp_bounded az network private-endpoint show --ids "$endpoint_id" \
      --query 'networkInterfaces[].id' --output tsv --only-show-errors 2>/dev/null)" || nic_ids=""
    while IFS= read -r nic_id; do
      [[ "$nic_id" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] || continue
      nic="$(cp_bounded az network nic show --ids "$nic_id" --output json \
        --only-show-errors 2>/dev/null)" || continue
      endpoint_addresses+="$(jq -r --arg login "$login" '
        .ipConfigurations[]? | select((.privateLinkConnectionProperties.fqdns // [])
          | index($login)) | .privateIPAddress // empty' <<<"$nic" 2>/dev/null)"$'\n'
    done <<<"$nic_ids"
  done <<<"$endpoint_ids"
  endpoint_addresses="$(awk 'NF' <<<"$endpoint_addresses" | sort -u)"
  if ! record_addresses="$(cp_capture_output cp_bounded az network private-dns record-set a show \
    --resource-group "$RG_PLATFORM" --zone-name privatelink.azurecr.io --name "$name" \
    --query 'aRecords[].ipv4Address' --output tsv --only-show-errors)"; then
    if cp_is_not_found "$record_addresses"; then
      rows+="private DNS record"$'\t'"missing"$'\n'
    else
      rows+="private DNS record"$'\t'"unavailable"$'\n'
    fi
  else
    record_addresses="$(awk 'NF' <<<"$record_addresses" | sort -u)"
    if [ -z "$record_addresses" ]; then
      rows+="private DNS record"$'\t'"missing"$'\n'
    elif [ -z "$endpoint_addresses" ]; then
      rows+="private DNS record"$'\t'"no endpoint address to compare"$'\n'
    elif [ "$record_addresses" = "$endpoint_addresses" ]; then
      rows+="private DNS record"$'\t'"matches the private endpoint"$'\n'
    else
      rows+="private DNS record"$'\t'"differs from the private endpoint"$'\n'
    fi
  fi
  build_nic="$(cp_bounded az vm show --resource-group "$RG_PLATFORM" --name "$machine" \
    --query 'networkProfile.networkInterfaces[0].id' --output tsv --only-show-errors \
    2>/dev/null)" || build_nic=""
  if [[ "$build_nic" =~ ^/subscriptions/[A-Za-z0-9/._-]+$ ]] && [ -n "$endpoint_addresses" ]; then
    routes="$(cp_bounded az network nic show-effective-route-table --ids "$build_nic" \
      --output json --only-show-errors 2>/dev/null)" || routes='unavailable'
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

if ! declare -F cp_release_summary >/dev/null; then
  cp_release_summary() {
    cp_release_read "${1:-}" site
  }
fi

if ! declare -F cp_release_images >/dev/null; then
  cp_release_images() {
    local summary
    summary="$(cp_release_read "${1:-}" images)" || return 1
    jq -ce '
      .images as $images
      | ["workflow-host", "exchange-relay", "notification-service", "partner-exchange"] as $names
      | select(all($names[]; ($images[.] | type == "string" and
          test("^[a-z0-9-]+\\.azurecr\\.io/[a-z0-9-]+@sha256:[0-9a-f]{64}$"))))
      | reduce $names[] as $name ({}; .[$name] = $images[$name])
    ' <<<"$summary"
  }
fi
