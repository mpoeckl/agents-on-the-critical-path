#!/usr/bin/env bash
# Usage: ./deploy.sh extension-versions <extension> [<extension> ...] | --site <run>
# Lists the five newest published versions of Azure CLI extensions with the SHA-256 of each package, from the extension index (nothing on Azure), for pinning in the bill of materials; a name with dots, such as microsoft.flux, is a cluster extension type, listed with its versions on the stable release train in the region; with --site, the extensions installed on the connected cluster of a site run, with their pinned and installed versions
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

name_pattern='^[a-z0-9][a-z0-9-]{0,62}$'
type_pattern='^[a-z][a-z0-9-]{0,62}(\.[a-z0-9][a-z0-9-]{0,62}){1,4}$'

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

# Extension type versions API: the first version that answers is used; the newer response
# lists one object per version, the older one lists the versions per release train.
extension_types_apis=(2024-11-01-preview 2023-05-01-preview 2022-01-15-preview)
type_versions='
  [
    ((if type == "array" then . else (.value // []) end)[]
      | {version: (.properties.version // ""),
         types: ((.properties.supportedClusterTypes // []) | join(", "))}),
    ((if type == "object" then (.versions // []) else [] end)[]
      | select(((.releaseTrain // "") | ascii_downcase) == "stable")
      | (.versions // [])[]
      | {version: ., types: ""})
  ]
  | map(select(.version != ""))
  | newest_versions(.version) | .[]
  | [$name, .version, (if .types == "" then "unknown" else .types end), $api] | @tsv'

type_rows() {
  local name="$1" api query response found="" answered=false error_file errors=""
  error_file="$(mktemp)"
  for api in "${extension_types_apis[@]}"; do
    query="api-version=${api}"
    [ "$api" = 2022-01-15-preview ] || query+="&releaseTrain=stable"
    if response="$(az rest --method get --only-show-errors \
      --url "/subscriptions/{subscriptionId}/providers/Microsoft.KubernetesConfiguration/locations/${AZURE_LOCATION}/extensionTypes/${name}/versions?${query}" \
      -o json 2>"$error_file")"; then
      answered=true
      found="$(jq -r --arg name "$name" --arg api "$api" "$newest_versions$type_versions" \
        <<<"$response" 2>/dev/null)" || found=""
      [ -z "$found" ] || break
    else
      errors+="$(printf '%s\terror\t%s\t%s' "$name" \
        "$(head -c 400 "$error_file" | tr '\n\t|' '   ')" "$api")"$'\n'
    fi
  done
  rm -f "$error_file"
  if [ -n "$found" ]; then
    printf '%s\n' "$found"
  elif [ "$answered" = true ]; then
    printf '%s\tnot found\tnone\tnone\n' "$name"
  else
    printf '%s' "$errors"
  fi
}

# The extension type resource types of the provider and their API versions, to choose an
# API version when a listing fails.
provider_rows() {
  cp_capture_output az provider show --namespace Microsoft.KubernetesConfiguration --only-show-errors \
    --query "resourceTypes[?contains(resourceType, 'xtensionType')].[resourceType, join(', ', apiVersions)]" \
    -o tsv | tr '|' ' ' || true
}

# The cluster extensions of a site run with the pinned and the installed version of each.
site_rows() {
  local run="$1" cluster_id response
  # The Azure CLI refuses --tag together with --resource-group, so the run tag is filtered in
  # the query; the run identifier has already been validated.
  cluster_id="$(az resource list --resource-group "$RG_SITE" \
    --resource-type Microsoft.Kubernetes/connectedClusters \
    --query "[?tags.run=='${run}'].id | [0]" -o tsv --only-show-errors)" || return 1
  [ -n "$cluster_id" ] || cp_fail "No connected cluster of run ${run}."
  response="$(az rest --method get --only-show-errors \
    --url "${cluster_id}/providers/Microsoft.KubernetesConfiguration/extensions?api-version=2025-03-01" \
    -o json)" || return 1
  jq -r '(.value // [])[] | [
      .name,
      (.properties.extensionType // "unknown"),
      (.properties.version // "none"),
      (.properties.currentVersion // "unknown"),
      ((.properties.autoUpgradeMinorVersion // false) | tostring),
      (.properties.provisioningState // "unknown")
    ] | @tsv' <<<"$response" |
    cp_table "Extension" "Type" "Pinned version" "Installed version" "Minor auto-upgrade" "State"
}

main() {
  if [ "${1:-}" = "--site" ]; then
    { [ "$#" -eq 2 ] && cp_run_id_ok "$2"; } || cp_fail "Usage: ./deploy.sh extension-versions --site <run>"
    cp_init
    site_rows "$2"
    return
  fi
  [ "$#" -ge 1 ] && [ "$#" -le 10 ] ||
    cp_fail "Usage: ./deploy.sh extension-versions <extension> [<extension> ...]"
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
    printf '%s' "$rows" |
      cp_table "Cluster extension type" "Version on the stable train" "Cluster types" "API version"
    printf '\n'
    provider_rows | cp_table "Resource type of the provider" "API versions"
  fi
}

main "$@" 2>&1 | cp_sanitise
