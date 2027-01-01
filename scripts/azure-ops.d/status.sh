#!/usr/bin/env bash
# Usage: ./deploy.sh status
# Lists the stacks, runs, running machines, hourly-charged gateways, unmanaged resources and soft-deleted resources of the test environment
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_tier_b.sh"

age_filter="$CP_JQ_TIME"' def age: (.systemData.createdAt // .properties.createdAtUtc // .properties.timestamp // .tags.createdAt // "") as $created | if $created == "" then "unknown" else (try ((now - ($created | cp_epoch)) / 3600 | floor | tostring) catch "unknown") end;'

main() {
  cp_init
  local group stacks rows clusters machines apim gateways_json resources managed_file site_stacks='[]'
  local platform_prefix cloud_prefix identity_name
  platform_prefix="$(cp_name_prefix platform)" || cp_fail "Could not read the platform name prefix."
  cloud_prefix="$(cp_name_prefix cloud-zone)" || cp_fail "Could not read the cloud-zone name prefix."
  local pipeline_found=false
  local -a groups=("$RG_PLATFORM" "$RG_CLOUD" "$RG_SITE")
  declare -A seen=()
  declare -A machine_seen=()
  declare -A unmanaged_seen=()
  local stack_rows="" run_rows="" cluster_rows="" machine_rows="" gateway_rows="" unmanaged_rows=""

  cp_section "Deployment stacks"
  for group in "${groups[@]}"; do
    [ -n "${seen[$group]:-}" ] && continue
    seen["$group"]=1
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    [ "$group" != "$RG_SITE" ] || site_stacks="$stacks"
    rows="$(jq -r --arg layer "$group" "$age_filter
      .[] | [.name, (.provisioningState // \"unknown\"), (.tags.layer // \$layer),
        (.tags.generation // \"unknown\"), (.tags.run // \"none\"), age] | @tsv" <<<"$stacks")"
    [ -z "$rows" ] || stack_rows+="$rows"$'\n'
  done
  printf '%s' "$stack_rows" | cp_table "Name" "State" "Layer" "Generation" "Run" "Age (hours)"

  cp_section "Site runs"
  run_rows="$(jq -r "$CP_JQ_TIME"'
    .[] | select(.name | startswith("cp-site-")) | select(.tags.run != null) |
      [ .tags.run, (.provisioningState // "unknown"),
        (if (.tags.createdAt // "") == "" then "unknown"
         else (try ((now - (.tags.createdAt | cp_epoch)) / 3600 | floor | tostring) catch "unknown") end) ] | @tsv
  ' <<<"$site_stacks")"
  printf '%s' "$run_rows" | cp_table "Run ID" "State" "Age (hours)"

  cp_section "Tier B site runs"
  run_rows="$(jq -r "$CP_JQ_TIME"'
    .[] | select(.name | startswith("cp-tierb-site-")) | select(.tags.run != null) |
      [ .tags.run, (.provisioningState // "unknown"),
        (if (.tags.createdAt // "") == "" then "unknown"
         else (try ((now - (.tags.createdAt | cp_epoch)) / 3600 | floor | tostring) catch "unknown") end) ] | @tsv
  ' <<<"$site_stacks")"
  printf '%s' "$run_rows" | cp_table "Run ID" "State" "Age (hours)"

  cp_section "Unlabelled Unknown role assignments (informational)"
  local subscription scope_root role_assignments review_assignments
  review_assignments=""
  if subscription="$(az account show --query id -o tsv --only-show-errors 2>/dev/null)" &&
    [ -n "$subscription" ]; then
    scope_root="/subscriptions/${subscription}/resourceGroups/${RG_SITE}"
    if role_assignments="$(cp_capture_output az role assignment list --all --fill-role-definition-name false \
        --fill-principal-name false -o json --only-show-errors)"; then
      if ! review_assignments="$(site_unlabelled_unknown_role_assignments \
          "$role_assignments" "$scope_root")"; then
        echo "Informational: malformed role-assignment data; no assignments were changed."
      fi
    else
      echo "Informational: could not list role assignments; no assignments were changed."
    fi
  else
    echo "Informational: could not determine the subscription for role-assignment reporting."
  fi
  printf '%s' "$review_assignments" |
    cp_table "Role assignment ID" "Scope" "Principal type" "Action"
  if [ -n "$review_assignments" ]; then
    echo "Unknown is a possible deleted identity, not proof; these assignments are informational only."
  fi

  cp_section "Connected clusters"
  clusters="$(az connectedk8s list --resource-group "$RG_SITE" -o json --only-show-errors)"
  cluster_rows="$(jq -r "$age_filter
    .[] | [.name, (.connectivityStatus // .connectivityState // \"unknown\"), age] | @tsv" <<<"$clusters")"
  printf '%s' "$cluster_rows" | cp_table "Name" "Connectivity" "Age (hours)"

  cp_section "Virtual machines"
  for group in "${groups[@]}"; do
    [ -n "${machine_seen[$group]:-}" ] && continue
    machine_seen["$group"]=1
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
    # The three layers may share one resource group; list each group once.
    [ -z "${unmanaged_seen[$group]:-}" ] || continue
    unmanaged_seen["$group"]=1
    identity_name="$(az group show --name "$group" --query tags.cpPipelineIdentityName \
      -o tsv --only-show-errors)" || cp_fail "Could not read the pipeline identity tag."
    [ "$identity_name" != None ] || identity_name=""
    identity_name="${identity_name:-id-critical-path-github}"
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    resources="$(az resource list --resource-group "$group" -o json --only-show-errors)"
    # The stack list exceeds the size limit of a single command-line argument, so the
    # managed IDs reach jq through standard input and a file.
    managed_file="$(mktemp)"
    jq -c '[.[] | .resources[]?.id | ascii_downcase]' <<<"$stacks" >"$managed_file"
    # The network interface of a private endpoint that a stack manages goes with its endpoint.
    rows="$(jq -r --slurpfile managed_list "$managed_file" --arg identity "${identity_name,,}" '
      $managed_list[0] as $managed |
      .[] as $resource |
      if (($resource.type | ascii_downcase) == "microsoft.managedidentity/userassignedidentities"
          and ($resource.name | ascii_downcase) == $identity) then
        "pipeline identity (not managed by a stack)"
      elif (($resource.type | ascii_downcase) == "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials"
          and ($resource.name | ascii_downcase | startswith($identity + "/"))) then
        empty
      elif (($resource.type | ascii_downcase) == "microsoft.sql/servers/databases"
          and ($resource.name | ascii_downcase | endswith("/master") or . == "master")) then
        empty
      elif (($resource.type | ascii_downcase) == "microsoft.compute/disks"
          and (($resource.managedBy // "" | ascii_downcase) as $owner
            | ($owner != "" and any($managed[]; . == $owner)))) then
        empty
      elif (($resource.type | ascii_downcase) == "microsoft.network/networkinterfaces"
          and ($resource.name | ascii_downcase | test("\\.nic\\.[0-9a-f-]{36}$"))
          and (($resource.name | ascii_downcase | sub("\\.nic\\.[0-9a-f-]{36}$"; "")) as $endpoint
            | $managed | any(endswith("/providers/microsoft.network/privateendpoints/" + $endpoint)))) then
        empty
      elif (($managed | index($resource.id | ascii_downcase)) == null) then
        [$resource.name, $resource.type] | @tsv
      else empty end' <<<"$resources")"
    rm -f -- "$managed_file"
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

  cp_section "Unknown resource group role assignments"
  local host_stack known_ids='[]' unknown_rows provider_id
  local -a known_principals=()
  while IFS= read -r host_stack; do
    [ -n "$host_stack" ] || continue
    # shellcheck disable=SC2034
    TIER_B_STACK="$host_stack"
    if tier_b_localbox_principals 2>/dev/null; then
      known_principals+=("${TIER_B_PRINCIPALS[@]}")
    fi
    provider_id="$(az group show --name "$RG_SITE" --query tags.cpAzureLocalProviderObjectId \
      -o tsv --only-show-errors 2>/dev/null || true)"
    if [[ "$provider_id" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
      known_principals+=("${provider_id,,}")
    fi
  done < <(jq -r '.[] | select(.name | test("^cp-tierb-r[0-9a-f]{6}$")) | .name' <<<"$site_stacks")
  # Live machines can outlast the host stack.
  if tier_b_localbox_principals --skip-stack 2>/dev/null; then
    known_principals+=("${TIER_B_PRINCIPALS[@]}")
  fi
  known_ids="$(printf '%s\n' "${known_principals[@]}" | jq -Rsc 'split("\n")')"
  if unknown_rows="$(tier_b_unknown_role_rows "$known_ids" 2>/dev/null)"; then
    printf '%s\n' "$unknown_rows" | cp_table "Assignment" "Action"
  else
    echo "Role assignments could not be read."
  fi

  cp_section "Soft-deleted resources"
  local deleted_kv deleted_ai deleted_apim deleted_rows=""
  deleted_kv="$(az keyvault list-deleted -o json --only-show-errors)"
  deleted_ai="$(az cognitiveservices account list-deleted -o json --only-show-errors)"
  deleted_apim="$(az apim deletedservice list -o json --only-show-errors)"
  deleted_rows="$(jq -r --arg prefix "$platform_prefix" '.[] | select(.name | startswith("kv-" + $prefix + "-")) | [.name, "Key Vault"] | @tsv' <<<"$deleted_kv")"
  rows="$(jq -r --arg prefix "$cloud_prefix" '.[] | select(.name | startswith("oai-" + $prefix + "-") or startswith("cs-" + $prefix + "-")) | [.name, "Azure AI services"] | @tsv' <<<"$deleted_ai")"
  deleted_rows+="${rows:+$'\n'$rows}"
  rows="$(jq -r --arg prefix "$cloud_prefix" '.[] | select(.name | startswith("apim-" + $prefix + "-")) | [.name, "API Management"] | @tsv' <<<"$deleted_apim")"
  deleted_rows+="${rows:+$'\n'$rows}"
  printf '%s' "$deleted_rows" | cp_table "Name" "Type"
}

main "$@" 2>&1 | cp_sanitise
