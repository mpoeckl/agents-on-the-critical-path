#!/usr/bin/env bash
# Usage: /azure build-release
# Builds and publishes a signed release on the private build machine.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cleanup_needed=false
machine=""

cleanup() {
  local status=$?
  trap - EXIT
  if [ "$cleanup_needed" = true ]; then
    local remaining
    remaining="$(cp_remaining)"
    if (( remaining > 0 )); then
      timeout "$remaining" az vm deallocate --resource-group "$RG_PLATFORM" --name "$machine" \
        --output none --only-show-errors >/dev/null 2>&1 || status=1
    else
      status=1
    fi
  fi
  exit "$status"
}

run_bounded() {
  local remaining
  remaining="$(cp_remaining)"
  (( remaining > 0 )) || return 124
  timeout "$remaining" "$@"
}

# Runs a guest script through Run Command and writes its response to the file named first.
# When the invocation itself fails, sets run_guest_reason to a reason that names no resource:
# the Azure error code in parentheses, "timed out" or "failed".
run_guest() {
  local output="$1" errors status=0 code
  shift
  errors="$(mktemp)"
  run_bounded az vm run-command invoke --resource-group "$RG_PLATFORM" --name "$machine" \
    --command-id RunShellScript "$@" --output json --only-show-errors \
    >"$output" 2>"$errors" || status=$?
  code="$(grep -oE '\([A-Za-z][A-Za-z0-9]{2,80}\)' "$errors" | head -n 1 | tr -d '()' || true)"
  rm -f "$errors"
  if [ "$status" -eq 0 ]; then
    return 0
  elif [ "$status" -eq 124 ]; then
    run_guest_reason="timed out"
  else
    run_guest_reason="${code:-failed}"
  fi
  return 1
}

# Prints the last lines of a guest script's output, shortened and without anything that looks
# like a token; the output of the command is sanitised as a whole.
redacted_tail() {
  tail -n 5 | stdbuf -oL cut -c1-240 |
    sed -u -E 's/eyJ[A-Za-z0-9_-]{8,}(\.[A-Za-z0-9_-]+)*/<token>/g; s/[A-Za-z0-9+\/=_-]{40,}/<redacted>/g'
}

# Prints the standard output of a guest script. A response without the expected shape, or
# with anything on standard error, fails after printing the last lines of that output. The
# pattern uses [\s\S] because "." of jq's regular expressions does not match a newline.
guest_output() {
  local parts stderr_text
  parts="$(jq -ec '
    .value | select(type == "array" and length == 1) | .[0] |
    select(.code == "ProvisioningState/succeeded") | .message | strings |
    capture("\\A(?:Enable succeeded: ?\\n)?\\[stdout\\]\\n(?<out>[\\s\\S]*?)\\n?\\n\\[stderr\\]\\n(?<err>[\\s\\S]*)\\z")
  ' <<<"$1")" || return 1
  stderr_text="$(jq -r '.err' <<<"$parts")"
  if [ -n "${stderr_text//[[:space:]]/}" ]; then
    # Standard output of the command, also when guest_output runs in a command substitution.
    printf '%s\n' "$stderr_text" | redacted_tail >&3
    return 1
  fi
  jq -r '.out' <<<"$parts"
}

# Prints the diagnostic lines of a failed guest script ("<prefix>: | <text>"), which the guest
# shortens and clears of anything that looks like a token; the output is sanitised as a whole.
print_diagnostics() {
  local line
  while IFS= read -r line; do
    [[ "$line" == "$1: | "* ]] && printf '%s\n' "${line#"$1: | "}"
  done <<<"$2"
  return 0
}

