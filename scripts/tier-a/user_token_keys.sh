#!/usr/bin/env bash
set -euo pipefail

export HOME=/root
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:"$PATH"
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
umask 077
exec 2>/dev/null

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
  work="$(mktemp -d)"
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
  k3s kubectl -n decision-service create secret generic tier-a-user-token-keys \
    --from-file="jwks.json=$work/jwks.json" --dry-run=client -o yaml |
    k3s kubectl label --local -f - critical-path/test-only=true -o yaml |
    k3s kubectl apply -f - >/dev/null
  k3s kubectl -n tier-a-tests create secret generic tier-a-user-token-signing \
    --from-file="private.pem=$work/private.pem" --from-file="kid=$work/kid" \
    --dry-run=client -o yaml |
    k3s kubectl label --local -f - critical-path/test-only=true -o yaml |
    k3s kubectl apply -f - >/dev/null
  result=created
else
  k3s kubectl -n decision-service delete secret tier-a-user-token-keys --ignore-not-found >/dev/null
  k3s kubectl -n tier-a-tests delete secret tier-a-user-token-signing --ignore-not-found >/dev/null
  result=removed
fi
k3s kubectl -n decision-service rollout restart deployment/decision-service >/dev/null
k3s kubectl -n decision-service rollout status deployment/decision-service --timeout=240s >/dev/null
printf '{"keys":"%s","restarted":true,"ready":true}\n' "$result"
