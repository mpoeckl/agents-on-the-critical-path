#!/usr/bin/env bash
# Usage: ./deploy.sh down [--all [--purge]]
# Removes deployed runs, optionally removes all stacks and purges soft-deleted resources.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
vault_temp=""
trap 'if [ -n "${vault_temp:-}" ]; then rm -f -- "$vault_temp"; fi' EXIT

run_step() {
  local step="$1"
  shift
  printf '\nStep: %s\n' "$step"
  bash "$(dirname "${BASH_SOURCE[0]}")/$step.sh" "$@"
}

main() {
  local all=false purge=false vault_preview="" vault_output="" vault_status=0 \
    verify_status=0 manual_required=false
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --all) [ "$all" = false ] || cp_fail "Duplicate --all option."; all=true ;;
      --purge) [ "$purge" = false ] || cp_fail "Duplicate --purge option."; purge=true ;;
      *) cp_fail "Usage: ./deploy.sh down [--all [--purge]]" ;;
    esac
    shift
  done
  [ "$purge" = false ] || [ "$all" = true ] || cp_fail "--purge requires --all."
  cp_init
  if [ "$purge" = true ]; then
    cp_subscription_purge_preflight || return $?
  fi
  local stacks run site_runs tier_b_runs
  stacks="$(az stack group list --resource-group "$RG_SITE" -o json --only-show-errors)" ||
    cp_fail "Could not list deployment stacks before removal."
  jq -e 'type == "array"' <<<"$stacks" >/dev/null ||
    cp_fail "Deployment stack inventory is malformed."
  site_runs="$(jq -r '[.[] | select((.name // "") | startswith("cp-site-"))
    | .tags.run // empty] | unique[]' <<<"$stacks")" ||
    cp_fail "Could not identify deployed site run IDs."
  tier_b_runs="$(jq -r '[.[] | select((.name // "") |
    test("^cp-tierb(-site)?-r[0-9a-f]{6}$"))
    | .name | capture("(?<run>r[0-9a-f]{6})$").run] | unique[]' <<<"$stacks")" ||
    cp_fail "Could not identify deployed Tier B run IDs."
  while IFS= read -r run; do
    [ -n "$run" ] || continue
    cp_run_id_ok "$run" || cp_fail "A deployment stack has an invalid run ID."
  done <<<"$site_runs"
  while IFS= read -r run; do
    [ -n "$run" ] || continue
    cp_run_id_ok "$run" || cp_fail "A Tier B stack has an invalid run ID."
    bash "$(dirname "${BASH_SOURCE[0]}")/tier-b-down.sh" --preflight "$run" || return $?
  done <<<"$tier_b_runs"
  if [ "$all" = true ] && [ "${CP_ASSUME_YES:-false}" = true ]; then
    bash "$(dirname "${BASH_SOURCE[0]}")/vault-remove.sh" --preflight || return $?
  fi
  while IFS= read -r run; do
    [ -n "$run" ] || continue
    run_step site-down "$run"
  done <<<"$site_runs"

  while IFS= read -r run; do
    [ -n "$run" ] || continue
    cp_run_id_ok "$run" || cp_fail "A Tier B stack has an invalid run ID."
    run_step tier-b-down "$run"
  done <<<"$tier_b_runs"

  cp_up_state_clear || return $?
  [ "$all" = true ] || return 0
  run_step cloud-zone-down
  run_step platform-down
  printf '\nStep: vault-remove\n'
  vault_temp="$(mktemp)" || return 1
  vault_output="$vault_temp"
  if CP_VAULT_SKIP_VERIFY=true bash "$(dirname "${BASH_SOURCE[0]}")/vault-remove.sh" 2>&1 |
    tee "$vault_output"; then
    vault_status=0
  else
    vault_status=$?
  fi
  vault_preview="$(<"$vault_output")"
  rm -f -- "$vault_output"
  vault_temp=""
  (( vault_status == 0 )) || return "$vault_status"
  grep -q '^  manual:' <<<"$vault_preview" && manual_required=true
  run_step status
  run_step sweep --all
  if [ "$purge" = true ]; then
    run_step soft-deleted purge
  else
    run_step soft-deleted
  fi
  run_step verify-empty || verify_status=$?
  if [ "${CP_ASSUME_YES:-false}" != true ] &&
    grep -q '^Recovery Services vault:' <<<"$vault_preview"; then
    if [ "$manual_required" = true ]; then
      echo "Next: complete the manual fallback in section 16.6 before vault removal."
    else
      echo "Next: ./deploy.sh --yes vault-remove"
    fi
  fi
  return "$verify_status"
}

main "$@"
