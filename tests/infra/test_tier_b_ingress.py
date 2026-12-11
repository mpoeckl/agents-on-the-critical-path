"""Tests for the Tier B ingress load balancer check."""

# ruff: noqa: S603, S607

import importlib.util
import json
import os
from pathlib import Path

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
    items = [{"metadata":{"name":"gateway"},"spec":{"type":"LoadBalancer"}}]
    print(json.dumps({"items":items if namespace == "istio-ingress" else []}))
elif "service" in args:
    ip = os.environ.get("ADDRESS", "192.0.2.12")
    print(json.dumps({"spec":{"ports":[{"name":"https","port":8443}]},
                      "status":{"loadBalancer":{"ingress":[{"ip":ip}] if ip else []}}}))
elif "create" in args:
    Path(os.environ["MANIFEST"]).write_text(sys.stdin.read())
elif "get" in args and "job" in args:
    print('{"status":{"succeeded":1}}')
elif "logs" in args:
    print(os.environ.get("PROBE_RESULT", "no refused"))
""",
        encoding="utf-8",
    )
    for path in (bicep, kubectl):
        path.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("CALLS", str(tmp_path / "calls"))
    monkeypatch.setenv("MANIFEST", str(tmp_path / "manifest"))
    monkeypatch.setenv("CP_INGRESS_REMAINING", "600")
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: ("yes", "tls-ok"))
    return tmp_path


def test_assigned_address_passes_and_job_is_deleted(
    cluster: Path, capsys: pytest.CaptureFixture
) -> None:
    assert ingress.main(ROOT, "t123456") == 0
    output = capsys.readouterr().out
    assert "istio-ingress/gateway\t192.0.2.12\tyes\tyes\tyes\ttls-ok" in output
    assert "istio-ingress/gateway (pod network)\t192.0.2.12\tyes\tyes\tno\trefused" in output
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
    clock = iter([0, 0, 301])
    monkeypatch.setattr(ingress.time, "monotonic", lambda: next(clock, 301))
    monkeypatch.setattr(ingress.time, "sleep", lambda _: None)
    assert ingress.main(ROOT, "t123456") == 1
    assert "istio-ingress/gateway\t-\tno\tno\tno\tnot-assigned" in capsys.readouterr().out
    assert not (cluster / "manifest").exists()


@pytest.mark.parametrize(
    ("address", "result", "row"),
    [
        ("192.0.2.21", "yes tls-ok", "yes\tno\tno\tout-of-range"),
        ("192.0.2.12", "yes tls-ok", "yes\tyes\tyes\ttls-ok"),
        ("192.0.2.12", "certificate secret-canary", "yes\tyes\tno\tinvalid-result"),
    ],
)
def test_failures_are_content_free(
    cluster: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture,
    address: str,
    result: str,
    row: str,
) -> None:
    monkeypatch.setenv("ADDRESS", address)
    monkeypatch.setenv("PROBE_RESULT", result)
    assert ingress.main(ROOT, "t123456") == 1
    output = capsys.readouterr().out
    assert row in output
    assert "certificate" not in output
    assert "secret-canary" not in output
    if (cluster / "manifest").exists():
        assert '"delete", "job", "ingress-probe-t123456"' in (cluster / "calls").read_text()


@pytest.mark.parametrize("result", [("timeout", "timeout"), ("no", "run-command-failed")])
def test_operator_failure_stops_check(
    cluster: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, result: tuple
) -> None:
    monkeypatch.setattr(ingress, "operator_probe", lambda *_: result)
    assert ingress.main(ROOT, "t123456") == 1
    assert "\t".join(result) in capsys.readouterr().out


def test_pod_timeout_is_refused(cluster: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROBE_RESULT", "timeout timeout")
    assert ingress.main(ROOT, "t123456") == 0
