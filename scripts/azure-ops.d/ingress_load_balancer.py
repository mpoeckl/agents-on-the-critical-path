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
from datetime import UTC, datetime, timedelta
from pathlib import Path

COMMAND_DEADLINE = float("inf")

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
    remaining = COMMAND_DEADLINE - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(args[0], 0)
    return subprocess.run(
        args, capture_output=True, text=True, timeout=min(30, remaining), check=True
    ).stdout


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


def operator_command(
    root: Path, address: str, port: int, remaining: int, *, diagnose: bool = False
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1/scripts/azure-ops.d/_tier_b_site.sh"; '
            "CP_DEADLINE=$((SECONDS + $4)); "
            'tier_b_site_run_sql_command "$CP_INGRESS_REGION" "$2" '
            '"$1/scripts/azure-ops.d/ingress_probe.ps1" "$CP_INGRESS_WORK" "" "" ingress "$3" '
            '"$5"',
            "ingress",
            str(root),
            address,
            str(port),
            str(remaining),
            "true" if diagnose else "false",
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
    return result


def operator_probe(root, address, port, remaining):
    result = operator_command(root, address, port, remaining)
    if result.returncode == 0 and result.stdout.strip() in (
        "yes tls-ok",
        "no tls-error",
        "timeout timeout",
    ):
        return result.stdout.strip().split()
    return ("no", "run-command-failed")


def azure_resource(run: str, suffix: str) -> dict:
    """Read only the site's Arc resources for the Tier B infrastructure check, section 15.7."""
    cluster = os.environ.get("TIER_B_SITE_CLUSTER", "aks-tb" + run.removeprefix("r"))
    url = (
        "https://management.azure.com/subscriptions/"
        + os.environ["TIER_B_SITE_SUBSCRIPTION_ID"]
        + "/resourceGroups/"
        + os.environ["RG_SITE"]
        + "/providers/Microsoft.Kubernetes/connectedClusters/"
        + cluster
        + "/providers/"
        + suffix
    )
    value = json.loads(
        command("az", "rest", "--method", "get", "--url", url, "--only-show-errors", "-o", "json")
    )
    return value if isinstance(value, dict) else {}


def read_json(*args: str) -> dict:
    """Keep unavailable Kubernetes evidence content-free, section 15.7."""
    try:
        value = json.loads(kubectl(*args))
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}


def ready_endpoints(namespace: str, name: str) -> list[dict]:
    """Select ready, not terminating service endpoints for the Tier B check, section 15.7."""
    listing = read_json(
        "-n",
        namespace,
        "get",
        "endpointslices.discovery.k8s.io",
        "-l",
        "kubernetes.io/service-name=" + name,
        "-o",
        "json",
    )
    return [
        endpoint
        for item in listing.get("items", [])
        for endpoint in item.get("endpoints", [])
        if endpoint.get("conditions", {}).get("ready") is True
        and not endpoint.get("conditions", {}).get("terminating", False)
    ]


def endpoint_count(namespace: str, name: str) -> int:
    """Count ready service endpoint addresses for the Tier B check, section 15.7."""
    return sum(len(endpoint.get("addresses", [])) for endpoint in ready_endpoints(namespace, name))


