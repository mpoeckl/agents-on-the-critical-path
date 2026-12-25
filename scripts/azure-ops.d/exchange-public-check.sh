#!/usr/bin/env bash
# shellcheck shell=bash
# shellcheck source=scripts/azure-ops.d/lib.sh
# Usage: ./deploy.sh exchange-public-check
# Confirms that Service Bus refuses requests to its public endpoint at the protocol level.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

main() {
  [ "$#" -eq 0 ] || {
    echo "Usage: ./deploy.sh exchange-public-check"
    return 1
  }
  cp_init || return 1
  cp_deadline 5 || return 1

  local state host queues queue token header url unauthenticated authenticated work
  state="$(cp_stack_state cp-platform "$RG_PLATFORM")" || return 1
  [ "$state" = succeeded ] || {
    echo "The cp-platform stack must have succeeded."
    return 1
  }
  host="$(cp_stack_output cp-platform "$RG_PLATFORM" serviceBusHost |
    jq -er 'select(type == "string" and test("^[a-z0-9-]+\\.servicebus\\.windows\\.net$"))')" || {
    echo "The Service Bus namespace host is unavailable."
    return 1
  }
  queues="$(cp_stack_output cp-platform "$RG_PLATFORM" queueIds)" || return 1
  queue="$(jq -er 'keys | sort | .[0] | select(type == "string" and
    test("^[a-z0-9][a-z0-9-]{0,49}$"))' <<<"$queues")" || {
    echo "A platform queue is unavailable."
    return 1
  }
  token="$(az account get-access-token --resource https://servicebus.azure.net/ \
    --query accessToken -o tsv --only-show-errors 2>/dev/null)" || {
    echo "The pipeline Service Bus access token is unavailable."
    return 1
  }
  [ -n "$token" ] || {
    echo "The pipeline Service Bus access token is unavailable."
    return 1
  }
  work="$(mktemp -d)" || return 1
  trap 'rm -rf -- "$work"' EXIT
  header="$work/authorization"
  (
    umask 077
    printf '%s: %s %s\n' Authorization Bearer "$token" >"$header"
  )
  unset token
  url="https://$host/$queue/messages"
  unauthenticated="$(curl --silent --connect-timeout 10 --max-time 10 --max-redirs 0 \
    --output /dev/null --write-out '%{http_code}' --request POST --data-binary '' \
    "$url" 2>/dev/null)" || unauthenticated=000
  authenticated="$(curl --silent --connect-timeout 10 --max-time 10 --max-redirs 0 \
    --output /dev/null --write-out '%{http_code}' --request POST --data-binary '' \
    --header "@$header" "$url" 2>/dev/null)" || authenticated=000
  [[ "$unauthenticated" =~ ^[0-9]{3}$ ]] || unauthenticated=000
  [[ "$authenticated" =~ ^[0-9]{3}$ ]] || authenticated=000
  printf 'Without token\t%s\nWith token\t%s\n' "$unauthenticated" "$authenticated" |
    cp_table "Request" "HTTP status"
  { [ "$unauthenticated" = 401 ] || [ "$unauthenticated" = 403 ]; } &&
    { [ "$authenticated" = 401 ] || [ "$authenticated" = 403 ]; }
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@" 2>&1 | cp_sanitise
fi
