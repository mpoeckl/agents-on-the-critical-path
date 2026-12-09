#!/usr/bin/env bash
set -euo pipefail
umask 077
exec >/dev/null 2>&1

root="${FIRST_BOOT_ROOT:-}"
work="${1:?}"
if [ -f "${root}/opt/critical-path/settings" ]; then
  # shellcheck source=/dev/null
  source "${root}/opt/critical-path/settings"
fi
read -r -a kubectl_command <<<"${SITE_KUBECTL:-k3s kubectl}"

site_kubectl() {
  "${kubectl_command[@]}" "$@"
}

if [ -n "${SITE_REGISTRY_PASSWORD_FILE:-}" ]; then
  install -m 600 "$SITE_REGISTRY_PASSWORD_FILE" "$work/registry-password"
fi
if [ -n "${SITE_SQL_ADMIN_PASSWORD_FILE:-}" ]; then
  install -m 600 "$SITE_SQL_ADMIN_PASSWORD_FILE" "$work/sql-admin-password"
fi

units=(decision-service workflow-host tool-gateway connector-host action-executor boundary-gateway)
logins=("${units[@]}" evaluation-runner log-verifier)
namespaces=(flux-system kyverno cert-manager istio-system istio-ingress "${units[@]}" evaluation-runner model-serving local-data tier-a-tests release-check telemetry-collector)

secret_exists() {
  local namespace="$1" name="$2" found
  found="$(site_kubectl -n "$namespace" get secret "$name" --ignore-not-found -o name)" || return
  printf '%s' "$found"
}

read_secret() {
  local namespace="$1" name="$2" key="$3" target="$4"
  site_kubectl -n "$namespace" get secret "$name" -o json >"$work/secret.json"
  python3 - "$work/secret.json" "$key" "$target" <<'PY'
import base64
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    value = json.load(source)["data"][sys.argv[2]]
content = base64.b64decode(value, validate=True)
if not content:
    raise ValueError("empty secret")
with open(sys.argv[3], "wb") as target:
    target.write(content)
PY
  rm -f "$work/secret.json"
}

new_password() {
  python3 - "$1" <<'PY'
import string
import sys
alphabet = string.ascii_letters + string.digits
with open("/dev/urandom", "rb") as random:
    while True:
        chars = []
        while len(chars) < 32:
            for byte in random.read(64):
                if byte < 248 and len(chars) < 32:
                    chars.append(alphabet[byte % 62])
        if any(c.islower() for c in chars) and any(c.isupper() for c in chars) and any(
            c.isdigit() for c in chars
        ):
            break
with open(sys.argv[1], "w", encoding="ascii") as target:
    target.write("".join(chars))
PY
}

for namespace in "${namespaces[@]}"; do
  found="$(site_kubectl get namespace "$namespace" --ignore-not-found -o name)"
  if [ -z "$found" ]; then
    site_kubectl create namespace "$namespace"
  fi
done

if [ -n "${SITE_OPERATOR_CA_DIR:-}" ]; then
  found="$(site_kubectl get namespace cert-manager --ignore-not-found -o name)"
  if [ -z "$found" ]; then
    site_kubectl create namespace cert-manager
  fi
  found="$(secret_exists cert-manager operator-ca)"
  if [ -z "$found" ]; then
    site_kubectl -n cert-manager create secret tls operator-ca \
      --cert="$SITE_OPERATOR_CA_DIR/tls.crt" --key="$SITE_OPERATOR_CA_DIR/tls.key"
  fi
  found="$(secret_exists local-data sql-tls)"
  if [ -z "$found" ]; then
    site_kubectl -n local-data create secret generic sql-tls \
      --from-file="ca.crt=$SITE_OPERATOR_CA_DIR/ca.crt"
  fi
fi

if [ -n "${SITE_REGISTRY_PASSWORD_FILE:-}" ]; then
  chmod 600 "$work/registry-password"
fi
python3 - "$SITE_REGISTRY" "$SITE_REGISTRY_TOKEN" "$work/registry-password" "$work/dockerconfig.json" <<'PY'
import base64
import json
import sys
with open(sys.argv[3], encoding="utf-8") as source:
    password = source.read()
auth = base64.b64encode((sys.argv[2] + ":" + password).encode()).decode()
with open(sys.argv[4], "w", encoding="utf-8") as target:
    json.dump({"auths": {sys.argv[1]: {"auth": auth}}}, target)
PY
for namespace in "${namespaces[@]}"; do
  found="$(secret_exists "$namespace" registry-pull)"
  if [ "${SITE_REFRESH_REGISTRY_PULL:-false}" = true ]; then
    site_kubectl -n "$namespace" create secret generic registry-pull \
      --type=kubernetes.io/dockerconfigjson --from-file=".dockerconfigjson=$work/dockerconfig.json" \
      --dry-run=client -o yaml | site_kubectl apply -f -
  elif [ -z "$found" ]; then
    site_kubectl -n "$namespace" create secret generic registry-pull \
      --type=kubernetes.io/dockerconfigjson --from-file=".dockerconfigjson=$work/dockerconfig.json"
  fi
done

found="$(secret_exists local-data unit-logins)"
if [ -z "$found" ]; then
  for unit in "${units[@]}"; do
    found="$(secret_exists "$unit" database)"
    [ -z "$found" ]
  done
  found="$(secret_exists decision-service ledger-verification-database)"
  [ -z "$found" ]
  login_args=()
  for unit in "${logins[@]}"; do
    new_password "$work/login-$unit"
    login_args+=("--from-file=$unit=$work/login-$unit")
  done
  site_kubectl -n local-data create secret generic unit-logins "${login_args[@]}"
