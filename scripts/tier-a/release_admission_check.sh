#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml

if [ "$#" -ne 2 ] || [[ ! "$1" =~ ^(check|remove)$ ]] ||
  [[ ! "$2" =~ ^prb-[0-9A-HJKMNP-TV-Z]{26}$ ]]; then
  printf '{"outcome":"arguments"}\n'
  exit 2
fi
state_dir=/var/lib/cp-e2e
state_file="$state_dir/$2.revision"
if [ "$1" = remove ]; then
  rm -f -- "$state_file"
  printf '{"outcome":"removed"}\n'
  exit 0
fi
umask 077
mkdir -p "$state_dir"
chmod 700 "$state_dir"

source_json="$(k3s kubectl get ocirepository release-release-check -n release-check -o json 2>/dev/null || printf '{}')"
kustomization_json="$(k3s kubectl get kustomization release-release-check-workload -n release-check -o json 2>/dev/null || printf '{}')"
marker_json="$(k3s kubectl get configmap release-marker -n release-check -o json 2>/dev/null || printf '{}')"
pod_json="$(k3s kubectl get pod admission-probe -n release-check -o json 2>/dev/null || printf '{}')"
policy_json="$(k3s kubectl get validatingpolicies.policies.kyverno.io restrict-unit-images -o json 2>/dev/null || printf '{}')"

python3 - "$source_json" "$kustomization_json" "$marker_json" "$pod_json" "$policy_json" "$state_file" <<'PY'
import json
import os
import sys

source, kustomization, marker, pod, policy = (
    json.loads(value) for value in sys.argv[1:6]
)
revision = (kustomization.get("status") or {}).get("lastAppliedRevision")
applied = "missing"
if isinstance(revision, str) and revision:
    try:
        fd = os.open(sys.argv[6], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        with open(sys.argv[6], encoding="utf-8") as state:
            applied = "unchanged" if state.read() == revision else "changed"
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as state:
            state.write(revision)
        applied = "unchanged"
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
    "ready": ready.get("status"),
    "reason": reason,
    "verified": verified_condition.get("status"),
    "podExists": metadata.get("name") == "admission-probe",
    "policyAction": policy_action,
    "policyGeneration": policy_metadata.get("generation"),
}
print(f"CHECK applied={applied}")
print(json.dumps(result, separators=(",", ":")))
PY
