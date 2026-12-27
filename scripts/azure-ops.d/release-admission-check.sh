#!/usr/bin/env bash
# Usage: ./deploy.sh release-admission-check <run>
# Confirms admission refuses another unit's image and workload changes to an admission policy.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

ADMISSION_OVERRIDE_STARTED=false
ADMISSION_STEPS=$'release applied\tNot run\nother unit\'s image refused\tNot run\nadmission policy change refused\tNot run\nconfiguration restored\tNot run'
ADMISSION_RELEASE_JSON=""
ADMISSION_PROBE=""
ADMISSION_PROBE_ID=""
ADMISSION_MARKER=""
ADMISSION_POLICY_GENERATION=""

admission_probe() {
  local response message applied
  response="$(cp_vm_run_command "$RG_SITE" "$(site_node_name)" release-admission-probe \
    "@$ADMISSION_PROBE_SCRIPT" --parameters action=check "probe=$ADMISSION_PROBE_ID")" || return $?
  message="$(jq -er '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\nCHECK applied=(?<applied>unchanged|changed|missing)\\n(?<out>[^\\n]+)\\n\\n\\[stderr\\]\\n\\s*\\z") | .out
  ' <<<"$response")" || return 1
  applied="$(jq -er '.value[0].message | capture("\\[stdout\\]\\nCHECK applied=(?<applied>unchanged|changed|missing)\\n").applied' <<<"$response")" || return 1
  message="$(jq -c --arg applied "$applied" '. + {applied: $applied}' <<<"$message")" || return 1
  jq -ce '
    select(type == "object" and
      (.marker == null or (.marker | type == "string")) and
      (.applied == "unchanged" or .applied == "changed" or .applied == "missing") and
      (.ready == null or (.ready | type == "string")) and
      (.reason == "admission-refused" or .reason == "forbidden" or .reason == "other") and
      (.verified == null or (.verified | type == "string")) and
      (.podExists | type == "boolean") and
      (.policyAction == null or (.policyAction | type == "string")) and
      (.policyGeneration == null or (.policyGeneration | type == "number")))
  ' <<<"$message" >/dev/null || return 1
  ADMISSION_PROBE="$message"
}

# Prints the compliance of every Flux configuration of the site and the state of the release
# check source when a wait ends without the expected state: names, states, object kinds and
# reason codes only.
admission_report_state() {
  local flux
  flux="$(az k8s-configuration flux list --cluster-name "$(site_cluster_name)" \
    --resource-group "$RG_SITE" --cluster-type connectedClusters -o json --only-show-errors \
    2>/dev/null || echo '[]')"
  site_flux_summary <<<"$flux" || true
  ADMISSION_PROBE=""
  admission_probe || true
  [ -z "$ADMISSION_PROBE" ] || jq -r '"Release check source: ready \(.ready // "unknown"), "
    + "reason \(.reason), verified \(.verified // "unknown"), probe pod \(.podExists), "
    + "admission policy \(.policyAction // "unknown")"' <<<"$ADMISSION_PROBE" 2>/dev/null || true
}

admission_sleep() {
  local remaining="$1"
  if (( remaining >= 30 )); then
    cp_sleep 30
  else
    cp_sleep "$remaining"
  fi
}

admission_wait_image_refusal() {
  local stop=$((SECONDS + 600)) remaining
  while true; do
    if admission_probe; then
      if jq -e --arg marker "$ADMISSION_MARKER" '
        .marker != $marker or .podExists
      ' <<<"$ADMISSION_PROBE" >/dev/null; then
        echo "The admission image probe was applied."
        return 1
      fi
      if jq -e '.ready == "False"' <<<"$ADMISSION_PROBE" >/dev/null; then
        jq -e '
          .reason == "admission-refused" and .verified == "True" and .applied == "unchanged"
        ' <<<"$ADMISSION_PROBE" >/dev/null || {
          echo "The admission image probe was refused for an unexpected reason."
          admission_report_state
          return 1
        }
        return 0
      fi
    fi
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || {
      echo "Timed out waiting for the admission image probe to be refused."
      admission_report_state
      return 1
    }
    admission_sleep "$remaining"
  done
}

