#!/usr/bin/env bash
# Usage: /azure extension-versions <extension> [<extension> ...]
# Lists the five newest published versions of Azure CLI extensions with the SHA-256 of each package, from the extension index (nothing on Azure), for pinning in the bill of materials
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

name_pattern='^[a-z0-9][a-z0-9-]{0,62}$'

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 10 ] ||
    cp_fail "Usage: /azure extension-versions <extension> [<extension> ...]"
  local name index found rows=""
  for name in "$@"; do
    [[ "$name" =~ $name_pattern ]] || cp_fail "Invalid extension name."
  done
  index="$(az extension list-available --show-details -o json --only-show-errors)"
  for name in "$@"; do
    found="$(jq -r --arg name "$name" '
      def version_part_key:
        capture("^(?<number>[0-9]+)(?<suffix>.*)$")
        | [
            (.number | tonumber),
            (if .suffix == "" then 1 else 0 end),
            (try (.suffix | capture("(?<number>[0-9]+)$").number | tonumber) catch 0),
            .suffix
          ];
      (.[$name] // [])
      | map(select((.metadata.version // "") != ""))
      | sort_by(.metadata.version | split(".") | map(version_part_key))
      | reverse | .[0:5][]
      | [$name, .metadata.version, ("sha256:" + (.sha256Digest // "unknown"))] | @tsv' <<<"$index")"
    if [ -n "$found" ]; then
      rows+="$found"$'\n'
    else
      rows+="$name"$'\tnot found\tnone\n'
    fi
  done
  printf '%s' "$rows" | cp_table "Extension" "Version" "Digest"
}

main "$@" 2>&1 | cp_sanitise
