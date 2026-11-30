#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
directory="$root/deploy/inner-loop"
env_file="$directory/.env"
compose=(docker compose --project-name critical-path-inner-loop --env-file "$env_file" -f "$directory/compose.yaml")
connection='Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;'

case "${1:-}" in
  up)
    if [ ! -f "$env_file" ]; then
      umask 077
      sql_pass="$(python -c 'import secrets; print("Aa1!" + secrets.token_hex(24))')"
      printf 'MSSQL_SA_PASSWORD=%s\n' "$sql_pass" > "$env_file"
    fi
    if ! "${compose[@]}" up -d; then
      echo "Inner-loop containers could not start or SQL Server did not become ready." >&2
      exit 1
    fi
    for ((attempt=0; attempt<120; attempt++)); do
      sql_id="$("${compose[@]}" ps -q sql)"
      if [ -n "$sql_id" ] &&
        [ "$(docker inspect --format '{{.State.Health.Status}}' "$sql_id")" = healthy ] &&
        curl --fail --silent --max-time 2 http://127.0.0.1:5300/health > /dev/null; then
        echo "Inner loop is ready."
        exit 0
      fi
      sleep 2
    done
    echo "Inner loop did not become ready within 240 seconds." >&2
    exit 1
    ;;
  down)
    if [ -f "$env_file" ]; then
      "${compose[@]}" down --volumes --remove-orphans
    else
      MSSQL_SA_PASSWORD=unused docker compose --project-name critical-path-inner-loop \
        --env-file /dev/null -f "$directory/compose.yaml" down --volumes --remove-orphans
    fi
    ;;
  env)
    if [ ! -f "$env_file" ]; then
      echo "Inner-loop settings are missing; run scripts/inner-loop.sh up first." >&2
      exit 1
    fi
    sql_pass="$(sed -n 's/^MSSQL_SA_PASSWORD=//p' "$env_file")"
    printf 'export INNER_LOOP_SQL_SERVER=%q\n' 'localhost,1433'
    printf 'export INNER_LOOP_SQL_PASSWORD=%q\n' "$sql_pass"
    printf 'export INNER_LOOP_SERVICEBUS_CONNECTION=%q\n' "$connection"
    ;;
  *)
    echo "Usage: bash scripts/inner-loop.sh {up|down|env}" >&2
    exit 2
    ;;
esac
