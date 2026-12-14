"""Tests for the Tier B ingress load balancer check."""

# ruff: noqa: S603, S607

import importlib.util
import json
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/azure-ops.d/ingress_load_balancer.py"
SPEC = importlib.util.spec_from_file_location("ingress_load_balancer", SCRIPT)
assert SPEC and SPEC.loader
ingress = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ingress)


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    bicep = bin_dir / "bicep"
    bicep.write_text(
        """#!/usr/bin/env python3
import json
print(json.dumps({"resources":[{"properties":{"parameters":{
    "loadBalancerAddresses":{"value":["192.0.2.10-192.0.2.20"]}}}}]}))
""",
        encoding="utf-8",
    )
    kubectl = bin_dir / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["CALLS"]).open("a") as f:
    f.write(json.dumps(args) + "\\n")
namespace = args[args.index("-n") + 1] if "-n" in args else ""
if "cronjob" in args:
    print(json.dumps({"spec":{"jobTemplate":{"spec":{"template":{"spec":{
        "containers":[{"image":"release-image"}]}}}}}}))
elif "services" in args:
    items = [{"metadata":{"name":"gateway"},"spec":{
        "type":"LoadBalancer","externalTrafficPolicy":"Local"}}]
    print(json.dumps({"items":items if namespace == "istio-ingress" else []}))
elif "service" in args:
    ip = os.environ.get("ADDRESS", "192.0.2.12")
    print(json.dumps({"spec":{"ports":[{"name":"https","port":8443}],
                              "externalTrafficPolicy":"Local"},
                      "status":{"loadBalancer":{"ingress":[{"ip":ip}] if ip else []}}}))
elif "endpointslices.discovery.k8s.io" in args:
    print(json.dumps({"items":[{"endpoints":[{"addresses":["192.0.2.1"],
                                            "conditions":{"ready":True}}]}]}))
elif "daemonsets" in args or "deployments" in args:
    speaker = "daemonsets" in args
    print(json.dumps({"items":[{
        "metadata":{"name":"arcnetworking-metallb-" + ("speaker" if speaker else "controller"),
                    "generation":1},
        "spec":{"replicas":1},
        "status":{"desiredNumberScheduled":1,"numberReady":1,
                  "readyReplicas":1,"observedGeneration":1}}]}))
elif "create" in args:
    Path(os.environ["MANIFEST"]).write_text(sys.stdin.read())
elif "get" in args and "job" in args:
    print('{"status":{"succeeded":1}}')
elif "logs" in args:
    print(os.environ.get("PROBE_RESULT", "no refused"))
""",
        encoding="utf-8",
    )
    az = bin_dir / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
print(json.dumps({"name":"site","properties":{"provisioningState":"Succeeded",
    "advertiseMode":"ARP","addresses":["192.0.2.10-192.0.2.20"]}}))
""",
        encoding="utf-8",
    )
    for path in (bicep, kubectl, az):
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    monkeypatch.setenv("MANIFEST", str(tmp_path / "manifest"))
    monkeypatch.setenv("CP_INGRESS_REMAINING", "600")
    monkeypatch.setenv("TIER_B_SITE_SUBSCRIPTION_ID", "subscription")
    monkeypatch.setenv("RG_SITE", "rg-site")
    monkeypatch.setattr(ingress, "COMMAND_DEADLINE", float("inf"))
    clock = [0.0]
    monkeypatch.setattr(
        ingress,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0], sleep=lambda delay: clock.__setitem__(0, clock[0] + delay)
        ),
    )
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: ("yes", "tls-ok"))
    monkeypatch.setattr(
        ingress,
        "operator_command",
        lambda *_, **__: subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                {
                    "ipv4": "192.0.2.5",
                    "prefix": "24",
                    "routeSource": "192.0.2.5",
                    "routePrefix": "192.0.2.0/24",
                    "nextHop": "0.0.0.0",  # noqa: S104 - on-link route, not a bind address
                    "neighbour": "Incomplete",
                }
            ),
            "",
        ),
    )
    return tmp_path


