#!/usr/bin/env bash
# Prepares a development environment: used by the Copilot setup steps and by developers.
set -euo pipefail

if command -v dpkg-query > /dev/null 2>&1; then
  missing=()
  for package in libltdl7 libkrb5-3 libgssapi-krb5-2; do
    if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
      missing+=("$package")
    fi
  done
  if [ "${#missing[@]}" -gt 0 ]; then
    if [ "$(id -u)" -eq 0 ]; then
      apt-get update
      apt-get install -y "${missing[@]}"
    else
      sudo apt-get update
      sudo apt-get install -y "${missing[@]}"
    fi
  fi
fi

python -m pip install --disable-pip-version-check --quiet uv
if [ -f pyproject.toml ]; then
  uv sync
fi
if [ -f deploy/inner-loop/compose.yaml ] && command -v docker > /dev/null 2>&1 &&
  docker info > /dev/null 2>&1; then
  MSSQL_SA_PASSWORD=unused docker compose -f deploy/inner-loop/compose.yaml pull
fi

# The pinned infrastructure tools and the Azure Verified Modules of every template. The Copilot
# setup steps run before the agent's firewall applies, so the modules restored here are in the
# Bicep cache when an agent session builds the templates or runs tests/infra. A failure only
# leaves the cache incomplete; the pull request checks restore the modules themselves.
if [ -f scripts/install-tools.sh ] && [ -d infra ]; then
  if bash scripts/install-tools.sh; then
    while IFS= read -r -d '' template; do
      .tools/bin/bicep restore "$template" || echo "Bicep modules were not restored: $template"
    done < <(find infra -type f -name main.bicep -print0)
  else
    echo "Infrastructure tools were not installed."
  fi
fi
