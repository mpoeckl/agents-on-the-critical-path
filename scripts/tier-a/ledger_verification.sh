#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

if [[ $# != 1 || ! "$1" =~ ^[a-z0-9]{1,20}$ ]]; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
fi

name="ledger-verification-$1"
if ! timeout 30s k3s kubectl -n decision-service create job "$name" \
  --from=cronjob/ledger-verification >/dev/null 2>&1; then
  printf '%s\n' '{"job":"failed","result":null}'
  exit 1
fi
cleanup() {
  timeout 30s k3s kubectl -n decision-service delete job "$name" --ignore-not-found \
    --wait=false >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 1' INT TERM

state=timeout
for ((attempt=0; attempt<120 && SECONDS<600; attempt++)); do
  remaining=$((600 - SECONDS))
  (( remaining > 5 )) && remaining=5
  conditions="$(timeout "${remaining}s" k3s kubectl -n decision-service get job "$name" \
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

logs="$(timeout 30s k3s kubectl -n decision-service logs "job/$name" \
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
            and all(type(value[key]) is int and value[key] >= 0 for key in ("records", "chains", "digests"))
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