def wait_ready(run: str, namespace: str, name: str, deadline: float) -> bool:
    """Wait for networking progress without exceeding the Tier B deadline, section 15.7."""
    started = last_progress = time.monotonic()
    stall = max(1, int(os.environ.get("CP_STALL_SECONDS", "1200")))
    best = {}
    while time.monotonic() < deadline:
        try:
            extension = (
                azure_resource(
                    run,
                    "Microsoft.KubernetesConfiguration/extensions/arcnetworking?api-version=2025-03-01",
                )
                .get("properties", {})
                .get("provisioningState")
                == "Succeeded"
            )
        except (ValueError, OSError, subprocess.SubprocessError):
            extension = False
        scores = {"extension": int(extension)}
        ready = extension
        workload_status = []
        for kind, role, desired_key in (
            ("daemonsets", "speaker", "desiredNumberScheduled"),
            ("deployments", "controller", "replicas"),
        ):
            workloads = [
                item
                for item in read_json("-n", "kube-system", "get", kind, "-o", "json").get(
                    "items", []
                )
                if item.get("metadata", {}).get("name", "").startswith("arcnetworking-metallb")
                and role in item["metadata"]["name"]
            ]
            ready &= bool(workloads)
            for item in workloads:
                status = item.get("status", {})
                desired = (
                    status.get(desired_key, 0)
                    if kind == "daemonsets"
                    else item.get("spec", {}).get("replicas", 1)
                )
                count = status.get("numberReady" if kind == "daemonsets" else "readyReplicas", 0)
                current = status.get("observedGeneration", 0) >= item["metadata"].get(
                    "generation", 1
                )
                scores[item["metadata"]["name"]] = count
                ready &= desired > 0 and count == desired and current
                workload_status.append(f"{role}={count}/{desired}")
        endpoints = endpoint_count(namespace, name)
        scores["endpoints"] = endpoints
        ready &= endpoints > 0
        now = time.monotonic()
        if any(value > best.get(key, -1) for key, value in scores.items()):
            last_progress = now
            best.update({key: max(value, best.get(key, -1)) for key, value in scores.items()})
        print(
            f"Ingress readiness: elapsed={int(now - started)}s "
            f"code={'ready' if ready else 'waiting'} "
            f"extension={'ready' if extension else 'waiting'} "
            f"{' '.join(workload_status)} endpoints={endpoints} "
            f"last-progress={int(now - last_progress)}s",
            flush=True,
        )
        if ready:
            return True
        if now - last_progress >= stall:
            print("Ingress readiness: code=stalled", flush=True)
            return False
        time.sleep(max(0, min(20, deadline - now, stall - (now - last_progress))))
    print("Ingress readiness: code=deadline", flush=True)
    return False


def retry_operator(root: Path, address: str, port: int, deadline: float) -> tuple[str, str]:
    """Allow announcements and TLS to recover for 300 seconds, section 15.7."""
    started = time.monotonic()
    stop = min(started + 300, deadline)
    attempt = 0
    outcome = ("no", "probe-window-expired")
    while time.monotonic() < stop:
        attempt += 1
        try:
            outcome = tuple(
                operator_probe(root, address, port, max(1, int(stop - time.monotonic())))
            )
        except subprocess.TimeoutExpired:
            outcome = ("timeout", "timeout")
        if outcome not in (
            ("yes", "tls-ok"),
            ("no", "tls-error"),
            ("timeout", "timeout"),
            ("no", "run-command-failed"),
        ):
            outcome = ("no", "invalid-result")
        print(
            f"Ingress operator probe: attempt={attempt} "
            f"elapsed={int(time.monotonic() - started)}s code={outcome[1]}",
            flush=True,
        )
        if outcome == ("yes", "tls-ok"):
            break
        if stop - time.monotonic() <= 20:
            time.sleep(max(0, stop - time.monotonic()))
            break
        time.sleep(20)
    return outcome


def safe_name(value: object) -> str:
    """Allow only short resource identifiers in Tier B evidence, section 15.7."""
    text = str(value)
    if re.fullmatch(r"[a-zA-Z0-9._/-]{1,120}", text) and not re.search(
        r"(?i)token|password|connectionstring|azurecr\.io|eyJ|[a-zA-Z0-9_-]{40}", text
    ):
        return text
    return "<redacted>"


def event_message(value: object) -> str:
    """Retain known failure causes, never arbitrary event content, section 15.7."""
    text = str(value).lower()
    for pattern, summary in (
        (r"secret.*not found", "secret <redacted> not found"),
        (r"failed.*mount|mount.*fail", "volume mount failed <redacted>"),
        (r"no available|exhaust", "address pool unavailable <redacted>"),
        (r"announc|assign", "address announcement <redacted>"),
    ):
        if re.search(pattern, text):
            return summary
    return "<redacted>"


def print_events(namespace: str, name: str, *, prefix: bool = False) -> None:
    """Report recent selected events without untrusted message content, section 15.7."""
    cutoff = datetime.now(UTC) - timedelta(minutes=30)
    for item in read_json("-n", namespace, "get", "events", "-o", "json").get("items", []):
        obj = item.get("involvedObject", {}).get("name", "")
        if not (obj.startswith(name) if prefix else obj == name):
            continue
        if prefix and item.get("type") != "Warning":
            continue
        stamp = (
            item.get("series", {}).get("lastObservedTime")
            or item.get("lastTimestamp")
            or item.get("eventTime")
            or item.get("metadata", {}).get("creationTimestamp", "")
        )
        try:
            if datetime.fromisoformat(stamp.replace("Z", "+00:00")) < cutoff:
                continue
        except (ValueError, TypeError):
            continue
        count = int(item.get("series", {}).get("count", item.get("count", 1)))
        print(
            f"Event {safe_name(obj)}: reason={safe_name(item.get('reason', 'unknown'))} "
            f"count={count} message={event_message(item.get('message', ''))}",
            flush=True,
        )