admission_wait_policy_refusal() {
  local stop=$((SECONDS + 600)) remaining
  while true; do
    if admission_probe; then
      if jq -e --arg marker "$ADMISSION_MARKER" \
        --argjson generation "$ADMISSION_POLICY_GENERATION" '
        .marker != $marker or .podExists or .policyAction != "Deny" or
        .policyGeneration != $generation
      ' <<<"$ADMISSION_PROBE" >/dev/null; then
        echo "The admission policy probe changed protected state."
        return 1
      fi
      if jq -e '.ready == "False"' <<<"$ADMISSION_PROBE" >/dev/null; then
        jq -e '
          .reason == "forbidden" and .verified == "True" and .applied == "unchanged"
        ' <<<"$ADMISSION_PROBE" >/dev/null || {
          echo "The admission policy probe was refused for an unexpected reason."
          admission_report_state
          return 1
        }
        return 0
      fi
    fi
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || {
      echo "Timed out waiting for the admission policy probe to be refused."
      admission_report_state
      return 1
    }
    admission_sleep "$remaining"
  done
}

# The sources and Kustomizations of the configurations reconcile at their interval of ten
# minutes, and the Flux extension reports compliance to Azure after that, so each recovery
# gets up to ADMISSION_RESTORE_SECONDS (20 minutes) within the deadline of the command.
admission_wait_restored() {
  local limit="${ADMISSION_RESTORE_SECONDS:-1200}" stop remaining
  [[ "$limit" =~ ^[0-9]+$ ]] || limit=1200
  remaining="$(cp_remaining)"
  (( remaining - 60 >= limit )) || limit=$((remaining - 60))
  (( limit > 0 )) || limit=0
  stop=$((SECONDS + limit))
  while true; do
    if site_flux_compliant >/dev/null && admission_probe &&
      jq -e --arg marker "$ADMISSION_MARKER" \
        --argjson generation "$ADMISSION_POLICY_GENERATION" '
        .marker == $marker and .ready == "True" and .verified == "True" and
        .podExists == false and .policyAction == "Deny" and
        .policyGeneration == $generation
      ' <<<"$ADMISSION_PROBE" >/dev/null; then
      return 0
    fi
    remaining=$((stop - SECONDS))
    (( remaining > 0 )) || {
      echo "Timed out waiting for the release configuration to recover."
      admission_report_state
      return 1
    }
    admission_sleep "$remaining"
  done
}

admission_restore() {
  CP_RELEASE_ARTEFACT_OVERRIDES='{}'
  export CP_RELEASE_ARTEFACT_OVERRIDES
  site_stack_up true "${CP_OIDC_ISSUER_URL:-}" "$ADMISSION_RELEASE_JSON"
}

admission_on_exit() {
  local status=$?
  trap - EXIT
  if [ "$ADMISSION_OVERRIDE_STARTED" = true ]; then
    if admission_restore && admission_wait_restored; then
      ADMISSION_OVERRIDE_STARTED=false
      admission_step "configuration restored" "Restored"
    else
      admission_step "configuration restored" "Failed"
      status=1
    fi
  fi
  if [ -n "$ADMISSION_PROBE_ID" ]; then
    cp_vm_run_command "$RG_SITE" "$(site_node_name)" release-admission-probe-remove \
      "@$ADMISSION_PROBE_SCRIPT" --parameters action=remove "probe=$ADMISSION_PROBE_ID" \
      >/dev/null || true
  fi
  rm -f "${SITE_PARAMETERS:-}" "${SITE_CUSTOM_DATA:-}"
  printf '%s' "$ADMISSION_STEPS" | cp_table "Step" "Result"
  exit "$status"
}

admission_step() {
  local step="$1" result="$2"
  ADMISSION_STEPS="$(printf '%s\n' "$ADMISSION_STEPS" |
    awk -F '\t' -v OFS='\t' -v step="$step" -v result="$result" '$1 == step {$2=result} {print}')"
}

admission_apply_override() {
  local tag="$1"
  CP_RELEASE_ARTEFACT_OVERRIDES="$(jq -cn --arg tag "$tag" \
    '{"release-check":{"tag":$tag}}')"
  export CP_RELEASE_ARTEFACT_OVERRIDES
  ADMISSION_OVERRIDE_STARTED=true
  site_stack_up true "${CP_OIDC_ISSUER_URL:-}" "$ADMISSION_RELEASE_JSON"
}

