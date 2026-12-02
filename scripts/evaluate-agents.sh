#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
report_directory="${EVALUATION_REPORT_DIRECTORY:-${RUNNER_TEMP:-/tmp}/critical-path-evaluation}"
cases=""
repeats=""
trace_enabled=false
while [ "$#" -gt 0 ]; do
  case "$1" in
    --cases)
      [ "$#" -ge 2 ] && [ -z "$cases" ] || { echo "Invalid cases."; exit 1; }
      cases="$2"
      IFS=, read -r -a case_ids <<< "$cases"
      [ "${#case_ids[@]}" -gt 0 ] && [ "${#case_ids[@]}" -le 8 ] &&
        [[ "$cases" != ,* && "$cases" != *, && "$cases" != *,,* ]] || { echo "Invalid cases."; exit 1; }
      for case_id in "${case_ids[@]}"; do
        [[ "$case_id" =~ ^[a-z0-9][a-z0-9-]{0,39}$ ]] || { echo "Invalid case ID."; exit 1; }
      done
      shift 2 ;;
    --repeats)
      [ "$#" -ge 2 ] && [ -z "$repeats" ] || { echo "Invalid repeats."; exit 1; }
      repeats="$2"
      [[ "$repeats" =~ ^[1-5]$ ]] || { echo "Invalid repeats."; exit 1; }
      shift 2 ;;
    --trace)
      [ "$trace_enabled" = false ] || { echo "Duplicate trace option."; exit 1; }
      trace_enabled=true
      shift ;;
    *) echo "Usage: evaluate-agents.sh [--cases <id>[,<id>...]] [--repeats <1-5>] [--trace]"; exit 1 ;;
  esac
done
diagnostic=false
if [ -n "$cases" ] || [ -n "$repeats" ]; then diagnostic=true; fi
report="$report_directory/hello-v1.hello-explorer.report.json"
if [ "$diagnostic" = true ]; then report="$report_directory/hello-v1.hello-explorer.diagnostic.json"; fi
trace="$report_directory/hello-v1.hello-explorer.trace.jsonl"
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
settings=()
if [ -n "$cases" ]; then settings+=("EVALUATION_CASES=$cases"); fi
if [ -n "$repeats" ]; then settings+=("EVALUATION_REPEATS=$repeats"); fi
if [ "$trace_enabled" = true ]; then
  : > "$trace"
  settings+=("EVALUATION_TRACE_FILE=$trace")
fi
run_logged bash "$root/scripts/inner-loop.sh" up
run_logged bash "$root/scripts/inner-loop.sh" model

cd "$root"
started=$SECONDS
if run_logged env INNER_LOOP_REQUIRED=1 MODEL_REQUIRED=1 OTEL_SDK_DISABLED=true \
  EVALUATION_REPORT_DIRECTORY="$report_directory" \
  "${settings[@]}" \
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
if [ "$trace_enabled" = true ]; then
  echo '<details><summary>Model trace</summary>'
  echo
  if [ -f "$trace" ]; then
    uv run python - "$trace" <<'PY'
import json
import sys
from pathlib import Path

def short(value):
    return str(value).replace("\n", "\\n")[:800]

entries = [json.loads(line) for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()]
remaining = 40000
shown = 0
for entry in entries:
    usage = entry.get("usage") or {}
    lines = [
        f"{short(entry['run'])} call {entry['call']}: {short(entry['model'])}",
        f"Tools: {short(entry['tools'])}; response format: {short(entry['response_format'])}",
        f"Last message ({short(entry['last_message']['role'])}): {short(entry['last_message']['content'])}",
        f"Status: {entry['status']}; finish reason: {short(entry['finish_reason'])}; tokens: {short(usage)}",
        f"Response: {short(entry['content'])}",
    ]
    lines += [
        f"Tool call {short(call['name'])}: {short(call['arguments'])}"
        for call in entry["tool_calls"]
    ]
    block = "\n".join(lines) + "\n\n"
    if len(block) + 60 > remaining:
        break
    print(block, end="")
    remaining -= len(block)
    shown += 1
print(f"{len(entries) - shown} calls left out.")
PY
  else
    echo "Trace file was not written."
  fi
  echo '</details>'
fi
echo "Report file: $report"
echo '<details><summary>Report</summary>'
echo
echo '```json'
cat "$report"
echo '```'
echo '</details>'

if [ "$gate_status" -ne 0 ] && [ "$diagnostic" = false ]; then
  exit "$gate_status"
fi
exit "$test_status"
