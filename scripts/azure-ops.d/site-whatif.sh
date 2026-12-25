#!/usr/bin/env bash
# Usage: ./deploy.sh site-whatif <lean|fidelity|gpu>
# Summarises the proposed changes to a cloud site without deploying it.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"

# A general-purpose size for previewing the GPU agent when the preflight
# validation of the what-if refuses the profile by quota or by policy.
readonly SITE_WHATIF_GPU_STAND_IN="Standard_D4s_v6"

# Prints the outer and inner error codes of a failed what-if, never a message.
site_whatif_error_codes() {
  {
    sed -nE \
      -e 's/^ERROR: \(([A-Za-z][A-Za-z0-9._-]{0,79})\).*/\1/p' \
      -e 's/^(ERROR: )?([A-Z][A-Za-z0-9._]{2,79}) - .*/\2/p' \
      -e 's/^Exception Details:[[:space:]]*\(([A-Za-z][A-Za-z0-9._-]{0,79})\).*/\1/p' \
      -e 's/^[[:space:]]+\(([A-Za-z][A-Za-z0-9._-]{0,79})\) .*/\1/p' \
      -e 's/^[[:space:]]*Code: ([A-Za-z][A-Za-z0-9._-]{0,79})[[:space:]]*$/\1/p' \
      "$1"
    grep -oE "[\"']code[\"'][[:space:]]*:[[:space:]]*[\"'][A-Za-z][A-Za-z0-9._-]{0,79}[\"']" "$1" |
      sed -E "s/.*[\"']([^\"']+)[\"']\$/\1/"
  } | awk '!seen[$0]++ && n < 8 { printf "%s%s", (n++ ? ", " : ""), $0 } END { if (n) print "" }'
}

site_whatif_remove_files() {
  local status=$?
  rm -f "${SITE_WHATIF_ERRORS:-}"
  site_remove_temp_files
  return "$status"
}

# Runs the what-if with the current parameters; its errors go to a private file.
site_whatif_run() {
  local remaining
  remaining="$(cp_remaining)"
  [ "$remaining" -gt 0 ] || return 1
  timeout "$remaining" az deployment group what-if --name cp-site-whatif --resource-group "$RG_SITE" \
    --template-file infra/sites/cloud/main.bicep --parameters "@$SITE_PARAMETERS" \
    --no-pretty-print --only-show-errors -o json 2>"$SITE_WHATIF_ERRORS"
}

# Succeeds when the error codes include a refusal by quota or by policy.
site_whatif_refused_by_subscription() {
  [[ ", $1, " == *", QuotaExceeded, "* || ", $1, " == *", RequestDisallowedByPolicy, "* ]]
}

# Replaces the size of the GPU agent pool with the stand-in size.
site_whatif_use_gpu_stand_in() {
  local updated
  updated="$(mktemp)" || return 1
  chmod 600 "$updated"
  if ! jq --arg size "$SITE_WHATIF_GPU_STAND_IN" '
    def stand_in: map(if .name == "gpu" then .size = $size else . end);
    if .parameters then .parameters.agentPools.value |= stand_in else .agentPools |= stand_in end
  ' "$SITE_PARAMETERS" >"$updated"; then
    rm -f "$updated"
    return 1
  fi
  cat "$updated" >"$SITE_PARAMETERS"
  rm -f "$updated"
}

main() {
  [ "$#" -eq 1 ] || { echo "Usage: ./deploy.sh site-whatif <lean|fidelity|gpu>"; return 1; }
  local parameter_file
  case "$1" in
    lean) parameter_file="infra/sites/cloud/test.bicepparam" ;;
    gpu) parameter_file="infra/sites/cloud/gpu.bicepparam" ;;
    fidelity) parameter_file="infra/sites/cloud/fidelity.bicepparam" ;;
    *) echo "Unknown site profile."; return 1 ;;
  esac
  cp_init || return 1
  cp_deadline 55 || return 1
  SITE_PARAMETERS="$(mktemp)"
  SITE_WHATIF_ERRORS="$(mktemp)"
  chmod 600 "$SITE_PARAMETERS" "$SITE_WHATIF_ERRORS"
  trap site_whatif_remove_files EXIT
  export SITE_WHATIF_PROFILE="$1"
  site_prepare r000000 || return 1
  site_build_parameters false "" '{}' "$SITE_PARAMETERS" "$parameter_file" || return 1
  local result rows codes
  if ! result="$(site_whatif_run)"; then
    codes="$(site_whatif_error_codes "$SITE_WHATIF_ERRORS" || true)"
    if [ "$1" != gpu ] || ! site_whatif_refused_by_subscription "$codes" ||
      ! site_whatif_use_gpu_stand_in; then
      echo "Site what-if failed${codes:+: $codes}."
      return 1
    fi
    echo "The what-if refused the gpu profile with $codes;" \
      "the preview uses the stand-in size $SITE_WHATIF_GPU_STAND_IN for the GPU agent."
    if ! result="$(site_whatif_run)"; then
      codes="$(site_whatif_error_codes "$SITE_WHATIF_ERRORS" || true)"
      echo "Site what-if failed${codes:+: $codes}."
      return 1
    fi
  fi
  if ! rows="$(jq -r '
    def resource_type:
      split("/") | [range(0; length) as $i | select(.[ $i ] | ascii_downcase == "providers") | $i] as $providers
      | if ($providers | length) == 0 then error("missing provider") else .[$providers[-1] + 1:] end
      | if length < 3 or (length % 2) != 1 then error("invalid resource id") else . end
      | [.[0], (range(1; length; 2) as $i | .[$i])] | join("/")
      | select(test("^[A-Za-z0-9.]+(/[A-Za-z0-9.-]+)+$"));
    if (.changes | type) != "array" then error("missing changes") else .changes end
    | map([(.resourceId | resource_type), (.changeType | select(test("^(Create|Delete|Deploy|Ignore|Modify|NoChange|Unsupported)$")))])
    | if any(.[]; length != 2) then error("invalid change") else . end
    | group_by(.)[] | [.[0][0], .[0][1], length] | @tsv
  ' <<<"$result")"; then
    echo "Site what-if returned an invalid result."
    return 1
  fi
  printf '%s\n' "$rows" | cp_table "Resource type" "Change" "Count"
}

main "$@" 2>&1 | cp_sanitise
