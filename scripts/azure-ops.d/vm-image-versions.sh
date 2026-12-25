#!/usr/bin/env bash
# Usage: ./deploy.sh vm-image-versions <publisher> <offer> <sku>
# Lists the five newest versions of a marketplace virtual machine image in the region of the test environment, for pinning in parameter files and the bill of materials
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

part_pattern='^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$'

main() {
  [ "$#" -eq 3 ] || cp_fail "Usage: ./deploy.sh vm-image-versions <publisher> <offer> <sku>"
  local part images rows
  for part in "$@"; do
    [[ "$part" =~ $part_pattern ]] || cp_fail "Invalid image name part."
  done
  cp_init
  images="$(az vm image list --location "$CP_LOCATION" --publisher "$1" --offer "$2" \
    --sku "$3" --all -o json --only-show-errors)" || cp_fail "Could not list the image versions."
  rows="$(jq -r --arg publisher "$1" --arg offer "$2" --arg sku "$3" '
    map(select(.publisher == $publisher and .offer == $offer and .sku == $sku) | .version)
    | unique
    | sort_by(split(".") | map(tonumber? // 0))
    | reverse | .[0:5][]
    | [$publisher, $offer, $sku, .] | @tsv' <<<"$images")"
  [ -n "$rows" ] || rows="$(printf '%s\t%s\t%s\tnot found' "$1" "$2" "$3")"
  printf '%s\n' "$rows" | cp_table "Publisher" "Offer" "SKU" "Version"
}

main "$@" 2>&1 | cp_sanitise
