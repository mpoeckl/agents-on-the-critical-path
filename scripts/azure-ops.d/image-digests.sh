#!/usr/bin/env bash
# Usage: ./deploy.sh image-digests <image reference> [<image reference> ...]
# Prints the digest of each tagged image and of its platform images, read on the runner (nothing on Azure), for pinning in the bill of materials
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

reference_pattern='^[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]+)?/[a-z0-9]+([._/-][a-z0-9]+)*:[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$'

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 10 ] ||
    cp_fail "Usage: ./deploy.sh image-digests <image reference> [<image reference> ...]"
  local reference manifest rows=""
  for reference in "$@"; do
    [[ "$reference" =~ $reference_pattern ]] ||
      cp_fail "Invalid image reference: use <registry>/<repository>:<tag>."
  done
  for reference in "$@"; do
    manifest="$(docker buildx imagetools inspect --format '{{json .Manifest}}' "$reference" 2>/dev/null)" ||
      cp_fail "Could not read the image reference $reference."
    rows+="$(jq -r --arg reference "$reference" '
      [$reference, (if .manifests then "index" else "image" end), .digest],
      (.manifests[]?
        | select((.platform.os // "unknown") != "unknown")
        | [$reference,
           "\(.platform.os)/\(.platform.architecture)\(if .platform.variant then "/" + .platform.variant else "" end)",
           .digest])
      | @tsv' <<<"$manifest")"$'\n'
  done
  printf '%s' "$rows" | cp_table "Reference" "Kind" "Digest"
}

main "$@" 2>&1 | cp_sanitise
