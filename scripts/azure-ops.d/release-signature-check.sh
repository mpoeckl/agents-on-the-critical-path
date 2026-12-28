#!/usr/bin/env bash
# Usage: ./deploy.sh release-signature-check <run>
# Confirms that Flux rejects an invalidly signed release without applying it.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

SIGNATURE_OVERRIDE_STARTED=false
SIGNATURE_STEPS=$'release applied\tNot run\ninvalid copy refused\tNot run\nmarker unchanged\tNot run\nconfiguration restored\tNot run'
SIGNATURE_RELEASE_JSON=""
SIGNATURE_PROBE=""
SIGNATURE_PROBE_ID=""

signature_probe() {
  local response message applied
  response="$(cp_vm_run_command "$RG_SITE" "$(site_node_name)" release-signature-probe \
    "@$SIGNATURE_PROBE_SCRIPT" --parameters action=check "probe=$SIGNATURE_PROBE_ID")" || return $?
  message="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\nCHECK applied=(?<applied>unchanged|changed|missing)\\n(?<out>[^\\n]+)\\n\\n\\[stderr\\]\\n\\s*\\z") |
    .out
  ' <<<"$response")" || return 1
  applied="$(jq -er '.value[0].message | capture("\\[stdout\\]\\nCHECK applied=(?<applied>unchanged|changed|missing)\\n").applied' <<<"$response")" || return 1
  message="$(jq -c --arg applied "$applied" '. + {applied: $applied}' <<<"$message")" || return 1
  jq -ce '
    select(type == "object" and
      (.marker == null or (.marker | type == "string")) and
      (.applied == "unchanged" or .applied == "changed" or .applied == "missing") and
      (.ready == null or (.ready | type == "string")) and
      (.reason == null or (.reason | type == "string")) and
      (.verified == null or (.verified | type == "string")) and
      (.failure == null or .failure == "no-matching-signatures" or .failure == "key-invalid" or
        .failure == "other"))
  ' <<<"$message" >/dev/null || return 1
  SIGNATURE_PROBE="$message"
}

# Prints the compliance of every Flux configuration of the site and the state of the release
# check source when a wait ends without the expected state: names, states, object kinds and
# reason codes only.
signature_report_state() {
  local flux
  flux="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors \
    2>/dev/null || echo '[]')"
  site_flux_summary <<<"$flux" || true
  SIGNATURE_PROBE=""
  signature_probe || true
  [ -z "$SIGNATURE_PROBE" ] || jq -r '"Release check source: ready \(.ready // "unknown"), "
    + "reason \(.reason // "unknown"), verified \(.verified // "unknown")"' \
    <<<"$SIGNATURE_PROBE" 2>/dev/null || true
}

# The invalid copy counts as refused only when Flux found no matching signature; a key that
# the source cannot read would refuse every release and proves nothing about the signature.
signature_wait_invalid() {
  local stop=$((SECONDS + 600)) remaining
  while true; do
    if signature_probe; then
      if jq -e '(.ready != "True") and (.verified == "False") and
        (.failure == "no-matching-signatures")' <<<"$SIGNATURE_PROBE" >/dev/null; then
        return 0
      fi
      if jq -e '.verified == "False" and .failure == "key-invalid"' \
        <<<"$SIGNATURE_PROBE" >/dev/null; then
        echo "The release check source could not read its verification key."
        signature_report_state
        return 1
      fi
    fi
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || {
      echo "Timed out waiting for the invalid signature to be refused."
      signature_report_state
      return 1
    }
    (( remaining >= 30 )) || cp_sleep "$remaining"
    (( remaining < 30 )) || cp_sleep 30
  done
}

# The sources and Kustomizations of the configurations reconcile at their interval of ten
# minutes, and the Flux extension reports compliance to Azure after that, so the recovery
# gets up to SIGNATURE_RESTORE_SECONDS (20 minutes) within the deadline of the command.
signature_wait_restored() {
  local limit="${SIGNATURE_RESTORE_SECONDS:-1200}" stop remaining
  [[ "$limit" =~ ^[0-9]+$ ]] || limit=1200
  remaining="$(cp_remaining)"
  (( remaining - 60 >= limit )) || limit=$((remaining - 60))
  (( limit > 0 )) || limit=0
  stop=$((SECONDS + limit))
  while true; do
    if site_flux_compliant >/dev/null && signature_probe &&
      jq -e '.ready == "True" and .verified == "True"' <<<"$SIGNATURE_PROBE" >/dev/null; then
      return 0
    fi
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || {
      echo "Timed out waiting for the release configuration to recover."
      signature_report_state
      return 1
    }
    (( remaining >= 30 )) || cp_sleep "$remaining"
    (( remaining < 30 )) || cp_sleep 30
  done
}

signature_restore() {
  CP_RELEASE_ARTEFACT_OVERRIDES='{}'
  export CP_RELEASE_ARTEFACT_OVERRIDES
  site_stack_up true "${CP_OIDC_ISSUER_URL:-}" "$SIGNATURE_RELEASE_JSON"
}