main() {
  exec 3>&1
  trap cleanup EXIT
  trap 'exit 1' INT TERM
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure build-release"
  cp_init
  cp_deadline 85

  local commit="${GITHUB_SHA:-}" run_number="${GITHUB_RUN_NUMBER:-}"
  local server="${GITHUB_SERVER_URL:-}" repository="${GITHUB_REPOSITORY:-}"
  local outputs registry key_vault release_key platform_key client_id state
  local repository_url version tools_response build_response guest summary rows response_file
  [[ "$commit" =~ ^[0-9a-f]{40}$ && "$run_number" =~ ^[0-9]+$ && "$run_number" != 0 ]] ||
    cp_fail "GitHub commit or run number is invalid."
  [[ "$server" =~ ^https://[A-Za-z0-9.-]+$ &&
    "$repository" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] ||
    cp_fail "GitHub repository settings are invalid."
  repository_url="$server/$repository.git"
  version="${commit:0:7}-$run_number"

  outputs="$(run_bounded az stack group show --name cp-platform --resource-group "$RG_PLATFORM" \
    --query outputs --output json --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read platform outputs."
  registry="$(jq -er '.registryLoginServer.value | strings | select(length > 0)' <<<"$outputs")" &&
    key_vault="$(jq -er '.keyVaultName.value | strings | select(length > 0)' <<<"$outputs")" &&
    release_key="$(jq -er '.releaseSigningKeyName.value | strings | select(length > 0)' <<<"$outputs")" &&
    platform_key="$(jq -er '.platformSigningKeyName.value | strings | select(length > 0)' <<<"$outputs")" &&
    client_id="$(jq -er '.buildIdentityClientId.value | strings | select(length > 0)' <<<"$outputs")" &&
    machine="$(jq -er '.buildMachineName.value | strings | select(length > 0)' <<<"$outputs")" ||
    cp_fail "Required platform outputs are missing."
  [[ "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ &&
    "$client_id" =~ ^[0-9a-fA-F-]{36}$ ]] ||
    cp_fail "Required platform outputs are invalid."

  state="$(run_bounded az vm get-instance-view --resource-group "$RG_PLATFORM" --name "$machine" \
    --query "instanceView.statuses[?starts_with(code, 'PowerState/')].code | [0]" \
    --output tsv --only-show-errors 2>/dev/null)" ||
    cp_fail "Could not read build machine state."
  case "$state" in
    PowerState/deallocated)
      cleanup_needed=true
      run_bounded az vm start --resource-group "$RG_PLATFORM" --name "$machine" \
        --output none --only-show-errors >/dev/null 2>&1 ||
        cp_fail "Could not start build machine."
      ;;
    PowerState/running) ;;
    *) cp_fail "Build machine state is unavailable." ;;
  esac

  run_guest_reason="failed"
  response_file="$(mktemp)"
  run_guest "$response_file" --scripts "@$root/scripts/build/tools.sh" ||
    cp_fail "Build machine tools could not be installed (Run Command: $run_guest_reason)."
  tools_response="$(cat "$response_file")"
  guest="$(guest_output "$tools_response")" ||
    cp_fail "Build machine tools returned invalid output."
  if [ "$guest" != "build-tools: ready" ]; then
    print_diagnostics "build-tools" "$guest"
    cp_fail "Build machine tools could not be installed."
  fi

  run_guest "$response_file" --scripts "@$root/scripts/build/build-release.sh" \
    --parameters "arg1=$repository_url" "arg2=$commit" "arg3=$version" "arg4=$registry" \
    "arg5=$key_vault" "arg6=$release_key" "arg7=$platform_key" "arg8=$client_id" ||
    cp_fail "Release build failed on the build machine (Run Command: $run_guest_reason)."
  build_response="$(cat "$response_file")"
  rm -f "$response_file"
  guest="$(guest_output "$build_response")" ||
    cp_fail "Release build returned invalid output."
  summary="${guest##*$'\n'}"
  if [[ "$summary" =~ ^build-release:\ ([a-z][a-z ]{0,40})\ failed$ ]]; then
    local failed_step="${BASH_REMATCH[1]}"
    print_diagnostics "build-release" "$guest"
    # A refused registry login also prints the Azure state of the path to the registry while
    # the build machine still runs.
    if [ "$failed_step" = login ]; then
      cp_registry_path_state "$registry" "$machine" || echo "Registry path state: unavailable"
    fi
    cp_fail "Release build failed in the step $failed_step."
  fi
  jq -e --arg version "$version" --arg commit "$commit" '
    type == "object" and .version == $version and .commit == $commit and
    (.images | type == "object") and (.scan | type == "object") and
    all(.images[]; type == "string" and test("^sha256:[0-9a-f]{64}$")) and
    all(.scan[]; type == "array" and length == 5 and all(.[]; type == "number")) and
    ((.images | keys) == (.scan | keys)) and
    (.platformArtefact | type == "string" and test("^sha256:[0-9a-f]{64}$")) and
    (.releaseArtefact | type == "string" and test("^sha256:[0-9a-f]{64}$")) and
    (.invalidReleaseArtefact | type == "string" and test("^sha256:[0-9a-f]{64}$")) and
    (.admissionProbeArtefacts.image |
      type == "object" and .tag == ($version + "-admission-image") and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$"))) and
    (.admissionProbeArtefacts.policy |
      type == "object" and .tag == ($version + "-admission-policy") and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$")))
  ' <<<"$summary" >/dev/null || {
    printf '%s\n' "$guest" | redacted_tail
    cp_fail "Release build returned an invalid summary."
  }

  # Inside to_entries the context is one image entry, so the counts are read from the bound
  # root object rather than from the entry.
  rows="$(jq -r '
    .scan as $scan | .images | to_entries[] |
    [.key, .value] + ($scan[.key] | map(tostring)) | @tsv
  ' <<<"$summary" | while IFS=$'\t' read -r image digest critical high medium low unknown; do
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$image" \
      "$registry/$image@$digest" "$critical" "$high" "$medium" "$low" "$unknown"
  done)"
  printf 'Version: %s\n\n' "$version"
  printf '| Image | Digest reference | Critical | High | Medium | Low | Unknown |\n'
  printf '| --- | --- | --- | --- | --- | --- | --- |\n'
  while IFS=$'\t' read -r image reference critical high medium low unknown; do
    printf '| %s | %s | %s | %s | %s | %s | %s |\n' \
      "$image" "$reference" "$critical" "$high" "$medium" "$low" "$unknown"
  done <<<"$rows"
  printf '\n| Artefact | Tag | Digest |\n| --- | --- | --- |\n'
  jq -r '
    "| platform | '"$version"' | \(.platformArtefact) |",
    "| release | '"$version"' | \(.releaseArtefact) |",
    "| release (invalid signature) | '"$version"'-invalid | \(.invalidReleaseArtefact) |",
    "| admission image probe | \(.admissionProbeArtefacts.image.tag) | \(.admissionProbeArtefacts.image.digest) |",
    "| admission policy probe | \(.admissionProbeArtefacts.policy.tag) | \(.admissionProbeArtefacts.policy.digest) |"
  ' <<<"$summary"
}

main "$@" 2>&1 | cp_sanitise
