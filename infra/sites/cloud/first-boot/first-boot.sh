#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

root="${FIRST_BOOT_ROOT:-}"
boot_dir="${root}/opt/critical-path"
# shellcheck source=/dev/null
source "$boot_dir/settings"
exec 3>&1
exec >/dev/null 2>&1
step=initialise
work=""
cleanup() {
  local status=$?
  [ -z "$work" ] || rm -rf -- "$work"
  exit "$status"
}
trap cleanup EXIT
trap 'printf "first-boot: %s failed\n" "$step" >&3' ERR
mkdir -p "${root}/run"
work="$(mktemp -d "${root}/run/critical-path.XXXXXXXX")"
export KUBECONFIG="${root}/etc/rancher/k3s/k3s.yaml"
export AZURE_CONFIG_DIR="$work/azure"
mkdir -m 700 "$AZURE_CONFIG_DIR"

start() {
  step="$1"
  printf 'first-boot: %s started\n' "$step" >&3
}

ok() {
  printf 'first-boot: %s ok\n' "$step" >&3
}

download() {
  local url="$1" digest="$2" target="$3"
  curl --fail --silent --show-error --location --retry 3 "$url" -o "$target"
  printf '%s  %s\n' "$digest" "$target" | sha256sum --check --status
}

start metadata-block
if ! command -v iptables >/dev/null; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends iptables
fi
install -d -m 755 "${root}/usr/local/sbin" "${root}/etc/systemd/system"
cat >"${root}/usr/local/sbin/critical-path-metadata-block" <<'SCRIPT'
#!/usr/bin/env bash
set -euo pipefail
for address in 169.254.169.254 168.63.129.16; do
  for chain in 'filter FORWARD' 'raw PREROUTING'; do
    read -r table name <<<"$chain"
    iptables -w -t "$table" -C "$name" -s 10.42.0.0/16 -d "$address" -j DROP ||
      iptables -w -t "$table" -I "$name" 1 -s 10.42.0.0/16 -d "$address" -j DROP
  done
done
SCRIPT
chmod 755 "${root}/usr/local/sbin/critical-path-metadata-block"
cat >"${root}/etc/systemd/system/critical-path-metadata-block.service" <<'UNIT'
[Unit]
Description=Block pod access to Azure host endpoints
Before=k3s.service
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/critical-path-metadata-block
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now critical-path-metadata-block.service
ok

start tools
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl gnupg iptables zstd
curl --fail --silent --show-error --location --retry 3 \
  https://packages.microsoft.com/keys/microsoft.asc -o "$work/microsoft.asc"
gpg --show-keys --with-colons "$work/microsoft.asc" >"$work/key-info"
mapfile -t fingerprints < <(awk -F: '$1 == "fpr" {print $10}' "$work/key-info")
[ "${#fingerprints[@]}" -eq 1 ]
[ "${fingerprints[0]}" = BC528686B50D79E339D3721CEB3E94ADBE1229CF ]
install -d -m 755 "${root}/etc/apt/keyrings" "${root}/etc/apt/sources.list.d"
gpg --dearmor <"$work/microsoft.asc" >"${root}/etc/apt/keyrings/microsoft.gpg"
chmod 644 "${root}/etc/apt/keyrings/microsoft.gpg"
printf '%s\n' 'deb [arch=amd64 signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/azure-cli/ noble main' \
  >"${root}/etc/apt/sources.list.d/azure-cli.list"
apt-get update
apt-get install -y --no-install-recommends 'azure-cli=2.94.0-1~noble'
download 'https://azcliprod.blob.core.windows.net/cli-extensions/connectedk8s-1.11.6-py2.py3-none-any.whl' \
  5080400ba06dff8c4fde2003e2ee5cc15f72ffa619864fc8a6a8cb964458421d \
  "$work/connectedk8s-1.11.6-py2.py3-none-any.whl"
az extension add --source "$work/connectedk8s-1.11.6-py2.py3-none-any.whl" --yes

install -d -m 755 "${root}/usr/local/bin"
download 'https://get.helm.sh/helm-v3.22.1-linux-amd64.tar.gz' \
  896cf63684a42a723d61c980369d6e588330927deb13676ca0d85006dd6da0ea \
  "$work/helm.tar.gz"
