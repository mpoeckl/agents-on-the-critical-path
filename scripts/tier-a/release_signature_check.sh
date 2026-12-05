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
# A failed verification is classified from its message into a fixed code; the message itself
# is never printed. A key that cannot be read must not count as a refused signature.
failure = None
if verified.get("status") == "False":
    message = str(verified.get("message") or ready.get("message") or "")
    if "no matching signatures" in message:
        failure = "no-matching-signatures"
    elif "PEM" in message or "public key" in message:
        failure = "key-invalid"
    else:
        failure = "other"
result = {
    "marker": (marker.get("data") or {}).get("version"),
    "applied": (kustomization.get("status") or {}).get("lastAppliedRevision"),
    "ready": ready.get("status"),
    "reason": ready.get("reason"),
    "verified": verified.get("status"),
    "failure": failure,
}
print(json.dumps(result, separators=(",", ":")))
PY