else
  site_kubectl -n local-data get secret unit-logins -o json >"$work/secret.json"
  has_verifier="$(python3 - "$work/secret.json" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    data = json.load(source)["data"]
if not isinstance(data, dict):
    raise ValueError("invalid secret")
print("yes" if "log-verifier" in data else "no")
PY
  )"
  if [ "$has_verifier" = no ]; then
    found="$(secret_exists decision-service ledger-verification-database)"
    [ -z "$found" ]
    new_password "$work/login-log-verifier"
    python3 - "$work/login-log-verifier" "$work/login-patch.json" <<'PY'
import base64
import json
import sys
with open(sys.argv[1], "rb") as source:
    value = base64.b64encode(source.read()).decode("ascii")
with open(sys.argv[2], "w", encoding="utf-8") as target:
    json.dump({"data": {"log-verifier": value}}, target)
PY
    site_kubectl -n local-data patch secret unit-logins --type merge \
      --patch-file "$work/login-patch.json"
    rm -f "$work/login-patch.json"
  fi
  rm -f "$work/secret.json"
fi

for unit in "${units[@]}"; do
  found="$(secret_exists "$unit" database)"
  if [ -z "$found" ]; then
    read_secret local-data unit-logins "$unit" "$work/password"
    # The login name differs from the unit's database role, which already holds the unit name.
    python3 - "$SITE_SQL_ENDPOINT" "$unit-login" "$work/password" "$work/connection-string" <<'PY'
import sys
with open(sys.argv[3], encoding="utf-8") as source:
    password = source.read()
with open(sys.argv[4], "w", encoding="utf-8") as target:
    target.write(
        f"Server={sys.argv[1]};Database=critical_path;UID={sys.argv[2]};"
        + "P" + "WD=" + password + ";Encrypt=yes;TrustServerCertificate=no"
    )
PY
    site_kubectl -n "$unit" create secret generic database \
      --from-file="connection-string=$work/connection-string"
  fi
done

found="$(secret_exists decision-service ledger-verification-database)"
if [ -z "$found" ]; then
  read_secret local-data unit-logins log-verifier "$work/password"
  python3 - "$SITE_SQL_ENDPOINT" "$work/password" "$work/connection-string" <<'PY'
import sys
with open(sys.argv[2], encoding="utf-8") as source:
    password = source.read()
with open(sys.argv[3], "w", encoding="utf-8") as target:
    target.write(
        f"Server={sys.argv[1]};Database=critical_path;UID=log-verifier-login;"
        + "P" + "WD=" + password + ";Encrypt=yes;TrustServerCertificate=no"
    )
PY
  site_kubectl -n decision-service create secret generic ledger-verification-database \
    --from-file="connection-string=$work/connection-string"
fi

found="$(secret_exists local-data sql-admin)"
if [ -z "$found" ]; then
  sql_login=sa
  if [ -n "${SITE_SQL_ADMIN_SECRET:-}" ]; then
    sql_login=cpadmin
    if [ -n "${SITE_SQL_ADMIN_PASSWORD_FILE:-}" ]; then
      install -m 600 "$work/sql-admin-password" "$work/password"
    else
      new_password "$work/password"
    fi
  elif [ -n "${SITE_SQL_ADMIN_PASSWORD_FILE:-}" ]; then
    install -m 600 "$work/sql-admin-password" "$work/password"
  else
    new_password "$work/password"
  fi
  python3 - "$SITE_SQL_ENDPOINT" "$sql_login" "$work/password" "$work/connection-string" <<'PY'
import sys
with open(sys.argv[3], encoding="utf-8") as source:
    password = source.read()
with open(sys.argv[4], "w", encoding="utf-8") as target:
    target.write(
        f"Server={sys.argv[1]};UID={sys.argv[2]};"
        + "P" + "WD=" + password + ";Encrypt=yes;TrustServerCertificate=no"
    )
PY
  site_kubectl -n local-data create secret generic sql-admin \
    --from-file="$work/password" --from-file="connection-string=$work/connection-string"
fi

private_exists="$(secret_exists decision-service run-token-signing)"
public_exists="$(secret_exists tool-gateway run-token-verification)"
if [ -z "$private_exists" ]; then
  [ -z "$public_exists" ]
  openssl genpkey -algorithm ED25519 -out "$work/private.pem"
  site_kubectl -n decision-service create secret generic run-token-signing \
    --from-file="private.pem=$work/private.pem"
else
  read_secret decision-service run-token-signing private.pem "$work/private.pem"
fi
openssl pkey -in "$work/private.pem" -pubout -out "$work/public.pem"
if [ -z "$public_exists" ]; then
  site_kubectl -n tool-gateway create secret generic run-token-verification \
    --from-file="public.pem=$work/public.pem"
else
  read_secret tool-gateway run-token-verification public.pem "$work/existing-public.pem"
  cmp -s "$work/public.pem" "$work/existing-public.pem"
fi

if [ "$SITE_IDENTITY_MODE" = certificate ]; then
  found="$(secret_exists boundary-gateway exchange-certificate)"
  if [ -z "$found" ]; then
    site_kubectl -n boundary-gateway create secret generic exchange-certificate \
      --from-file="certificate.pem=$work/certificate.pem"
  fi
fi