signature_on_exit() {
  local status=$?
  trap - EXIT
  if [ "$SIGNATURE_OVERRIDE_STARTED" = true ]; then
    if signature_restore; then
      SIGNATURE_OVERRIDE_STARTED=false
      [[ "$SIGNATURE_STEPS" != *"configuration restored"$'\t'"Not run"* ]] ||
        SIGNATURE_STEPS="${SIGNATURE_STEPS//$'configuration restored\tNot run'/$'configuration restored\tRestored'}"
    else
      SIGNATURE_STEPS="${SIGNATURE_STEPS//$'configuration restored\tNot run'/$'configuration restored\tFailed'}"
      status=1
    fi
  fi
  if [ -n "$SIGNATURE_PROBE_ID" ]; then
    cp_vm_run_command "$RG_SITE" "$(site_node_name)" release-signature-probe-remove \
      "@$SIGNATURE_PROBE_SCRIPT" --parameters action=remove "probe=$SIGNATURE_PROBE_ID" \
      >/dev/null || true
  fi
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}"
  printf '%s' "$SIGNATURE_STEPS" | cp_table "Step" "Result"
  exit "$status"
}

signature_step() {
  local step="$1" result="$2"
  SIGNATURE_STEPS="$(printf '%s\n' "$SIGNATURE_STEPS" |
    awk -F '\t' -v OFS='\t' -v step="$step" -v result="$result" '$1 == step {$2=result} {print}')"
}

main() {
  trap signature_on_exit EXIT
  trap 'exit 1' INT TERM
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh release-signature-check <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 40 || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_NAME_PREFIX CP_RUN_ID
  SIGNATURE_PROBE_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/tier-a/release_signature_check.sh"
  SITE_PARAMETERS="$(mktemp)"

  local state configured marker summary invalid_tag
  state="$(cp_stack_state "$SITE_STACK" "$RG_SITE")" || return 1
  [ "$state" = succeeded ] || {
    echo "The site stack must have succeeded."
    return 1
  }
  configured="$(cp_stack_output "$SITE_STACK" "$RG_SITE" clusterConfigurationApplied)" || return 1
  [ "$(jq -r 'if . == true or . == "true" then "true" else "false" end' <<<"$configured")" = true ] || {
    echo "The site has no release configuration."
    return 1
  }
  site_load_stack_settings || return 1
  SIGNATURE_RELEASE_JSON="$(site_read_release)" || {
    echo "The release configuration could not be read."
    return 1
  }
  site_has_flux_configuration "release-release-check" || {
    echo "The site has no release configuration."
    return 1
  }
  site_prepare "$1" || return 1
  SIGNATURE_PROBE_ID="$(cp_new_id prb)" || return 1
  signature_probe || {
    echo "The site release state could not be read."
    return 1
  }
  marker="$(jq -er '.marker | strings | select(length > 0)' <<<"$SIGNATURE_PROBE")" || {
    echo "The site release marker is unavailable."
    return 1
  }
  cp_release_version_valid "$marker" || {
    echo "The site release marker is unavailable."
    return 1
  }
  summary="$(cp_release_read "$marker" site)" || {
    echo "The release summary could not be read."
    return 1
  }
  invalid_tag="$marker-invalid"
  jq -e --arg marker "$marker" --arg repository "$(jq -r '.releaseRepository' <<<"$SIGNATURE_RELEASE_JSON")" '
    .version == $marker and .releaseRepository == $repository and
    (.invalidReleaseArtefact | type == "object" and .tag == ($marker + "-invalid") and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$")))
  ' <<<"$summary" >/dev/null || {
    if ! jq -e '.invalidReleaseArtefact | type == "object"' <<<"$summary" >/dev/null; then
      echo "The release has no invalid copy; build a new release."
    else
      echo "The release summary does not match the deployed release."
    fi
    return 1
  }
  jq -e --arg marker "$marker" '
    .marker == $marker and .ready == "True" and .verified == "True"
  ' <<<"$SIGNATURE_PROBE" >/dev/null || {
    echo "The deployed release is not ready or verified."
    return 1
  }
  jq -e '.applied == "unchanged"' <<<"$SIGNATURE_PROBE" >/dev/null || {
    echo "The release configuration has no applied revision."
    return 1
  }
  signature_step "release applied" "Applied"

  CP_RELEASE_ARTEFACT_OVERRIDES="$(jq -cn --arg tag "$invalid_tag" \
    '{"release-check":{"tag":$tag}}')"
  export CP_RELEASE_ARTEFACT_OVERRIDES
  SIGNATURE_OVERRIDE_STARTED=true
  site_stack_up true "${CP_OIDC_ISSUER_URL:-}" "$SIGNATURE_RELEASE_JSON" || return 1
  if ! signature_wait_invalid; then
    signature_step "invalid copy refused" "Timed out or failed"
    return 1
  fi
  signature_step "invalid copy refused" "Refused"
  signature_probe || return 1
  if [ "$(jq -r '.marker // empty' <<<"$SIGNATURE_PROBE")" = "$invalid_tag" ]; then
    echo "A release with an invalid signature was applied."
    signature_step "marker unchanged" "Failed"
    return 1
  fi
  if jq -e --arg marker "$marker" \
    '.marker == $marker and .applied == "unchanged"' <<<"$SIGNATURE_PROBE" >/dev/null; then
    signature_step "marker unchanged" "Unchanged"
  else
    signature_step "marker unchanged" "Failed"
    return 1
  fi

  signature_restore || return 1
  SIGNATURE_OVERRIDE_STARTED=false
  if ! signature_wait_restored; then
    signature_step "configuration restored" "Timed out or failed"
    return 1
  fi
  jq -e --arg marker "$marker" '.marker == $marker' <<<"$SIGNATURE_PROBE" >/dev/null || {
    signature_step "configuration restored" "Failed"
    return 1
  }
  signature_step "configuration restored" "Restored"
}

main "$@" 2>&1 | cp_sanitise
