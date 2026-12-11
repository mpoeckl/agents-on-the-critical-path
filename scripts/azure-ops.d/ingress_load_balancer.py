"""Check Tier B ingress load balancers through cluster connect."""

# ruff: noqa: S603, S607

import ipaddress
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

PROBE = r"""
import socket, ssl, sys
ip, port, hostname, path = sys.argv[1:]
try:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        raw = socket.create_connection((ip, int(port)), timeout=10)
    except ConnectionRefusedError:
        print("no refused")
        sys.exit(0)
    except (socket.timeout, TimeoutError):
        print("timeout timeout")
        sys.exit(0)
    with raw:
        with context.wrap_socket(raw, server_hostname=hostname) as connection:
            if path:
                connection.sendall(("GET " + path + " HTTP/1.1\r\nHost: " + hostname +
                                    "\r\nConnection: close\r\n\r\n").encode())
                line = b""
                while not line.endswith(b"\n") and len(line) < 128:
                    chunk = connection.recv(1)
                    if not chunk:
                        break
                    line += chunk
                parts = line.split()
                if len(parts) < 2 or not parts[1].isdigit():
                    print("no http-invalid")
                else:
                    code = int(parts[1])
                    print(("yes" if code == 200 else "no") + " http-" + str(code))
            else:
                print("yes tls-ok")
except (socket.timeout, TimeoutError):
    print("no tls-error")
except (OSError, ssl.SSLError):
    print("no tls-error")
"""


def command(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30, check=True).stdout


def kubectl(*args):
    return command("kubectl", "--request-timeout=10s", *args)


def ranges(root):
    template = json.loads(
        command("bicep", "build", "--stdout", str(root / "infra/tier-b/site.bicep"))
    )
    values = [
        resource["properties"]["parameters"]["loadBalancerAddresses"]["value"]
        for resource in template["resources"]
        if "loadBalancerAddresses" in resource.get("properties", {}).get("parameters", {})
    ]
    if len(values) != 1 or not values[0]:
        raise ValueError("range unavailable")
    result = []
    for value in values[0]:
        first, last = value.split("-")
        first, last = ipaddress.ip_address(first), ipaddress.ip_address(last)
        if first.version != last.version or first > last:
            raise ValueError("invalid range")
        result.append((first, last))
    return result


def job_manifest(name, image, ip, port, hostname, path):
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": "tier-a-tests"},
        "spec": {
            "backoffLimit": 0,
            "activeDeadlineSeconds": 90,
            "ttlSecondsAfterFinished": 300,
            "template": {
                "metadata": {"labels": {"critical-path/ingress-probe": "true"}},
                "spec": {
                    "restartPolicy": "Never",
                    "automountServiceAccountToken": False,
                    "enableServiceLinks": False,
                    "imagePullSecrets": [{"name": "registry-pull"}],
                    "securityContext": {
                        "runAsNonRoot": True,
                        "runAsUser": 10001,
                        "runAsGroup": 10001,
                        "fsGroup": 10001,
                        "seccompProfile": {"type": "RuntimeDefault"},
                    },
                    "containers": [
                        {
                            "name": "probe",
                            "image": image,
                            "command": ["python", "-c", PROBE, ip, str(port), hostname, path],
                            "resources": {
                                "requests": {"cpu": "100m", "memory": "256Mi"},
                                "limits": {"cpu": "1", "memory": "1Gi"},
                            },
                            "securityContext": {
                                "allowPrivilegeEscalation": False,
                                "readOnlyRootFilesystem": True,
                                "capabilities": {"drop": ["ALL"]},
                            },
                        }
                    ],
                },
            },
        },
    }


def probe(name, image, ip, port, namespace):
    hostname = (
        "decision-api.critical-path.local" if namespace == "istio-ingress" else "boundary-gateway"
    )
    path = "/readyz" if namespace == "boundary-gateway" else ""
    manifest = json.dumps(job_manifest(name, image, ip, port, hostname, path))
    try:
        subprocess.run(
            ["kubectl", "--request-timeout=10s", "create", "-f", "-"],
            input=manifest,
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        deadline = time.monotonic() + 100
        while time.monotonic() < deadline:
            job = json.loads(kubectl("-n", "tier-a-tests", "get", "job", name, "-o", "json"))
            status = job.get("status", {})
            if status.get("succeeded"):
                output = kubectl("-n", "tier-a-tests", "logs", "job/" + name).strip()
                if re.fullmatch(
                    r"(yes tls-ok|(?:yes|no) http-[1-5][0-9]{2}|"
                    r"no (?:tls-error|http-invalid|refused)|timeout timeout)",
                    output,
                ):
                    return tuple(output.split())
                return ("no", "invalid-result")
            if status.get("failed"):
                return ("no", "job-failed")
            time.sleep(2)
        return ("no", "job-timeout")
    finally:
        subprocess.run(
            [
                "kubectl",
                "--request-timeout=10s",
                "-n",
                "tier-a-tests",
                "delete",
                "job",
                name,
                "--ignore-not-found",
                "--wait=false",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )


def operator_probe(root, address, port, remaining):
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1/scripts/azure-ops.d/_tier_b_site.sh"; '
            "CP_DEADLINE=$((SECONDS + $4)); "
            'tier_b_site_run_sql_command "$CP_INGRESS_REGION" "$2" '
            '"$1/scripts/azure-ops.d/ingress_probe.ps1" "$CP_INGRESS_WORK" "" "" ingress "$3"',
            "ingress",
            str(root),
            address,
            str(port),
            str(remaining),
        ],
        capture_output=True,
        text=True,
        timeout=remaining,
        check=False,
    )
    if result.stderr:
        for line in result.stderr.splitlines():
            if re.fullmatch(
                r"Ingress run command: state=[A-Za-z0-9._-]+ code=(?:-?[0-9]+|unknown)", line
            ):
                print(line, file=sys.stderr)
    if result.returncode == 0 and result.stdout.strip() in (
        "yes tls-ok",
        "no tls-error",
        "timeout timeout",
    ):
        return result.stdout.strip().split()
    return ("no", "run-command-failed")


