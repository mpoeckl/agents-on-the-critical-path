#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

readonly FIRST_BOOT_WAIT_SECONDS=600
readonly FIRST_BOOT_CRD_WAIT_SECONDS=120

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

if [ -n "$SITE_EGRESS_PROXY" ]; then
  export HTTP_PROXY="$SITE_EGRESS_PROXY" HTTPS_PROXY="$SITE_EGRESS_PROXY" NO_PROXY="$SITE_EGRESS_NO_PROXY"
  export http_proxy="$HTTP_PROXY" https_proxy="$HTTPS_PROXY" no_proxy="$NO_PROXY"
  install -d -m 755 "${root}/etc/apt/apt.conf.d"
  printf 'Acquire::http::Proxy "%s";\nAcquire::https::Proxy "%s";\n' \
    "$HTTP_PROXY" "$HTTPS_PROXY" >"${root}/etc/apt/apt.conf.d/90critical-path-proxy"
fi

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
Before=k3s.service k3s-agent.service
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
download 'https://github.com/k3s-io/k3s/releases/download/v1.37.2%2Bk3s1/k3s' \
  265b3ee6a3198ef14033c63ef46cbb32370d83795199fb6d1b01f21575eddbda \
  "$work/k3s"
download 'https://github.com/k3s-io/k3s/releases/download/v1.37.2%2Bk3s1/k3s-airgap-images-amd64.tar.zst' \
  35a5af1e69b57b8b627a4f6b1c29ea104209b661067b8c97fd40dc3f860bfcd2 \
  "$work/k3s-images.tar.zst"
install -d -m 755 "${root}/usr/local/bin" "${root}/var/lib/rancher/k3s/agent/images"
install -m 755 "$work/k3s" "${root}/usr/local/bin/k3s"
install -m 644 "$work/k3s-images.tar.zst" "${root}/var/lib/rancher/k3s/agent/images/k3s-airgap-images-amd64.tar.zst"
# BEGIN SERVER TOOLS
if [ "$SITE_NODE_ROLE" = server ]; then
download 'https://azcliprod.blob.core.windows.net/cli-extensions/connectedk8s-1.11.6-py2.py3-none-any.whl' \
  5080400ba06dff8c4fde2003e2ee5cc15f72ffa619864fc8a6a8cb964458421d \
  "$work/connectedk8s-1.11.6-py2.py3-none-any.whl"
az extension add --source "$work/connectedk8s-1.11.6-py2.py3-none-any.whl" --yes
download 'https://get.helm.sh/helm-v3.22.1-linux-amd64.tar.gz' \
  896cf63684a42a723d61c980369d6e588330927deb13676ca0d85006dd6da0ea \
  "$work/helm.tar.gz"
tar -xzf "$work/helm.tar.gz" -C "$work" linux-amd64/helm
install -m 755 "$work/linux-amd64/helm" "${root}/usr/local/bin/helm"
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
fi
# END SERVER TOOLS
ok

vault_secret() {
  local name="$1" output="$2"
  curl --fail --silent --show-error --connect-timeout 10 --max-time 30 --noproxy '*' -H Metadata:true \
    'http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net' \
    -o "$work/identity.json" || return 1
  python3 - "$work/identity.json" "$work/curl.conf" <<'PY' || return 1
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    token = json.load(source)["access_token"]
with open(sys.argv[2], "w", encoding="utf-8") as target:
    target.write("header = " + json.dumps("Authorization: Bearer " + token) + "\n")
PY
  curl --fail --silent --show-error --connect-timeout 10 --max-time 30 --config "$work/curl.conf" \
    "https://${SITE_KEY_VAULT_NAME}.vault.azure.net/secrets/${name}?api-version=7.4" \
    -o "$work/vault.json" || return 1
  python3 - "$work/vault.json" "$output" <<'PY' || return 1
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

start node-config
[[ "$SITE_JOIN_SECRET" =~ ^site-r[0-9a-f]{6}-join$ ]]
[ "$SITE_JOIN_SECRET" = "site-${SITE_RUN}-join" ]
deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
until vault_secret "$SITE_JOIN_SECRET" "$work/join-token"; do
  (( SECONDS < deadline ))
  sleep 5
done
python3 - "${root}/etc/rancher/k3s/config.yaml" "$work/join-token" \
  "$SITE_NODE_ROLE" "$SITE_SERVER_ADDRESS" "$SITE_NODE_COUNT" \
  "$SITE_NODE_POOL_LABELS" "$SITE_NODE_POOL_TAINTS" "$SITE_JOIN_SECRET" \
  "$SITE_NODE_LABELS" "$SITE_NODE_SUBNET_PREFIX" <<'PY'
import ipaddress
import json
from pathlib import Path
import re
import sys

config, token_file, role, address, count, label_text, taint_text, secret, default_labels, subnet = sys.argv[1:]
if role not in ("server", "agent") or not re.fullmatch(r"[1-9][0-9]*", count):
    raise ValueError("invalid node settings")
network = ipaddress.IPv4Network(subnet)
node_address = ipaddress.IPv4Address(address)
if node_address not in network or node_address in (network.network_address, network.broadcast_address):
    raise ValueError("invalid server address")
if not re.fullmatch(r"site-r[0-9a-f]{6}-join", secret):
    raise ValueError("invalid secret name")
labels = label_text.split(",") if label_text else []
if not labels and role == "server":
    labels = default_labels.split(",")
taints = taint_text.split(",") if taint_text else []
def qualified_name(value):
    parts = value.split("/")
    if len(parts) > 2:
        return False
    name = parts[-1]
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?", name):
        return False
    if len(parts) == 2:
        prefix = parts[0]
        if len(prefix) > 253 or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in prefix.split(".")
        ):
            return False
    return True

