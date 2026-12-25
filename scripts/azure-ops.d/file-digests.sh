#!/usr/bin/env bash
# Usage: ./deploy.sh file-digests <https URL> [<https URL> ...]
# Downloads each release file on the runner (nothing on Azure) and prints its size and SHA-256, for pinning in the bill of materials
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

allowed_hosts=(
  github.com
  raw.githubusercontent.com
  get.helm.sh
  azcliprod.blob.core.windows.net
  packages.microsoft.com
  huggingface.co
)
url_pattern='^https://([a-z0-9.-]+)/[A-Za-z0-9._~%/+@:=-]+$'

host_allowed() {
  local host="$1" allowed
  for allowed in "${allowed_hosts[@]}"; do
    [ "$host" = "$allowed" ] && return 0
  done
  return 1
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 10 ] ||
    cp_fail "Usage: ./deploy.sh file-digests <https URL> [<https URL> ...]"
  local url directory file rows="" size digest
  for url in "$@"; do
    [[ "$url" =~ $url_pattern ]] || cp_fail "Invalid URL: use https://<host>/<path> without a query."
    host_allowed "${BASH_REMATCH[1]}" ||
      cp_fail "The host of a URL is not one of the allowed release hosts."
  done
  directory="$(mktemp -d "${RUNNER_TEMP:-/tmp}/file-digests.XXXXXX")"
  trap 'rm -rf -- "$directory"' EXIT
  for url in "$@"; do
    file="$directory/download"
    if curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
      --max-filesize 4000000000 --max-time 900 --output "$file" "$url" 2>/dev/null; then
      size="$(stat -c %s "$file")"
      digest="sha256:$(sha256sum "$file" | cut -d ' ' -f 1)"
    else
      size="failed"
      digest="none"
    fi
    rm -f -- "$file"
    rows+="$url"$'\t'"$size"$'\t'"$digest"$'\n'
  done
  printf '%s' "$rows" | cp_table "URL" "Size" "Digest"
}

main "$@" 2>&1 | cp_sanitise
