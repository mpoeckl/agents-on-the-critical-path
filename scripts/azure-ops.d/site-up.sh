#!/usr/bin/env bash
# Usage: /azure site-up <run> [<release version>]
# Creates the cloud site for a Tier A run.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] || {
    echo "Usage: /azure site-up <run> [<release version>]"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  local run="$1" version="${2:-}" release_json="" stacks deploying issuer started duration rows=""
  local requested_mode="${CP_IDENTITY_MODE:-workload-identity}"
  if [ -n "$version" ] && [[ ! "$version" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]]; then
    echo "Invalid release version; expected a commit hash and build number."
    return 1
  fi
  cp_init || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  export CP_NAME_PREFIX
  site_install_extensions || return 1
  cp_deadline 55 || return 1
  SITE_STACK="cp-site-$run"
  CP_RUN_ID="$run"
  export CP_RUN_ID
  # shellcheck disable=SC2034
  SITE_PARAMETERS="$(mktemp)"
  SITE_CREATED=false
  trap site_up_exit EXIT

  SITE_PHASE="sweep stale runs"
  site_sweep false || return 1
  CP_IDENTITY_MODE="$requested_mode"
  CP_CREATED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  CP_OIDC_ISSUER_URL=""
  export CP_IDENTITY_MODE CP_CREATED_AT CP_OIDC_ISSUER_URL

  if [ -n "$version" ]; then
    if ! declare -F cp_release_summary >/dev/null; then
      echo "Release summary support is unavailable; run without a version or install M6-9."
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

  site_prepare "$run" || return 1
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  deploying="$(jq -er --arg own "$SITE_STACK" '
    [.[] | select(.name | startswith("cp-site-")) | select(.name != $own) |
      select((.provisioningState // "") == "deploying")] | length' <<<"$stacks")" || return 1
  if [ "$deploying" -gt 0 ]; then
    echo "Another cloud site stack is deploying; retry when it has finished."
    return 1
  fi

  rows=""
  SITE_PHASE="deploy site resources (phase one)"
  started="$SECONDS"
  SITE_CREATED=true
  site_stack_up false "" '{}' || return 1
  duration=$((SECONDS - started))
  rows+="phase one (infrastructure)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'

  SITE_PHASE="wait for Azure Arc connection"
  started="$SECONDS"
  cp_wait "Azure Arc cluster connection" 1800 site_cluster_connected || return 1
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

  SITE_PHASE="configure site (phase two)"
  started="$SECONDS"
  if [ -n "$version" ]; then
    site_stack_up true "$issuer" "$release_json" || return 1
  else
    site_stack_up false "$issuer" '{}' || return 1
  fi
  duration=$((SECONDS - started))
  rows+="phase two (configuration)"$'\t'"Succeeded"$'\t'"${duration}s"$'\n'

  if [ -n "$version" ]; then
    # shellcheck disable=SC2034
    SITE_PHASE="wait for Flux compliance"
    started="$SECONDS"
    cp_wait "Flux configurations to become Compliant" 1500 site_flux_compliant || return 1
    duration=$((SECONDS - started))
    rows+="Flux"$'\t'"Compliant"$'\t'"${duration}s"$'\n'
  fi

  # shellcheck disable=SC2034
  SITE_CREATED=false
  printf '%s' "$rows" | cp_table "Phase" "State" "Duration"
}

main "$@" 2>&1 | cp_sanitise
