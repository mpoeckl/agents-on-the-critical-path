#!/usr/bin/env bash
# Read-only first-boot evidence for a cloud site without an Arc connection. Only fixed
# labels, allowlisted states and counts leave the node, never settings or log content.
set -u
python3 - <<'PY'
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys


def run(arguments, timeout=10, environment=None):
    try:
        return subprocess.run(arguments, capture_output=True, text=True, timeout=timeout,
                              env=environment)
    except subprocess.SubprocessError:
        return None
    except OSError:
        return subprocess.CompletedProcess(arguments, 127, "", "")


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def document(arguments):
    result = run(arguments)
    try:
        value = json.loads(result.stdout) if result else {}
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def line(check, state):
    print(f"boot\t{check}\t{state}", flush=True)


settings = {}
for entry in read("/opt/critical-path/settings").splitlines():
    match = re.fullmatch(
        r"(SITE_REGISTRY|SITE_LOCATION|SITE_NODE_ROLE|SITE_EGRESS_PROXY|SITE_EGRESS_NO_PROXY)=(.*)",
        entry
    )
    if match:
        try:
            values = shlex.split(match[2], comments=True)
            if len(values) == 1:
                settings[match[1]] = values[0]
        except ValueError:
            pass

probe_environment = dict(os.environ)
proxy = settings.get("SITE_EGRESS_PROXY", "")
if re.fullmatch(r"http://[a-zA-Z0-9.-]+:[0-9]{1,5}", proxy):
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        probe_environment[key] = proxy
    for key in ("NO_PROXY", "no_proxy"):
        probe_environment[key] = settings.get("SITE_EGRESS_NO_PROXY", "")

cloud = document(["cloud-init", "status", "--format", "json"])
status = cloud.get("status")
line("cloud-init", status if status in {
    "not started", "running", "done", "disabled", "error", "degraded"
} else "unknown")

stages = {
    "initialise", "metadata-block", "tools", "node-config", "kernel-limits",
    "registry-credential", "wait-server", "gpu-driver", "k3s", "calico",
    "arc", "issuer", "secrets", "resolve"
}
boot = read("/var/log/cloud-init-output.log").splitlines()
failed = next((match[1] for entry in boot
               if (match := re.fullmatch(r"first-boot: ([a-z-]+) failed", entry))
               and match[1] in stages), None)
done = "first-boot: done" in boot
line("first-failed-stage", failed or ("none" if done else "unknown"))

installed = shutil.which("k3s") is not None
line("k3s-installed", "yes" if installed else "no")
service = "k3s-agent" if settings.get("SITE_NODE_ROLE") == "agent" else "k3s"
result = run(["systemctl", "is-active", service])
state = result.stdout.strip() if result else ""
line("k3s-service", state if state in {
    "active", "inactive", "failed", "activating", "deactivating", "reloading"
} else "unknown")

kubectl = ["k3s", "kubectl", "--request-timeout=10s"]
hostname = run(["hostname"])
name = hostname.stdout.strip() if hostname and hostname.returncode == 0 else ""
node_kubectl = kubectl + ([
    "--kubeconfig", "/var/lib/rancher/k3s/agent/kubelet.kubeconfig"
] if service == "k3s-agent" else [])
node = document([*node_kubectl, "get", "node", name, "-o", "json"]) if installed and name else {}
ready = "unknown"
if node.get("metadata", {}).get("name") == name:
    for condition in node.get("status", {}).get("conditions", []):
        if condition.get("type") == "Ready" and condition.get("status") in {
            "True", "False", "Unknown"
        }:
            ready = condition["status"]
line("node-ready", ready)

namespaces = document([*kubectl, "get", "namespaces", "-o", "json"]) if installed else {}
known = isinstance(namespaces.get("items"), list)
exists = any(item.get("metadata", {}).get("name") == "azure-arc"
             for item in namespaces.get("items", []))
line("arc-namespace", ("yes" if exists else "no") if known else "unknown")
deployments = document([*kubectl, "get", "deployments", "-n", "azure-arc", "-o", "json"]) if exists else {}
items = deployments.get("items")
if isinstance(items, list):
    counts = []
    for deployment in items:
        desired = deployment.get("spec", {}).get("replicas", 1)
        available = deployment.get("status", {}).get("readyReplicas", 0)
        if type(desired) is not int or type(available) is not int or min(desired, available) < 0:
            counts = None
            break
        counts.append(desired > 0 and available >= desired)
    line("arc-deployments-ready", f"{sum(counts)}/{len(items)}" if counts is not None else "unknown")
else:
    line("arc-deployments-ready", "unknown")

registry = settings.get("SITE_REGISTRY", "").split(":")[0]
if not re.fullmatch(r"[a-z0-9-]+\.azurecr\.io", registry):
    registry = ""
location = settings.get("SITE_LOCATION", "")
if not re.fullmatch(r"[a-z0-9]+", location):
    location = ""
endpoints = [
    ("registry", registry),
    ("arc-resource-manager", "management.azure.com"),
    ("arc-dataplane", f"{location}.dp.kubernetesconfiguration.azure.com" if location else ""),
    ("arc-login", f"{location}.login.microsoft.com" if location else ""),
    ("arc-identity", "gbl.his.arc.azure.com"),
    ("arc-notification", "guestnotificationservice.azure.com"),
    ("entra-login", "login.microsoftonline.com"),
    ("entra-legacy", "login.windows.net"),
    ("entra-sts", "sts.windows.net"),
    ("arc-images", "mcr.microsoft.com"),
]
for label, host in endpoints:
    dns = "none"
    if host:
        # A child process bounds getaddrinfo as well as the HTTPS request.
        result = run([sys.executable, "-c",
                      "import json,socket,sys; print(json.dumps(sorted({"
                      "x[4][0] for x in socket.getaddrinfo(sys.argv[1],443)})))", host])
        try:
            addresses = [ipaddress.ip_address(value) for value in json.loads(result.stdout)] if result else []
            if addresses:
                dns = "private" if all(value.is_private for value in addresses) else "public"
        except (ValueError, TypeError):
            pass
    line(f"{label}-dns", dns)
    https = "no"
    if host:
        result = run(["curl", "--silent", "--output", "/dev/null", "--max-time", "10",
                      "--proto", "=https", f"https://{host}/"], timeout=11,
                     environment=probe_environment)
        https = "timeout" if result is None or result.returncode == 28 else (
            "yes" if result.returncode == 0 else "no"
        )
    line(f"{label}-https", https)

# Cloud-init runs only first-boot in runcmd. Its exception records the wrapper's exit
# code on failure; a completed first-boot records the fixed done line instead.
log = read("/var/log/cloud-init.log")
exit_codes = re.findall(
    r"Command: \['/var/lib/cloud/instance/scripts/runcmd'\]\nExit code: ([0-9]{1,3})\n",
    log
)
code = exit_codes[-1] if exit_codes and int(exit_codes[-1]) <= 255 else "unknown"
line("first-boot-exit", "0" if done and not failed else code)
PY
