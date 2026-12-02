#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
report_directory="${EVALUATION_REPORT_DIRECTORY:-${RUNNER_TEMP:-/tmp}/critical-path-evaluation}"
report="$report_directory/hello-v1.hello-explorer.report.json"
baseline="$root/samples/hello-world/evaluation/hello-v1.rules-only.report.json"

cleanup() {
  bash "$root/scripts/inner-loop.sh" down || true
}
trap cleanup EXIT

mkdir -p "$report_directory"
bash "$root/scripts/inner-loop.sh" up
bash "$root/scripts/inner-loop.sh" model

cd "$root"
started=$SECONDS
set +e
INNER_LOOP_REQUIRED=1 MODEL_REQUIRED=1 EVALUATION_REPORT_DIRECTORY="$report_directory" \
  uv run pytest -m model -q tests/integration/test_hello_v1_agent.py
test_status=$?
set -e
run_time=$((SECONDS - started))

if [ ! -f "$report" ]; then
  echo "Agent evaluation report was not written."
  if [ "$test_status" -eq 0 ]; then
    exit 1
  fi
  exit "$test_status"
fi

echo "Evaluation run time: ${run_time} seconds"
echo "Report: $report"
echo "Gate result:"
set +e
uv run python -m evaluation_runner gate --report "$report" --baseline "$baseline"
gate_status=$?
set -e
echo "Measure values:"
jq -r '.measureValues | to_entries[] | "\(.key): \(.value.value) (\(.value.runs) runs)"' "$report"

if [ "$gate_status" -ne 0 ]; then
  exit "$gate_status"
fi
exit "$test_status"