def main(root, run):
    deadline_budget = time.monotonic() + int(os.environ["CP_INGRESS_REMAINING"])
    address_ranges = ranges(root)
    cron = json.loads(kubectl("-n", "tier-a-tests", "get", "cronjob", "tier-a-e2e", "-o", "json"))
    image = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["image"]
    services = []
    for namespace in ("istio-ingress", "boundary-gateway"):
        listing = json.loads(kubectl("-n", namespace, "get", "services", "-o", "json"))
        for item in listing["items"]:
            if item.get("spec", {}).get("type") == "LoadBalancer":
                name = item["metadata"]["name"]
                if not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", name):
                    raise ValueError("invalid service")
                services.append((namespace, name))
    if not services or not any(namespace == "istio-ingress" for namespace, _ in services):
        raise ValueError("ingress service unavailable")
    print("Service\tAddress\tAddress-assigned\tIn-range\tAnswers\tCode", flush=True)
    deadline = min(time.monotonic() + 300, deadline_budget - 30)
    pending = set(services)
    found = {}
    while pending and time.monotonic() < deadline:
        for namespace, name in sorted(pending):
            service = json.loads(kubectl("-n", namespace, "get", "service", name, "-o", "json"))
            entries = service.get("status", {}).get("loadBalancer", {}).get("ingress", [])
            if entries and entries[0].get("ip"):
                found[(namespace, name)] = service
                pending.remove((namespace, name))
        if pending:
            time.sleep(min(5, max(0, deadline - time.monotonic())))
    success = True
    for namespace, name in services:
        service = found.get((namespace, name))
        pod_row = None
        address, assigned, inside, answers, code = "-", "no", "no", "no", "not-assigned"
        if service:
            try:
                ip = ipaddress.ip_address(service["status"]["loadBalancer"]["ingress"][0]["ip"])
                address, assigned = str(ip), "yes"
                if any(
                    ip.version == start.version and start <= ip <= end
                    for start, end in address_ranges
                ):
                    inside = "yes"
                    ports = [
                        p
                        for p in service["spec"].get("ports", [])
                        if p.get("protocol", "TCP") == "TCP"
                        and (
                            p.get("name", "").lower() in ("https", "tls")
                            or p.get("appProtocol", "").lower() in ("https", "tls")
                            or p.get("port") in (443, 8443)
                        )
                    ]
                    if len(ports) == 1 and isinstance(ports[0].get("port"), int):
                        if namespace == "istio-ingress":
                            remaining = int(deadline_budget - time.monotonic()) - 150
                            if remaining <= 0:
                                raise ValueError("deadline")
                            answers, code = operator_probe(
                                root, address, ports[0]["port"], remaining
                            )
                            pod_answers, pod_code = probe(
                                "ingress-probe-" + run, image, address, ports[0]["port"], namespace
                            )
                            refused = (pod_answers, pod_code) in (
                                ("no", "refused"),
                                ("timeout", "timeout"),
                            )
                            pod_row = (
                                f"{namespace}/{name} (pod network)\t{address}\t{assigned}\t"
                                f"{inside}\t{'no' if refused else pod_answers}\t"
                                f"{'refused' if refused else pod_code}"
                            )
                            success &= refused
                        else:
                            answers, code = probe(
                                "ingress-probe-" + run, image, address, ports[0]["port"], namespace
                            )
                    else:
                        code = "tls-port-unavailable"
                else:
                    code = "out-of-range"
            except ValueError:
                code = "invalid-address"
        print(f"{namespace}/{name}\t{address}\t{assigned}\t{inside}\t{answers}\t{code}", flush=True)
        if pod_row:
            print(pod_row, flush=True)
        success &= assigned == inside == answers == "yes"
    return 0 if success else 1


if __name__ == "__main__":

    def interrupted(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupted)
    try:
        sys.exit(main(Path(sys.argv[1]), sys.argv[2]))
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        subprocess.SubprocessError,
        KeyboardInterrupt,
    ):
        print("Ingress load balancer check unavailable.", file=sys.stderr)
        sys.exit(1)
