#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

source_json="$(k3s kubectl get ocirepository release-release-check -n release-check -o json 2>/dev/null || printf '{}')"
kustomization_json="$(k3s kubectl get kustomization release-release-check-workload -n release-check -o json 2>/dev/null || printf '{}')"
marker_json="$(k3s kubectl get configmap release-marker -n release-check -o json 2>/dev/null || printf '{}')"
pod_json="$(k3s kubectl get pod admission-probe -n release-check -o json 2>/dev/null || printf '{}')"
policy_json="$(k3s kubectl get validatingpolicies.policies.kyverno.io restrict-unit-images -o json 2>/dev/null || printf '{}')"

python3 - "$source_json" "$kustomization_json" "$marker_json" "$pod_json" "$policy_json" <<'PY'
import json
import sys

source, kustomization, marker, pod, policy = (
    json.loads(value) for value in sys.argv[1:]
)
conditions = (kustomization.get("status") or {}).get("conditions") or []
ready = next((condition for condition in conditions if condition.get("type") == "Ready"), {})
source_conditions = (source.get("status") or {}).get("conditions") or []
verified_condition = next(
    (condition for condition in source_conditions if condition.get("type") == "SourceVerified"),
    {},
)
message = ready.get("message")
message = message.lower() if isinstance(message, str) else ""
if "admission webhook" in message and "policy restrict-unit-images failed" in message:
    reason = "admission-refused"
elif "forbidden" in message and "validatingpolicies" in message:
    reason = "forbidden"
else:
    reason = "other"

metadata = pod.get("metadata") or {}
policy_metadata = policy.get("metadata") or {}
actions = (policy.get("spec") or {}).get("validationActions")
policy_action = ",".join(actions) if isinstance(actions, list) and all(
    isinstance(action, str) for action in actions
) else None
result = {
    "marker": (marker.get("data") or {}).get("version"),
    "applied": (kustomization.get("status") or {}).get("lastAppliedRevision"),
    "ready": ready.get("status"),
    "reason": reason,
    "verified": verified_condition.get("status"),
    "podExists": metadata.get("name") == "admission-probe",
    "policyAction": policy_action,
    "policyGeneration": policy_metadata.get("generation"),
}
print(json.dumps(result, separators=(",", ":")))
PY
