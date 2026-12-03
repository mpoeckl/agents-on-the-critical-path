#!/usr/bin/env bash
set -euo pipefail

directory="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

python3 - "$directory" <<'PY'
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import sys
import uuid

directory = Path(sys.argv[1])
names = (
    "SITE_RUN", "SITE_CLUSTER_NAME", "SITE_RESOURCE_GROUP", "SITE_LOCATION",
    "SITE_SUBSCRIPTION_ID", "SITE_TENANT_ID", "SITE_REGISTRY",
    "SITE_REGISTRY_TOKEN", "SITE_KEY_VAULT_NAME", "SITE_REGISTRY_SECRET",
    "SITE_IDENTITY_MODE", "SITE_EXCHANGE_CERTIFICATE_SECRET", "SITE_NODE_LABELS",
    "SITE_SQL_ENDPOINT", "SITE_SQL_ADMIN_SECRET", "SITE_EXCHANGE_NAMESPACE", "SITE_PRIVATE_ENDPOINT_PREFIX",
    "SITE_GATEWAY_CLIENT_ID", "SITE_GATEWAY_TENANT_ID",
    "SITE_NODE_ROLE", "SITE_SERVER_ADDRESS", "SITE_NODE_COUNT", "SITE_NODE_SUBNET_PREFIX",
    "SITE_NODE_POOL_LABELS", "SITE_NODE_POOL_TAINTS", "SITE_JOIN_SECRET",
    "SITE_EGRESS_PROXY", "SITE_EGRESS_NO_PROXY",
)
values = {}

def invalid(name):
    print(f"first-boot: invalid {name}", file=sys.stderr)
    raise SystemExit(1)

for name in names:
    if name not in os.environ:
        invalid(name)
    values[name] = os.environ[name]

def matches(name, expression):
    if not re.fullmatch(expression, values[name], re.ASCII):
        invalid(name)

def guid(name, optional=False):
    value = values[name]
    if optional and not value:
        return
    try:
        if str(uuid.UUID(value)) != value.lower():
            invalid(name)
    except ValueError:
        invalid(name)

def hostname(name, value, port=False):
    if port and ":" in value:
        value, number = value.rsplit(":", 1)
        if not number.isascii() or not number.isdigit() or not 1 <= int(number) <= 65535:
            invalid(name)
    if len(value) > 253 or not value or any(
        not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
        for label in value.split(".")
    ):
        invalid(name)

matches("SITE_RUN", r"r[0-9a-f]{6}")
matches("SITE_CLUSTER_NAME", r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?")
matches("SITE_RESOURCE_GROUP", r"(?:[a-zA-Z0-9_().-]{0,89}[a-zA-Z0-9_()-])")
matches("SITE_LOCATION", r"[a-zA-Z0-9]{1,64}")
guid("SITE_SUBSCRIPTION_ID")
guid("SITE_TENANT_ID")
hostname("SITE_REGISTRY", values["SITE_REGISTRY"], port=True)
matches("SITE_REGISTRY_TOKEN", r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")
matches("SITE_KEY_VAULT_NAME", r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{1,22}[a-zA-Z0-9])")
if "--" in values["SITE_KEY_VAULT_NAME"]:
    invalid("SITE_KEY_VAULT_NAME")
matches("SITE_REGISTRY_SECRET", r"[a-zA-Z0-9-]{1,127}")
matches("SITE_IDENTITY_MODE", r"certificate|workload-identity")
certificate = values["SITE_IDENTITY_MODE"] == "certificate"
if values["SITE_EXCHANGE_CERTIFICATE_SECRET"] or certificate:
    matches("SITE_EXCHANGE_CERTIFICATE_SECRET", r"[a-zA-Z0-9-]{1,127}")
guid("SITE_GATEWAY_CLIENT_ID", optional=not certificate)
guid("SITE_GATEWAY_TENANT_ID", optional=not certificate)

def check_label(label, name):
    if not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?/)?"
        r"[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?="
        r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?)?",
        label,
        re.ASCII,
    ):
        invalid(name)
    key = label.split("=", 1)[0]
    if "/" in key:
        prefix = key.split("/", 1)[0]
        if len(prefix) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in prefix.split(".")
        ):
            invalid(name)

labels = values["SITE_NODE_LABELS"].split(",")
for label in labels:
    check_label(label, "SITE_NODE_LABELS")
matches("SITE_NODE_ROLE", r"server|agent")
if values["SITE_EGRESS_PROXY"]:
    matches("SITE_EGRESS_PROXY", r"http://[a-zA-Z0-9.-]+:[0-9]{1,5}")
    host, port = values["SITE_EGRESS_PROXY"][7:].rsplit(":", 1)
    hostname("SITE_EGRESS_PROXY", host)
    if not 1 <= int(port) <= 65535:
        invalid("SITE_EGRESS_PROXY")
    matches("SITE_EGRESS_NO_PROXY", r"[a-zA-Z0-9./:,-]+")
elif values["SITE_EGRESS_NO_PROXY"]:
    invalid("SITE_EGRESS_NO_PROXY")
matches("SITE_NODE_COUNT", r"[1-9][0-9]*")
matches("SITE_JOIN_SECRET", r"site-r[0-9a-f]{6}-join")
if values["SITE_JOIN_SECRET"] != f"site-{values['SITE_RUN']}-join":
    invalid("SITE_JOIN_SECRET")
try:
    subnet = ipaddress.IPv4Network(values["SITE_NODE_SUBNET_PREFIX"], strict=True)
except ValueError:
    invalid("SITE_NODE_SUBNET_PREFIX")
