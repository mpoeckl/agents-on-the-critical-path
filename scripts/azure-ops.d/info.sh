#!/usr/bin/env bash
# Usage: ./deploy.sh info <whoami|quota|skus|models|rg|deployments> [arguments]
# Displays read-only subscription and resource information.
set -euo pipefail

case "${1:-}" in
  whoami|quota|skus|models|rg|deployments) ;;
  *) printf 'Usage: ./deploy.sh info <whoami|quota|skus|models|rg|deployments> [arguments]\n' >&2; exit 2 ;;
esac
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
bash "$script_dir/azure-ops.sh" "/azure $*" |
  sed '/^RESULT command=/d'