def label_value(value):
    return not value or bool(re.fullmatch(
        r"[A-Za-z0-9](?:[A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?", value
    ))

for label in labels:
    key, separator, value = label.partition("=")
    if not separator or not qualified_name(key) or not label_value(value):
        raise ValueError("invalid node label")
for taint in taints:
    expression, separator, effect = taint.partition(":")
    key, equal, value = expression.partition("=")
    if (not separator or effect not in ("NoSchedule", "PreferNoSchedule", "NoExecute")
            or not qualified_name(key) or not label_value(value) or (not equal and value)):
        raise ValueError("invalid node setting")
lines = []
if role == "server":
    lines.extend((
        "flannel-backend: none",
        "disable-network-policy: true",
        "disable: [traefik]",
        "cluster-cidr: 10.42.0.0/16",
        "service-cidr: 10.43.0.0/16",
        "secrets-encryption: true",
        'write-kubeconfig-mode: "0600"',
    ))
else:
    lines.append("server: " + json.dumps(f"https://{address}:6443"))
token = Path(token_file).read_text(encoding="utf-8")
if not token or any(ord(char) < 32 or ord(char) == 127 for char in token):
    raise ValueError("invalid join token")
lines.append("token: " + json.dumps(token))
for key, values in (("node-label", labels), ("node-taint", taints)):
    if values:
        lines.append(key + ":")
        lines.extend("  - " + json.dumps(value) for value in values)
Path(config).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY
chmod 600 "${root}/etc/rancher/k3s/config.yaml"
ok

start kernel-limits
# The agents of the cluster, its extensions and the workloads of a site node together hold more
# inotify instances than the distribution's default of 128 per user; Fluent Bit of the
# Container insights agent then fails with "Too many open files" and no container logs leave the
# node. The limits apply before K3s starts and after every restart of the node.
install -d -m 755 "${root}/etc/sysctl.d"
printf '%s\n' 'fs.inotify.max_user_instances = 8192' 'fs.inotify.max_user_watches = 524288' \
  >"${root}/etc/sysctl.d/90-critical-path-inotify.conf"
chmod 644 "${root}/etc/sysctl.d/90-critical-path-inotify.conf"
sysctl -p "${root}/etc/sysctl.d/90-critical-path-inotify.conf"
ok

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

if [ "$SITE_NODE_ROLE" = agent ]; then
  start wait-server
  deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
  # shellcheck disable=SC2016
  until timeout 5 bash -c 'exec 3<>"/dev/tcp/$1/6443"' _ "$SITE_SERVER_ADDRESS"; do
    (( SECONDS < deadline ))
    sleep 5
  done
  ok
fi

