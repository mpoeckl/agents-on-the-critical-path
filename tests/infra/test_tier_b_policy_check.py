"""Tests for the Tier B Azure Policy extension check."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.sh"
RUN = "r1a2b3c"
CANARY = "sensitive-message-content"


def _environment(tmp_path: Path, mode: str) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, os, signal, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
def option(name):
    return args[args.index(name) + 1]
extension = Path(os.environ["EXTENSION"])
assignment = Path(os.environ["ASSIGNMENT"])
mode = os.environ["MODE"]
if args[:2] == ["extension", "show"]:
    print({"aksarc":"1.5.117", "connectedk8s":"1.11.6",
        "k8s-configuration":"2.3.0", "k8s-extension":"1.9.5",
        "connectedmachine":"3.1.0"}[option("--name")])
elif args[:3] == ["stack", "group", "show"]:
    query = option("--query")
    if query == "provisioningState":
        print("Succeeded")
    elif query == "parameters.release.value":
        print(json.dumps({"releaseArtefact":{"tag":"abcdef0-1"}}))
    elif query == "outputs":
        print(json.dumps({"registryLoginServer":{"value":"registry.azurecr.io"},
            "buildIdentityClientId":{"value":"11111111-2222-4333-8444-555555555555"},
            "buildMachineName":{"value":"build"}}))
    elif query == "outputs.registryLoginServer.value":
        print(json.dumps("registry.azurecr.io"))
    else:
        raise SystemExit(90)
elif args[:2] == ["account", "show"]:
    print("11111111-2222-4333-8444-555555555555")
elif args[:2] == ["connectedk8s", "show"]:
    print(json.dumps({"kind":"provisionedCluster","distribution":"aks_workload",
        "kubernetesVersion":"1.33.5"}))
elif args[:2] == ["connectedk8s", "proxy"]:
    Path(option("--file")).write_text("kubeconfig")
    signal.pause()
elif args[:2] == ["rest", "--method"]:
    print(json.dumps({"value":[{"properties":{"version":"1.21.0"}}]}))
elif args[:2] == ["k8s-extension", "show"]:
    if not extension.exists():
        raise SystemExit(3)
    print(json.dumps({"provisioningState":"Failed" if mode == "extension-fails" else "Succeeded",
        "currentVersion":None if mode == "version-fallback" else
            ("invalid version" if mode == "version-invalid" else "1.22.0"),
        "version":"1.21.0", "error":{"code":"InstallFailed","message":os.environ["CANARY"]}}))
elif args[:2] == ["k8s-extension", "list"]:
    print(json.dumps([{"name":"azurepolicy"}] if extension.exists() else []))
elif args[:2] == ["k8s-extension", "create"]:
    extension.touch()
elif args[:2] == ["k8s-extension", "delete"]:
    extension.unlink(missing_ok=True)
elif args[:2] == ["vm", "get-instance-view"]:
    print("PowerState/deallocated" if mode in ("build-stopped", "build-read-fails")
        else "PowerState/running")
elif args[:2] in (["vm", "start"], ["vm", "deallocate"]):
    pass
elif args[:3] == ["vm", "run-command", "invoke"]:
    if mode == "build-read-fails":
        raise SystemExit(1)
    images = {"decision-service":"registry.azurecr.io/decision-service@sha256:" + "a"*64,
        "tier-a-tests":"registry.azurecr.io/tier-a-tests@sha256:" + "b"*64}
    summary = json.dumps({"version":"abcdef0-1","images":images}, separators=(",",":"))
    message = "[stdout]\\\\n" + summary + "\\\\n\\\\n[stderr]\\\\n"
    print(json.dumps({"value":[{"code":"ProvisioningState/succeeded",
        "message":message}]}).replace("\\\\\\\\n", "\\\\n"))
elif args[:3] == ["policy", "assignment", "create"]:
    if mode == "assignment-refused":
        print("ERROR: (AuthorizationFailed) " + os.environ["CANARY"], file=sys.stderr)
        raise SystemExit(1)
    assignment.write_text(json.dumps({"name":option("--name"),"scope":option("--scope"),
        "parameters":json.loads(option("--params"))}))
elif args[:3] == ["policy", "assignment", "delete"]:
    if not assignment.exists():
        print("ERROR: (ResourceNotFound) " + os.environ["CANARY"], file=sys.stderr)
        raise SystemExit(1)
    assignment.unlink(missing_ok=True)
elif args[:3] == ["policy", "assignment", "show"]:
    print("ERROR: (ResourceNotFound) " + os.environ["CANARY"], file=sys.stderr)
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["KUBECTL_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["get", "--raw=/readyz"]:
    pass
elif args[:2] == ["get", "pods"]:
    pods = []
    if Path(os.environ["EXTENSION"]).exists():
        for namespace, name in [("kube-system","azure-policy-1"),
                                ("gatekeeper-system","gatekeeper-controller-manager-1")]:
            pods.append({"metadata":{"namespace":namespace,"name":name},
                "status":{"phase":"Running","conditions":[{"type":"Ready","status":"True"}]}})
    print(json.dumps({"items":pods}))
elif args[:2] == ["get", "k8sazurev2containerallowedimages.constraints.gatekeeper.sh"]:
    assignment = json.loads(Path(os.environ["ASSIGNMENT"]).read_text())
    identifier = (assignment["scope"] + "/providers/Microsoft.Authorization/policyAssignments/"
        + assignment["name"])
    print(json.dumps({"items":[{"metadata":{"name":"azurepolicy-test",
        "annotations":{"azure-policy-assignment-id":identifier}}}]}))
elif args[:1] == ["create"]:
    Path(os.environ["POD"]).write_text(sys.stdin.read())
    if os.environ["MODE"] == "admitted":
        raise SystemExit(0)
    webhook = ("validate.kyverno.svc" if os.environ["MODE"] == "kyverno"
        else "validation.gatekeeper.sh")
    print('Error from server: admission webhook "' + webhook +
        '" denied the request: [azurepolicy-test] ' + os.environ["CANARY"], file=sys.stderr)
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "EXTENSION": str(tmp_path / "extension"),
        "ASSIGNMENT": str(tmp_path / "assignment"),
        "POD": str(tmp_path / "pod"),
        "MODE": mode,
        "CANARY": CANARY,
        "CP_WAIT_INTERVAL": "1",
        "CP_RELEASE_READ_ATTEMPTS": "1",
    }


@pytest.mark.parametrize(
    ("mode", "expected", "text"),
    [
        ("success", 0, "validation.gatekeeper.sh"),
        ("extension-fails", 1, "policy-extension removed"),
        ("kyverno", 1, "Kyverno denied the probe"),
        ("assignment-refused", 1, "AuthorizationFailed"),
        ("admitted", 1, "admitted"),
        ("build-stopped", 0, "validation.gatekeeper.sh"),
        ("build-read-fails", 1, "The release summary is unavailable."),
        ("version-fallback", 0, "validation.gatekeeper.sh"),
        ("version-invalid", 0, "validation.gatekeeper.sh"),
    ],
)
def test_policy_check_cleans_up_and_reports_only_safe_fields(
    tmp_path: Path, mode: str, expected: int, text: str
) -> None:
    env = _environment(tmp_path, mode)
    result = subprocess.run(
        ["bash", str(COMMAND), f"/azure tier-b-policy-check {RUN}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert text in result.stdout
    assert CANARY not in result.stdout + result.stderr
    assert not Path(env["ASSIGNMENT"]).exists()
    assert Path(env["EXTENSION"]).exists() == (mode != "extension-fails")
    if mode != "extension-fails":
        installed_version = {"version-fallback": "1.21.0", "version-invalid": "Unknown"}.get(
            mode, "1.22.0"
        )
        assert f"| installed version | {installed_version} |" in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    create = next(call for call in calls if call[:2] == ["k8s-extension", "create"])
    assert "--version" not in create
    assert create[create.index("--release-train") + 1] == "stable"
    assert create[create.index("--auto-upgrade-minor-version") + 1] == "true"
    if mode not in ("extension-fails", "build-read-fails"):
        assignment = next(call for call in calls if call[:3] == ["policy", "assignment", "create"])
        parameters = json.loads(assignment[assignment.index("--params") + 1])
        assert parameters["effect"]["value"] == "deny"
        assert parameters["namespaces"]["value"] == ["tier-a-tests"]
        allowed = parameters["allowedContainerImagesRegex"]["value"]
        assert re.fullmatch(allowed, "registry.azurecr.io/tier-a-tests@sha256:" + "b" * 64)
        assert not re.fullmatch(allowed, "registry.azurecr.io/decision-service@sha256:" + "a" * 64)
        assert not re.fullmatch(allowed, "registryXazurecrXio/tier-a-tests@sha256:" + "b" * 64)
        assert any(call[:3] == ["policy", "assignment", "delete"] for call in calls)
        if mode == "assignment-refused":
            assert sum(call[:3] == ["policy", "assignment", "create"] for call in calls) == 1
            assert "| assignment removed | Yes |" in result.stdout
    if mode in ("build-stopped", "build-read-fails"):
        start = next(i for i, call in enumerate(calls) if call[:2] == ["vm", "start"])
        read = next(
            i for i, call in enumerate(calls) if call[:3] == ["vm", "run-command", "invoke"]
        )
        deallocate = next(i for i, call in enumerate(calls) if call[:2] == ["vm", "deallocate"])
        assert start < read < deallocate
    if mode == "build-stopped":
        assignment = next(
            i for i, call in enumerate(calls) if call[:3] == ["policy", "assignment", "create"]
        )
        assert deallocate < assignment
        assert "| constraint present | Yes |" in result.stdout
        assert "| probe denied by Gatekeeper | Yes |" in result.stdout
        assert "| assignment removed | Yes |" in result.stdout
    if mode == "build-read-fails":
        assert not any(call[:3] == ["policy", "assignment", "create"] for call in calls)


def test_policy_check_reuses_a_succeeded_extension(tmp_path: Path) -> None:
    env = _environment(tmp_path, "success")
    Path(env["EXTENSION"]).touch()
    result = subprocess.run(
        ["bash", str(COMMAND), f"/azure tier-b-policy-check {RUN}"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(
        call[:2] in (["k8s-extension", "create"], ["k8s-extension", "delete"]) for call in calls
    )
