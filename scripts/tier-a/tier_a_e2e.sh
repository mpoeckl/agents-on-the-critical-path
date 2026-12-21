#!/usr/bin/env bash
set -euo pipefail

export HOME="${HOME:-/root}"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
umask 077
case "${CP_KUBECTL:-k3s kubectl}" in
  "k3s kubectl") KUBECTL_COMMAND=(k3s kubectl) ;;
  kubectl) KUBECTL_COMMAND=(kubectl) ;;
  *) printf '%s\n' '{"action":"invalid","outcome":"configuration"}'; exit 2 ;;
esac
export KUBECONFIG="${CP_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
if [ ! -r "$KUBECONFIG" ]; then
  printf '%s\n' '{"action":"invalid","outcome":"configuration"}'
  exit 2
fi
CP_WORK_DIR="${CP_WORK_DIR:-$PWD}"
if ! mkdir -p -- "$CP_WORK_DIR" || ! chmod 700 -- "$CP_WORK_DIR"; then
  printf '%s\n' '{"action":"invalid","outcome":"configuration"}'
  exit 2
fi
cp_kubectl() { "${KUBECTL_COMMAND[@]}" "$@"; }

action="${1:-}"
run="${2:-}"
if [[ ! "$run" =~ ^t[0-9a-f]{6}$ ]]; then
  printf '%s\n' '{"action":"invalid","outcome":"arguments"}'
  exit 2
fi

filter_result_lines() {
  python3 -c '
import json
import re
import sys

run = sys.argv[1]
steps = {"proposal", "notification-sent", "approved", "handed-off", "closed", "ledger", "cleanup", "summary"}
for line in sys.stdin:
    if len(line.encode("utf-8")) > 4096:
        continue
    try:
        value = json.loads(line)
    except ValueError:
        continue
    if not isinstance(value, dict) or value.get("run") != run:
        continue
    if value.get("step") not in steps or value.get("outcome") not in {"passed", "failed"}:
        continue
    if set(value) - {
        "run", "step", "outcome", "code", "decisionId", "handoffId", "passed", "failed",
        "closedCases", "correlationId", "messageId",
    }:
        continue
    code = value.get("code")
    if code is not None and (not isinstance(code, str) or not re.fullmatch(r"[a-z0-9-]{1,64}", code)):
        continue
    if "decisionId" in value and (
        not isinstance(value["decisionId"], str)
        or not re.fullmatch(r"dec-[0-9A-HJKMNP-TV-Z]{26}", value["decisionId"])
    ):
        continue
    if "handoffId" in value and (
        not isinstance(value["handoffId"], str)
        or not re.fullmatch(r"ho-[0-9A-HJKMNP-TV-Z]{26}", value["handoffId"])
    ):
        continue
    for key, prefix in (("correlationId", "cor"), ("messageId", "msg")):
        if key in value and (
            not isinstance(value[key], str)
            or not re.fullmatch(prefix + r"-[0-9A-HJKMNP-TV-Z]{26}", value[key])
        ):
            break
    else:
        key = None
    if key is not None:
        continue
    if value["step"] == "summary" and any(
        type(value.get(key)) is not int or value[key] < 0 for key in ("passed", "failed")
    ):
        continue
    if value["step"] == "cleanup":
        if type(value.get("closedCases")) is not int or value["closedCases"] < 0:
            continue
    elif "closedCases" in value:
        continue
    print(json.dumps(value, separators=(",", ":"), sort_keys=True))
' "$1"
}

if [ "$action" = start ]; then
  if [ "$#" -ne 4 ]; then
    printf '%s\n' '{"action":"start","outcome":"arguments"}'
    exit 2
  fi
  started_at="$3"
  record_id="$4"
  if ! python3 - "$started_at" "$record_id" <<'PY'
import re
import sys
from datetime import datetime

try:
    value = datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
except ValueError:
    raise SystemExit(1)
if value.tzinfo is None or value.utcoffset() is None:
    raise SystemExit(1)
if not re.fullmatch(r"[A-Za-z0-9:_-]{1,255}", sys.argv[2]):
    raise SystemExit(1)
PY
  then
    printf '%s\n' '{"action":"start","outcome":"arguments"}'
    exit 2
  fi
  job="tier-a-e2e-${run}"
  if cp_kubectl -n tier-a-tests get job "$job" >/dev/null 2>&1; then
    printf '%s\n' '{"action":"start","outcome":"exists"}'
    exit 1
  fi
  cp_kubectl -n tier-a-tests get cronjob tier-a-e2e -o json 2>/dev/null |
    python3 -c '
import json
import sys

run, started_at, record_id = sys.argv[1:]
cronjob = json.load(sys.stdin)
job = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "metadata": {
        "name": "tier-a-e2e-" + run,
        "namespace": "tier-a-tests",
        "labels": {"critical-path/test-run": run},
    },
    "spec": cronjob["spec"]["jobTemplate"]["spec"],
}
template = job["spec"]["template"]
template.setdefault("metadata", {}).setdefault("labels", {})["critical-path/test-run"] = run
container = next(item for item in template["spec"]["containers"] if item["name"] == "e2e")
values = {item["name"]: item for item in container["env"]}
values["SITE_TEST_RUN"]["value"] = run
values["TIER_A_E2E_STARTED_AT"]["value"] = started_at
values["TIER_A_E2E_RECORD_ID"]["value"] = record_id
json.dump(job, sys.stdout, separators=(",", ":"))
' "$run" "$started_at" "$record_id" |
    cp_kubectl -n tier-a-tests create -f - >/dev/null 2>&1
  printf '{"action":"start","run":"%s","job":"%s","outcome":"started"}\n' "$run" "$job"
  exit 0
