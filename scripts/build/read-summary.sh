#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 4 ]; then
  exit 1
fi

registry="$1"
version="$2"
client_id="$3"
kind="$4"
tool_dir="${CP_BUILD_TOOLS_DIR:-/var/lib/critical-path-build}"
export PATH="$tool_dir/bin:$PATH"
export HOME="${HOME:-/root}"

# Standard error reaches the command only on a failed read, which prints its last lines masked.
# The line number and the free space of the tool directory locate the failing step.
report_failure() {
  local free
  free="$(df -Pk "$tool_dir" 2>/dev/null | awk 'NR == 2 { print $4 }')" || free=""
  printf 'read-summary: line %s failed; free space %s KiB\n' "$1" "${free:-unknown}" >&2
}
trap 'report_failure "$LINENO"' ERR
[[ "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ ]] || exit 1
[[ "$version" =~ ^[0-9a-f]{7,40}-[0-9]+$ ]] || exit 1
[[ "$client_id" =~ ^[0-9a-fA-F-]{36}$ ]] || exit 1
[[ "$kind" == site || "$kind" == images ]] || exit 1

directory="$(mktemp -d "$tool_dir/summary.XXXXXX")"
trap 'rm -rf -- "$directory"' EXIT
mkdir -m 700 "$directory/docker"
chmod 700 "$directory/docker"
export DOCKER_CONFIG="$directory/docker"
az login --identity --client-id "$client_id" --allow-no-subscriptions --output none \
  >/dev/null 2>&1
token="$(az acr login --name "${registry%%.*}" --expose-token --query accessToken \
  --output tsv --only-show-errors)"
[ -n "$token" ]
printf '%s' "$token" | oras login "$registry" \
  --username 00000000-0000-0000-0000-000000000000 --password-stdin >/dev/null 2>&1
oras pull "$registry/releases/summary:$version" --output "$directory" >/dev/null 2>&1
jq -ec --arg version "$version" --arg registry "$registry" '
  select(type == "object" and .version == $version and
    .platformRepository == ("oci://" + $registry + "/releases/platform") and
    .releaseRepository == ("oci://" + $registry + "/releases/local-zone") and
    (.platformArtefact | type == "object" and
      (.tag | type == "string" and length > 0) and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$"))) and
    (.releaseArtefact | type == "object" and
      (.tag | type == "string" and length > 0) and
      (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$"))) and
    ((.invalidReleaseArtefact == null) or
      (.invalidReleaseArtefact | type == "object" and
        (.tag | type == "string" and length > 0) and
        (.digest | type == "string" and test("^sha256:[0-9a-f]{64}$")))) and
    (.platformPublicKey | type == "string" and startswith("-----BEGIN PUBLIC KEY-----")) and
    (.releasePublicKey | type == "string" and startswith("-----BEGIN PUBLIC KEY-----")))
' "$directory/summary.json" >/dev/null
if [ "$kind" = site ]; then
  jq -c '{version,platformRepository,releaseRepository,platformArtefact,
    releaseArtefact,invalidReleaseArtefact,admissionProbeArtefacts,
    platformPublicKey,releasePublicKey}' "$directory/summary.json"
else
  jq -ec --arg registry "$registry" '
    select(.images | type == "object" and
      all(.[]; type == "string" and
        test("^" + $registry + "/[a-z0-9-]+@sha256:[0-9a-f]{64}$")))
    | {version,images}
  ' "$directory/summary.json"
fi
