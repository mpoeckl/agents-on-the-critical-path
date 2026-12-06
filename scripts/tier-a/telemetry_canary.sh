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
manifest="$(jq -ce --arg name "$job" --arg token "$token" \
  --arg library "$library_run_id" --arg raw "$raw_run_id" '
  .spec.jobTemplate as $template |
  select($template.spec.template.spec.containers
    | any(.[]; .name == "workflow-host"
      and (.image | test("(^|/)workflow-host@sha256:[0-9a-f]{64}$")))) |
  {
    apiVersion: "batch/v1",
    kind: "Job",
    metadata: {name: $name, namespace: "workflow-host"},
    spec: ($template.spec + {
      template: ($template.spec.template + {
        spec: ($template.spec.template.spec + {
          containers: [
            $template.spec.template.spec.containers[] |
            if .name == "workflow-host" then
              .env += [
                {name: "CANARY_TOKEN", value: $token},
                {name: "CANARY_LIBRARY_RUN_ID", value: $library},
                {name: "CANARY_RAW_RUN_ID", value: $raw}
              ]
            else . end
          ]
        })
      })
    })
  }
' <<<"$definition")" || exit 1

if ! printf '%s\n' "$manifest" | k3s kubectl create -f - >/dev/null 2>&1; then
  exit 1
fi
admitted=true

deadline=$((SECONDS + 300))
while (( SECONDS < deadline )); do
  condition="$(k3s kubectl get job "$job" -n "$namespace" -o json 2>/dev/null |
    jq -r '[.status.conditions[]? | select(.status == "True") | .type] |
      if index("Failed") != null then "Failed"
      elif index("Complete") != null then "Complete"
      else "Running" end')" || exit 1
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
    records = [
        json.loads(line)
        for line in sys.stdin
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

if [ "$succeeded" != true ] ||
  ! jq -e 'all(.[]; . == 200)' <<<"$raw" >/dev/null; then
  exit 1
fi
