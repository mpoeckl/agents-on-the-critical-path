#!/usr/bin/env bash
# Usage: /azure status
# Lists the stacks, runs, running machines, hourly-charged gateways, unmanaged resources and soft-deleted resources of the test environment
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

age_filter='def age: (.systemData.createdAt // .properties.createdAtUtc // .properties.timestamp // .tags.createdAt // "") as $created | if $created == "" then "unknown" else ((now - ($created | fromdateiso8601)) / 3600 | floor | tostring) end;'

main() {
  cp_init
  local group stacks rows runs clusters machines apim gateways_json resources managed
  local pipeline_found=false
  local -a groups=("$RG_PLATFORM" "$RG_CLOUD" "$RG_SITE") site_groups=("$RG_SITE")
  declare -A seen=()
  declare -A site_seen=()
  local stack_rows="" run_rows="" cluster_rows="" machine_rows="" gateway_rows="" unmanaged_rows=""

  runs="$(az group list --tag project=agents-on-the-critical-path -o json --only-show-errors)"
  rows="$(jq -r '.[] | select(.tags.run != null) | .name' <<<"$runs")"
  while IFS= read -r group; do
    [ -z "$group" ] || groups+=("$group")
    [ -z "$group" ] || site_groups+=("$group")
  done <<< "$rows"

  cp_section "Deployment stacks"
  for group in "${groups[@]}"; do
    [ -n "${seen[$group]:-}" ] && continue
    seen["$group"]=1
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    rows="$(jq -r --arg layer "$group" "$age_filter
      .[] | [.name, (.properties.provisioningState // \"unknown\"), (.tags.layer // \$layer),
        (.tags.generation // \"unknown\"), (.tags.run // \"none\"), age] | @tsv" <<<"$stacks")"
    [ -z "$rows" ] || stack_rows+="$rows"$'\n'
  done
  printf '%s' "$stack_rows" | cp_table "Name" "State" "Layer" "Generation" "Run" "Age (hours)"

  cp_section "Site runs"
  run_rows="$(jq -r "$age_filter
    .[] | select(.tags.run != null) |
      [.tags.run, (.tags.state // .properties.provisioningState // \"unknown\"), age] | @tsv" <<<"$runs")"
  printf '%s' "$run_rows" | cp_table "Run ID" "State" "Age (hours)"

  cp_section "Connected clusters"
  for group in "${site_groups[@]}"; do
    [ -n "${site_seen[$group]:-}" ] && continue
    site_seen["$group"]=1
    clusters="$(az connectedk8s list --resource-group "$group" -o json --only-show-errors)"
    rows="$(jq -r "$age_filter
      .[] | [.name, (.connectivityStatus // .connectivityState // \"unknown\"), age] | @tsv" <<<"$clusters")"
    [ -z "$rows" ] || cluster_rows+="$rows"$'\n'
  done
  printf '%s' "$cluster_rows" | cp_table "Name" "Connectivity" "Age (hours)"

  cp_section "Virtual machines"
  for group in "${site_groups[@]}"; do
    [ -n "${site_seen[$group]:-}" ] || continue
    machines="$(az vm list -d --resource-group "$group" -o json --only-show-errors)"
    rows="$(jq -r '.[] | [.name, (.powerState // "unknown")] | @tsv' <<<"$machines")"
    [ -z "$rows" ] || machine_rows+="$rows"$'\n'
  done
  printf '%s' "$machine_rows" | cp_table "Name" "Power state"

  cp_section "Hourly-charged gateways"
  apim="$(az apim list --resource-group "$RG_CLOUD" -o json --only-show-errors)"
  gateways_json="$(az network application-gateway list --resource-group "$RG_CLOUD" -o json --only-show-errors)"
  gateway_rows="$(jq -r "$age_filter
    .[] | [\"API Management: \" + .name, age] | @tsv" <<<"$apim")"
  local application_rows
  application_rows="$(jq -r "$age_filter
    .[] | [\"Application Gateway: \" + .name, age] | @tsv" <<<"$gateways_json")"
  gateway_rows+="${application_rows:+$'\n'$application_rows}"
  printf '%s' "$gateway_rows" | cp_table "Name" "Age (hours)"

  cp_section "Unmanaged resources"
  for group in "${groups[@]}"; do
    [ -n "${seen[$group]:-}" ] || continue
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    resources="$(az resource list --resource-group "$group" -o json --only-show-errors)"
    managed="$(jq -cn --argjson stacks "$stacks" \
      '[$stacks[] | .properties.resources[]? | (.id // .resourceId // empty) | ascii_downcase]')"
    rows="$(jq -r --argjson managed "$managed" '
      .[] as $resource |
      if (($resource.name | ascii_downcase) == "id-critical-path-github"
          or ($resource.name | ascii_downcase | startswith("id-critical-path-github/"))) then
        "pipeline identity (not managed by a stack)"
      elif (($resource.type | ascii_downcase) == "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials"
          and ($resource.name | ascii_downcase | startswith("id-critical-path-github/"))) then
        empty
      elif (($managed | index($resource.id | ascii_downcase)) == null) then
        [$resource.name, $resource.type] | @tsv
      else empty end' <<<"$resources")"
    while IFS= read -r row; do
      [ -z "$row" ] && continue
      if [ "$row" = "pipeline identity (not managed by a stack)" ]; then
        pipeline_found=true
      else
        unmanaged_rows+="$row"$'\n'
      fi
    done <<< "$rows"
  done
  [ "$pipeline_found" = false ] || unmanaged_rows+="pipeline identity (not managed by a stack)"$'\n'
  printf '%s' "$unmanaged_rows" | cp_table "Name" "Type"

  cp_section "Soft-deleted resources"
  local deleted_kv deleted_ai deleted_apim deleted_rows=""
  deleted_kv="$(az keyvault list-deleted -o json --only-show-errors)"
  deleted_ai="$(az cognitiveservices account list-deleted -o json --only-show-errors)"
  deleted_apim="$(az apim deletedservice list --location "$CP_LOCATION" -o json --only-show-errors)"
  deleted_rows="$(jq -r '.[] | select(.name | startswith("kv-cp-")) | [.name, "Key Vault"] | @tsv' <<<"$deleted_kv")"
  rows="$(jq -r '.[] | select(.name | startswith("oai-cp-") or startswith("cs-cp-")) | [.name, "Azure AI services"] | @tsv' <<<"$deleted_ai")"
  deleted_rows+="${rows:+$'\n'$rows}"
  rows="$(jq -r '.[] | select(.name | startswith("apim-cp-")) | [.name, "API Management"] | @tsv' <<<"$deleted_apim")"
  deleted_rows+="${rows:+$'\n'$rows}"
  printf '%s' "$deleted_rows" | cp_table "Name" "Type"
}

main "$@" 2>&1 | cp_sanitise
