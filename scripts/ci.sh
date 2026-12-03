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
  uv run mypy src/framework src/services

  if find infra -type f ! -name README.md -print -quit | grep -q . ||
    find deploy -type f ! -name README.md ! -path 'deploy/inner-loop/*' -print -quit | grep -q .; then
    # The infrastructure tests run once, in check-infra.sh, with the tools that they need.
    uv run pytest -m "not integration and not model" -q --ignore=tests/infra
    bash scripts/install-tools.sh
    bash scripts/check-infra.sh
  else
    uv run pytest -m "not integration and not model" -q
  fi

  if command -v docker > /dev/null 2>&1 && docker info > /dev/null 2>&1; then
    for service in decision-service connector-host action-executor tool-gateway workflow-host boundary-gateway exchange-relay partner-exchange notification-service; do
      echo "$service image"
      docker build -f src/services/Dockerfile --build-arg SERVICE="$service" \
        -t "critical-path-$service-ci" .
      container=$(docker run -d --rm "critical-path-$service-ci")
      trap 'docker rm -f "$container" > /dev/null 2>&1 || true' EXIT
      ready=false
      for _ in {1..20}; do
        if docker exec "$container" python -c \
          'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=1).status == 200' \
          > /dev/null 2>&1; then
          ready=true
          break
        fi
        sleep 1
      done
      "$ready"
      test "$(docker exec "$container" id -u)" -ne 0
      docker rm -f "$container" > /dev/null
      trap - EXIT
    done
    echo "evaluation-runner image"
    docker build -f src/services/Dockerfile --build-arg SERVICE=evaluation-runner \
      -t critical-path-evaluation-runner-ci .
    docker run --rm critical-path-evaluation-runner-ci python -m evaluation_runner --help
    test "$(docker run --rm critical-path-evaluation-runner-ci id -u)" -ne 0
  else
    echo "Docker unavailable; service image checks skipped."
  fi

  if [ -f deploy/inner-loop/compose.yaml ] && command -v docker > /dev/null 2>&1 &&
    docker info > /dev/null 2>&1; then
    missing=()
    if command -v dpkg-query > /dev/null 2>&1; then
      for package in libltdl7 libkrb5-3 libgssapi-krb5-2; do
        if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
          missing+=("$package")
        fi
      done
    fi
    if [ "${#missing[@]}" -gt 0 ]; then
      if [ "$(id -u)" -eq 0 ]; then
        apt-get update
        apt-get install -y "${missing[@]}"
      else
        sudo apt-get update
        sudo apt-get install -y "${missing[@]}"
      fi
    fi
    trap 'bash scripts/inner-loop.sh down' EXIT
    bash scripts/inner-loop.sh up
    INNER_LOOP_REQUIRED=1 uv run pytest -m integration -q
  else
    echo "Docker or inner-loop configuration unavailable; integration tests skipped."
  fi
else
  echo "No Python workspace yet; Python checks skipped."
fi
