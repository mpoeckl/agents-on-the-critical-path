#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

# Azure Arc creates OCIRepository release-release-check and Kustomization
# release-release-check-workload for this configuration.
source_json="$(k3s kubectl get ocirepository release-release-check -n release-check -o json 2>/dev/null || printf '{}')"
kustomization_json="$(k3s kubectl get kustomization release-release-check-workload -n release-check -o json 2>/dev/null || printf '{}')"
marker_json="$(k3s kubectl get configmap release-marker -n release-check -o json 2>/dev/null || printf '{}')"

python3 - "$source_json" "$kustomization_json" "$marker_json" <<'PY'
import json
import sys

source, kustomization, marker = (json.loads(value) for value in sys.argv[1:])
conditions = (source.get("status") or {}).get("conditions") or []
ready = next((condition for condition in conditions if condition.get("type") == "Ready"), {})
verified = next(
    (condition for condition in conditions if condition.get("type") == "SourceVerified"), {}
)
result = {
    "marker": (marker.get("data") or {}).get("version"),
    "applied": (kustomization.get("status") or {}).get("lastAppliedRevision"),
    "ready": ready.get("status"),
    "reason": ready.get("reason"),
    "verified": verified.get("status"),
}
print(json.dumps(result, separators=(",", ":")))
PY
