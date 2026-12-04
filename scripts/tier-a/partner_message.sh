#!/usr/bin/env bash
set -euo pipefail
umask 077

if [ "$#" -ne 7 ]; then
  printf '%s\n' '{"httpStatus":0,"messageId":null,"status":"arguments"}'
  exit 2
fi

vault_name="$1"
gateway="$2"
partition="$3"
application="$4"
issuer="$5"
audience="$6"
body_base64="$7"
if [[ ! "$gateway" =~ ^[A-Za-z0-9.-]{1,253}$ ||
  ! "$vault_name" =~ ^[A-Za-z0-9-]{3,24}$ ||
  ! "$partition" =~ ^[A-Za-z0-9_-]{1,64}$ ||
  ! "$application" =~ ^[0-9a-fA-F-]{36}$ ||
  -z "$issuer" || -z "$audience" || ${#body_base64} -gt 16384 ]]; then
  printf '%s\n' '{"httpStatus":0,"messageId":null,"status":"arguments"}'
  exit 2
fi

work="$(mktemp -d)"
chmod 700 "$work"
result_emitted=false
cleanup() {
  local status=$?
  rm -rf -- "$work"
  if [ "$status" -ne 0 ] && [ "$result_emitted" = false ]; then
    printf '%s\n' '{"httpStatus":0,"messageId":null,"status":"failed"}'
  fi
}
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

python3 - "$body_base64" "$work/body.json" <<'PY'
import base64
import json
import sys
from pathlib import Path

raw = base64.b64decode(sys.argv[1], validate=True)
if len(raw) > 8192:
    raise SystemExit(1)
value = json.loads(raw)
if not isinstance(value, dict):
    raise SystemExit(1)
Path(sys.argv[2]).write_bytes(raw)
PY

curl --fail --silent --show-error --connect-timeout 10 --max-time 30 --noproxy '*' \
  -H Metadata:true \
  'http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net' \
  -o "$work/identity.json" 2>/dev/null
python3 - "$work/identity.json" "$work/vault-curl.conf" <<'PY'
import json
import sys
from pathlib import Path

token = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["access_token"]
if not isinstance(token, str) or not token:
    raise SystemExit(1)
Path(sys.argv[2]).write_text(
    "header = " + json.dumps("Authorization: Bearer " + token) + "\n",
    encoding="utf-8",
)
PY
chmod 600 "$work/vault-curl.conf"

vault_secret() {
  local name="$1" output="$2"
  curl --fail --silent --show-error --connect-timeout 10 --max-time 30 \
    --config "$work/vault-curl.conf" \
    "https://${vault_name}.vault.azure.net/secrets/${name}?api-version=7.4" \
    -o "$work/secret.json" 2>/dev/null
  python3 - "$work/secret.json" "$output" <<'PY'
import json
import sys
from pathlib import Path

value = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))["value"]
if not isinstance(value, str) or not value:
    raise SystemExit(1)
Path(sys.argv[2]).write_text(value, encoding="utf-8")
PY
  chmod 600 "$output"
}

vault_secret partner-test-issuer "$work/issuer.pem"
vault_secret "partner-test-client-${partition}" "$work/client.p12.b64"
vault_secret partner-gateway-tls "$work/gateway.p12.b64"
python3 - "$work/client.p12.b64" "$work/client.p12" \
  "$work/gateway.p12.b64" "$work/gateway.p12" <<'PY'
import base64
import sys
from pathlib import Path

for source, target in ((sys.argv[1], sys.argv[2]), (sys.argv[3], sys.argv[4])):
    Path(target).write_bytes(base64.b64decode(Path(source).read_text().strip(), validate=True))
PY
chmod 600 "$work/client.p12" "$work/gateway.p12"
openssl pkcs12 -in "$work/client.p12" -clcerts -nokeys -passin pass: \
  -out "$work/client.crt" 2>/dev/null
openssl pkcs12 -in "$work/client.p12" -nocerts -nodes -passin pass: \
  -out "$work/client.key" 2>/dev/null
openssl pkcs12 -in "$work/gateway.p12" -clcerts -nokeys -passin pass: \
  -out "$work/gateway.crt" 2>/dev/null
chmod 600 "$work/client.crt" "$work/client.key" "$work/gateway.crt"
openssl rsa -in "$work/issuer.pem" -noout -modulus -out "$work/modulus" 2>/dev/null

python3 - "$work/modulus" "$work/issuer.pem" "$work/signing-input" \
  "$work/token-parts.json" "$issuer" "$audience" "$application" "$partition" <<'PY'
import base64
import hashlib
import json
import sys
import time
from pathlib import Path

modulus = Path(sys.argv[1]).read_text(encoding="ascii").strip().split("=", 1)[1]
number = int(modulus, 16)
raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
b64 = lambda value: base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")
public = {"e": "AQAB", "kty": "RSA", "n": b64(raw)}
kid = b64(hashlib.sha256(json.dumps(public, sort_keys=True, separators=(",", ":")).encode()).digest())
header = {"alg": "RS256", "typ": "JWT", "kid": kid}
now = int(time.time())
payload = {
    "iss": sys.argv[5],
    "aud": sys.argv[6],
    "azp": sys.argv[7],
    "idtyp": "app",
    "roles": ["Partner." + sys.argv[8]],
    "iat": now - 60,
    "nbf": now - 60,
    "exp": now + 300,
}
segments = [b64(json.dumps(value, separators=(",", ":")).encode()) for value in (header, payload)]
Path(sys.argv[3]).write_text(".".join(segments), encoding="ascii")
Path(sys.argv[4]).write_text(json.dumps({"kid": kid, "segments": segments}), encoding="ascii")
PY
openssl dgst -sha256 -sign "$work/issuer.pem" -out "$work/signature" "$work/signing-input" \
  2>/dev/null
python3 - "$work/token-parts.json" "$work/signature" "$work/token" <<'PY'
import base64
import json
import sys
from pathlib import Path

parts = json.loads(Path(sys.argv[1]).read_text(encoding="ascii"))["segments"]
signature = base64.urlsafe_b64encode(Path(sys.argv[2]).read_bytes()).rstrip(b"=").decode("ascii")
Path(sys.argv[3]).write_text(".".join([*parts, signature]), encoding="ascii")
PY
chmod 600 "$work/token"
python3 - "$work/token" "$work/auth.header" <<'PY'
import sys
from pathlib import Path

Path(sys.argv[2]).write_text(
    "Authorization: Bearer " + Path(sys.argv[1]).read_text(encoding="ascii") + "\n",
    encoding="ascii",
)
PY
chmod 600 "$work/auth.header"

submit_status="$(curl --silent --connect-timeout 10 --max-time 30 --output "$work/submit.json" \
  --write-out '%{http_code}' --cacert "$work/gateway.crt" \
  --cert "$work/client.crt" --key "$work/client.key" --header "@$work/auth.header" \
  --header 'Content-Type: application/json' --data-binary "@$work/body.json" \
  "https://${gateway}/partner/v1/messages" 2>/dev/null)" || submit_status=000
[[ "$submit_status" =~ ^[0-9]{3}$ ]] || submit_status=000
if [ "$submit_status" != 202 ]; then
  result_emitted=true
  python3 - "$submit_status" <<'PY'
import json
import sys
print(json.dumps({"httpStatus": int(sys.argv[1]), "messageId": None, "status": "not-submitted"}, separators=(",", ":")))
PY
  exit 1
fi

message_id="$(python3 - "$work/submit.json" <<'PY'
import json
import re
import sys
from pathlib import Path

try:
    value = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")).get("messageId")
except (OSError, ValueError, AttributeError):
    raise SystemExit(1)
if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,128}", value):
    raise SystemExit(1)
print(value)
PY
)" || exit 1
status_code="$(curl --silent --connect-timeout 10 --max-time 30 --output "$work/status.json" \
  --write-out '%{http_code}' --cacert "$work/gateway.crt" \
  --cert "$work/client.crt" --key "$work/client.key" --header "@$work/auth.header" \
  "https://${gateway}/partner/v1/messages/${message_id}" 2>/dev/null)" || status_code=000
[[ "$status_code" =~ ^[0-9]{3}$ ]] || status_code=000
python3 - "$submit_status" "$message_id" "$status_code" "$work/status.json" <<'PY'
import json
import re
import sys
from pathlib import Path

try:
    status = json.loads(Path(sys.argv[4]).read_text(encoding="utf-8")).get("status")
except (OSError, ValueError, AttributeError):
    status = "unavailable"
if not isinstance(status, str) or not re.fullmatch(r"[a-z-]{1,32}", status):
    status = "unavailable"
print(json.dumps({
    "httpStatus": int(sys.argv[1]),
    "messageId": sys.argv[2],
    "status": status if sys.argv[3] == "200" else "unavailable",
}, separators=(",", ":")))
PY
result_emitted=true
[ "$status_code" = 200 ]
