#!/usr/bin/env bash
# Usage: ./deploy.sh platform-up [fidelity] [--force]
# Creates or updates cp-platform; fidelity deployments can take 30 to 45 minutes.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_platform.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PATH="$root/.tools/bin:$PATH"
export PATH
# The storage type of the build machine's OS disk in infra/platform/modules/build-machine.bicep.
BUILD_DISK_TYPE=Premium_LRS

build_parameters() {
  local generation="$1" destination="$2" profile="$3" bicep_bin="${CP_BICEP_BIN:-bicep}"
  if ! AZURE_LOCATION="$CP_LOCATION" CP_GENERATION="$generation" \
    "$bicep_bin" build-params "$root/infra/platform/$profile.bicepparam" --stdout 2>/dev/null |
    jq -er '.parametersJson | select(type == "string" and length > 0)' \
      >"$destination" 2>/dev/null; then
    cp_fail "Could not compile platform parameters."
  fi
}

temporary_files=()

new_temporary_file() {
  new_temporary_file_path="$(mktemp)"
  chmod 600 "$new_temporary_file_path"
  temporary_files+=("$new_temporary_file_path")
}

cleanup_platform_files() {
  local path
  for path in "${temporary_files[@]}"; do
    rm -f -- "$path"
  done
}

deployer_principal_id() {
  local account user_type account_name principal_id
  account="$(az account show -o json --only-show-errors)" ||
    cp_fail "Could not read the signed-in Azure principal."
  user_type="$(jq -er '.user.type | select(. == "user" or . == "servicePrincipal")' \
    <<<"$account")" || cp_fail "The signed-in Azure principal type is unavailable."
  case "$user_type" in
    user) DEPLOYER_PRINCIPAL_TYPE=User ;;
    servicePrincipal) DEPLOYER_PRINCIPAL_TYPE=ServicePrincipal ;;
  esac
  if [ -n "${CP_DEPLOYER_OBJECT_ID:-}" ]; then
    principal_id="$CP_DEPLOYER_OBJECT_ID"
  else
    case "$user_type" in
      user)
        principal_id="$(az ad signed-in-user show --query id -o tsv --only-show-errors)" ||
          cp_fail "Could not read the signed-in user object ID."
        ;;
      servicePrincipal)
        account_name="$(jq -er '.user.name | select(type == "string" and length > 0)' \
          <<<"$account")" || cp_fail "The signed-in service principal ID is unavailable."
        principal_id="$(az ad sp show --id "$account_name" --query id -o tsv --only-show-errors)" ||
          cp_fail "Could not read the signed-in service principal object ID; set CP_DEPLOYER_OBJECT_ID."
        ;;
    esac
  fi
  [[ "$principal_id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]] ||
    cp_fail "The signed-in Azure principal object ID is invalid."
  printf '%s\t%s\n' "$principal_id" "$DEPLOYER_PRINCIPAL_TYPE"
}

ensure_role() {
  local principal_id="$1" principal_type="$2" group_id="$3" role="$4" exists
  exists="$(az role assignment list --assignee-object-id "$principal_id" --scope "$group_id" \
    --query "[?roleDefinitionName=='$role'].id | [0]" -o tsv --only-show-errors)"
  if [ -z "$exists" ] || [ "$exists" = "None" ]; then
    az role assignment create --assignee-object-id "$principal_id" \
      --assignee-principal-type "$principal_type" --role "$role" --scope "$group_id" \
      --output none --only-show-errors
  fi
}

deployer_is_owner() {
  local owner_assignment
  owner_assignment="$(az role assignment list --assignee-object-id "$1" --scope "$2" \
    --include-inherited --query "[?roleDefinitionName=='Owner'].id | [0]" \
    -o tsv --only-show-errors)" || cp_fail "Could not check the deployer's Owner role."
  [ -n "$owner_assignment" ] && [ "$owner_assignment" != "None" ]
}

update_stack() {
  local parameters_file="$1" generation="$2" profile="$3" remaining status
  local stack_no_wait="${CP_STACK_NO_WAIT:-false}"
  [ "$profile" != fidelity ] || stack_no_wait=true
  if [ "$profile" = fidelity ]; then
    CP_NEW_GENERATION="${generation#g}" CP_STACK_NO_WAIT=true \
      CP_STACK_RESUME_ACTIVE=true CP_PLATFORM_PROFILE="$profile" \
      cp_stack_up cp-platform "$RG_PLATFORM" "$root/infra/platform/main.bicep" \
      "$parameters_file" "$PLATFORM_DENY_SETTINGS_MODE" \
      "${PLATFORM_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}" -- \
      --action-on-unmanage "$PLATFORM_ACTION_ON_UNMANAGE"
    return $?
  fi
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 75
  if CP_NEW_GENERATION="${generation#g}" CP_STACK_NO_WAIT="$stack_no_wait" \
    CP_PLATFORM_PROFILE="$profile" \
    timeout "$remaining" bash -c '
    source "$1"
    shift
    cp_stack_up "$@"
  ' bash "$root/scripts/azure-ops.d/lib.sh" cp-platform "$RG_PLATFORM" \
    "$root/infra/platform/main.bicep" "$parameters_file" "$PLATFORM_DENY_SETTINGS_MODE" \
    "${PLATFORM_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}" -- \
    --action-on-unmanage "$PLATFORM_ACTION_ON_UNMANAGE"; then
    return 0
  else
    status=$?
    [ "$status" -ne 124 ] || return 75
    return "$status"
  fi
}

deployed_platform_profile() {
  local result
  if result="$(cp_capture_output az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query tags.platformProfile -o tsv --only-show-errors)"; then
    case "$result" in
      fidelity|test) printf '%s\n' "$result" ;;
      None|"") printf '%s\n' test ;;
      *) echo "The deployed platform profile is invalid." >&2; return 1 ;;
    esac
  elif cp_is_not_found "$result"; then
    printf '%s\n' test
  else
    printf 'Could not read the deployed platform profile (code %s).\n' \
      "$(cp_az_error_code "$result")" >&2
    return 1
  fi
}

