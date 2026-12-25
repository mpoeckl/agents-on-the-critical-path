#!/usr/bin/env bash
# Usage: ./deploy.sh verify <run> [--tier-b]
# Runs the documented Tier A checks and optionally the Tier B checks in order.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"

run_step() {
  local step="$1"
  shift
  printf '\nStep: %s\n' "$step"
  bash "$(dirname "${BASH_SOURCE[0]}")/$step.sh" "$@"
}

main() {
  [ "$#" -ge 1 ] && [ "$#" -le 2 ] || cp_fail "Usage: ./deploy.sh verify <run> [--tier-b]"
  local run="$1" tier_b=false
  if [ "$#" -eq 2 ]; then
    [ "$2" = --tier-b ] || cp_fail "Usage: ./deploy.sh verify <run> [--tier-b]"
    tier_b=true
  fi
  cp_run_id_ok "$run" || cp_fail "Invalid run ID."
  cp_init

  run_step tier-a-test "$run"
  run_step site-isolation-check "$run"
  run_step exchange-public-check
  run_step release-signature-check "$run"
  run_step release-admission-check "$run"
  run_step tier-a-e2e "$run"
  run_step telemetry-canary-check "$run"
  run_step link-loss-check "$run"
  run_step incident-drill "$run"
  run_step extension-versions --site "$run"
  if [ "$tier_b" = true ]; then
    run_step tier-b-e2e "$run"
    run_step tier-b-policy-check "$run"
    run_step tier-b-audit-diagnostics "$run"
  fi
}

main "$@"
