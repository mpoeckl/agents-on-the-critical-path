"""Tests for the Azure Local Tier B site diagnostics command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/tier-b-site-diagnostics.sh"
RUN = "r1a2b3c"
RESOURCE_TYPES = (
    "ocirepositories.source.toolkit.fluxcd.io,"
    "helmcharts.source.toolkit.fluxcd.io,"
    "kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io"
)
STAGED_DATA = "c3ludGhldGljLXN0YWdlZC1zZWNyZXQtbWFya2VyLTAxMjM0NTY3ODlhYmNkZWY="
READABLE_MESSAGE = f"Controller could not mount the staged credential: {STAGED_DATA}"


def _environment(
    tmp_path: Path,
    *,
    connectivity: str = "Connected",
    missing_site: bool = False,
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import signal
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["extension", "show"]:
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[args[args.index("--name") + 1]])
elif args[:3] == ["stack", "group", "show"]:
    if os.environ["MISSING_SITE"] == "true":
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
    print("Succeeded")
elif args[:2] == ["connectedk8s", "show"]:
    print(os.environ["CONNECTIVITY"])
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(os.environ["FLUX_CONFIGURATIONS"])
elif args[:2] == ["connectedk8s", "proxy"]:
    target = Path(args[args.index("--file") + 1])
    target.write_text("apiVersion: v1\\n", encoding="utf-8")
    Path(os.environ["PROXY_PID"]).write_text(str(os.getpid()), encoding="utf-8")
    signal.pause()
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["KUBECTL_LOG"]).open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\\\n")
if args[:2] == ["get", "--raw=/readyz"]:
    raise SystemExit(0)
if args[:2] == ["get", "pods"]:
    print(json.dumps({{"items": [{{
        "kind": "Pod",
        "metadata": {{"namespace": "flux-system", "name": "controller"}},
        "status": {{
            "phase": "Pending",
            "conditions": [{{"status": "False", "message": {READABLE_MESSAGE!r}}}],
        }},
    }}]}}))
elif args[:2] == ["get", "{RESOURCE_TYPES}"]:
    print(json.dumps({{"items": [{{
        "kind": "Kustomization",
        "metadata": {{"namespace": "flux-system", "name": "platform"}},
        "status": {{"conditions": [{{
            "type": "Ready",
            "status": "False",
            "reason": "NotReady",
            "message": {READABLE_MESSAGE!r},
        }}]}},
    }}]}}))
elif args[:2] == ["get", "events"]:
    print(json.dumps({{"items": [{{
        "type": "Warning",
        "reason": "FailedScheduling",
        "message": {READABLE_MESSAGE!r},
        "involvedObject": {{
            "kind": "Pod",
            "namespace": "flux-system",
            "name": "controller",
        }},
    }}]}}))
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)

    configurations = [
        {
            "name": "platform",
            "complianceState": "Noncompliant",
            "statuses": [
                {
                    "kind": "Kustomization",
                    "complianceState": "Noncompliant",
                    "statusConditions": [
                        {
                            "type": "Ready",
                            "status": "False",
                            "reason": "NotReady",
                            "message": READABLE_MESSAGE,
                        }
                    ],
                }
            ],
        }
    ]
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "TMPDIR": str(tmp_path),
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "PROXY_PID": str(tmp_path / "proxy.pid"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "CONNECTIVITY": connectivity,
        "MISSING_SITE": str(missing_site).lower(),
        "FLUX_CONFIGURATIONS": json.dumps(configurations),
    }


def _run(arguments: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(COMMAND), *arguments],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=30,
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ([], "Usage: /azure tier-b-site-diagnostics <run>"),
        ([RUN, "extra"], "Usage: /azure tier-b-site-diagnostics <run>"),
        (["R1A2B3C"], "Invalid run ID"),
        (["r1a2b3"], "Invalid run ID"),
    ],
)
def test_rejects_invalid_arguments_before_azure(
    tmp_path: Path, arguments: list[str], message: str
) -> None:
    env = _environment(tmp_path)
    result = _run(arguments, env)

    assert result.returncode != 0
    assert message in result.stdout
    assert not Path(env["AZ_LOG"]).exists()


def test_reports_a_missing_site(tmp_path: Path) -> None:
    env = _environment(tmp_path, missing_site=True)

    result = _run([RUN], env)

    assert result.returncode != 0
    assert "The Tier B site does not exist." in result.stdout
    assert not Path(env["PROXY_PID"]).exists()
    assert not Path(env["KUBECTL_LOG"]).exists()


def test_disconnected_cluster_skips_workload_diagnostics(tmp_path: Path) -> None:
    env = _environment(tmp_path, connectivity="Offline")

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "Stack state: succeeded" in result.stdout
    assert "| Flux configuration |" in result.stdout
    assert "The connected cluster is not Connected; its workloads cannot be read." in result.stdout
    assert not Path(env["PROXY_PID"]).exists()
    assert not Path(env["KUBECTL_LOG"]).exists()


def test_connected_cluster_reports_tables_and_cleans_up_proxy(tmp_path: Path) -> None:
    env = _environment(tmp_path)

    result = _run([RUN], env)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "| Flux configuration |" in result.stdout
    assert "| Pod not ready |" in result.stdout
    assert "| Flux object not ready |" in result.stdout
    assert "| Warning event (UTC) |" in result.stdout
    assert "Kustomization flux-system/platform" in result.stdout
    assert "flux-system/controller" in result.stdout
    assert STAGED_DATA not in result.stdout + result.stderr
    assert "<data>" in result.stdout
    assert "Controller could not mount the staged credential:" in result.stdout
    assert "NotReady" in result.stdout
    assert "FailedScheduling" in result.stdout

    pid = int(Path(env["PROXY_PID"]).read_text(encoding="utf-8"))
    process = subprocess.run(
        ["ps", "-p", str(pid), "-o", "stat="],
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )
    assert not process.stdout.strip()
    assert not list(tmp_path.glob("tmp.*"))