ensure_pull_token_password() {
  local outputs="$1" registry_login_server key_vault_id token_name secret_resource_id
  local secret_details secret_exists current_expiry now_epoch renewal_threshold
  local secret_state expiry_epoch expiry_date credentials_file password_file body_file
  local token_details token_passwords
  registry_login_server="$(jq -er '.registryLoginServer.value | strings' <<<"$outputs")"
  key_vault_id="$(jq -er '.keyVaultId.value | strings' <<<"$outputs")"
  token_name="$(jq -er '.pullTokenName.value | strings' <<<"$outputs")"
  secret_resource_id="${key_vault_id}/secrets/registry-pull-password"
  now_epoch="$(date -u +%s)"
  renewal_threshold=$((now_epoch + 10 * 24 * 60 * 60))

  # Every stack update deploys the token again, and Azure Container Registry removes the
  # passwords of a token that is deployed again, so the stored password may no longer exist.
  token_details="$(az acr token show --name "$token_name" \
    --registry "${registry_login_server%%.*}" --resource-group "$RG_PLATFORM" \
    --output json --only-show-errors)" || cp_fail "Could not read the site pull token."
  token_passwords="$(jq -r '[.credentials.passwords[]? | select(.name == "password1")] | length' \
    <<<"$token_details")" || cp_fail "Could not read the site pull token."

  if secret_details="$(cp_capture_output az resource show --ids "$secret_resource_id" \
    --api-version 2023-07-01 --query '{name:name,expiry:properties.attributes.exp}' \
    --output json --only-show-errors)"; then
    secret_exists="$(jq -r '.name // empty' <<<"$secret_details")"
    current_expiry="$(jq -r '.expiry // empty' <<<"$secret_details")"
  elif cp_is_not_found "$secret_details"; then
    secret_exists=""
    current_expiry=""
  else
    cp_fail "Could not read the site pull token secret attributes."
  fi

  if [ -n "$secret_exists" ] && [[ "$current_expiry" =~ ^[0-9]+$ ]] &&
    (( current_expiry > renewal_threshold )) && [ "$token_passwords" = 1 ]; then
    secret_state="current"
    expiry_epoch="$current_expiry"
  else
    if [ -z "$secret_exists" ]; then
      secret_state="created"
    elif [ "$token_passwords" != 1 ]; then
      secret_state="regenerated"
    else
      secret_state="renewed"
    fi
    expiry_epoch="$(date -u -d '+30 days' +%s)"
    expiry_date="$(date -u -d "@$expiry_epoch" '+%Y-%m-%dT%H:%M:%SZ')"
    new_temporary_file
    credentials_file="$new_temporary_file_path"
    new_temporary_file
    password_file="$new_temporary_file_path"
    new_temporary_file
    body_file="$new_temporary_file_path"

    if ! az acr token credential generate --name "$token_name" \
      --registry "${registry_login_server%%.*}" --resource-group "$RG_PLATFORM" \
      --password1 --expiration-in-days 30 --output json --only-show-errors \
      >"$credentials_file"; then
      cp_fail "Could not renew the site pull token password."
    fi
    if ! jq -er '.passwords[] | select(.name == "password1") | .value | strings | select(length > 0)' \
      "$credentials_file" >"$password_file"; then
      cp_fail "Could not read the generated site pull token password."
    fi
    jq -n --rawfile value "$password_file" --argjson expiry "$expiry_epoch" \
      '{properties:{value:($value | sub("\\n$";"")),attributes:{enabled:true,exp:$expiry}}}' \
      >"$body_file"
    az rest --method put \
      --url "https://management.azure.com${secret_resource_id}?api-version=2023-07-01" \
      --headers Content-Type=application/json --body "@$body_file" \
      --output none --only-show-errors
  fi

  expiry_date="$(date -u -d "@$expiry_epoch" '+%Y-%m-%d')"
  pull_token_status_row="$(printf '%s\t%s (%s)' registry-pull-password "$secret_state" "$expiry_date")"
}

