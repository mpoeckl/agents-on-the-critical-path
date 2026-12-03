#!/usr/bin/env bash
# Usage: /azure platform-down
# Removes the platform layer after dependent stacks have been removed
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || cp_fail "Usage: /azure platform-down"
  cp_init
  local group stacks dependent resources rows
  declare -A seen=()
  for group in "$RG_CLOUD" "$RG_SITE"; do
    [ -n "${seen[$group]:-}" ] && continue
    seen["$group"]=1
    stacks="$(az stack group list --resource-group "$group" -o json --only-show-errors)"
    dependent="$(jq -r '
      .[] | select(.name == "cp-cloud" or (.name | startswith("cp-site-"))) | .name
    ' <<<"$stacks")"
    if [ -n "$dependent" ]; then
      printf 'Cannot remove the platform while dependent stacks remain:\n%s\n' "$dependent"
      echo "Run /azure sweep --all and /azure cloud-zone-down first."
      return 1
    fi
  done

  cp_stack_down cp-platform "$RG_PLATFORM"
  # The CLI does not combine --tag with --resource-group, so the tag filter runs in jq.
  resources="$(az resource list --resource-group "$RG_PLATFORM" -o json --only-show-errors)"
  rows="$(jq -r '.[] | select((.tags // {}).layer == "platform") | [.name, .type] | @tsv' \
    <<<"$resources")"
  printf '%s' "$rows" | cp_table "Remaining resource" "Type"
}

main "$@" 2>&1 | cp_sanitise
