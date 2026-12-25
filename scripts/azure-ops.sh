#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  /azure|"/azure "*)
    printf 'The /azure prefix is no longer used; run ./deploy.sh <command>.\n' >&2
    printf 'RESULT command=azure-ops status=usage exit=2\n'
    exit 2
    ;;
esac

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec "$root/deploy.sh" "$@"