tar -xzf "$work/helm.tar.gz" -C "$work" linux-amd64/helm
install -m 755 "$work/linux-amd64/helm" "${root}/usr/local/bin/helm"
download 'https://github.com/k3s-io/k3s/releases/download/v1.37.2%2Bk3s1/k3s' \
  265b3ee6a3198ef14033c63ef46cbb32370d83795199fb6d1b01f21575eddbda \
  "$work/k3s"
download 'https://github.com/k3s-io/k3s/releases/download/v1.37.2%2Bk3s1/k3s-airgap-images-amd64.tar.zst' \
  35a5af1e69b57b8b627a4f6b1c29ea104209b661067b8c97fd40dc3f860bfcd2 \
  "$work/k3s-images.tar.zst"
install -d -m 755 "${root}/usr/local/bin" "${root}/var/lib/rancher/k3s/agent/images"
install -m 755 "$work/k3s" "${root}/usr/local/bin/k3s"
install -m 644 "$work/k3s-images.tar.zst" "${root}/var/lib/rancher/k3s/agent/images/k3s-airgap-images-amd64.tar.zst"
download 'https://raw.githubusercontent.com/projectcalico/calico/v3.33.1/manifests/tigera-operator.yaml' \
  45b60c303e2f00c94bf742fe198a83c435157cd7be3e064cae153afae6d54694 \
  "$work/tigera-operator.yaml"
download 'https://raw.githubusercontent.com/projectcalico/calico/v3.33.1/manifests/operator-crds.yaml' \
  bf24f4d32cbbfe2f8c418e88bcbe5699917c5aaa2e91161747a186e0731a74ba \
  "$work/operator-crds.yaml"
sed -i 's|quay.io/tigera/operator:v1.44.1|quay.io/tigera/operator@sha256:6ab9a5d52aa88bda4279605c40c6fd4b722007f10d683cd8324fd9fbe1b68969|' \
  "$work/tigera-operator.yaml"
grep -Fq 'quay.io/tigera/operator@sha256:6ab9a5d52aa88bda4279605c40c6fd4b722007f10d683cd8324fd9fbe1b68969' \
  "$work/tigera-operator.yaml"
if grep -Fq 'quay.io/tigera/operator:' "$work/tigera-operator.yaml"; then
  false
fi
ok

vault_secret() {
  local name="$1" output="$2"
  curl --fail --silent --show-error --noproxy '*' -H Metadata:true \
    'http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net' \
    -o "$work/identity.json"
  python3 - "$work/identity.json" "$work/curl.conf" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    token = json.load(source)["access_token"]
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write("header = " + json.dumps("Authorization: Bearer " + token) + "\n")
PY
  curl --fail --silent --show-error --config "$work/curl.conf" \
    "https://${SITE_KEY_VAULT_NAME}.vault.azure.net/secrets/${name}?api-version=7.4" \
    -o "$work/vault.json"
  python3 - "$work/vault.json" "$output" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    value = json.load(source)["value"]
if not isinstance(value, str) or not value:
    raise ValueError("empty secret")
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write(value)
PY
  rm -f "$work/identity.json" "$work/curl.conf" "$work/vault.json"
}

start registry-credential
vault_secret "$SITE_REGISTRY_SECRET" "$work/registry-password"
install -d -m 700 "${root}/etc/rancher/k3s"
python3 - "$SITE_REGISTRY" "$SITE_REGISTRY_TOKEN" "$work/registry-password" \
  "${root}/etc/rancher/k3s/registries.yaml" <<'PY'
import json
import sys
with open(sys.argv[3], encoding="utf-8") as source:
    password = source.read()
document = {"configs": {sys.argv[1]: {"auth": {"username": sys.argv[2], "password": password}}}}
with open(sys.argv[4], "w", encoding="utf-8") as target:
    json.dump(document, target)
PY
chmod 600 "${root}/etc/rancher/k3s/registries.yaml"
ok

start k3s
cat >"${root}/etc/systemd/system/k3s.service" <<'UNIT'
[Unit]
Description=K3s Kubernetes server
Requires=critical-path-metadata-block.service
After=network-online.target critical-path-metadata-block.service
Wants=network-online.target
[Service]
Type=notify
ExecStart=/usr/local/bin/k3s server
Restart=always
RestartSec=5
Delegate=yes
KillMode=process
LimitNOFILE=1048576
LimitNPROC=infinity
LimitCORE=infinity
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now k3s.service
ok