fi

if [ "$action" = close ]; then
  [ "$#" -eq 2 ] || {
    printf '%s\n' '{"action":"close","outcome":"arguments"}'
    exit 2
  }
  job="tier-a-e2e-${run}-close"
  if cp_kubectl -n tier-a-tests get job "$job" >/dev/null 2>&1; then
    printf '%s\n' '{"action":"close","outcome":"exists"}'
    exit 1
  fi
  cp_kubectl -n tier-a-tests get cronjob tier-a-e2e -o json 2>/dev/null |
    python3 -c '
import json
import sys

run = sys.argv[1]
cronjob = json.load(sys.stdin)
job = {
    "apiVersion": "batch/v1",
    "kind": "Job",
    "metadata": {
        "name": "tier-a-e2e-" + run + "-close",
        "namespace": "tier-a-tests",
        "labels": {"critical-path/test-run": run},
    },
    "spec": cronjob["spec"]["jobTemplate"]["spec"],
}
template = job["spec"]["template"]
template.setdefault("metadata", {}).setdefault("labels", {})["critical-path/test-run"] = run
container = next(item for item in template["spec"]["containers"] if item["name"] == "e2e")
values = {item["name"]: item for item in container["env"]}
values["SITE_TEST_RUN"]["value"] = run
values["TIER_A_E2E_MODE"]["value"] = "close-open-cases"
json.dump(job, sys.stdout, separators=(",", ":"))
' "$run" 2>/dev/null |
    cp_kubectl -n tier-a-tests create -f - >/dev/null 2>&1
  delete_job() {
    cp_kubectl -n tier-a-tests delete job "$job" --ignore-not-found >/dev/null 2>&1 || true
  }
  trap delete_job EXIT
  SECONDS=0
  deadline=$((SECONDS + 300))
  state=""
  while (( SECONDS < deadline )); do
    remaining=$((deadline - SECONDS))
    state="$(
      timeout "$remaining" "${KUBECTL_COMMAND[@]}" -n tier-a-tests get job "$job" -o json \
        2>/dev/null | python3 -c '
import json
import sys

try:
    value = json.load(sys.stdin)
except (ValueError, TypeError):
    raise SystemExit(1)
conditions = value.get("status", {}).get("conditions", [])
if any(item.get("type") == "Failed" and item.get("status") == "True" for item in conditions):
    print("failed")
elif any(item.get("type") == "Complete" and item.get("status") == "True" for item in conditions):
    print("complete")
' 2>/dev/null
    )" || state=""
    case "$state" in
      complete|failed) break ;;
    esac
    remaining=$((deadline - SECONDS))
    (( remaining > 0 )) || break
    sleep "$((remaining < 2 ? remaining : 2))"
  done
  case "$state" in
    complete|failed) ;;
    *) exit 1 ;;
  esac
  pod="$(
    cp_kubectl -n tier-a-tests get pods -l "job-name=${job}" \
      -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true
  )"
  [ -n "$pod" ] || exit 1
  result="$(
    timeout 15 "${KUBECTL_COMMAND[@]}" -n tier-a-tests logs "$pod" -c e2e \
      --limit-bytes=4096 2>/dev/null | filter_result_lines "$run"
  )" || result=""
  [ -n "$result" ] || exit 1
  delete_job
  trap - EXIT
  printf '%s\n' "$result"
  exit 0
fi

if [ "$action" = remove ]; then
  [ "$#" -eq 2 ] || {
    printf '%s\n' '{"action":"remove","outcome":"arguments"}'
    exit 2
  }
  cp_kubectl -n tier-a-tests delete job "tier-a-e2e-${run}" "tier-a-e2e-${run}-close" \
    --ignore-not-found >/dev/null 2>&1
  printf '{"action":"remove","run":"%s","outcome":"removed"}\n' "$run"
  exit 0
fi

if [ "$action" = status ] && [ "$#" -eq 2 ]; then
  job="tier-a-e2e-${run}"
  pod="$(
    cp_kubectl -n tier-a-tests get pods -l "job-name=${job}" \
      -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true
  )"
  [ -n "$pod" ] || exit 0
  # The log of a container that is still starting cannot be read yet; the status then holds no
  # result lines, as when the pod does not exist yet.
  logs="$(cp_kubectl -n tier-a-tests logs "$pod" -c e2e --limit-bytes=4096 2>/dev/null)" ||
    logs=""
  [ -n "$logs" ] || exit 0
  printf '%s\n' "$logs" | filter_result_lines "$run"
  exit 0
fi

printf '%s\n' '{"action":"invalid","outcome":"arguments"}'
exit 2
