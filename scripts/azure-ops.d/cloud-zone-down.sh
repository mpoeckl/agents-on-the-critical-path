#!/usr/bin/env bash
# Usage: /azure cloud-zone-down
# Removes the cloud zone stack cp-cloud at the end of a test session
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  cp_init || return 1
  cp_deadline 60 || return 1

  local stacks site_stack remaining deleted rows
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" || return 1
  site_stack="$(jq -r '[.[] | select(.name | startswith("cp-site-")) | .name][0] // ""' \
    <<<"$stacks")" || return 1
  [ -z "$site_stack" ] || {
    echo "A site stack is still present. Run /azure sweep --all first."
    return 1
  }

  cp_stack_down cp-cloud "$RG_CLOUD" || return 1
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

  cp_section "Soft-deleted Azure AI services accounts"
  deleted="$(az cognitiveservices account list-deleted -o json --only-show-errors)" || return 1
  rows="$(jq -r '.[] | select(.name | startswith("oai-cp-") or startswith("cs-cp-")) |
    [.name, (.deletionDate // .deletedDate // .properties.deletionDate
      // .properties.deletedDate // .systemData.deletedAt // "unknown"),
      (.scheduledPurgeDate // .properties.scheduledPurgeDate // "unknown")] | @tsv' \
    <<<"$deleted")"
  printf '%s' "$rows" | cp_table "Name" "Deletion date" "Scheduled purge date"
  echo "For soft-deleted resources in the test location, run /azure soft-deleted."
  echo "The next cloud-zone deployment creates a new generation."
}

if main "$@" 2>&1 | cp_sanitise; then
  :
else
  exit 1
fi
