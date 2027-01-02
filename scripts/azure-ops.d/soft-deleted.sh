#!/usr/bin/env bash
# Usage: ./deploy.sh soft-deleted [purge]
# Lists matching soft-deleted resources in the test location and optionally purges them.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

cp_az() {
  local remaining
  remaining="$(cp_remaining)"
  [ "$remaining" -gt 0 ] || return 124
  timeout "$remaining" az "$@"
}

main() {
  local json_output=false
  if [ "$#" -eq 1 ] && [ "$1" = "--json" ]; then
    json_output=true
    set --
  fi
  if [ "$#" -gt 1 ] || { [ "$#" -eq 1 ] && [ "$1" != "purge" ]; }; then
    cp_fail "Usage: ./deploy.sh soft-deleted [purge]"
  fi
  cp_init
  cp_deadline 30 || return 1

  local key_vaults ai_accounts apim_services log_workspaces resources rows platform_prefix cloud_prefix
  platform_prefix="$(cp_name_prefix platform)" || cp_fail "Could not read the platform name prefix."
  cloud_prefix="$(cp_name_prefix cloud-zone)" || cp_fail "Could not read the cloud-zone name prefix."
  key_vaults="$(cp_az keyvault list-deleted -o json \
    --only-show-errors 2>/dev/null)" || cp_fail "Could not list soft-deleted Key Vaults."
  ai_accounts="$(cp_az cognitiveservices account list-deleted -o json \
    --only-show-errors 2>/dev/null)" || cp_fail "Could not list soft-deleted Azure AI services accounts."
  apim_services="$(cp_az apim deletedservice list -o json \
    --only-show-errors 2>/dev/null)" || cp_fail "Could not list soft-deleted API Management services."
  log_workspaces="$(cp_az monitor log-analytics workspace list-deleted-workspaces -o json \
    --only-show-errors 2>/dev/null)" || cp_fail "Could not list deleted Log Analytics workspaces."

  resources="$(jq -cn \
    --arg location "$CP_LOCATION" \
    --arg platformPrefix "$platform_prefix" \
    --arg cloudPrefix "$cloud_prefix" \
    --argjson keyVaults "$key_vaults" \
    --argjson aiAccounts "$ai_accounts" \
    --argjson apimServices "$apim_services" \
    --argjson logWorkspaces "$log_workspaces" '
      def resource_location:
        (.location // .properties.location // "") as $location
        | if $location != "" then $location
          else
            (.id // "" | split("/") as $parts
              | [range(0; ($parts | length)) as $i
                | select($parts[$i] | ascii_downcase == "locations") | $i] as $locations
              | if ($locations | length) == 0 then ""
                else $parts[$locations[0] + 1] end)
          end;
      def normalised_location:
        ascii_downcase | gsub("[^a-z0-9]"; "");
      def in_location:
        ((resource_location | normalised_location)
          == ($location | normalised_location));
      def dates:
        {
          deletionDate: (.deletionDate // .deletedDate // .properties.deletionDate
            // .properties.deletedDate // .systemData.deletedAt // "unknown"),
          scheduledPurgeDate: (.scheduledPurgeDate // .properties.scheduledPurgeDate // "unknown")
        };
      def resource_group:
        if (.resourceGroup | type) == "string" then .resourceGroup
        else
          (.id // "" | split("/") as $parts
            | [range(0; ($parts | length)) as $i
              | select($parts[$i] | ascii_downcase == "resourcegroups") | $i] as $groups
            | if ($groups | length) == 0 then "" else $parts[$groups[0] + 1] end)
        end;
      [
        ($keyVaults | map(select(in_location and ((.name // "") |
          (startswith("kv-" + $platformPrefix + "-") or test("^localbox-kv-[a-z0-9]{5}$"))))
          | . as $resource
          | ($resource | dates) + {name: .name, type: "Key Vault", resourceGroup: "-"})),
        ($aiAccounts | map(select(in_location and
          ((.name // "") | (startswith("oai-" + $cloudPrefix + "-") or startswith("cs-" + $cloudPrefix + "-"))))
          | . as $resource
          | ($resource | dates) + {
              name: .name, type: "Azure AI services",
              resourceGroup: (($resource | resource_group) // "-")
            })),
        ($apimServices | map(select(in_location and
          (((.name // .serviceName // "") | startswith("apim-" + $cloudPrefix + "-"))))
          | . as $resource
          | ($resource | dates) + {
              name: ($resource.name // $resource.serviceName),
              type: "API Management", resourceGroup: "-"
            })),
        ($logWorkspaces | map(select(in_location and
          ((.name // "") | startswith("log-" + $platformPrefix + "-")))
          | . as $resource
          | ($resource | dates) + {
              name: .name, type: "Log Analytics workspace", resourceGroup: "-"
            }))
      ] | add | sort_by(.type, .name)
    ')" || cp_fail "Could not read soft-deleted resource results."

  rows="$(jq -r '.[] | [.name, .type, .deletionDate, .scheduledPurgeDate] | @tsv' \
    <<<"$resources")" || cp_fail "Could not format soft-deleted resource results."
  if [ "$json_output" = true ]; then
    printf '%s\n' "$resources"
    return 0
  fi
  if [ "$#" -eq 0 ]; then
    printf '%s\n' "$rows" | cp_table "Name" "Type" "Deletion date" "Scheduled purge date"
    return 0
  fi

  local purgeable_count
  purgeable_count="$(jq '[.[] | select(.type != "Log Analytics workspace" and
    ((.name | test("^localbox-kv-[a-z0-9]{5}$")) | not))] | length' <<<"$resources")" ||
    cp_fail "Could not count soft-deleted purge targets."
  if (( purgeable_count > 0 )); then
    cp_subscription_purge_preflight || return $?
  fi

  local name type resource_group deletion_date purge_date error_text result failed=0
  local -a purge_command=()
  local result_rows=""
  while IFS=$'\t' read -r name type resource_group deletion_date purge_date; do
    [ -n "$name" ] || continue
    if [[ "$name" =~ ^localbox-kv-[a-z0-9]{5}$ ]]; then
      result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"review manually"$'\n'
      continue
    fi
    [[ "$name" =~ ^[A-Za-z0-9-]+$ ]] || {
      name="unresolved"
      result="failed"
      failed=1
      result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"$result"$'\n'
      continue
    }
    case "$type:$name" in
      "Key Vault:kv-${platform_prefix}-"?*|"Azure AI services:oai-${cloud_prefix}-"?*|\
      "Azure AI services:cs-${cloud_prefix}-"?*|"API Management:apim-${cloud_prefix}-"?*|\
      "Log Analytics workspace:log-${platform_prefix}-"?*) ;;
      *)
        failed=1
        result_rows+="unresolved"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"failed"$'\n'
        continue
        ;;
    esac

    case "$type" in
      "Log Analytics workspace")
        result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"review manually"$'\n'
        continue
        ;;
      "Key Vault")
        purge_command=(keyvault purge --name "$name" --location "$CP_LOCATION" --only-show-errors)
        ;;
      "Azure AI services")
        if [ "$resource_group" = "-" ] ||
          [[ ! "$resource_group" =~ ^[A-Za-z0-9_.()-]{1,90}$ ]]; then
          result="failed"
          failed=1
          result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"$result"$'\n'
          continue
        fi
        purge_command=(cognitiveservices account purge --location "$CP_LOCATION"
          --name "$name" --resource-group "$resource_group" --only-show-errors)
        ;;
      "API Management")
        purge_command=(apim deletedservice purge --location "$CP_LOCATION"
          --service-name "$name" --only-show-errors)
        ;;
      *)
        result="failed"
        failed=1
        result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"$result"$'\n'
        continue
        ;;
    esac

    if error_text="$(cp_az "${purge_command[@]}" 2>&1)"; then
      result="purged"
    elif grep -Eiq 'AuthorizationFailed|Forbidden|permission|not authorized|(^|[^0-9])403([^0-9]|$)' \
      <<<"$error_text"; then
      result="no permission"
      failed=1
    else
      result="failed"
      failed=1
    fi
    result_rows+="$name"$'\t'"$type"$'\t'"$deletion_date"$'\t'"$purge_date"$'\t'"$result"$'\n'
  done < <(jq -r '.[] | [.name, .type, .resourceGroup, .deletionDate, .scheduledPurgeDate] | @tsv' \
    <<<"$resources")
  printf '%s' "$result_rows" | cp_table "Name" "Type" "Deletion date" "Scheduled purge date" "Purge result"
  [ "$failed" -eq 0 ]
}

set +e
if [ "${1:-}" = "--json" ]; then
  ( set -e; main "$@" ) 2> >(cp_sanitise >&2) | cp_sanitise
  command_status="${PIPESTATUS[0]}"
else
  ( set -e; main "$@" ) 2>&1 | cp_sanitise
  command_status="${PIPESTATUS[0]}"
fi
set -e
case "$command_status" in
  0|4|75) exit "$command_status" ;;
  *) exit 1 ;;
esac