main() {
  trap admission_on_exit EXIT
  trap 'exit 1' INT TERM
  [ "$#" -eq 1 ] || {
    echo "Usage: ./deploy.sh release-admission-check <run>"
    return 1
  }
  cp_run_id_ok "$1" || {
    echo "Invalid site run ID; expected r followed by six lower-case hexadecimal characters."
    return 1
  }
  cp_init || return 1
  cp_deadline 70 || return 1
  CP_NAME_PREFIX="${CP_NAME_PREFIX:-cp}"
  SITE_STACK="cp-site-$1"
  CP_RUN_ID="$1"
  export CP_NAME_PREFIX CP_RUN_ID
  ADMISSION_PROBE_SCRIPT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)/scripts/tier-a/release_admission_check.sh"
  SITE_PARAMETERS="$(mktemp)"

  local state configured summary image_tag policy_tag response marker_line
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
  ADMISSION_RELEASE_JSON="$(site_read_release)" || {
    echo "The release configuration could not be read."
    return 1
  }
  site_has_flux_configuration "release-release-check" || {
    echo "The site has no release configuration."
    return 1
  }
  site_prepare "$1" || return 1
  ADMISSION_PROBE_ID="$(cp_new_id prb)" || return 1
  response="$(cp_vm_run_command "$RG_SITE" "$(site_node_name)" release-admission-version \
    $'#!/usr/bin/env bash\n''set -euo pipefail; version="$(k3s kubectl -n release-check get configmap release-marker -o "jsonpath={.data.version}")"; printf "RELEASE_FIELD version=%s\n" "$version"')" || {
    echo "The site release marker is unavailable."
    return 1
  }
  marker_line="$(jq -er '.value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[^\\n]+)\\n\\n\\[stderr\\]\\n\\s*\\z") | .out' \
    <<<"$response")" || {
    echo "The site release marker is unavailable."
    return 1
  }
  [[ "$marker_line" == "RELEASE_FIELD version="* ]] || {
    echo "The site release marker is unavailable."
    return 1
  }
  ADMISSION_MARKER="${marker_line#RELEASE_FIELD version=}"
  cp_release_version_valid "$ADMISSION_MARKER" || {
    echo "The site release marker is unavailable."
    return 1
  }
  summary="$(cp_release_read "$ADMISSION_MARKER" site)" || {
    echo "The release summary could not be read."
    return 1
  }
  jq -e --arg marker "$ADMISSION_MARKER" \
    --arg repository "$(jq -r '.releaseRepository' <<<"$ADMISSION_RELEASE_JSON")" '
    .version == $marker and .releaseRepository == $repository and
    (.admissionProbeArtefacts.image |
      type == "object" and .tag == ($marker + "-admission-image") and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$"))) and
    (.admissionProbeArtefacts.policy |
      type == "object" and .tag == ($marker + "-admission-policy") and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$")))
  ' <<<"$summary" >/dev/null || {
    if ! jq -e '
      (.admissionProbeArtefacts.image | type == "object") and
      (.admissionProbeArtefacts.policy | type == "object")
    ' <<<"$summary" >/dev/null; then
      echo "The release has no admission probe copies; build a new release."
    else
      echo "The release summary does not match the deployed release."
    fi
    return 1
  }
  admission_probe || {
    echo "The site release state could not be read."
    return 1
  }
  jq -e '.applied == "unchanged"' <<<"$ADMISSION_PROBE" >/dev/null || {
    echo "The release configuration has no applied revision."
    return 1
  }
  ADMISSION_POLICY_GENERATION="$(jq -er '.policyGeneration | numbers | select(. > 0)' \
    <<<"$ADMISSION_PROBE")" || {
    echo "The admission policy state is unavailable."
    return 1
  }
  jq -e '.policyAction == "Deny"' <<<"$ADMISSION_PROBE" >/dev/null || {
    echo "The admission policy is not enforcing."
    return 1
  }
  jq -e --arg marker "$ADMISSION_MARKER" '
    .marker == $marker and .ready == "True" and .verified == "True"
  ' <<<"$ADMISSION_PROBE" >/dev/null || {
    echo "The deployed release is not ready or verified."
    return 1
  }
  image_tag="$(jq -r '.admissionProbeArtefacts.image.tag' <<<"$summary")"
  policy_tag="$(jq -r '.admissionProbeArtefacts.policy.tag' <<<"$summary")"
  admission_step "release applied" "Applied"

  admission_apply_override "$image_tag" || return 1
  if ! admission_wait_image_refusal; then
    admission_step "other unit's image refused" "Failed"
    return 1
  fi
  admission_step "other unit's image refused" "Refused"
  admission_restore || return 1
  ADMISSION_OVERRIDE_STARTED=false
  if ! admission_wait_restored; then
    admission_step "configuration restored" "Timed out or failed"
    return 1
  fi
  admission_step "configuration restored" "Restored"

  admission_apply_override "$policy_tag" || return 1
  if ! admission_wait_policy_refusal; then
    admission_step "admission policy change refused" "Failed"
    return 1
  fi
  admission_step "admission policy change refused" "Refused"
  admission_restore || return 1
  ADMISSION_OVERRIDE_STARTED=false
  if ! admission_wait_restored; then
    admission_step "configuration restored" "Timed out or failed"
    return 1
  fi
  admission_step "configuration restored" "Restored"
}

main "$@" 2>&1 | cp_sanitise