def test_assigned_address_passes_and_job_is_deleted(
    cluster: Path, capsys: pytest.CaptureFixture
) -> None:
    assert ingress.main(ROOT, "t123456") == 0
    output = capsys.readouterr().out
    assert "istio-ingress/gateway\t192.0.2.12\tyes\tyes\tyes\ttls-ok" in output
    assert (
        "istio-ingress/gateway (pod network, informational; externalTrafficPolicy=Local)"
        "\t192.0.2.12\tyes\tyes\tno\trefused"
    ) in output
    assert "Ingress load balancer diagnosis:" not in output
    assert output.index("istio-ingress/gateway\t") < output.index("istio-ingress/gateway (pod")
    job = json.loads((cluster / "manifest").read_text())
    pod = job["spec"]["template"]["spec"]
    assert pod["containers"][0]["image"] == "release-image"
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["containers"][0]["securityContext"]["readOnlyRootFilesystem"] is True
    assert '"delete", "job", "ingress-probe-t123456"' in (cluster / "calls").read_text()


def test_no_address_fails_after_wait(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("ADDRESS", "")
    assert ingress.main(ROOT, "t123456") == 1
    assert "istio-ingress/gateway\t-\tno\tno\tno\tnot-assigned" in capsys.readouterr().out
    assert not (cluster / "manifest").exists()


@pytest.mark.parametrize(
    ("address", "result", "row", "status"),
    [
        ("192.0.2.21", "yes tls-ok", "yes\tno\tno\tout-of-range", 1),
        ("192.0.2.12", "yes tls-ok", "yes\tyes\tyes\ttls-ok", 0),
        ("192.0.2.12", "certificate secret-canary", "yes\tyes\tno\tinvalid-result", 0),
    ],
)
def test_failures_are_content_free(
    cluster: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    address: str,
    result: str,
    row: str,
    status: int,
) -> None:
    monkeypatch.setenv("ADDRESS", address)
    monkeypatch.setenv("PROBE_RESULT", result)
    assert ingress.main(ROOT, "t123456") == status
    output = capsys.readouterr().out
    assert row in output
    assert "certificate" not in output
    assert "secret-canary" not in output
    if (cluster / "manifest").exists():
        assert '"delete", "job", "ingress-probe-t123456"' in (cluster / "calls").read_text()


@pytest.mark.parametrize(
    "result", [("timeout", "timeout"), ("no", "tls-error"), ("no", "run-command-failed")]
)
def test_operator_failure_stops_check(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, result: tuple
) -> None:
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: result)
    assert ingress.main(ROOT, "t123456") == 1
    output = capsys.readouterr().out
    assert "\t".join(result) in output
    assert output.count("Ingress operator probe:") == 15
    assert "attempt=15 elapsed=280s" in output
    assert ingress.time.monotonic() == 300
    assert "Ingress load balancer diagnosis:" in output
    assert output.index("Ingress load balancer diagnosis:") < output.index(
        "istio-ingress/gateway\t"
    )
    assert "advertise-mode=ARP addresses=192.0.2.10-192.0.2.20" in output
    assert "ready-endpoints=1" in output
    assert "SQL VM neighbour=Incomplete" in output


@pytest.mark.parametrize("pod_result", ["timeout timeout", "no refused"])
@pytest.mark.parametrize(
    ("operator_result", "status"), [(("yes", "tls-ok"), 0), (("no", "tls-error"), 1)]
)
def test_pod_result_is_reported_without_changing_verdict(
    cluster: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    pod_result: str,
    operator_result: tuple[str, str],
    status: int,
) -> None:
    monkeypatch.setenv("PROBE_RESULT", pod_result)
    monkeypatch.setattr(ingress, "retry_operator", lambda *_: operator_result)
    monkeypatch.setattr(ingress, "diagnose", lambda *_: None)
    assert ingress.main(ROOT, "t123456") == status
    output = capsys.readouterr().out
    pod_answers, pod_code = pod_result.split()
    assert (
        "istio-ingress/gateway (pod network, informational; externalTrafficPolicy=Local)"
        f"\t192.0.2.12\tyes\tyes\t{pod_answers}\t{pod_code}"
    ) in output


def test_pod_network_result_does_not_override_operator_probe(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setenv("PROBE_RESULT", "yes tls-ok")
    assert ingress.main(ROOT, "t123456") == 0
    output = capsys.readouterr().out
    assert "istio-ingress/gateway\t192.0.2.12\tyes\tyes\tyes\ttls-ok" in output
    assert (
        "istio-ingress/gateway (pod network, informational; externalTrafficPolicy=Local)"
        "\t192.0.2.12\tyes\tyes\tyes\ttls-ok"
    ) in output


@pytest.mark.parametrize("transient", [("timeout", "timeout"), ("no", "tls-error")])
def test_operator_retries_until_tls_answers(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, transient: tuple
) -> None:
    outcomes = iter([transient, transient, ("yes", "tls-ok")])
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: next(outcomes))
    assert ingress.main(ROOT, "t123456") == 0
    output = capsys.readouterr().out
    assert output.count("Ingress operator probe:") == 3
    assert "attempt=3 elapsed=40s code=tls-ok" in output
    assert "Ingress load balancer diagnosis:" not in output


