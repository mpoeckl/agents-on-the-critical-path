#!/usr/bin/env bash
set -euo pipefail

namespace=workflow-host
job=""
admitted=false
succeeded=false
raw='{"traces":null,"logs":null,"metrics":null}'

finish() {
  local status=$?
  trap - EXIT
  if [ -n "$job" ]; then
    k3s kubectl delete job "$job" -n "$namespace" --ignore-not-found \
      --wait=false >/dev/null 2>&1 || status=1
  fi
  printf '{"admitted":%s,"succeeded":%s,"raw":%s}\n' "$admitted" "$succeeded" "$raw"
  exit "$status"
}

trap finish EXIT

if [ "$#" -ne 3 ] ||
  ! [[ "$1" =~ ^canary\.[0-9a-f]{32}$ ]] ||
  ! [[ "$2" =~ ^run-[0-9A-HJKMNP-TV-Z]{26}$ ]] ||
  ! [[ "$3" =~ ^run-[0-9A-HJKMNP-TV-Z]{26}$ ]]; then
  exit 2
fi

token="$1"
library_run_id="$2"
raw_run_id="$3"
suffix="${token#canary.}"
job="telemetry-canary-${suffix}"

definition="$(k3s kubectl get cronjob telemetry-canary -n "$namespace" -o json 2>/dev/null)" ||
  exit 1
# The site node has no jq, so the node tools read and write JSON with Python.
manifest="$(python3 -c '
import json
import re
import sys

name, token, library, raw = sys.argv[1:5]
try:
    template = json.load(sys.stdin)["spec"]["jobTemplate"]
    pod = template["spec"]["template"]["spec"]
    containers = pod["containers"]
except (ValueError, KeyError, TypeError):
    raise SystemExit(1)
image = re.compile(r"(^|/)workflow-host@sha256:[0-9a-f]{64}$")
if not isinstance(containers, list) or not any(
    isinstance(item, dict)
    and item.get("name") == "workflow-host"
    and isinstance(item.get("image"), str)
    and image.search(item["image"])
    for item in containers
):
    raise SystemExit(1)
updated = []
for item in containers:
    if isinstance(item, dict) and item.get("name") == "workflow-host":
        item = dict(item)
        item["env"] = list(item.get("env") or []) + [
            {"name": "CANARY_TOKEN", "value": token},
            {"name": "CANARY_LIBRARY_RUN_ID", "value": library},
            {"name": "CANARY_RAW_RUN_ID", "value": raw},
        ]
    updated.append(item)
job_template = dict(template["spec"]["template"])
job_template["spec"] = dict(pod, containers=updated)
print(json.dumps({
    "apiVersion": "batch/v1",
    "kind": "Job",
    "metadata": {"name": name, "namespace": "workflow-host"},
    "spec": dict(template["spec"], template=job_template),
}, separators=(",", ":")))
' "$job" "$token" "$library_run_id" "$raw_run_id" <<<"$definition")" || exit 1

if ! printf '%s\n' "$manifest" | k3s kubectl create -f - >/dev/null 2>&1; then
  exit 1
fi
admitted=true

deadline=$((SECONDS + 300))
while (( SECONDS < deadline )); do
  condition="$(k3s kubectl get job "$job" -n "$namespace" -o json 2>/dev/null |
    python3 -c '
import json
import sys

try:
    conditions = (json.load(sys.stdin).get("status") or {}).get("conditions") or []
except (ValueError, AttributeError):
    raise SystemExit(1)
types = {
    item.get("type")
    for item in conditions
    if isinstance(item, dict) and item.get("status") == "True"
}
print("Failed" if "Failed" in types else "Complete" if "Complete" in types else "Running")
')" || exit 1
  case "$condition" in
    Complete)
      succeeded=true
      break
      ;;
    Failed)
      exit 1
      ;;
  esac
  sleep 2
done

[ "$succeeded" = true ] || exit 1
logs="$(k3s kubectl logs "job/$job" -n "$namespace" 2>/dev/null || true)"
raw="$(CANARY_EXPECTED_TOKEN="$token" CANARY_EXPECTED_LIBRARY="$library_run_id" \
  CANARY_EXPECTED_RAW="$raw_run_id" python3 -c '
import json
import os
import sys

try:
    lines = [line.strip() for line in sys.stdin]
    records = [
        json.loads(line)
        for line in lines
        if line.startswith("{") and line.endswith("}")
    ]
    result = records[-1]
    if (
        result.get("token") != os.environ["CANARY_EXPECTED_TOKEN"]
        or result.get("libraryRunId") != os.environ["CANARY_EXPECTED_LIBRARY"]
        or result.get("rawRunId") != os.environ["CANARY_EXPECTED_RAW"]
    ):
        raise ValueError
    raw = result.get("raw", {})
    statuses = {
        key: value if isinstance(value, int) and 100 <= value <= 599 else None
        for key, value in raw.items()
        if key in {"traces", "logs", "metrics"}
    }
    print(json.dumps(
        {key: statuses.get(key) for key in ("traces", "logs", "metrics")},
        separators=(",", ":"),
    ))
except Exception:
    print("{\"traces\":null,\"logs\":null,\"metrics\":null}")
' <<<"$logs")"

if [ "$succeeded" != true ] || ! python3 -c '
import json
import sys

try:
    statuses = json.loads(sys.argv[1])
except ValueError:
    raise SystemExit(1)
raise SystemExit(0 if all(value == 200 for value in statuses.values()) else 1)
' "$raw"; then
  exit 1
fi
