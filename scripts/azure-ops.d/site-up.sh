#!/usr/bin/env bash
# Usage: ./deploy.sh site-up <run> [<release version>] [<profile>]
# Creates the cloud site for a Tier A run. Failure reporting and cleanup use a separate 1800-second budget that can extend beyond --max-minutes.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

site_wait() {
  local description="$1"
  # shellcheck disable=SC2034
  local CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error
  shift
  cp_wait_progress "$description" "${CP_STALL_SECONDS:-1200}" "$@"
}

site_write_run_secret() (
  umask 077
  local secret_name="$1" kind="$2" expiry="$3" directory
  directory="$(mktemp -d)" || return 1
  trap 'rm -rf -- "$directory"' EXIT
  python3 - "$directory/value" "$kind" <<'PY' || return 1
import string
import secrets
import sys

kind = sys.argv[2]
if kind == "sql":
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_+?"
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(48))
        if (any(char.islower() for char in value) and any(char.isupper() for char in value)
                and any(char.isdigit() for char in value)
                and any(not char.isalnum() for char in value)):
            break
else:
    alphabet = string.ascii_letters + string.digits
    value = "".join(secrets.choice(alphabet) for _ in range(48))
with open(sys.argv[1], "w", encoding="ascii") as output:
    output.write(value)
PY
  jq -n --rawfile value "$directory/value" --argjson expiry "$expiry" \
    '{properties:{value:$value,contentType:"text/plain",attributes:{enabled:true,exp:$expiry}}}' \
    >"$directory/body" || return 1
  if ! az rest --method put \
    --url "https://management.azure.com${CP_KEY_VAULT_ID}/secrets/${secret_name}?api-version=2023-07-01" \
    --headers Content-Type=application/json --body "@$directory/body" \
    --output none --only-show-errors >/dev/null 2>&1; then
    echo "Could not write a site run secret."
    return 1
  fi
)

site_write_run_secrets() {
  local expiry
  expiry="$(date -u -d '+1 day' +%s)" || return 1
  site_write_run_secret "site-${CP_RUN_ID}-join" join "$expiry" || return 1
  if [ "$CP_SITE_PROFILE" = fidelity ]; then
    site_write_run_secret "site-${CP_RUN_ID}-sql" sql "$expiry" || return 1
    site_write_run_secret "site-${CP_RUN_ID}-vpn" vpn "$expiry" || return 1
  fi
}

# Succeeds when the run's stack succeeded and its last deployment applied the cluster
# configuration.
site_configured_run() {
  local state configured
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || return 1
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied \
    2>/dev/null)" || return 1
  [ "$(jq -r 'if . == true or . == "true" then "true" else "false" end' \
    <<<"$configured" 2>/dev/null)" = true ]
}

site_check_run_secret_expiry() {
  local name="$1" expiry
  expiry="$(az resource show --ids "${CP_KEY_VAULT_ID}/secrets/${name}" \
    --api-version 2023-07-01 --query properties.attributes.exp -o tsv --only-show-errors \
    2>/dev/null)" || {
    echo "Could not read the existing site run secret expiry."
    return 1
  }
  if ! [[ "$expiry" =~ ^[0-9]{1,12}$ ]] || (( expiry <= $(date -u +%s) )); then
    echo "An existing site run secret is missing or expired; remove the run before retrying."
    return 1
  fi
}

site_validate_telemetry_outputs() {
  local output variable
  for output in telemetryDataCollectionEndpointId telemetryDataCollectionRuleId \
    telemetryLogsEndpoint telemetryTracesEndpoint telemetryMetricsEndpoint; do
    case "$output" in
      telemetryDataCollectionEndpointId) variable=CP_DATA_COLLECTION_ENDPOINT_ID ;;
      telemetryDataCollectionRuleId) variable=CP_TELEMETRY_DATA_COLLECTION_RULE_ID ;;
      telemetryLogsEndpoint) variable=CP_TELEMETRY_LOGS_ENDPOINT ;;
      telemetryTracesEndpoint) variable=CP_TELEMETRY_TRACES_ENDPOINT ;;
      telemetryMetricsEndpoint) variable=CP_TELEMETRY_METRICS_ENDPOINT ;;
    esac
    if [ -z "${!variable:-}" ]; then
      echo "Platform output $output is missing. Run ./deploy.sh platform-up."
      return 1
    fi
  done
}