if [ "$SITE_NODE_ROLE" = agent ] && [[ ",${SITE_NODE_POOL_LABELS}," == *",critical-path/gpu=true,"* ]]; then
  start gpu-driver
  curl --fail --silent --show-error --location --retry 3 \
    https://nvidia.github.io/libnvidia-container/gpgkey -o "$work/nvidia.asc"
  gpg --show-keys --with-colons "$work/nvidia.asc" >"$work/nvidia-key-info"
  [ "$(awk -F: '$1 == "pub" { count++ } END { print count+0 }' "$work/nvidia-key-info")" -eq 1 ]
  primary_fingerprint="$(awk -F: '$1 == "pub" { primary=1; next } primary && $1 == "fpr" { print $10; exit }' "$work/nvidia-key-info")"
  [ "$primary_fingerprint" = C95B321B61E88C1809C4F759DDCAE044F796ECB0 ]
  install -d -m 755 "${root}/usr/share/keyrings" "${root}/etc/apt/sources.list.d"
  gpg --dearmor <"$work/nvidia.asc" >"${root}/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg"
  chmod 644 "${root}/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg"
  architecture="$(dpkg --print-architecture)"
  [ "$architecture" = amd64 ]
  printf '%s\n' "deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://nvidia.github.io/libnvidia-container/stable/deb/${architecture} /" \
    >"${root}/etc/apt/sources.list.d/nvidia-container-toolkit.list"
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    "linux-modules-nvidia-580-server-$(uname -r)" \
    'nvidia-utils-580-server=580.173.02-0ubuntu0.24.04.1' \
    'nvidia-compute-utils-580-server=580.173.02-0ubuntu0.24.04.1' \
    'libnvidia-compute-580-server=580.173.02-0ubuntu0.24.04.1' \
    'nvidia-container-toolkit=1.20.2-1' \
    'nvidia-container-toolkit-base=1.20.2-1' \
    'libnvidia-container-tools=1.20.2-1' \
    'libnvidia-container1=1.20.2-1'
  modprobe nvidia
  [ "$(modinfo -F version nvidia)" = 580.173.02 ]
  nvidia-smi -L >"$work/gpus"
  gpu_count="$(grep -c '^GPU [0-9][0-9]*:' "$work/gpus")"
  [ "$gpu_count" -gt 0 ]
  printf 'first-boot: gpu-driver gpus=%s\n' "$gpu_count" >&3
  ok
fi

start k3s
if [ "$SITE_NODE_ROLE" = server ]; then
  service=k3s
else
  service=k3s-agent
fi
proxy_environment=""
if [ -n "$SITE_EGRESS_PROXY" ]; then
  printf 'HTTP_PROXY=%s\nHTTPS_PROXY=%s\nNO_PROXY=%s\n' \
    "$HTTP_PROXY" "$HTTPS_PROXY" "$NO_PROXY" >"${root}/etc/systemd/system/${service}.service.env"
  proxy_environment="EnvironmentFile=/etc/systemd/system/${service}.service.env"
fi
cat >"${root}/etc/systemd/system/${service}.service" <<UNIT
[Unit]
Description=K3s Kubernetes ${SITE_NODE_ROLE}
Requires=critical-path-metadata-block.service
After=network-online.target critical-path-metadata-block.service
Wants=network-online.target
[Service]
Type=notify
${proxy_environment}
ExecStart=/usr/local/bin/k3s ${SITE_NODE_ROLE}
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
systemctl enable "${service}.service"
systemctl start --no-block "${service}.service"
deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
until systemctl is-active --quiet "${service}.service"; do
  (( SECONDS < deadline ))
  sleep 5
done
ok

if [ "$SITE_NODE_ROLE" = agent ]; then
  step="done"
  printf 'first-boot: done\n' >&3
  exit 0
fi

# BEGIN SERVER ONLY
wait_nodes() {
  local deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
  until k3s kubectl get nodes -o json --request-timeout=10s >"$work/nodes.json" &&
    python3 - "$work/nodes.json" "$SITE_NODE_COUNT" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as source:
    nodes = json.load(source)["items"]
if len(nodes) < int(sys.argv[2]) or any(
    not any(c.get("type") == "Ready" and c.get("status") == "True"
            for c in node.get("status", {}).get("conditions", []))
    for node in nodes
):
    raise SystemExit(1)
PY
  do
    (( SECONDS < deadline ))
    sleep 5
  done
}

start calico
deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
until k3s kubectl get --raw=/readyz --request-timeout=10s; do
  (( SECONDS < deadline ))
  sleep 5
done
k3s kubectl apply --server-side -f "$work/operator-crds.yaml"
k3s kubectl apply -f "$work/tigera-operator.yaml"
k3s kubectl wait --for=condition=Established \
  --timeout="${FIRST_BOOT_CRD_WAIT_SECONDS}s" \
  crd/installations.operator.tigera.io crd/imagesets.operator.tigera.io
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
wait_nodes
ok

