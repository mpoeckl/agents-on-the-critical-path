#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
report_directory="${EVALUATION_REPORT_DIRECTORY:-${RUNNER_TEMP:-/tmp}/critical-path-evaluation}"
report="$report_directory/hello-v1.hello-explorer.report.json"
baseline="$root/samples/hello-world/evaluation/hello-v1.rules-only.report.json"
log_directory="${RUNNER_TEMP:-${TMPDIR:-/tmp}}"
mkdir -p "$log_directory"
log="$(mktemp "$log_directory/evaluate-agents.XXXXXX.log")"

show_failure_log() {
  echo "Last 40 lines of evaluation log:"
  tail -n 40 "$log"
}

run_logged() {
  local status=0
  "$@" >>"$log" 2>&1 || status=$?
  if [ "$status" -ne 0 ]; then
    show_failure_log
  fi
  return "$status"
}

cleanup() {
  set +e
  bash "$root/scripts/inner-loop.sh" down >>"$log" 2>&1
  local status=$?
  if [ "$status" -ne 0 ]; then
    show_failure_log
  else
    rm -f "$log"
  fi
}
trap cleanup EXIT

mkdir -p "$report_directory"
run_logged bash "$root/scripts/inner-loop.sh" up
run_logged bash "$root/scripts/inner-loop.sh" model

cd "$root"
started=$SECONDS
if run_logged env INNER_LOOP_REQUIRED=1 MODEL_REQUIRED=1 \
  EVALUATION_REPORT_DIRECTORY="$report_directory" \
  uv run pytest -m model -q tests/integration/test_hello_v1_agent.py; then
  test_status=0
else
  test_status=$?
fi
run_time=$((SECONDS - started))

echo "Evaluation run time: ${run_time} seconds"
if [ ! -f "$report" ]; then
  echo "Agent evaluation report was not written."
  if [ "$test_status" -eq 0 ]; then
    exit 1
  fi
  exit "$test_status"
fi

echo "Gate result:"
set +e
uv run python -m evaluation_runner gate --report "$report" --baseline "$baseline"
gate_status=$?
set -e
echo "Measure values:"
jq -r '.measureValues | to_entries[] | "\(.key): \(.value.value) (\(.value.runs) runs)"' "$report"
echo "Report file: $report"
echo '<details><summary>Report</summary>'
echo
echo '```json'
cat "$report"
echo '```'
echo '</details>'

if [ "$gate_status" -ne 0 ]; then
  exit "$gate_status"
fi
exit "$test_status"
