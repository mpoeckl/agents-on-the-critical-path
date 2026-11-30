#!/usr/bin/env bash
# Prepares a development environment: used by the Copilot setup steps and by developers.
set -euo pipefail

python -m pip install --disable-pip-version-check --quiet uv
if [ -f pyproject.toml ]; then
  uv sync
fi
