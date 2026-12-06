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

if [ "$action" = remove ]; then
  [ "$#" -eq 2 ] || {
    printf '%s\n' '{"action":"remove","outcome":"arguments"}'
    exit 2
  }
  cp_kubectl -n tier-a-tests delete job "tier-a-e2e-${run}" --ignore-not-found \
    >/dev/null 2>&1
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
  cp_kubectl -n tier-a-tests logs "$pod" -c e2e --limit-bytes=4096 2>/dev/null |
    python3 -c '
import json
import re
import sys

run = sys.argv[1]
steps = {"proposal", "approved", "handed-off", "closed", "ledger", "summary"}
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
    if set(value) - {"run", "step", "outcome", "code", "decisionId", "handoffId", "passed", "failed"}:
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
    if value["step"] == "summary" and any(
        type(value.get(key)) is not int or value[key] < 0 for key in ("passed", "failed")
    ):
        continue
    print(json.dumps(value, separators=(",", ":"), sort_keys=True))
' "$run"
  exit 0
fi

printf '%s\n' '{"action":"invalid","outcome":"arguments"}'
exit 2
