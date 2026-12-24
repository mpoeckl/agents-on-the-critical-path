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

  local commit repository
  local outputs registry key_vault release_key platform_key client_id state
  local repository_url version tools_response build_response guest summary rows line
  local marker_count=0 marker_repository marker_digest digests='{}'
  local commit_marker_count=0 commit_marker
  version="$(cp_release_default_version "$root")" || return $?
  commit="${CP_SOURCE_COMMIT:-$(git -C "$root" rev-parse HEAD 2>/dev/null || true)}"
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || {
    echo "Invalid source commit." >&2
    return 3
  }
  repository="${CP_SOURCE_REPOSITORY:-$(git -C "$root" remote get-url origin 2>/dev/null || true)}"
  if [[ "$repository" =~ ^git@([A-Za-z0-9.-]+):([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$ ]]; then
    repository="https://${BASH_REMATCH[1]}/${BASH_REMATCH[2]}"
  elif [[ "$repository" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
    repository="https://github.com/$repository"
  fi
  [[ "$repository" =~ ^https://[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || {
    echo "Invalid source repository." >&2
    return 3
  }
  repository_url="$repository"
  [[ "$repository_url" == *.git ]] || repository_url="$repository_url.git"
  local changes line refs remote_commit remote_ref remote_match=false
  changes="$(git -C "$root" status --porcelain --untracked-files=normal 2>/dev/null)" || {
    echo "Source tree is not clean." >&2
    return 3
  }
  while IFS= read -r line; do
    [[ -z "$line" || "$line" == "?? result.md" ]] || {
      echo "Source tree is not clean." >&2
      return 3
    }
  done <<<"$changes"
  (( $(cp_remaining) > 0 )) || return 75
  if ! refs="$(GIT_TERMINAL_PROMPT=0 run_bounded git ls-remote "$repository_url" 2>/dev/null)"; then
    (( $(cp_remaining) > 0 )) || return 75
    echo "Source commit is not available on the remote." >&2
    return 3
  fi
  while read -r remote_commit remote_ref; do
    [[ "$remote_commit" =~ ^[0-9a-f]{40}$ ]] || continue
    if [ "$remote_commit" = "$commit" ] ||
      git -C "$root" merge-base --is-ancestor "$commit" "$remote_commit" 2>/dev/null; then
      remote_match=true
      break
    fi
  done <<<"$refs"
  if [ "$remote_match" != true ]; then
    echo "Source commit is not available on the remote." >&2
    return 3
  fi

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

  tools_response="$(cp_vm_run_command "$RG_PLATFORM" "$machine" build-tools \
    "@$root/scripts/build/tools.sh")" ||
    cp_fail "Build machine tools could not be installed."
  guest="$(guest_output "$tools_response")" ||
    cp_fail "Build machine tools returned invalid output."
  if [ "$guest" != "build-tools: ready" ]; then
    print_diagnostics "build-tools" "$guest"
    cp_fail "Build machine tools could not be installed."
  fi

  build_response="$(cp_vm_run_command "$RG_PLATFORM" "$machine" build-release \
    "@$root/scripts/build/build-release.sh" \
    --parameters "arg1=$repository_url" "arg2=$commit" "arg3=$version" "arg4=$registry" \
    "arg5=$key_vault" "arg6=$release_key" "arg7=$platform_key" "arg8=$client_id")" ||
    cp_fail "Release build failed on the build machine."
  guest="$(guest_output "$build_response")" ||
    cp_fail "Release build returned invalid output."
  summary="$(awk '!/^BUILD_DIGEST / && !/^BUILD_COMMIT / { last = $0 } END { print last }' \
    <<<"$guest")"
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
  while IFS= read -r line; do
    [[ "$line" == BUILD_DIGEST* ]] || continue
    [[ "$line" =~ ^BUILD_DIGEST[[:space:]]([A-Za-z0-9._/-]+)=sha256:([0-9a-f]{64})$ ]] ||
      cp_fail "Release build returned a malformed digest marker."
    marker_repository="${BASH_REMATCH[1]}"
    marker_digest="sha256:${BASH_REMATCH[2]}"
    jq -e --arg repository "$marker_repository" 'has($repository) | not' \
      <<<"$digests" >/dev/null ||
      cp_fail "Release build returned a duplicate digest marker."
    digests="$(jq -c --arg repository "$marker_repository" --arg digest "$marker_digest" \
      '. + {($repository): $digest}' <<<"$digests")" ||
      cp_fail "Release build returned invalid digest markers."
    marker_count=$((marker_count + 1))
  done <<<"$guest"
  (( marker_count > 0 )) || cp_fail "Release build returned no digest markers."
  while IFS= read -r line; do
    [[ "$line" == BUILD_COMMIT* ]] || continue
    [[ "$line" =~ ^BUILD_COMMIT[[:space:]]([0-9a-f]{12})$ ]] ||
      cp_fail "Release build returned a malformed commit marker."
    commit_marker="${BASH_REMATCH[1]}"
    commit_marker_count=$((commit_marker_count + 1))
  done <<<"$guest"
  (( commit_marker_count == 1 )) ||
    cp_fail "Release build returned a missing or duplicate commit marker."
  [[ "$commit_marker" == "${commit:0:12}" ]] ||
    cp_fail "Release build returned a different commit."
  jq -e --argjson digests "$digests" '
    all(.images | keys[]; $digests["images/" + .] | type == "string") and
    all(["platform", "release", "invalid-release", "admission-image", "admission-policy"][];
      $digests[.] | type == "string") and
    (($digests | keys | length) == ((.images | length) + 5))
  ' <<<"$summary" >/dev/null ||
    cp_fail "Release build returned incomplete digest markers."
  summary="$(jq -ce --arg commit "$commit" --argjson digests "$digests" '
    . + {commit: $commit} |
    .images |= with_entries(.value = $digests["images/" + .key]) |
    .platformArtefact = $digests.platform |
    .releaseArtefact = $digests.release |
    .invalidReleaseArtefact = $digests["invalid-release"] |
    .admissionProbeArtefacts.image.digest = $digests["admission-image"] |
    .admissionProbeArtefacts.policy.digest = $digests["admission-policy"]
  ' <<<"$summary")" || cp_fail "Release build returned invalid digest markers."
  jq -e --arg version "$version" --arg commit "$commit" --argjson digests "$digests" '
    type == "object" and .version == $version and .commit == $commit and
    (.images | type == "object") and (.scan | type == "object") and
    (($digests | keys | length) == ((.images | length) + 5)) and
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
