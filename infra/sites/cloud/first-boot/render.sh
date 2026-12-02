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
    "SITE_SQL_ENDPOINT", "SITE_EXCHANGE_NAMESPACE", "SITE_PRIVATE_ENDPOINT_PREFIX",
    "SITE_GATEWAY_CLIENT_ID", "SITE_GATEWAY_TENANT_ID",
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

labels = values["SITE_NODE_LABELS"].split(",")
for label in labels:
    if not re.fullmatch(
        r"(?:[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?/)?"
        r"[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?="
        r"(?:[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?)?",
        label,
        re.ASCII,
    ):
        invalid("SITE_NODE_LABELS")
    key = label.split("=", 1)[0]
    if "/" in key:
        prefix = key.split("/", 1)[0]
        if len(prefix) > 253 or any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
            for part in prefix.split(".")
        ):
            invalid("SITE_NODE_LABELS")

sql = values["SITE_SQL_ENDPOINT"].rsplit(",", 1)
if len(sql) != 2 or not sql[1].isascii() or not sql[1].isdigit() or not 1 <= int(sql[1]) <= 65535:
    invalid("SITE_SQL_ENDPOINT")
hostname("SITE_SQL_ENDPOINT", sql[0])
hostname("SITE_EXCHANGE_NAMESPACE", values["SITE_EXCHANGE_NAMESPACE"])
matches("SITE_PRIVATE_ENDPOINT_PREFIX", r"[0-9.]+/(?:[0-9]|[12][0-9]|3[0-2])")
try:
    ipaddress.IPv4Network(values["SITE_PRIVATE_ENDPOINT_PREFIX"], strict=True)
except ValueError:
    invalid("SITE_PRIVATE_ENDPOINT_PREFIX")

settings = "\n".join(f"{name}={shlex.quote(values[name])}" for name in names)
config = "\n".join((
    "flannel-backend: none",
    "disable-network-policy: true",
    "disable: [traefik]",
    "cluster-cidr: 10.42.0.0/16",
    "service-cidr: 10.43.0.0/16",
    "secrets-encryption: true",
    'write-kubeconfig-mode: "0600"',
    "node-label:",
    *(f"  - {json.dumps(label)}" for label in labels),
))

def indent(content):
    return "\n".join("      " + line for line in content.rstrip("\n").split("\n"))

try:
    document = (directory / "cloud-init.yaml").read_text()
    replacements = {
        "{{FIRST_BOOT}}": (directory / "first-boot.sh").read_text(),
        "{{SITE_SECRETS}}": (directory / "site-secrets.sh").read_text(),
        "{{SETTINGS}}": settings,
        "{{K3S_CONFIG}}": config,
    }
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