@pytest.mark.parametrize("recover", [True, False])
def test_speaker_wait_tracks_progress_and_stalls(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, recover: bool
) -> None:
    monkeypatch.setenv("CP_STALL_SECONDS", "45")
    original = ingress.read_json

    def workloads(*args):
        data = original(*args)
        if "daemonsets" in args:
            now = ingress.time.monotonic()
            status = data["items"][0]["status"]
            status["desiredNumberScheduled"] = 3
            status["numberReady"] = min(3 if recover else 2, 1 + int(now / 40))
        return data

    monkeypatch.setattr(ingress, "read_json", workloads)
    assert ingress.wait_ready("r123456", "istio-ingress", "gateway", 600) is recover
    assert ingress.time.monotonic() == (80 if recover else 85)
    assert ("code=ready" if recover else "code=stalled") in capsys.readouterr().out


def test_retry_keeps_deadline_reserve(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: ("timeout", "timeout"))
    assert ingress.retry_operator(ROOT, "192.0.2.12", 8443, 35) == ("timeout", "timeout")
    assert ingress.time.monotonic() == 35
    assert capsys.readouterr().out.count("Ingress operator probe:") == 2


def test_diagnosis_masks_untrusted_fields(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    original = ingress.read_json
    canaries = [
        "eyJ" + "a" * 50,
        "token=short-token",
        "AccountKey=short-key",
        "Server=private;******",
        "private.azurecr.io/image:tag",
    ]
    stamp = ingress.datetime.now(ingress.UTC).isoformat()

    def evidence(*args):
        if "events" in args:
            return {
                "items": [
                    {
                        "involvedObject": {"name": "arcnetworking-metallb-speaker"},
                        "type": "Warning",
                        "lastTimestamp": stamp,
                        "reason": "FailedMount",
                        "count": 3,
                        "message": 'secret "arcnetworking-metallb-memberlist" not found '
                        + " ".join(canaries),
                    },
                    {
                        "involvedObject": {"name": "gateway"},
                        "type": "Normal",
                        "lastTimestamp": stamp,
                        "reason": "nodeAssigned",
                        "message": " ".join(canaries),
                    },
                    {
                        "involvedObject": {"name": "arcnetworking-metallb-old"},
                        "type": "Warning",
                        "lastTimestamp": "2000-01-01T00:00:00Z",
                        "reason": "OldEvent",
                    },
                ]
            }
        if "pods" in args:
            return {
                "items": [
                    {
                        "metadata": {"name": "arcnetworking-metallb-speaker"},
                        "status": {
                            "phase": "Running",
                            "containerStatuses": [{"ready": False, "restartCount": 2}],
                        },
                    }
                ]
            }
        if args[2:4] == ("get", "ipaddresspools.metallb.io"):
            return {
                "items": [
                    {
                        "metadata": {"name": "site-pool"},
                        "spec": {"addresses": ["192.0.2.0/24", *canaries]},
                    }
                ]
            }
        return original(*args)

    monkeypatch.setattr(ingress, "read_json", evidence)
    monkeypatch.setattr(
        ingress,
        "operator_command",
        lambda *_, **__: subprocess.CompletedProcess(
            [],
            0,
            json.dumps(
                dict.fromkeys(
                    ["ipv4", "prefix", "routeSource", "routePrefix", "nextHop", "neighbour"],
                    " ".join(canaries),
                )
            ),
            "",
        ),
    )
    ingress.diagnose(ROOT, "r123456", "istio-ingress", "gateway", "192.0.2.12", 8443, 90)
    output = capsys.readouterr().out
    assert "ready=0/1 status=Running restarts=2" in output
    assert "reason=FailedMount count=3 message=secret <redacted> not found" in output
    assert "reason=nodeAssigned" in output
    assert "addresses=192.0.2.0/24 service-in-pool=yes" in output
    assert "OldEvent" not in output
    for canary in canaries:
        assert canary not in output


@pytest.mark.parametrize(
    ("announcing_node", "endpoint_node", "expected"),
    [
        ("node-a", "node-a", "yes"),
        ("node-b", "node-a", "no"),
        (None, "node-a", "unknown"),
        ("node-token-private", "node-token-private", "yes"),
        ("node-token-private", "other-token-private", "no"),
        ("node-a", None, "unknown"),
    ],
)
def test_diagnosis_reports_announcing_and_ready_endpoint_nodes(
    cluster: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    announcing_node: str | None,
    endpoint_node: str | None,
    expected: str,
) -> None:
    original = ingress.kubectl

    def kubectl(*args):
        if args[2:4] == ("get", "service"):
            return json.dumps(
                {"spec": {"externalTrafficPolicy": "Local", "internalTrafficPolicy": "Cluster"}}
            )
        if args[2:4] == ("get", "endpointslices.discovery.k8s.io"):
            return json.dumps(
                {
                    "items": [
                        {
                            "endpoints": [
                                {
                                    "nodeName": endpoint_node,
                                    "conditions": {"ready": True},
                                    "addresses": ["198.51.100.1"],
                                },
                                {"nodeName": "not-ready", "conditions": {"ready": False}},
                                {
                                    "nodeName": "terminating",
                                    "conditions": {"ready": True, "terminating": True},
                                },
                            ]
                        },
                        {
                            "endpoints": [
                                {
                                    "nodeName": "node-c",
                                    "conditions": {"ready": True},
                                    "addresses": ["198.51.100.2"],
                                }
                            ]
                        },
                    ]
                }
            )
        if args[2:4] == ("get", "servicel2statuses.metallb.io"):
            assert args[:2] == ("-n", "kube-system")
            if announcing_node is None:
                raise subprocess.CalledProcessError(1, args, stderr="resource unavailable")
            return json.dumps(
                {
                    "items": [
                        {
                            "status": {
                                "serviceName": service,
                                "serviceNamespace": namespace,
                                "node": node,
                            }
                        }
                        for service, namespace, node in (
                            ("gateway", "other-namespace", "unrelated-node"),
                            ("other-service", "istio-ingress", "unrelated-node"),
                            ("gateway", "istio-ingress", announcing_node),
                        )
                    ]
                }
            )
        return original(*args)

    monkeypatch.setattr(ingress, "kubectl", kubectl)
    ingress.diagnose(ROOT, "r123456", "istio-ingress", "gateway", "192.0.2.12", 8443, 90)
    output = capsys.readouterr().out
    assert "externalTrafficPolicy=Local internalTrafficPolicy=Cluster" in output
    assert "ready-endpoints=2" in output
    assert f"ready-endpoint-node={ingress.safe_name(endpoint_node or 'unavailable')}" in output
    assert "ready-endpoint-node=node-c" in output
    announcing = ingress.safe_name(announcing_node) if announcing_node else "unavailable"
    assert f"announcing-node={announcing}\n" in output
    assert f"announcing-node-hosts-endpoint={expected}\n" in output
    for excluded in (
        "not-ready",
        "terminating",
        "unrelated-node",
        "node-token-private",
        "other-token-private",
        "198.51.100.1",
        "198.51.100.2",
    ):
        assert excluded not in output


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_powershell_diagnosis_and_unchanged_probe_output() -> None:
    result = subprocess.run(
        [
            "pwsh",
            "-NoProfile",
            "-Command",
            """
function Find-NetRoute {
    param($RemoteIPAddress)
    [pscustomobject]@{IPAddress='192.0.2.5';PrefixLength=24}
    [pscustomobject]@{DestinationPrefix='192.0.2.0/24';NextHop='0.0.0.0';InterfaceIndex=2}
}
function Get-NetNeighbor {
    param($AddressFamily, $IPAddress, $InterfaceIndex)
    [pscustomobject]@{State='Reachable'}
}
& $env:INGRESS_SCRIPT -Address 192.0.2.12 -Port 8443 -Diagnose true
& $env:INGRESS_SCRIPT -Address 127.0.0.1 -Port 0
""",
        ],
        env=os.environ | {"INGRESS_SCRIPT": str(SCRIPT.with_name("ingress_probe.ps1"))},
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    diagnosis, probe = result.stdout.strip().splitlines()
    assert json.loads(diagnosis) == {
        "ipv4": "192.0.2.5",
        "prefix": "24",
        "routeSource": "192.0.2.5",
        "routePrefix": "192.0.2.0/24",
        "nextHop": "0.0.0.0",  # noqa: S104 - on-link route, not a bind address
        "neighbour": "Reachable",
    }
    assert probe == "no tls-error"
    assert result.stderr == ""
