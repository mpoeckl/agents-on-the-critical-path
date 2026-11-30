#!/usr/bin/env bash
# Checks of continuous integration, without Azure access. Run by the CI workflow for
# pull requests and usable locally. Every check is skipped until the code it checks exists.
set -euo pipefail

if ! command -v uv > /dev/null 2>&1; then
  python -m pip install --disable-pip-version-check --quiet uv
fi

if [ -f pyproject.toml ]; then
  echo "Python workspace"
  uv sync --locked
  uv run ruff check .
  uv run ruff format --check .
  uv run mypy src/framework
  uv run pytest -m "not integration" -q
else
  echo "No Python workspace yet; Python checks skipped."
fi
