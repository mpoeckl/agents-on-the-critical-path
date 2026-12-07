#!/usr/bin/env bash
# Checks of continuous integration, without Azure access. Run by the CI workflow for
# pull requests and usable locally. Every check is skipped until the code it checks exists.
set -euo pipefail

if ! command -v uv > /dev/null 2>&1; then
  python -m pip install --disable-pip-version-check --quiet uv
fi

services=(decision-service connector-host action-executor tool-gateway workflow-host
  boundary-gateway exchange-relay partner-exchange notification-service)
images_pid=""
images_log=""
integration_pid=""
integration_log=""
inner_loop_started=false
container=""

docker_available() {
  command -v docker > /dev/null 2>&1 && docker info > /dev/null 2>&1
}

# Builds the image of every service and of the evaluation runner, then pulls the images of the
# inner loop. Runs in the background while the other checks run.
build_images() {
  local service
  for service in "${services[@]}" evaluation-runner; do
    echo "$service image"
    docker build -f src/services/Dockerfile --build-arg SERVICE="$service" \
      -t "critical-path-$service-ci" .
  done
  if [ -f deploy/inner-loop/compose.yaml ]; then
    MSSQL_SA_PASSWORD=unused docker compose --project-name critical-path-inner-loop \
      --env-file /dev/null -f deploy/inner-loop/compose.yaml pull --quiet ||
      echo "Inner-loop images were not pulled in advance."
  fi
}

# Starts the inner loop and runs the integration tests. Runs in the background while the
# static, unit and infrastructure checks run, because it takes the longest.
run_integration_tests() {
  bash scripts/inner-loop.sh up
  INNER_LOOP_REQUIRED=1 uv run pytest -m integration -q -p no:cacheprovider --durations=10
}

# Installs the Ubuntu libraries that mssql-python needs, when they are missing.
install_sql_client_libraries() {
  local package
  local -a missing=()
  command -v dpkg-query > /dev/null 2>&1 || return 0
  for package in libltdl7 libkrb5-3 libgssapi-krb5-2; do
    if ! dpkg-query -W -f='${db:Status-Status}' "$package" 2>/dev/null | grep -qx installed; then
      missing+=("$package")
    fi
  done
  [ "${#missing[@]}" -gt 0 ] || return 0
  if [ "$(id -u)" -eq 0 ]; then
    apt-get update
    apt-get install -y "${missing[@]}"
  else
    sudo apt-get update
    sudo apt-get install -y "${missing[@]}"
  fi
}

stop_job() {
  [ -n "$1" ] || return 0
  pkill -TERM -P "$1" > /dev/null 2>&1 || true
  kill "$1" > /dev/null 2>&1 || true
}

cleanup() {
  local status=$?
  trap - EXIT
  stop_job "$images_pid"
  stop_job "$integration_pid"
  [ -z "$container" ] || docker rm -f "$container" > /dev/null 2>&1 || true
  if [ "$inner_loop_started" = true ]; then
    bash scripts/inner-loop.sh down || status=1
  fi
  rm -f "$images_log" "$integration_log"
  exit "$status"
}
trap cleanup EXIT

if [ -f pyproject.toml ]; then
  echo "Python workspace"
  uv sync --locked
  if docker_available; then
    images_log="$(mktemp)"
    build_images > "$images_log" 2>&1 &
    images_pid=$!
    if [ -f deploy/inner-loop/compose.yaml ]; then
      install_sql_client_libraries
      integration_log="$(mktemp)"
      inner_loop_started=true
      run_integration_tests > "$integration_log" 2>&1 &
      integration_pid=$!
    fi
  fi
  uv run ruff check .
  uv run ruff format --check .
  uv run mypy src/framework src/services

  if find infra -type f ! -name README.md -print -quit | grep -q . ||
    find deploy -type f ! -name README.md ! -path 'deploy/inner-loop/*' -print -quit | grep -q .; then
    # The infrastructure tests run once, in check-infra.sh, with the tools that they need.
    uv run pytest -m "not integration and not model" -q --ignore=tests/infra \
      -n auto --dist loadgroup --durations=15
    bash scripts/install-tools.sh
    bash scripts/check-infra.sh
  else
    uv run pytest -m "not integration and not model" -q \
      -n auto --dist loadgroup --durations=15
  fi

  if [ -n "$images_pid" ]; then
    images_status=0
    wait "$images_pid" || images_status=$?
    images_pid=""
    if [ "$images_status" -ne 0 ]; then
      cat "$images_log" >&2
      echo "The service images could not be built." >&2
      exit "$images_status"
    fi
    grep -E '^[a-z-]+ image$|not pulled in advance' "$images_log" || true
    for service in "${services[@]}"; do
      echo "$service image check"
      container=$(docker run -d --rm "critical-path-$service-ci")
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
      container=""
    done
    echo "evaluation-runner image check"
    docker run --rm critical-path-evaluation-runner-ci python -m evaluation_runner --help
    test "$(docker run --rm critical-path-evaluation-runner-ci id -u)" -ne 0
  else
    echo "Docker unavailable; service image checks skipped."
  fi

  if [ -n "$integration_pid" ]; then
    echo "Integration tests"
    integration_status=0
    wait "$integration_pid" || integration_status=$?
    integration_pid=""
    cat "$integration_log"
    if [ "$integration_status" -ne 0 ]; then
      echo "The inner loop could not start or the integration tests failed." >&2
      exit "$integration_status"
    fi
  else
    echo "Docker or inner-loop configuration unavailable; integration tests skipped."
  fi
else
  echo "No Python workspace yet; Python checks skipped."
fi
