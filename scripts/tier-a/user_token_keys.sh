#!/usr/bin/env bash
set -euo pipefail

export HOME="${HOME:-/root}"
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
umask 077
exec 2>/dev/null

case "${CP_KUBECTL:-k3s kubectl}" in
  "k3s kubectl") KUBECTL_COMMAND=(k3s kubectl) ;;
  kubectl) KUBECTL_COMMAND=(kubectl) ;;
  *) printf '%s\n' '{"error":"configuration"}'; exit 2 ;;
esac
export KUBECONFIG="${CP_KUBECONFIG:-/etc/rancher/k3s/k3s.yaml}"
if [ ! -r "$KUBECONFIG" ]; then
  printf '%s\n' '{"error":"configuration"}'
  exit 2
fi
CP_WORK_DIR="${CP_WORK_DIR:-$PWD}"
if ! mkdir -p -- "$CP_WORK_DIR" || ! chmod 700 -- "$CP_WORK_DIR"; then
  printf '%s\n' '{"error":"configuration"}'
  exit 2
fi
cp_kubectl() { "${KUBECTL_COMMAND[@]}" "$@"; }

if [ "$#" -ne 1 ] || { [ "$1" != create ] && [ "$1" != remove ]; }; then
  printf '%s\n' '{"error":"arguments"}'
  exit 2
fi

work=""
cleanup() {
  local status=$?
  if [ -n "$work" ]; then rm -rf -- "$work"; fi
  if [ "$status" -ne 0 ]; then printf '%s\n' '{"error":"operation"}'; fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

if [ "$1" = create ]; then
  work="$(mktemp -d "$CP_WORK_DIR/user-token-keys.XXXXXX")"
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 \
    -pkeyopt rsa_keygen_pubexp:65537 -out "$work/private.pem" >/dev/null
  openssl rsa -in "$work/private.pem" -noout -modulus >"$work/modulus"
  python3 - "$work" <<'PY'
import base64
import hashlib
import json
import pathlib
import sys

directory = pathlib.Path(sys.argv[1])
modulus = int((directory / "modulus").read_text().strip().split("=", 1)[1], 16)

def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")

n = b64(modulus.to_bytes((modulus.bit_length() + 7) // 8, "big"))
jwk = {"e": "AQAB", "kty": "RSA", "n": n}
canonical = json.dumps(jwk, separators=(",", ":"), sort_keys=True).encode()
kid = b64(hashlib.sha256(canonical).digest())
(directory / "kid").write_text(kid)
(directory / "jwks.json").write_text(
    json.dumps({"keys": [{**jwk, "kid": kid, "use": "sig", "alg": "RS256"}]})
)
PY
  cp_kubectl -n decision-service create secret generic tier-a-user-token-keys \
    --from-file="jwks.json=$work/jwks.json" --dry-run=client -o yaml |
    cp_kubectl label --local -f - critical-path/test-only=true -o yaml |
    cp_kubectl apply -f - >/dev/null
  cp_kubectl -n tier-a-tests create secret generic tier-a-user-token-signing \
    --from-file="private.pem=$work/private.pem" --from-file="kid=$work/kid" \
    --dry-run=client -o yaml |
    cp_kubectl label --local -f - critical-path/test-only=true -o yaml |
    cp_kubectl apply -f - >/dev/null
  expected="$(cat "$work/kid")"
  result=created
else
  cp_kubectl -n decision-service delete secret tier-a-user-token-keys --ignore-not-found >/dev/null
  cp_kubectl -n tier-a-tests delete secret tier-a-user-token-signing --ignore-not-found >/dev/null
  rm -rf -- "$CP_WORK_DIR"/user-token-keys.*
  expected=absent
  result=removed
fi

# The decision service reads the test key set from its optional Secret volume and reloads it when
# the file changes, so the keys take effect without a restart. A restart would change the pod
# template, which Flux reverts at its next reconciliation with a second rollout that replaces the
# service's only pod during a test. The tool waits until the mounted file shows the change.
mounted_keys() {
  cp_kubectl -n decision-service exec deploy/decision-service -c decision-service -- \
    python -c '
import json

try:
    with open("/var/run/secrets/user-token-keys/jwks.json", encoding="utf-8") as handle:
        keys = json.load(handle)["keys"]
    print(",".join(sorted(str(key["kid"]) for key in keys)) or "none")
except FileNotFoundError:
    print("absent")
except Exception:
    print("invalid")
'
}
deadline=$((SECONDS + ${CP_KEY_WAIT_SECONDS:-180}))
until [ "$(mounted_keys || true)" = "$expected" ]; do
  (( SECONDS < deadline )) || exit 1
  sleep "${CP_KEY_POLL_SECONDS:-5}"
done
printf '{"keys":"%s","mounted":true,"ready":true}\n' "$result"
