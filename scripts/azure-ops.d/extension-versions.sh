#!/usr/bin/env bash
# Usage: /azure extension-versions <extension> [<extension> ...]
# Lists the five newest published versions of Azure CLI extensions with the SHA-256 of each package, from the extension index (nothing on Azure), for pinning in the bill of materials; a name with dots, such as microsoft.flux, is a cluster extension type, listed with its versions on the stable release train in the region
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

name_pattern='^[a-z0-9][a-z0-9-]{0,62}$'
type_pattern='^[a-z][a-z0-9-]{0,62}(\.[a-z0-9][a-z0-9-]{0,62}){1,4}$'
extension_types_api='2024-11-01-preview'

# jq definition: newest_versions sorts version strings such as 1.3.0b6 numerically,
# a final release before its prereleases, and keeps the five newest.
newest_versions='
  def version_part_key:
    capture("^(?<number>[0-9]+)(?<suffix>.*)$")
    | [
        (.number | tonumber),
        (if .suffix == "" then 1 else 0 end),
        (try (.suffix | capture("(?<number>[0-9]+)$").number | tonumber) catch 0),
        .suffix
      ];
  def version_key: split(".") | map(version_part_key);
  def newest_versions(get_version): sort_by(get_version | version_key) | reverse | .[0:5];'

cli_rows() {
  local index="$1" name="$2" found
  found="$(jq -r --arg name "$name" "$newest_versions"'
      (.[$name] // [])
      | map(select((.metadata.version // "") != ""))
      | newest_versions(.metadata.version) | .[]
      | [$name, .metadata.version, ("sha256:" + (.sha256Digest // "unknown"))] | @tsv' <<<"$index")"
  if [ -n "$found" ]; then
    printf '%s\n' "$found"
  else
    printf '%s\tnot found\tnone\n' "$name"
  fi
}

type_rows() {
  local name="$1" response found
  response="$(az rest --method get --only-show-errors \
    --url "/subscriptions/{subscriptionId}/providers/Microsoft.KubernetesConfiguration/locations/${AZURE_LOCATION}/extensionTypes/${name}/versions?api-version=${extension_types_api}&releaseTrain=stable" \
    -o json 2>/dev/null)" || response='{"value": []}'
  found="$(jq -r --arg name "$name" "$newest_versions"'
      (.value // [])
      | map(select((.properties.version // "") != ""))
      | newest_versions(.properties.version) | .[]
      | [$name, .properties.version, ((.properties.supportedClusterTypes // []) | join(", "))] | @tsv' <<<"$response")"
  if [ -n "$found" ]; then
    printf '%s\n' "$found"
  else
    printf '%s\tnot found\tnone\n' "$name"
  fi
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 10 ] ||
    cp_fail "Usage: /azure extension-versions <extension> [<extension> ...]"
  local name index="" cli_names=() type_names=() rows=""
  for name in "$@"; do
    if [[ "$name" =~ $name_pattern ]]; then
      cli_names+=("$name")
    elif [[ "$name" =~ $type_pattern ]]; then
      type_names+=("$name")
    else
      cp_fail "Invalid extension name."
    fi
  done
  if [ "${#type_names[@]}" -gt 0 ] && [ -z "${AZURE_LOCATION:-}" ]; then
    cp_fail "Required Azure environment setting is missing: AZURE_LOCATION"
  fi
  if [ "${#cli_names[@]}" -gt 0 ]; then
    index="$(az extension list-available --show-details -o json --only-show-errors)"
    for name in "${cli_names[@]}"; do
      rows+="$(cli_rows "$index" "$name")"$'\n'
    done
    printf '%s' "$rows" | cp_table "Extension" "Version" "Digest"
  fi
  if [ "${#type_names[@]}" -gt 0 ]; then
    rows=""
    for name in "${type_names[@]}"; do
      rows+="$(type_rows "$name")"$'\n'
    done
    [ "${#cli_names[@]}" -eq 0 ] || printf '\n'
    printf '%s' "$rows" | cp_table "Cluster extension type" "Version on the stable train" "Cluster types"
  fi
}

main "$@" 2>&1 | cp_sanitise