# The OS disk of the deallocated build machine can be changed to another storage type outside
# the stack, for example by cost automation of the subscription. Azure refuses a stack update
# that would change the type back through the virtual machine, so the disk gets the type of the
# template first. The machine must be deallocated for this change. Without a name prefix in the
# parameters the machine name is unknown, and the check is left to the stack update.
restore_build_disk() {
  local parameters_file="$1" name_prefix machine_name disk_id sku remaining
  build_disk_status_row="$(printf 'build machine disk\t%s' unchanged)"
  name_prefix="$(jq -r '.parameters.namePrefix.value // empty | strings' "$parameters_file")" ||
    cp_fail "The platform parameters could not be read."
  if ! [[ "$name_prefix" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,30}$ ]]; then
    build_disk_status_row="$(printf 'build machine disk\t%s' 'not checked')"
    return 0
  fi
  machine_name="vm-${name_prefix}-build"
  disk_id="$(az vm show --resource-group "$RG_PLATFORM" --name "$machine_name" \
    --query storageProfile.osDisk.managedDisk.id -o tsv --only-show-errors 2>/dev/null)" ||
    return 0
  [[ "$disk_id" =~ ^/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\.Compute/disks/[^/]+$ ]] ||
    return 0
  sku="$(az disk show --ids "$disk_id" --query sku.name -o tsv --only-show-errors)" ||
    cp_fail "Could not read the build machine disk."
  [[ "$sku" =~ ^[A-Za-z]+_[A-Z]+$ ]] || cp_fail "The build machine disk type is unavailable."
  [ "$sku" != "$BUILD_DISK_TYPE" ] || return 0
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The build machine disk update exceeded its deadline."
  timeout "$remaining" az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine_name" \
    --output none --only-show-errors || cp_fail "Could not deallocate the build machine."
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The build machine disk update exceeded its deadline."
  timeout "$remaining" az disk update --ids "$disk_id" --sku "$BUILD_DISK_TYPE" \
    --output none --only-show-errors || cp_fail "Could not restore the build machine disk type."
  build_disk_status_row="$(printf 'build machine disk\trestored from %s' "$sku")"
}

