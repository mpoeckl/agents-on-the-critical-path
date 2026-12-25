#!/usr/bin/env bash
# Usage: ./deploy.sh info <name> [arguments]
# Displays read-only subscription and resource information.
set -euo pipefail

case "${1:-}" in
  whoami|quota|skus|models|rg|deployments) ;;
  *) printf 'Usage: ./deploy.sh info <whoami|quota|skus|models|rg|deployments> [arguments]\n' >&2; exit 2 ;;
esac
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
source "$(dirname "${BASH_SOURCE[0]}")/_info.sh"
cp_info "$@"