main() {
  if [ -n "${CP_SITE_UP_BUDGET_SECONDS:-}" ] &&
    [[ ! "$CP_SITE_UP_BUDGET_SECONDS" =~ ^[0-9]{1,6}$ ]]; then
    echo "Invalid site-up time budget; expected seconds."
    return 1
  fi
  [ "$#" -ge 1 ] && [ "$#" -le 3 ] || {
    echo "Usage: ./deploy.sh site-up <run> [<release version>] [<profile>]"
    echo "Failure reporting and cleanup use a separate 1800-second budget that can extend beyond --max-minutes."
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  local run="$1" version="${2:-}" profile="${3:-${CP_SITE_PROFILE:-lean}}" release_json="" stacks deploying other_stack issuer started duration rows="" existing phase_one_configure phase_one_issuer phase_one_release selected
  if [ "$version" = lean ] || [ "$version" = gpu ] || [ "$version" = fidelity ]; then
    [ "$#" -eq 2 ] || { echo "A release version cannot follow a profile."; return 1; }
    profile="$version"
    version=""
  fi
  site_profile_valid "$profile" || { echo "Unknown site profile."; return 1; }
  local requested_mode="${CP_IDENTITY_MODE:-workload-identity}"
  if [ -n "$version" ]; then
    cp_release_version_check "$version" || return $?
  fi
  cp_init || return 1
  export CP_AZ_RETRY=true
  cp_enable_az_retries
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_NAME_PREFIX
  export CP_EXTRA_NAMESPACE_VARIABLES
  site_install_extensions || return 1
  cp_deadline 0 || return $?
  SITE_STACK="cp-site-$run"
  CP_RUN_ID="$run"
  CP_SITE_PROFILE="$profile"
  export CP_RUN_ID
  export CP_SITE_PROFILE
  # shellcheck disable=SC2034
  SITE_PARAMETERS="$(mktemp)"
  SITE_CREATED=false
  trap site_remove_temp_files EXIT

  CP_IDENTITY_MODE="$requested_mode"
  CP_CREATED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  CP_OIDC_ISSUER_URL=""
  export CP_IDENTITY_MODE CP_CREATED_AT CP_OIDC_ISSUER_URL

  site_prepare "$run" || return 1
  SITE_PHASE="site preflight"
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  selected="$(site_sweep_selection false "" "$run" <<<"$stacks")" || return 1
  # shellcheck disable=SC2034
  SITE_PREFLIGHT_SWEEP_RUNS="$(jq -Rsc \
    'split("\n") | map(select(length > 0) | split("\t")[0])' <<<"$selected")" || return 1
  local preflight_status=0
  site_preflight || preflight_status=$?
  if [ "$preflight_status" -ne 0 ]; then
    echo "Failed phase: $SITE_PHASE"
    return "$preflight_status"
  fi
  unset SITE_PREFLIGHT_SWEEP_RUNS
  trap site_up_exit EXIT

  SITE_PHASE="sweep stale runs"
  local sweep_status=0
  ( site_sweep false "" "$run" "$selected" ) || sweep_status=$?
  [ "$sweep_status" -ne 75 ] || return 75
  [ "$sweep_status" -eq 0 ] ||
    echo "Some stale runs could not be removed; deployment continues after conflict checks."
  SITE_PHASE="site preflight"
  site_preflight || return $?

  SITE_PHASE="validate telemetry outputs"
  site_validate_telemetry_outputs || return 1

  if [ -n "$version" ]; then
    if ! declare -F cp_release_summary >/dev/null; then
      echo "cp_release_summary is unavailable; restore the deployment scripts before running ./deploy.sh site-up. Publish the release with ./deploy.sh build-release."
      return 1
    fi
    release_json="$(cp_release_summary "$version")" || return 1
    jq -e 'type == "object" and (.platformRepository | type == "string" and length > 0) and
      (.releaseRepository | type == "string" and length > 0) and
      (.platformArtefact | type == "object") and (.releaseArtefact | type == "object") and
      (.platformPublicKey | type == "string" and length > 0) and
      (.releasePublicKey | type == "string" and length > 0)' <<<"$release_json" >/dev/null || {
      echo "The release summary is invalid."
      return 1
    }
  fi

  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  deploying="$(jq -r --arg own "$SITE_STACK" '
    [.[] | select(.name | startswith("cp-site-")) | select(.name != $own) |
      select((.provisioningState // "" | ascii_downcase) as $state |
        ["succeeded", "failed", "canceled"] | index($state) == null)] | .[].name' <<<"$stacks")" || return 1
  while IFS= read -r other_stack; do
    [ -z "$other_stack" ] || \
      CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error \
        cp_stack_settle "$other_stack" "$RG_SITE" || return $?
  done <<<"$deploying"
  CP_WAIT_TRANSIENT_PREDICATE=site_wait_transient_error \
    cp_stack_settle "$SITE_STACK" "$RG_SITE" || return $?

  SITE_PHASE="write join secret"
  existing=false
  if jq -e --arg own "$SITE_STACK" 'any(.[]; .name == $own)' <<<"$stacks" >/dev/null; then
    existing=true
    site_check_run_secret_expiry "site-${CP_RUN_ID}-join" || return 1
    if [ "$profile" = fidelity ]; then
      site_check_run_secret_expiry "site-${CP_RUN_ID}-sql" || return 1
      site_check_run_secret_expiry "site-${CP_RUN_ID}-vpn" || return 1
    fi
  else
    site_write_run_secrets || return 1
  fi

  # A run whose last deployment applied the cluster configuration keeps it in phase one: a stack
  # update without it would delete the extensions and Flux configurations, and with them the
  # workloads, before phase two creates them again.
  phase_one_configure=false
  phase_one_issuer=""
  phase_one_release='{}'
  if [ "$existing" = true ] && site_configured_run; then
    SITE_PHASE="read the deployed release"
    site_load_stack_settings || return 1
    phase_one_release="$(site_read_release)" || {
      echo "The deployed release configuration could not be read; remove the run before retrying."
      return 1
    }
    phase_one_configure=true
    phase_one_issuer="${CP_OIDC_ISSUER_URL:-}"
  fi

  rows=""
  SITE_PHASE="deploy site resources (phase one)"
  started="$SECONDS"
  [ "$existing" = true ] || SITE_CREATED=true
  site_stack_up "$phase_one_configure" "$phase_one_issuer" "$phase_one_release" || return $?
  duration=$((SECONDS - started))
  rows+="phase one (infrastructure)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'

  SITE_PHASE="wait for Azure Arc connection"
  started="$SECONDS"
  site_wait "Azure Arc cluster connection" site_cluster_connected || return $?
  duration=$((SECONDS - started))
  rows+="Arc connection"$'\t'"Connected"$'\t'"${duration}s"$'\n'

  issuer=""
  if [ "$CP_IDENTITY_MODE" = "workload-identity" ]; then
    SITE_PHASE="read the workload identity issuer"
    issuer="$(az connectedk8s show --name "$(site_cluster_name)" --resource-group "$RG_SITE" \
      --query oidcIssuerProfile.issuerUrl -o tsv --only-show-errors)" || return 1
    [ -n "$issuer" ] && [ "$issuer" != "None" ] || {
      echo "The connected cluster did not report an OIDC issuer URL."
      return 1
    }
  fi

  if [ -n "$version" ]; then
    SITE_PHASE="configure platform (phase two)"
    started="$SECONDS"
    site_stack_up true "$issuer" "$release_json" true || return $?
    duration=$((SECONDS - started))
    rows+="phase two (platform)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'

    # shellcheck disable=SC2034
    SITE_PHASE="wait for Flux platform compliance"
    started="$SECONDS"
    SITE_FLUX_VERIFICATION_FAILED=false
    SITE_VERIFICATION_SINCE=""
    site_wait "Flux platform configuration to become Compliant" \
      site_flux_platform_settled || return $?
    if [ "$SITE_FLUX_VERIFICATION_FAILED" = true ]; then
      echo "A Flux source kept failing signature verification, so the wait ended early."
      return 1
    fi
    duration=$((SECONDS - started))
    rows+="Flux platform"$'\t'"Compliant"$'\t'"${duration}s"$'\n'

    SITE_PHASE="configure releases (phase two)"
    started="$SECONDS"
    site_stack_up true "$issuer" "$release_json" false || return $?
    duration=$((SECONDS - started))
    rows+="phase two (releases)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'

    # shellcheck disable=SC2034
    SITE_PHASE="wait for Flux compliance"
    started="$SECONDS"
    SITE_FLUX_VERIFICATION_FAILED=false
    # shellcheck disable=SC2034
    SITE_VERIFICATION_SINCE=""
    site_wait "Flux configurations to become Compliant" site_flux_settled || return $?
    if [ "$SITE_FLUX_VERIFICATION_FAILED" = true ]; then
      echo "A Flux source kept failing signature verification, so the wait ended early."
      return 1
    fi
    duration=$((SECONDS - started))
    rows+="Flux"$'\t'"Compliant"$'\t'"${duration}s"$'\n'
  else
    # shellcheck disable=SC2034
    SITE_PHASE="configure site (phase two)"
    started="$SECONDS"
    site_stack_up false "$issuer" '{}' || return $?
    duration=$((SECONDS - started))
    rows+="phase two (configuration)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'
  fi

  # shellcheck disable=SC2034
  SITE_CREATED=false
  printf '%s' "$rows" | cp_table "Phase" "State" "Duration"
}

if [ "$#" -ge 2 ] && [ -n "$2" ]; then
  site_profile_valid "$2" || cp_release_version_check "$2" || exit $?
fi
main "$@" 2>&1 | cp_sanitise
