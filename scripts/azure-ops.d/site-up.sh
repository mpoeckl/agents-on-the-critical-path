#!/usr/bin/env bash
# Usage: /azure site-up <run> [<release version>]
# Creates the cloud site for a Tier A run.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

site_write_join_secret() (
  umask 077
  local directory expiry
  directory="$(mktemp -d)" || return 1
  trap 'rm -rf -- "$directory"' EXIT
  expiry="$(date -u -d '+1 day' +%s)" || return 1
  python3 - "$directory/token" <<'PY' || return 1
import string
import sys

alphabet = string.ascii_letters + string.digits
token = []
with open("/dev/urandom", "rb") as random:
    while len(token) < 48:
        token.extend(alphabet[byte % len(alphabet)] for byte in random.read(64) if byte < 248)
with open(sys.argv[1], "w", encoding="ascii") as output:
    output.write("".join(token[:48]))
PY
  jq -n --rawfile value "$directory/token" --argjson expiry "$expiry" \
    '{properties:{value:$value,contentType:"text/plain",attributes:{enabled:true,exp:$expiry}}}' \
    >"$directory/body" || return 1
  if ! az rest --method put \
    --url "https://management.azure.com${CP_KEY_VAULT_ID}/secrets/site-${CP_RUN_ID}-join?api-version=2023-07-01" \
    --headers Content-Type=application/json --body "@$directory/body" \
    --output none --only-show-errors >/dev/null 2>&1; then
    echo "Could not write the site join secret."
    return 1
  fi
)

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] || {
    echo "Usage: /azure site-up <run> [<release version>]"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  local run="$1" version="${2:-}" release_json="" stacks deploying issuer started duration rows="" expiry
  local requested_mode="${CP_IDENTITY_MODE:-workload-identity}"
  if [ -n "$version" ] && [[ ! "$version" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]]; then
    echo "Invalid release version; expected a commit hash and build number."
    return 1
  fi
  cp_init || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  CP_EXTRA_NAMESPACE_VARIABLES='{}'
  export CP_NAME_PREFIX
  export CP_EXTRA_NAMESPACE_VARIABLES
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

  SITE_PHASE="write join secret"
  if jq -e --arg own "$SITE_STACK" 'any(.[]; .name == $own)' <<<"$stacks" >/dev/null; then
    expiry="$(az resource show --ids "${CP_KEY_VAULT_ID}/secrets/site-${CP_RUN_ID}-join" \
      --api-version 2023-07-01 --query properties.attributes.exp -o tsv --only-show-errors \
      2>/dev/null)" || {
      echo "Could not read the existing site join secret expiry."
      return 1
    }
    if ! [[ "$expiry" =~ ^[0-9]{1,12}$ ]] || (( expiry <= $(date -u +%s) )); then
      echo "The existing site join secret is missing or expired; remove the run before retrying."
      return 1
    fi
  else
    site_write_join_secret || return 1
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