start arc
az login --identity --allow-no-subscriptions
az account set --subscription "$SITE_SUBSCRIPTION_ID"
arc_transient() {
  local error
  error="$(<"$work/arc-error")"
  grep -Eiq 'AuthorizationFailed|Forbidden|Invalid(Input|Template|ResourceType)|BadRequest|QuotaExceeded|NotFound' <<<"$error" && return 1
  grep -Eiq 'HCRP409' <<<"$error" && return 0
  if grep -Eiq 'Conflict|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+409([^0-9]|$)' <<<"$error"; then
    grep -Eiq 'OperationInProgress|(^|:[[:space:]]*|another[[:space:]]+|an?[[:space:]]+|the[[:space:]]+)operation([[:space:]]+(on|for)[[:space:]]+(this|the|same)[[:space:]]+resource)?[[:space:]]+(is[[:space:]]+)?((already|currently)[[:space:]]+)?in[[:space:]]+progress' <<<"$error"
    return
  fi
  grep -Eiq 'TooManyRequests|Throttl(ed|ing)|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+429([^0-9]|$)|InternalServerError|ServiceUnavailable|BadGateway|GatewayTimeout|(HTTP|status([[:space:]]+code)?|error|response)[[:space:]:=]+5[0-9]{2}([^0-9]|$)|OperationInProgress|connection (reset|aborted)|ConnectionResetError|remote end closed connection' <<<"$error"
}

arc_retry() {
  local attempt
  for attempt in 1 2 3 4; do
    if "$@" 2>"$work/arc-error"; then return 0; fi
    if (( attempt == 4 )) || ! arc_transient; then return 1; fi
    printf 'first-boot: arc retry %s\n' "$attempt" >&3
    sleep "$((30 * 2 ** (attempt - 1)))"
  done
}

arc_show() {
  az connectedk8s show --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" \
    --query connectivityStatus -o tsv
}

arc_reconcile() {
  local connectivity
  if connectivity="$(arc_retry arc_show)"; then
    case "$connectivity" in
      Connected) return 0 ;;
      Disconnected)
        if ! arc_retry az connectedk8s delete --name "$SITE_CLUSTER_NAME" \
          --resource-group "$SITE_RESOURCE_GROUP" --yes; then
          grep -Eiq 'ResourceNotFound' "$work/arc-error" || return 1
        fi
        return 2
        ;;
      *) return 1 ;;
    esac
  fi
  grep -Eiq 'ResourceNotFound' "$work/arc-error" && return 2
  return 1
}

arc_status=0
arc_reconcile || arc_status=$?
if (( arc_status == 2 )); then
  arc_args=()
  if [ "$SITE_IDENTITY_MODE" = workload-identity ]; then
    arc_args+=(--enable-oidc-issuer)
  fi
  if [ -n "$SITE_EGRESS_PROXY" ]; then
    arc_args+=(--proxy-https "$SITE_EGRESS_PROXY" --proxy-http "$SITE_EGRESS_PROXY" --proxy-skip-range "$SITE_EGRESS_NO_PROXY")
  fi
  for attempt in 1 2 3 4; do
    if az connectedk8s connect --name "$SITE_CLUSTER_NAME" --resource-group "$SITE_RESOURCE_GROUP" \
      --location "$SITE_LOCATION" --kube-config "$KUBECONFIG" --disable-auto-upgrade \
      --tags project=agents-on-the-critical-path layer=site "run=$SITE_RUN" "${arc_args[@]}" \
      2>"$work/arc-error"; then
      break
    fi
    if ! arc_transient; then false; fi
    if (( attempt < 4 )); then
      printf 'first-boot: arc retry %s\n' "$attempt" >&3
      sleep "$((30 * 2 ** (attempt - 1)))"
    fi
    arc_status=0
    arc_reconcile || arc_status=$?
    if (( arc_status == 0 )); then break; fi
    (( arc_status == 2 ))
    (( attempt < 4 ))
  done
elif (( arc_status != 0 )); then
  false
fi
deadline=$((SECONDS + FIRST_BOOT_WAIT_SECONDS))
while :; do
  connectivity="$(arc_retry arc_show)"
  [ "$connectivity" != Connected ] || break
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
  wait_nodes
  ok
fi

start secrets
if [ "$SITE_IDENTITY_MODE" = certificate ]; then
  vault_secret "$SITE_EXCHANGE_CERTIFICATE_SECRET" "$work/certificate.pem"
fi
if [ -n "$SITE_SQL_ADMIN_SECRET" ]; then
  vault_secret "$SITE_SQL_ADMIN_SECRET" "$work/sql-admin-password"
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
# END SERVER ONLY