def address_evidence(values: list, address: str) -> tuple[str, bool]:
    """Report validated pool ranges and service membership, section 15.7."""
    ranges = []
    inside = False
    for value in values:
        try:
            if "-" in value:
                first, last = map(ipaddress.ip_address, value.split("-"))
                if first.version != last.version or first > last:
                    continue
                inside |= first.version == ipaddress.ip_address(address).version and (
                    first <= ipaddress.ip_address(address) <= last
                )
                ranges.append(f"{first}-{last}")
            else:
                network = ipaddress.ip_network(value)
                inside |= ipaddress.ip_address(address) in network
                ranges.append(str(network))
        except (ValueError, TypeError):
            continue
    return ",".join(ranges) or "unavailable", inside


def diagnose(
    root: Path, run: str, namespace: str, name: str, address: str, port: int, deadline: float
) -> None:
    """Print allowlisted network evidence before the step table, section 15.7."""
    global COMMAND_DEADLINE
    previous_deadline = COMMAND_DEADLINE
    COMMAND_DEADLINE = deadline
    print("Ingress load balancer diagnosis:", flush=True)
    try:
        pods = read_json("-n", "kube-system", "get", "pods", "-o", "json")
        for item in pods.get("items", []):
            pod_name = item.get("metadata", {}).get("name", "")
            if not pod_name.startswith("arcnetworking-metallb"):
                continue
            status = item.get("status", {})
            containers = status.get("containerStatuses", [])
            reasons = [
                safe_name(state["reason"])
                for container in containers
                for state in container.get("state", {}).values()
                if state.get("reason")
            ]
            print(
                f"Pod {safe_name(pod_name)}: "
                f"ready={sum(c.get('ready') is True for c in containers)}/{len(containers)} "
                f"status={safe_name(status.get('phase', 'unknown'))} "
                f"restarts={sum(int(c.get('restartCount', 0)) for c in containers)} "
                f"reasons={','.join(reasons) or 'none'}",
                flush=True,
            )
        print_events("kube-system", "arcnetworking-metallb", prefix=True)
        for kind in ("ipaddresspools", "l2advertisements", "bgpadvertisements"):
            listing = read_json("-n", "kube-system", "get", kind + ".metallb.io", "-o", "json")
            if not listing.get("items"):
                print(f"{kind}: unavailable", flush=True)
            for item in listing.get("items", []):
                spec = item.get("spec", {})
                addresses, inside = address_evidence(spec.get("addresses", []), address)
                print(
                    f"{kind} {safe_name(item.get('metadata', {}).get('name', 'unknown'))}: "
                    f"addresses={addresses} service-in-pool={'yes' if inside else 'no'} "
                    f"pools={','.join(safe_name(p) for p in spec.get('ipAddressPools', []))}",
                    flush=True,
                )
        print_events(namespace, name)
        endpoints = ready_endpoints(namespace, name)
        service = read_json("-n", namespace, "get", "service", name, "-o", "json").get("spec", {})
        print(
            f"Service {safe_name(name)}: "
            f"ready-endpoints={sum(len(e.get('addresses', [])) for e in endpoints)} "
            "externalTrafficPolicy="
            f"{safe_name(service.get('externalTrafficPolicy', 'unavailable'))} "
            "internalTrafficPolicy="
            f"{safe_name(service.get('internalTrafficPolicy', 'unavailable'))}",
            flush=True,
        )
        for endpoint in endpoints:
            print(
                f"ready-endpoint-node={safe_name(endpoint.get('nodeName') or 'unavailable')}",
                flush=True,
            )
        announcing_nodes = {
            status["node"]
            for item in read_json(
                "-n", "kube-system", "get", "servicel2statuses.metallb.io", "-o", "json"
            ).get("items", [])
            if (status := item.get("status", {})).get("serviceName") == name
            and status.get("serviceNamespace") == namespace
            and status.get("node")
        }
        print(
            "announcing-node="
            + (",".join(safe_name(node) for node in sorted(announcing_nodes)) or "unavailable"),
            flush=True,
        )
        endpoint_nodes = {endpoint.get("nodeName") for endpoint in endpoints}
        hosts_endpoint = "unknown"
        if announcing_nodes and endpoint_nodes and all(endpoint_nodes):
            hosts_endpoint = "yes" if announcing_nodes <= endpoint_nodes else "no"
        print(f"announcing-node-hosts-endpoint={hosts_endpoint}", flush=True)
        try:
            lb = azure_resource(
                run, "Microsoft.KubernetesRuntime/loadBalancers/site?api-version=2024-03-01"
            )
            properties = lb.get("properties", {})
            addresses, _ = address_evidence(properties.get("addresses", []), address)
            print(
                f"Azure load balancer {safe_name(lb.get('name', 'site'))}: "
                f"state={safe_name(properties.get('provisioningState', 'unknown'))} "
                f"advertise-mode={safe_name(properties.get('advertiseMode', 'unknown'))} "
                f"addresses={addresses}",
                flush=True,
            )
        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
            print("Azure load balancer: unavailable", flush=True)
        remaining = int(deadline - time.monotonic())
        if remaining > 0:
            result = operator_command(root, address, port, remaining, diagnose=True)
            # The shell helper validates this schema too; never print raw Run Command output.
            if result.returncode == 0:
                data = json.loads(result.stdout)
                if not isinstance(data, dict):
                    raise ValueError("invalid diagnosis")
                for field in (
                    "ipv4",
                    "prefix",
                    "routeSource",
                    "routePrefix",
                    "nextHop",
                    "neighbour",
                ):
                    value = str(data.get(field, "unavailable"))
                    valid = value == "unavailable"
                    if field == "neighbour":
                        valid |= value in (
                            "Unreachable",
                            "Incomplete",
                            "Probe",
                            "Delay",
                            "Stale",
                            "Reachable",
                            "Permanent",
                        )
                    else:
                        try:
                            if field == "prefix":
                                valid |= 0 <= int(value) <= 32
                            else:
                                valid |= ipaddress.ip_interface(value).version == 4
                        except ValueError:
                            pass
                    print(f"SQL VM {field}={value if valid else '<redacted>'}", flush=True)
            else:
                print("SQL VM network diagnosis: unavailable", flush=True)
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
        print("Ingress diagnosis: unavailable", flush=True)
    finally:
        COMMAND_DEADLINE = previous_deadline


