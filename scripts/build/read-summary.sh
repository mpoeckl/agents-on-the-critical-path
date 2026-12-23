#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 4 ] || [ "$#" -gt 5 ]; then
  exit 1
fi

registry="$1"
version="$2"
client_id="$3"
kind="$4"
mode="${5:-json}"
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

release_version_valid() {
  local value="$1"
  [[ "$value" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,38}$ ]] || return 1
  [[ ! "$value" =~ eyJ[A-Za-z0-9_-]{8,} ]] || return 1
  [[ ! "$value" =~ [0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12} ]] || return 1
  [[ ! "$value" =~ ([0-9]{1,3}\.){3}[0-9]{1,3} ]]
}

release_artefact_tag() {
  local version="$1"
  case "$2" in
    platform|release) printf '%s\n' "$version" ;;
    invalid) printf '%s-invalid\n' "$version" ;;
    admission-image) printf '%s-admission-image\n' "$version" ;;
    admission-policy) printf '%s-admission-policy\n' "$version" ;;
    *) return 2 ;;
  esac
}

[[ "$registry" =~ ^[a-z0-9-]+\.azurecr\.io$ ]] || exit 1
release_version_valid "$version" || exit 1
[[ "$client_id" =~ ^[0-9a-fA-F-]{36}$ ]] || exit 1
[[ "$kind" == site || "$kind" == images ]] || exit 1
[[ "$mode" == json || "$mode" == markers ]] || exit 1

directory="$(mktemp -d "$tool_dir/summary.XXXXXX")"
trap 'rm -rf -- "$directory"' EXIT
mkdir -m 700 "$directory/docker"
chmod 700 "$directory/docker"
export DOCKER_CONFIG="$directory/docker"
az login --identity --client-id "$client_id" --allow-no-subscriptions --output none \
  >/dev/null 2>&1
# A refused login prints how the login server resolves (private, public or none) and whether it
# answers HTTPS, without addresses, before the failure line; the command repeats the read.
if ! token="$(az acr login --name "${registry%%.*}" --expose-token --query accessToken \
  --output tsv --only-show-errors)" || [ -z "$token" ]; then
  addresses="$(timeout 5 getent ahostsv4 "$registry" 2>/dev/null | awk '{ print $1 }' |
    sort -u)" || addresses=""
  state=none
  while IFS= read -r address; do
    [ -n "$address" ] || continue
    case "$address" in
      10.* | 192.168.* | 172.1[6-9].* | 172.2[0-9].* | 172.3[01].*)
        [ "$state" = public ] || state=private
        ;;
      *) state=public ;;
    esac
  done <<<"$addresses"
  printf 'registry login server resolves: %s\n' "$state" >&2
  if curl --silent --output /dev/null --connect-timeout 10 --max-time 15 --proto '=https' \
    "https://$registry/v2/" 2>/dev/null; then
    printf 'registry login server answers HTTPS: yes\n' >&2
  else
    printf 'registry login server answers HTTPS: no\n' >&2
  fi
  false
fi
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
if [ "$mode" = markers ]; then
  printf 'RELEASE_FIELD version=%s\n' "$version"
  for field in platform release invalid admission-image admission-policy; do
    expected="$(release_artefact_tag "$version" "$field")"
    if ! jq -e --arg field "$field" --arg expected "$expected" '
      (if $field == "platform" then .platformArtefact
       elif $field == "release" then .releaseArtefact
       elif $field == "invalid" then .invalidReleaseArtefact
       elif $field == "admission-image" then .admissionProbeArtefacts.image
       else .admissionProbeArtefacts.policy end) as $artefact
      | if $artefact == null and ($field != "platform" and $field != "release")
        then true else $artefact.tag == $expected end
    ' "$directory/summary.json" >/dev/null; then
      echo "CHECK tags=mismatch"
      printf 'Release tag mismatch: %s; run build-release again.\n' "$field" >&2
      exit 1
    fi
  done
  echo "CHECK tags=ok"
  exit 0
fi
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
