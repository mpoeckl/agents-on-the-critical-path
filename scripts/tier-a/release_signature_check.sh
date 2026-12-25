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

# Azure Arc creates OCIRepository release-release-check and Kustomization
# release-release-check-workload for this configuration.
source_json="$(k3s kubectl get ocirepository release-release-check -n release-check -o json 2>/dev/null || printf '{}')"
kustomization_json="$(k3s kubectl get kustomization release-release-check-workload -n release-check -o json 2>/dev/null || printf '{}')"
marker_json="$(k3s kubectl get configmap release-marker -n release-check -o json 2>/dev/null || printf '{}')"

python3 - "$source_json" "$kustomization_json" "$marker_json" "$state_file" <<'PY'
import json
import os
import sys

source, kustomization, marker = (json.loads(value) for value in sys.argv[1:4])
revision = (kustomization.get("status") or {}).get("lastAppliedRevision")
applied = "missing"
if isinstance(revision, str) and revision:
    try:
        fd = os.open(sys.argv[4], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        with open(sys.argv[4], encoding="utf-8") as state:
            applied = "unchanged" if state.read() == revision else "changed"
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as state:
            state.write(revision)
        applied = "unchanged"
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
    "ready": ready.get("status"),
    "reason": ready.get("reason"),
    "verified": verified.get("status"),
    "failure": failure,
}
print(f"CHECK applied={applied}")
print(json.dumps(result, separators=(",", ":")))
PY