preflight_build_disk_name() {
  local parameters_file="$1" name_prefix disk_name resources owner
  name_prefix="$(jq -er '.parameters.namePrefix.value | strings |
    select(test("^[A-Za-z0-9][A-Za-z0-9-]{0,30}$"))' "$parameters_file" 2>/dev/null)" || {
    build_disk_status_row="$(printf 'build machine disk\t%s' 'not checked')"
    return 0
  }
  disk_name="vm-${name_prefix}-build-disk-os-01"
  resources="$(az resource list --resource-group "$RG_PLATFORM" -o json --only-show-errors)" ||
    cp_fail "Could not check for an orphaned build machine disk."
  jq -e 'type == "array" and all(.[]; (.id | type) == "string" and
    (.name | type) == "string" and (.type | type) == "string")' <<<"$resources" >/dev/null ||
    cp_fail "The platform resource inventory is malformed."
  owner="$(jq -r --arg name "$disk_name" '
    [.[] | select((.type | ascii_downcase) == "microsoft.compute/disks" and
      (.name | ascii_downcase) == ($name | ascii_downcase))
      | (.managedBy // "")] | first // ""' <<<"$resources")" ||
    cp_fail "Could not inspect the build machine disk owner."
  if [ -z "$owner" ]; then
    if jq -e --arg name "$disk_name" '
      any(.[]; (.type | ascii_downcase) == "microsoft.compute/disks" and
        (.name | ascii_downcase) == ($name | ascii_downcase))
    ' <<<"$resources" >/dev/null; then
      printf 'Unowned build machine disk %s blocks platform deployment.\n' "$disk_name" >&2
      echo "Confirm the disk is unused, remove it, then retry ./deploy.sh platform-up." >&2
      return 1
    fi
  fi
}

deallocate_build_machine() {
  local outputs="$1" machine_name power_state remaining
  machine_name="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs")" ||
    cp_fail "The build machine name is missing from platform outputs."
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || cp_fail "The build machine power state check exceeded its deadline."
  power_state="$(timeout "$remaining" az vm get-instance-view --resource-group "$RG_PLATFORM" \
    --name "$machine_name" --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    --output tsv --only-show-errors)" || cp_fail "Could not read the build machine power state."
  case "$power_state" in
    PowerState/deallocated) ;;
    PowerState/running|PowerState/stopped|PowerState/starting|PowerState/stopping|PowerState/deallocating)
      remaining="$(cp_remaining)"
      (( remaining > 0 )) || cp_fail "The build machine deallocation exceeded its deadline."
      timeout "$remaining" az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine_name" \
        --output none --only-show-errors || cp_fail "Could not deallocate the build machine."
      power_state="PowerState/deallocated"
      ;;
    *) cp_fail "The build machine power state is unavailable." ;;
  esac
  build_machine_status_row="$(printf 'build machine power state\t%s' "${power_state#PowerState/}")"
}

