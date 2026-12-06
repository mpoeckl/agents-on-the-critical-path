#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
if [[ $# != 1 || ! "$1" =~ ^[a-z0-9]{1,20}$ ]]; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
fi
case "${CP_KUBECTL:-k3s kubectl}" in
  "k3s kubectl") KUBECTL_COMMAND=(k3s kubectl) ;;
  kubectl) KUBECTL_COMMAND=(kubectl) ;;
  *) printf '%s\n' '{"job":"failed","result":null}'; exit 2 ;;
esac
export KUBECONFIG="${CP_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
if [ ! -r "$KUBECONFIG" ]; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 2
fi
CP_WORK_DIR="${CP_WORK_DIR:-$PWD}"
if ! mkdir -p -- "$CP_WORK_DIR" || ! chmod 700 -- "$CP_WORK_DIR"; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 2
fi
cp_kubectl() { "${KUBECTL_COMMAND[@]}" "$@"; }

deadline=$((SECONDS + 300))
while :; do
  remaining=$((deadline - SECONDS))
  if (( remaining <= 0 )); then
    printf '%s\n' '{"job":"busy","result":null}'
    exit 1
  fi
  (( remaining > 5 )) && remaining=5
  jobs="$(timeout "${remaining}s" "${KUBECTL_COMMAND[@]}" -n decision-service get jobs -o json \
    2>/dev/null)" || {
    if (( SECONDS >= deadline )); then
      printf '%s\n' '{"job":"busy","result":null}'
    else
      printf '%s\n' '{"job":"failed","result":null}'
    fi
    exit 1
  }
  active="$(python3 -c '
import json, sys
try:
    jobs = json.load(sys.stdin)["items"]
    if not isinstance(jobs, list):
        raise ValueError
    active = any(
        any(owner.get("kind") == "CronJob" and owner.get("name") == "ledger-verification"
            for owner in job["metadata"].get("ownerReferences", []))
        and not any(condition.get("type") in ("Complete", "Failed")
                    and condition.get("status") == "True"
                    for condition in job.get("status", {}).get("conditions", []))
        for job in jobs
    )
    print("yes" if active else "no")
except (ValueError, KeyError, TypeError, AttributeError):
    sys.exit(1)
' <<<"$jobs" 2>/dev/null)" || {
    printf '%s\n' '{"job":"failed","result":null}'
    exit 1
  }
  [[ "$active" == no ]] && break
  remaining=$((deadline - SECONDS))
  if (( remaining > 0 )); then
    (( remaining > 5 )) && remaining=5
    sleep "$remaining"
  fi
done

name="ledger-verification-$1"
owner="$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
template="$(timeout 30s "${KUBECTL_COMMAND[@]}" -n decision-service create job "$name" \
  --from=cronjob/ledger-verification --dry-run=client -o json 2>/dev/null)" || {
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
}
manifest="$(python3 -c '
import json, sys
job = json.load(sys.stdin)
job["metadata"].setdefault("labels", {})["critical-path/verification-owner"] = sys.argv[1]
json.dump(job, sys.stdout)
' "$owner" <<<"$template" 2>/dev/null)" || {
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
}
cleanup() {
  local actual
  actual="$(timeout 30s "${KUBECTL_COMMAND[@]}" -n decision-service get job "$name" \
    -o 'jsonpath={.metadata.labels.critical-path/verification-owner}' 2>/dev/null || true)"
  if [[ "$actual" == "$owner" ]]; then
    timeout 30s "${KUBECTL_COMMAND[@]}" -n decision-service delete job "$name" --ignore-not-found \
      --wait=false >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT
trap 'exit 1' INT TERM
if ! timeout 30s "${KUBECTL_COMMAND[@]}" -n decision-service create -f - \
  >/dev/null 2>&1 <<<"$manifest"; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
fi

SECONDS=0
state=timeout
for ((attempt=0; attempt<120 && SECONDS<600; attempt++)); do
  remaining=$((600 - SECONDS))
  (( remaining > 5 )) && remaining=5
  conditions="$(timeout "${remaining}s" "${KUBECTL_COMMAND[@]}" -n decision-service get job "$name" \
    -o jsonpath='{range .status.conditions[?(@.status=="True")]}{.type}{"\n"}{end}' \
    2>/dev/null || true)"
  if grep -qx Complete <<<"$conditions"; then
    state=complete
    break
  elif grep -qx Failed <<<"$conditions"; then
    state=failed
    break
  fi
  remaining=$((600 - SECONDS))
  if (( remaining > 0 )); then
    (( remaining > 5 )) && remaining=5
    sleep "$remaining"
  fi
done

logs="$(timeout 30s "${KUBECTL_COMMAND[@]}" -n decision-service logs "job/$name" \
  -c ledger-verification 2>/dev/null || true)"
python3 - "$state" "$logs" <<'PY'
import json
import sys

state, logs = sys.argv[1:]
codes = {
    "changed-record", "chain-fork", "chain-gap", "snapshot-isolation-off",
    "ledger-digests-missing", "ledger-verification-failed", "invalid-record",
    "invalid-writer", "ledger-digest-generation-failed", "ledger-digest-conflict",
    "ledger-digest-storage-failed",
}
result = None
try:
    value = json.loads(logs)
    if isinstance(value, dict) and value.get("verification") == "ledger":
        if (
            set(value) == {"verification", "passed", "records", "chains", "digests", "failureCodes"}
            and isinstance(value["passed"], bool)
            and all(
                type(value[key]) is int and value[key] >= 0
                for key in ("records", "chains", "digests")
            )
            and isinstance(value["failureCodes"], list)
            and all(isinstance(code, str) and code in codes for code in value["failureCodes"])
        ) or (
            set(value) == {"verification", "error"}
            and value["error"] in ("database-unavailable", "verification-unavailable")
        ):
            result = value
except (ValueError, TypeError):
    pass
print(json.dumps({"job": state, "result": result}, separators=(",", ":")))
PY
[[ "$state" == complete ]]