try:
    address = ipaddress.IPv4Address(values["SITE_SERVER_ADDRESS"])
    if address not in subnet or address in (subnet.network_address, subnet.broadcast_address):
        invalid("SITE_SERVER_ADDRESS")
except ValueError:
    invalid("SITE_SERVER_ADDRESS")
pool_labels = values["SITE_NODE_POOL_LABELS"].split(",") if values["SITE_NODE_POOL_LABELS"] else []
for label in pool_labels:
    check_label(label, "SITE_NODE_POOL_LABELS")
taints = values["SITE_NODE_POOL_TAINTS"].split(",") if values["SITE_NODE_POOL_TAINTS"] else []
for taint in taints:
    expression, separator, effect = taint.partition(":")
    key, equal, value = expression.partition("=")
    if not separator or effect not in ("NoSchedule", "PreferNoSchedule", "NoExecute"):
        invalid("SITE_NODE_POOL_TAINTS")
    check_label(key + "=" + (value if equal else ""), "SITE_NODE_POOL_TAINTS")

sql = values["SITE_SQL_ENDPOINT"].rsplit(",", 1)
if len(sql) != 2 or not sql[1].isascii() or not sql[1].isdigit() or not 1 <= int(sql[1]) <= 65535:
    invalid("SITE_SQL_ENDPOINT")
hostname("SITE_SQL_ENDPOINT", sql[0])
hostname("SITE_EXCHANGE_NAMESPACE", values["SITE_EXCHANGE_NAMESPACE"])
if values["SITE_SQL_ADMIN_SECRET"]:
    matches("SITE_SQL_ADMIN_SECRET", r"site-r[0-9a-f]{6}-sql")
matches("SITE_PRIVATE_ENDPOINT_PREFIX", r"[0-9.]+/(?:[0-9]|[12][0-9]|3[0-2])")
try:
    ipaddress.IPv4Network(values["SITE_PRIVATE_ENDPOINT_PREFIX"], strict=True)
except ValueError:
    invalid("SITE_PRIVATE_ENDPOINT_PREFIX")

node_markers = {
    "SITE_NODE_ROLE": "__K3S_ROLE__",
    "SITE_SERVER_ADDRESS": "__K3S_SERVER_ADDRESS__",
    "SITE_NODE_COUNT": "__K3S_EXPECTED_NODES__",
    "SITE_NODE_POOL_LABELS": "__K3S_NODE_LABELS__",
    "SITE_NODE_POOL_TAINTS": "__K3S_NODE_TAINTS__",
    "SITE_JOIN_SECRET": "__K3S_TOKEN_SECRET__",
    "SITE_NODE_SUBNET_PREFIX": "__K3S_NODE_SUBNET_PREFIX__",
    "SITE_EGRESS_PROXY": "__SITE_EGRESS_PROXY__",
    "SITE_EGRESS_NO_PROXY": "__SITE_EGRESS_NO_PROXY__",
}
settings = "\n".join(
    f"{name}='{values[name]}' # {node_markers[name]}"
    if name in node_markers else f"{name}={shlex.quote(values[name])}"
    for name in names
)
server_config = (
    "flannel-backend: none",
    "disable-network-policy: true",
    "disable: [traefik]",
    "cluster-cidr: 10.42.0.0/16",
    "service-cidr: 10.43.0.0/16",
    "secrets-encryption: true",
    'write-kubeconfig-mode: "0600"',
)
config_lines = list(server_config if values["SITE_NODE_ROLE"] == "server" else (
    "server: " + json.dumps(f"https://{values['SITE_SERVER_ADDRESS']}:6443"),
))
node_labels = pool_labels or (labels if values["SITE_NODE_ROLE"] == "server" else [])
for key, items in (("node-label", node_labels), ("node-taint", taints)):
    if items:
        config_lines.append(key + ":")
        config_lines.extend(f"  - {json.dumps(item)}" for item in items)
config = "\n".join(config_lines)

def indent(content):
    return "\n".join("      " + line for line in content.rstrip("\n").split("\n"))

try:
    document = (directory / "cloud-init.yaml").read_text()
    first_boot = (directory / "first-boot.sh").read_text()
    if values["SITE_NODE_ROLE"] == "agent":
        def remove_block(content, start, end):
            if content.count(start) != 1 or content.count(end) != 1:
                raise ValueError("invalid server block")
            before, after = content.split(start, 1)
            _, after = after.split(end, 1)
            return before + after

        document = remove_block(
            document, "  # BEGIN SERVER SECRET FILE\n", "  # END SERVER SECRET FILE\n"
        )
        first_boot = remove_block(first_boot, "# BEGIN SERVER ONLY\n", "# END SERVER ONLY\n")
        first_boot = remove_block(first_boot, "# BEGIN SERVER TOOLS\n", "# END SERVER TOOLS\n")
    replacements = {
        "{{FIRST_BOOT}}": first_boot,
        "{{SETTINGS}}": settings,
        "{{K3S_CONFIG}}": config,
    }
    if values["SITE_NODE_ROLE"] == "server":
        replacements["{{SITE_SECRETS}}"] = (directory / "site-secrets.sh").read_text()
    for placeholder in replacements:
        if document.count(placeholder) != 1:
            raise ValueError("invalid template")
    document = re.sub(
        r"\{\{(?:FIRST_BOOT|SITE_SECRETS|SETTINGS|K3S_CONFIG)\}\}",
        lambda match: indent(replacements[match.group()]),
        document,
    )
except (OSError, ValueError):
    print("first-boot: renderer unavailable", file=sys.stderr)
    raise SystemExit(1)
sys.stdout.write(document)
PY