start calico
k3s kubectl apply --server-side -f "$work/operator-crds.yaml"
k3s kubectl apply -f "$work/tigera-operator.yaml"
k3s kubectl wait --for=condition=Established --timeout=120s crd/installations.operator.tigera.io crd/imagesets.operator.tigera.io
cat >"$work/calico.yaml" <<'YAML'
apiVersion: operator.tigera.io/v1
kind: ImageSet
metadata:
  name: calico-v3.33.1
spec:
  images:
    - image: calico/calico
      digest: sha256:fc7c26a079896ada2bea3b0bd7732430e0b095a9af726ed2150fe0894d748d4b
    - image: calico/node
      digest: sha256:1820b229f4aa6192bd2fc73930fcebd724387e6b8ff944c45061e81529bbd337
    - image: calico/third-party-cni-plugins
      digest: sha256:3e1f07559df83c36cc3ff6db7d288e8893893ea9517434d5d9cf1e326737b6f3
---
apiVersion: operator.tigera.io/v1
kind: Installation
metadata:
  name: default
spec:
  registry: quay.io/
  calicoNetwork:
    ipPools:
      - cidr: 10.42.0.0/16
        encapsulation: VXLAN
        natOutgoing: Enabled
        nodeSelector: all()
YAML
k3s kubectl apply -f "$work/calico.yaml"
k3s kubectl wait --for=condition=Ready node --all --timeout=600s
ok

start arc
az login --identity --allow-no-subscriptions
az account set --subscription "$SITE_SUBSCRIPTION_ID"
if ! az connectedk8s show --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" >/dev/null; then
  arc_args=()
  if [ "$SITE_IDENTITY_MODE" = workload-identity ]; then
    arc_args+=(--enable-oidc-issuer)
  fi
  az connectedk8s connect --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" \
    --location "$SITE_LOCATION" --kube-config "$KUBECONFIG" --disable-auto-upgrade \
    --tags project=agents-on-the-critical-path layer=site "run=$SITE_RUN" "${arc_args[@]}"
fi
deadline=$((SECONDS + 600))
until [ "$(az connectedk8s show --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" \
  --query connectivityStatus -o tsv)" = Connected ]; do
  (( SECONDS < deadline ))
  sleep 10
done
ok

if [ "$SITE_IDENTITY_MODE" = workload-identity ]; then
  start issuer
  az connectedk8s show --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" \
    --query oidcIssuerProfile.issuerUrl -o tsv >"$work/issuer"
  python3 - "$work/issuer" "${root}/etc/rancher/k3s/config.yaml" <<'PY'
import json
import re
import sys
from urllib.parse import urlsplit
with open(sys.argv[1], encoding="utf-8") as source:
    issuer = source.read().strip()
parsed = urlsplit(issuer)
if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
    raise ValueError("invalid issuer")
if not re.fullmatch(r"https://[A-Za-z0-9._~/-]+", issuer):
    raise ValueError("invalid issuer")
with open(sys.argv[2], encoding="utf-8") as source:
    config = source.read()
config = config.split("\nkube-apiserver-arg:\n", 1)[0].rstrip()
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write(config + "\nkube-apiserver-arg:\n")
    target.write("  - " + json.dumps("service-account-issuer=" + issuer) + "\n")
    target.write('  - "service-account-max-token-expiration=24h"\n')
PY
  systemctl restart k3s.service
  k3s kubectl wait --for=condition=Ready node --all --timeout=600s
  ok
fi

start secrets
if [ "$SITE_IDENTITY_MODE" = certificate ]; then
  vault_secret "$SITE_EXCHANGE_CERTIFICATE_SECRET" "$work/certificate.pem"
fi
bash "$boot_dir/site-secrets.sh" "$work"
ok

start resolve
for item in servicebus registry; do
  if [ "$item" = servicebus ]; then host="$SITE_EXCHANGE_NAMESPACE"; else host="${SITE_REGISTRY%%:*}"; fi
  getent ahostsv4 "$host" >"$work/addresses"
  result="$(python3 - "$SITE_PRIVATE_ENDPOINT_PREFIX" "$work/addresses" <<'PY'
import ipaddress
import sys
network = ipaddress.IPv4Network(sys.argv[1])
with open(sys.argv[2], encoding="utf-8") as source:
    addresses = {ipaddress.IPv4Address(line.split()[0]) for line in source if line.strip()}
if not addresses:
    raise ValueError("no addresses")
print("private" if all(address in network for address in addresses) else "public")
PY
)"
  printf 'first-boot: resolve-%s %s\n' "$item" "$result" >&3
done
ok
step="done"
printf 'first-boot: done\n' >&3
