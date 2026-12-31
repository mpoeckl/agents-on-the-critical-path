#!/usr/bin/env bash
# shellcheck source=scripts/azure-ops.d/lib.sh
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script_dir="$root/scripts/azure-ops.d"
source "$script_dir/lib.sh"
printf -v original_arguments ' %q' "$@"
export CP_VAULT_RESUME="./deploy.sh$original_arguments"

usage() {
  printf 'Usage: ./deploy.sh [options] <command> [arguments]\n'
  printf 'Options: --subscription <id> --location <region> --resource-group <name>\n'
  printf '         --config <path> --output text|markdown --log-dir <path>\n'
  printf '         --max-minutes <positive minutes> --yes --no-mask\n'
}

help() {
  local command_file command_usage purpose
  if [ "$#" -gt 1 ]; then
    usage >&2
    return 2
  fi
  if [ "$#" -eq 1 ]; then
    command="$1"
    [[ "$command" =~ ^[a-z][a-z0-9-]*$ ]] || {
      printf 'Unknown command: %s\n' "$command" >&2
      return 2
    }
    command_file="$script_dir/$command.sh"
    [ -f "$command_file" ] || {
      printf 'Unknown command: %s\n' "$command" >&2
      return 2
    }
    mapfile -t command_details < <(cp_command_usage "$command_file")
    command_usage="${command_details[0]:-}"
    purpose="${command_details[1]:-}"
    [ -n "$command_usage" ] || {
      printf 'No usage declaration found for %s.\n' "$command" >&2
      return 2
    }
    printf '%s\n%s\n' "$command_usage" "$purpose"
    return 0
  fi
  usage
  printf '\nCommands:\n'
  for command_file in "$script_dir"/*.sh; do
    [ -f "$command_file" ] || continue
    command="$(basename "$command_file" .sh)"
    [[ "$command" == _* || "$command" == lib ]] && continue
    mapfile -t command_details < <(cp_command_usage "$command_file")
    command_usage="${command_details[0]:-}"
    purpose="${command_details[1]:-}"
    [ -n "$command_usage" ] && printf '  %-54s %s\n' "$command_usage" "$purpose"
  done
  printf '  info <whoami|quota|skus|models|rg|deployments> [arguments]\n'
  printf '  prepare, check, up [--tier-b], verify <run>, down [--all [--purge]]\n'
}

result_command=deploy
remaining_args=("$@")
while [ "${#remaining_args[@]}" -gt 0 ]; do
  case "${remaining_args[0]}" in
    --subscription|--location|--resource-group|--config|--output|--log-dir|--max-minutes)
      [ "${#remaining_args[@]}" -ge 2 ] || break
      remaining_args=("${remaining_args[@]:2}")
      ;;
    --yes|--no-mask) remaining_args=("${remaining_args[@]:1}") ;;
    --*) break ;;
    *) result_command="${remaining_args[0]}"; break ;;
  esac
done
cp_command_start "$result_command" "${*:-}"
CP_COMMAND_RESULT_COMMAND="$result_command"

command_name=""
config_path="${CP_CONFIG:-$root/deploy.env}"
output=text
log_dir="${CP_LOG_DIR:-${XDG_STATE_HOME:-${HOME:-/tmp}/.local/state}/critical-path}"
max_minutes=""
assume_yes=false
mask_identifiers=true
declare -A file_config=()
declare -A command_config=()
allowed_keys=" AZURE_SUBSCRIPTION_ID AZURE_LOCATION AZURE_RESOURCE_GROUP TIER_B_INSTANCE_REGION TIER_B_VM_SIZE CP_DEPLOYER_OBJECT_ID CP_STALL_SECONDS CP_IMAGE_STALL_SECONDS CP_VM_RUN_COMMAND_STALL_SECONDS CP_NOTIFICATION_STALL_SECONDS CP_PROVISIONING_STALL_SECONDS CP_RELEASE_NUMBER CP_RUN_ID "

usage_error() {
  if [ -n "$command_name" ]; then
    CP_COMMAND_RESULT_COMMAND="${command_name//[^A-Za-z0-9_.-]/}"
    [ -n "$CP_COMMAND_RESULT_COMMAND" ] || CP_COMMAND_RESULT_COMMAND=deploy
  fi
  printf '%s\n' "$1" >&2
  usage >&2
  exit 2
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --subscription|--location|--resource-group|--config|--output|--log-dir|--max-minutes)
      [ "$#" -ge 2 ] || usage_error "Missing value for $1."
      value="$2"
      case "$1" in
        --subscription) command_config[AZURE_SUBSCRIPTION_ID]="$value" ;;
        --location) command_config[AZURE_LOCATION]="$value" ;;
        --resource-group) command_config[AZURE_RESOURCE_GROUP]="$value" ;;
        --config) config_path="$value" ;;
        --output) output="$value" ;;
        --log-dir) log_dir="$value" ;;
        --max-minutes) max_minutes="$value" ;;
      esac
      shift 2
      ;;
    --yes) assume_yes=true; shift ;;
    --no-mask) mask_identifiers=false; shift ;;
    --*) usage_error "Unknown option: $1." ;;
    *) command_name="$1"; shift; break ;;
  esac
done

[ -n "$command_name" ] || usage_error "A command is required."
[[ "$command_name" =~ ^[a-z][a-z0-9-]*$ ]] || usage_error "Invalid command name."
CP_COMMAND_RESULT_COMMAND="$command_name"
export CP_COMMAND_RESULT_COMMAND
if [[ "$command_name" = mirror-images || "$command_name" = up ]]; then
  cp_validate_mirror_credentials || exit 1
fi
case "$output" in text|markdown) ;; *) usage_error "--output must be text or markdown." ;; esac
if [ -n "$max_minutes" ]; then
  [[ "$max_minutes" =~ ^[1-9][0-9]{0,5}$ ]] || usage_error "--max-minutes must be a positive integer."
  export CP_MAX_MINUTES="$max_minutes"
  cp_max_init || exit $?
fi

mkdir -p -- "$log_dir"
log_file="$log_dir/$(date -u +%Y%m%dT%H%M%SZ)-$command_name.log"
transcript() {
  trap '' INT TERM
  {
    trap '' INT TERM
    if [ "$output" = markdown ] && [ "${CP_TRANSCRIPT_STDERR:-false}" != true ]; then
      printf '%s\n' '````text'
    fi
    if [ "$mask_identifiers" = true ]; then
      CP_MASK_IDENTIFIERS=true cp_sanitise
    else
      cat
    fi
    if [ "$output" = markdown ] && [ "${CP_TRANSCRIPT_STDERR:-false}" != true ]; then
      printf '%s\n' '````'
    fi
  } | {
    trap '' INT TERM
    tee -p -a "$log_file"
  }
}
trap '' INT TERM
exec > >(transcript) 2> >(CP_TRANSCRIPT_STDERR=true transcript >&2)
trap 'cp_command_interrupted' INT TERM
export CP_LOG_DIR="$log_dir"

if [ "$command_name" = help ]; then
  help "$@"
  exit $?
fi

if [ -f "$config_path" ]; then
  line_number=0
  while IFS= read -r line || [ -n "$line" ]; do
    line_number=$((line_number + 1))
    line="${line%$'\r'}"
    [[ "$line" =~ ^[[:space:]]*$ || "$line" =~ ^[[:space:]]*# ]] && continue
    [[ "$line" =~ ^([A-Z][A-Z0-9_]*)=(.*)$ ]] || {
      printf 'Invalid configuration at %s:%s.\n' "$config_path" "$line_number" >&2
      exit 2
    }
    key="${BASH_REMATCH[1]}"
    value="${BASH_REMATCH[2]}"
    [[ "$allowed_keys" == *" $key "* ]] || {
      printf 'Unknown configuration key at %s:%s: %s\n' "$config_path" "$line_number" "$key" >&2
      exit 2
    }
    file_config["$key"]="$value"
  done < "$config_path"
elif [ "$config_path" != "$root/deploy.env" ] || [ -n "${CP_CONFIG:-}" ]; then
  printf 'Configuration file does not exist: %s\n' "$config_path" >&2
  exit 2
fi

for key in AZURE_SUBSCRIPTION_ID AZURE_LOCATION AZURE_RESOURCE_GROUP \
  TIER_B_INSTANCE_REGION TIER_B_VM_SIZE CP_DEPLOYER_OBJECT_ID CP_STALL_SECONDS CP_IMAGE_STALL_SECONDS \
  CP_VM_RUN_COMMAND_STALL_SECONDS CP_NOTIFICATION_STALL_SECONDS CP_PROVISIONING_STALL_SECONDS \
  CP_RELEASE_NUMBER CP_RUN_ID; do
  if [ -z "${!key:-}" ] && [ "${file_config[$key]+x}" = x ]; then
    printf -v "$key" '%s' "${file_config[$key]}"
    declare -gx "$key"
  fi
done
for key in "${!command_config[@]}"; do
  printf -v "$key" '%s' "${command_config[$key]}"
  declare -gx "$key"
done
case "$command_name" in
  up|vault-remove)
    CP_COMMAND_RESULT_RESUME="./deploy.sh$original_arguments"
    ;;
  build-release)
    cp_release_source "$root" || exit $?
    CP_RELEASE_NUMBER="$(cp_release_default_version)" || exit $?
    export CP_RELEASE_NUMBER
    CP_COMMAND_RESULT_RESUME="CP_RELEASE_NUMBER=$CP_RELEASE_NUMBER CP_SOURCE_COMMIT=$CP_SOURCE_COMMIT CP_SOURCE_REPOSITORY=$CP_SOURCE_REPOSITORY build-release"
    ;;
  tier-a-run)
    CP_RUN_ID="${CP_RUN_ID:-$(cp_new_run_id)}"
    export CP_RUN_ID
    CP_COMMAND_RESULT_RESUME="CP_RUN_ID=$CP_RUN_ID tier-a-run ${1:-}"
    ;;
  *)
    # The shared EXIT handler in lib.sh consumes this value.
    # shellcheck disable=SC2034
    CP_COMMAND_RESULT_RESUME="$command_name ${*:-}"
    ;;
esac

if [ -n "${AZURE_SUBSCRIPTION_ID:-}" ]; then
  if account_subscription="$(az account show --query id --output tsv --only-show-errors 2>/dev/null)"; then
    :
  else
    account_status=$?
    [ "$account_status" -ne 75 ] || exit 75
    if [ -n "${AZURE_CLIENT_ID:-}" ] && [ -n "${AZURE_TENANT_ID:-}" ] &&
      { [ -n "${AZURE_CLIENT_SECRET:-}" ] || [ -n "${AZURE_CLIENT_CERTIFICATE_PATH:-}" ]; }; then
      if [ -n "${AZURE_CLIENT_SECRET:-}" ]; then
        credential=(--password "$AZURE_CLIENT_SECRET")
      else
        credential=(--certificate "$AZURE_CLIENT_CERTIFICATE_PATH")
      fi
      if ! az login --service-principal --username "$AZURE_CLIENT_ID" \
        --tenant "$AZURE_TENANT_ID" "${credential[@]}" --output none --only-show-errors >/dev/null 2>&1; then
        printf 'Service principal sign-in failed.\n' >&2
        exit 3
      fi
      account_subscription="$(az account show --query id --output tsv --only-show-errors 2>/dev/null)" || {
        account_status=$?
        [ "$account_status" -ne 75 ] || exit 75
        printf 'Could not read the active Azure subscription.\n' >&2
        exit 3
      }
    else
      printf 'Could not read the active Azure subscription.\n' >&2
      exit 3
    fi
  fi
  if [ "${account_subscription,,}" != "${AZURE_SUBSCRIPTION_ID,,}" ]; then
    printf 'Active Azure subscription does not match AZURE_SUBSCRIPTION_ID.\n' >&2
    exit 3
  fi
else
  printf 'AZURE_SUBSCRIPTION_ID is required.\n' >&2
  exit 2
fi
[ -n "${AZURE_LOCATION:-}" ] || { printf 'AZURE_LOCATION is required.\n' >&2; exit 2; }
[ -n "${AZURE_RESOURCE_GROUP:-}" ] || { printf 'AZURE_RESOURCE_GROUP is required.\n' >&2; exit 2; }

cd "$root"
if [ "$command_name" = up ]; then
  CP_NEW_GENERATION="$(od -An -N3 -tx1 /dev/urandom | tr -d ' \n')"
  [[ "$CP_NEW_GENERATION" =~ ^[0-9a-f]{6}$ ]] || {
    printf 'Could not create a deployment generation.\n' >&2
    exit 3
  }
  export CP_NEW_GENERATION
fi

case "$command_name" in
  help|check|info|whoami|quota|skus|models|rg|deployments|providers|setup-check|status|cloud-events|cloud-provision-logs|extension-versions|file-digests|flow-diagnostics|image-digests|partner-path-logs|site-diagnostics|site-flow-state|tier-b-audit-diagnostics|tier-b-site-diagnostics|vm-image-versions|platform-whatif|site-whatif)
    mutating=false
    ;;
  *) mutating=true ;;
esac

if [ "$mutating" = true ]; then
  exec 9<>"$log_dir/.deploy.lock"
  if ! flock -n 9; then
    printf 'Another deployment command holds the lock for resource group %s.\n' \
      "$AZURE_RESOURCE_GROUP" >&2
    exit 3
  fi
  : >"$log_dir/.deploy.lock"
  printf '%s\n' "$AZURE_RESOURCE_GROUP" >&9
fi

export CP_ASSUME_YES="$assume_yes" CP_MASK_IDENTIFIERS="$mask_identifiers"
if [ -f "$script_dir/$command_name.sh" ]; then
  if command -v setsid >/dev/null 2>&1; then
    CP_COMMAND_CHILD_GROUP=true
    (trap - EXIT INT TERM; exec setsid bash "$script_dir/$command_name.sh" "$@") <&0 &
  else
    # The shared signal handler in lib.sh consumes this value.
    # shellcheck disable=SC2034
    CP_COMMAND_CHILD_GROUP=false
    (trap - EXIT INT TERM; exec bash "$script_dir/$command_name.sh" "$@") <&0 &
  fi
  CP_COMMAND_CHILD_PID=$!
  if wait "$CP_COMMAND_CHILD_PID"; then
    unset CP_COMMAND_CHILD_PID CP_COMMAND_CHILD_GROUP
  else
    status=$?
    unset CP_COMMAND_CHILD_PID CP_COMMAND_CHILD_GROUP
    exit "$status"
  fi
else
  printf 'Unknown command: %s\n' "$command_name" >&2
  exit 2
fi