main() {
  [ "$#" -le 2 ] || cp_fail "Usage: ./deploy.sh platform-up [fidelity] [--force]"
  local profile=test force=false argument
  for argument in "$@"; do
    case "$argument" in
      fidelity)
        [ "$profile" = test ] || cp_fail "Usage: ./deploy.sh platform-up [fidelity] [--force]"
        profile=fidelity
        ;;
      --force)
        [ "$force" = false ] || cp_fail "Usage: ./deploy.sh platform-up [fidelity] [--force]"
        force=true
        ;;
      *) cp_fail "Usage: ./deploy.sh platform-up [fidelity] [--force]" ;;
    esac
  done
  cp_init
  if [ "$profile" = fidelity ]; then cp_max_init; else cp_deadline 75; fi
  cp_deployment_tool_preflight || cp_fail "Deployment tool preflight failed."
  cp_deployment_provider_preflight platform ||
    cp_fail "Resource provider preflight failed."
  local started="$SECONDS" group_id principal_id principal_type principal_info stacks dependent
  local current_profile
  local generation outputs output_names rows stack_status=0 parameters_file name_prefix machine_name
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" ||
    cp_fail "Could not check site deployment stacks."
  dependent="$(jq -er '[.[] | select(.name |
    startswith("cp-site-") or startswith("cp-tierb-")) | .name] | join("\n")' \
    <<<"$stacks")" || cp_fail "Could not read site deployment stacks."
  current_profile="$(deployed_platform_profile)" ||
    cp_fail "Could not determine the deployed platform profile."
  if [ "$current_profile" != "$profile" ] && [ -n "$dependent" ] &&
    [ "$force" != true ]; then
    printf 'Cannot change the platform profile from %s while dependent site stacks exist:\n%s\n' \
      "$current_profile" "$dependent"
    printf 'Remove the sites and rerun ./deploy.sh platform-up %s, or use --force to override.\n' \
      "$current_profile"
    return 1
  fi
  if [ -n "$dependent" ]; then
    if [ "$force" != true ]; then
      printf 'Cannot update the platform while site stacks use its registry token:\n%s\n' "$dependent"
      echo "Remove the sites first, or use ./deploy.sh platform-up --force to accept an interruption to image pulls."
      return 1
    fi
    echo "Warning: updating the platform can interrupt image pulls for existing sites."
  fi
  group_id="$(az group show --name "$RG_PLATFORM" --query id -o tsv --only-show-errors)"
  [ -n "$group_id" ] && [ "$group_id" != "None" ] ||
    cp_fail "The platform resource group could not be read."
  generation="$(cp_generation cp-platform "$RG_PLATFORM")"
  [[ "$generation" =~ ^g[0-9a-f]{6}$ ]] || cp_fail "The platform generation is invalid."
  trap cleanup_platform_files EXIT
  new_temporary_file
  parameters_file="$new_temporary_file_path"
  build_parameters "$generation" "$parameters_file" "$profile"
  name_prefix="$(jq -er '.parameters.namePrefix.value | strings' "$parameters_file")" ||
    name_prefix=""
  if [ -n "$name_prefix" ]; then
    [[ "$name_prefix" =~ ^[A-Za-z0-9][A-Za-z0-9-]{0,30}$ ]] ||
      cp_fail "The platform name prefix is invalid."
    machine_name="vm-${name_prefix}-build"
  else
    machine_name="$(cp_stack_output cp-platform "$RG_PLATFORM" buildMachineName |
      jq -er 'strings | select(test("^[A-Za-z0-9][A-Za-z0-9-]{0,63}$"))')" ||
      cp_fail "The platform build machine name is missing from compiled parameters and stack outputs; set namePrefix in the platform parameter file."
  fi
  cp_build_machine_lease "$RG_PLATFORM" "$machine_name" || return $?
  cp_build_machine_wait_for_run_commands "$RG_PLATFORM" "$machine_name" platform-up || return $?
  cp_deployment_soft_delete_preflight "$RG_PLATFORM" "$root/infra/platform/main.bicep" \
    "$parameters_file" "$CP_LOCATION" cp-platform "$PLATFORM_DENY_SETTINGS_MODE" \
    "${PLATFORM_DENY_SETTINGS_EXCLUDED_ACTIONS[@]}" || cp_fail "Platform soft-delete preflight failed."
  preflight_build_disk_name "$parameters_file" ||
    cp_fail "Platform build disk preflight failed."
  principal_info="$(deployer_principal_id)" || return $?
  IFS=$'\t' read -r principal_id principal_type <<<"$principal_info"
  if deployer_is_owner "$principal_id" "$group_id"; then
    echo "Deployer is Owner; resource role assignments are not required."
  else
    ensure_role "$principal_id" "$principal_type" "$group_id" "Azure Deployment Stack Owner"
    ensure_role "$principal_id" "$principal_type" "$group_id" "Resource Policy Contributor"
    ensure_role "$principal_id" "$principal_type" "$group_id" "Monitoring Data Reader"
  fi
  cp_wait_progress "Deployment stack permission" "${CP_STALL_SECONDS:-1200}" \
    cp_stack_permission_visible "$group_id" || return $?

  restore_build_disk "$parameters_file"
  update_stack "$parameters_file" "$generation" "$profile" >/dev/null || stack_status=$?
  if [ "$stack_status" -ne 0 ]; then
    [ "$stack_status" -eq 75 ] || cp_report_stack_failure cp-platform "$RG_PLATFORM"
    case "$stack_status" in
      4|75) return "$stack_status" ;;
      *) cp_fail "The platform stack update failed." ;;
    esac
  fi

  outputs="$(az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs -o json --only-show-errors)"
  deallocate_build_machine "$outputs"
  cp_stack_output cp-platform "$RG_PLATFORM" suffix >/dev/null
  output_names="$(jq -r 'keys[]' <<<"$outputs")"
  rows="$(sed -E 's/$/\tlisted/' <<<"$output_names")"
  rows+=$'\n'"$build_disk_status_row"
  rows+=$'\n'"$build_machine_status_row"
  ensure_pull_token_password "$outputs"
  rows+=$'\n'"$pull_token_status_row"
  printf 'Generation: %s\nDuration: %s seconds\n' "$generation" "$((SECONDS - started))"
  printf '%s' "$rows" | cp_table "Output name" "Status"
}

main "$@" 2>&1 | cp_sanitise
