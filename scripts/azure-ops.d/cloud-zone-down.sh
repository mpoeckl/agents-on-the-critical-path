#!/usr/bin/env bash
# Usage: ./deploy.sh cloud-zone-down
# Removes the cloud zone stack cp-cloud at the end of a test session
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

cloud_zone_resources_absent() {
  local resources
  resources="$(az resource list --resource-group "$RG_CLOUD" -o json --only-show-errors)" || return 1
  jq -e 'all(.[]; (.tags // {}).layer != "cloud-zone")' <<<"$resources" >/dev/null
}

main() {
  cp_init || return 1
  cp_deadline 60 || return 1

  local stacks site_stack remaining deleted rows wait_seconds cloud_prefix
  cloud_prefix="$(cp_name_prefix cloud-zone)" || cp_fail "Could not read the cloud-zone name prefix."
  wait_seconds="${CP_CLOUD_DOWN_WAIT_SECONDS:-900}"
  if [[ ! "$wait_seconds" =~ ^[0-9]+$ ]]; then
    echo "CP_CLOUD_DOWN_WAIT_SECONDS must be an integer."
    return 1
  fi
  if (( wait_seconds > 900 )); then wait_seconds=900; fi

  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  site_stack="$(jq -r '[.[] | select(.name |
    startswith("cp-site-") or startswith("cp-tierb-")) | .name] | join("\n")' \
    <<<"$stacks")" || return 1
  [ -z "$site_stack" ] || {
    printf 'Dependent stacks are still present:\n%s\n' "$site_stack"
    echo "Run ./deploy.sh sweep --all first. For Tier B, run ./deploy.sh tier-b-down <run> first."
    return 1
  }

  cp_stack_down cp-cloud "$RG_CLOUD" || return 1
  cp_wait "cloud-zone resources to be removed" "$wait_seconds" \
    cloud_zone_resources_absent || true
  # The CLI does not combine --tag with --resource-group, so the tag filter runs in jq.
  remaining="$(az resource list --resource-group "$RG_CLOUD" -o json --only-show-errors)" || return 1
  rows="$(jq -r '.[] | select((.tags // {}).layer == "cloud-zone") | [.type, .name] | @tsv' \
    <<<"$remaining")"
  if [ -n "$rows" ]; then
    while IFS=$'\t' read -r type name; do
      printf 'Remaining cloud-zone resource: %s %s\n' "$type" "$name"
    done <<<"$rows"
    return 1
  fi
  bash "$(dirname "${BASH_SOURCE[0]}")/verify-empty.sh"

  cp_section "Soft-deleted Azure AI services accounts"
  deleted="$(az cognitiveservices account list-deleted -o json --only-show-errors)" || return 1
  rows="$(jq -r --arg prefix "$cloud_prefix" '.[] | select(.name | startswith("oai-" + $prefix + "-") or startswith("cs-" + $prefix + "-")) |
    [.name, (.deletionDate // .deletedDate // .properties.deletionDate
      // .properties.deletedDate // .systemData.deletedAt // "unknown"),
      (.scheduledPurgeDate // .properties.scheduledPurgeDate // "unknown")] | @tsv' \
    <<<"$deleted")"
  printf '%s' "$rows" | cp_table "Name" "Deletion date" "Scheduled purge date"
  echo "For soft-deleted resources in the test location, run ./deploy.sh soft-deleted."
  echo "The next cloud-zone deployment creates a new generation."
}

set +e
( set -e; main "$@" ) 2>&1 | cp_sanitise
command_status="${PIPESTATUS[0]}"
set -e
case "$command_status" in
  0|4|75) exit "$command_status" ;;
  *) exit 1 ;;
esac