def main(root, run):
    global COMMAND_DEADLINE
    deadline_budget = time.monotonic() + int(os.environ["CP_INGRESS_REMAINING"])
    COMMAND_DEADLINE = deadline_budget - 30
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
                            # Leave time for the pod probe, diagnosis and outer cleanup.
                            operator_deadline = deadline_budget - 240
                            COMMAND_DEADLINE = operator_deadline
                            networking_ready = wait_ready(run, namespace, name, operator_deadline)
                            COMMAND_DEADLINE = deadline_budget - 30
                            if networking_ready:
                                answers, code = retry_operator(
                                    root, address, ports[0]["port"], operator_deadline
                                )
                            else:
                                answers, code = "no", "networking-not-ready"
                            if (answers, code) != ("yes", "tls-ok"):
                                diagnose(
                                    root,
                                    run,
                                    namespace,
                                    name,
                                    address,
                                    ports[0]["port"],
                                    min(time.monotonic() + 90, deadline_budget - 150),
                                )
                            pod_answers, pod_code = probe(
                                "ingress-probe-" + run, image, address, ports[0]["port"], namespace
                            )
                            refused = (pod_answers, pod_code) in (
                                ("no", "refused"),
                                ("timeout", "timeout"),
                            )
                            traffic_policy = safe_name(
                                service["spec"].get("externalTrafficPolicy", "unavailable")
                            )
                            pod_row = (
                                f"{namespace}/{name} (pod network, informational; "
                                f"externalTrafficPolicy={traffic_policy})\t{address}\t{assigned}\t"
                                f"{inside}\t{'no' if refused else pod_answers}\t"
                                f"{'refused' if refused else pod_code}"
                            )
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
