"""Tests for the Tier B Azure Policy extension check."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/tier-b-policy-check.sh"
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
if args[:2] == ["resource", "list"]:
    print("[]")
    raise SystemExit(0)
def option(name):
    return args[args.index(name) + 1]
extension = Path(os.environ["EXTENSION"])
assignment = Path(os.environ["ASSIGNMENT"])
stale_assignments = Path(os.environ["STALE_ASSIGNMENTS"])
list_page = Path(os.environ["LIST_PAGE"])
run_command = Path(os.environ["RUN_COMMAND"])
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
    method, url = option("--method"), option("--url")
    definition = ("/providers/Microsoft.Authorization/policyDefinitions/"
        "febd0533-8e55-448f-b837-bd0e06f16469")
    definition_url = "https://management.azure.com" + definition + "?api-version=2023-04-01"
    if method == "get" and url == definition_url:
        if mode == "definition-not-found":
            print(os.environ["CANARY"], file=sys.stderr)
            raise SystemExit(1)
        invalid = mode == "definition-invalid"
        print(json.dumps({"properties":{"mode":"invalid mode" if invalid
            else "Microsoft.Kubernetes.Data",
            "version":"invalid version" if invalid else "1.0.0"}}))
    elif method == "get" and "/extensionTypes/microsoft.policyinsights/versions?" in url:
        print(json.dumps({"value":[{"properties":{"version":"1.21.0"}}]}))
    elif method == "get" and (
        "/providers/Microsoft.Authorization/policyAssignments?api-version=" in url
    ):
        resources = json.loads(stale_assignments.read_text())
        if assignment.exists():
            resources.append(json.loads(assignment.read_text()))
        if mode == "lease-pagination-invalid" and not list_page.exists():
            list_page.touch()
            print(json.dumps({"value":resources,"nextLink":"https://foreign.example/assignments"}))
        elif mode == "lease-expired" and not list_page.exists():
            list_page.touch()
            print(json.dumps({"value":[],"nextLink":url + "&$skipToken=second"}))
        else:
            print(json.dumps({"value":resources}))
    elif method == "get" and "/providers/Microsoft.Authorization/policyAssignments/" in url:
        name = url.split("/providers/Microsoft.Authorization/policyAssignments/", 1)[1]
        name = name.split("?", 1)[0]
        current = json.loads(assignment.read_text()) if assignment.exists() else None
        resources = json.loads(stale_assignments.read_text())
        found = current if current and current["name"] == name else next(
            (resource for resource in resources if resource["name"] == name), None)
        if found is None:
            print("ERROR: (ResourceNotFound) " + os.environ["CANARY"], file=sys.stderr)
            raise SystemExit(1)
        if mode == "lease-changed" and found["name"].startswith("cp-policy-r9a8b7c-"):
            found["properties"]["metadata"]["cp-lease-until"] = "2099-01-01T00:00:00Z"
        print(json.dumps(found))
    elif (method in ("put", "delete") and
          "/providers/Microsoft.Authorization/policyAssignments/" in url):
        prefix = "https://management.azure.com"
        suffix = "?api-version=2023-04-01"
        assert url.startswith(prefix) and url.endswith(suffix)
        resource = url[len(prefix):-len(suffix)]
        scope, name = resource.split("/providers/Microsoft.Authorization/policyAssignments/")
        if method == "put":
            body_path = Path(option("--body").removeprefix("@"))
            assert body_path.stat().st_mode & 0o777 == 0o600
            body = json.loads(body_path.read_text())
            Path(os.environ["ASSIGNMENT_BODY"]).write_text(json.dumps(body))
            if mode in ("assignment-refused", "assignment-refused-json"):
                if mode == "assignment-refused":
                    print("ERROR: (AuthorizationFailed) " + os.environ["CANARY"], file=sys.stderr)
                else:
                    print('ERROR: {"error":{"code":"PolicyDefinitionNotFound","message":"' +
                        os.environ["CANARY"] + '"}}', file=sys.stderr)
                raise SystemExit(1)
            assignment.write_text(json.dumps({
                "id":scope + "/providers/Microsoft.Authorization/policyAssignments/" + name,
                "name":name,"scope":scope,
                "properties":body["properties"]}))
        elif mode in ("delete-fails", "lease-delete-fails"):
            print('ERROR: {"error":{"code":"AuthorizationFailed","message":"' +
                os.environ["CANARY"] + '"}}', file=sys.stderr)
            raise SystemExit(1)
        elif assignment.exists() and json.loads(assignment.read_text())["name"] == name:
            assignment.unlink()
        else:
            resources = json.loads(stale_assignments.read_text())
            stale = next((resource for resource in resources if resource["name"] == name), None)
            if stale is None:
                if mode == "assignment-refused-json":
                    print('ERROR: {"error":{"code":"PolicyAssignmentNotFound","message":"' +
                        os.environ["CANARY"] + '"}}', file=sys.stderr)
                else:
                    print("ERROR: (ResourceNotFound) " + os.environ["CANARY"], file=sys.stderr)
                raise SystemExit(1)
            stale_assignments.write_text(json.dumps(
                [resource for resource in resources if resource["name"] != name]))
    else:
        raise SystemExit(90)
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
elif args[:3] == ["vm", "run-command", "show"]:
    if not run_command.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    command = json.loads(run_command.read_text())
    print(json.dumps({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": command["state"], "exitCode": command["exit_code"],
            "output": command["output"], "error": command["error"],
        }},
    }))
elif args[:3] == ["vm", "run-command", "create"]:
    key = ("MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2cmiU3mz6Tx5v2yUMqHmZk2G/hKR"
        "F3LruOwsAIgo8x+EwPmBsxEF9zVWcERVweEqf6yRXrTMVkTkqo9Q4NiMcg==")
    digest = "sha256:" + "a"*64
    markers = [
        "RELEASE_FIELD version=abcdef0-1",
        "CHECK tags=ok",
        "CHECK repositories=ok",
        "CHECK images=ok",
        "PUBLIC_KEY_SPKI platform=" + key,
        "PUBLIC_KEY_SPKI release=" + key,
        "RELEASE_DIGEST platform=" + digest,
        "RELEASE_DIGEST release=" + digest,
    ]
    for name, digit in (("decision-service", "a"), ("tier-a-tests", "b"),
                        ("connector-host", "c")):
        markers.extend([
            "RELEASE_DIGEST image." + name + "=sha256:" + digit * 64,
            "RELEASE_FIELD image." + name + ".path=" + name,
        ])
    run_command.write_text(json.dumps({
        "hash": option("--tags").split("=", 1)[1],
        "state": "Failed" if mode == "build-read-fails" else "Succeeded",
        "exit_code": 1 if mode == "build-read-fails" else 0,
        "output": "\\n".join(markers),
        "error": "ERROR: (RunCommandFailed) private detail" if mode == "build-read-fails" else "",
    }))
elif args[:3] == ["vm", "run-command", "delete"]:
    run_command.unlink(missing_ok=True)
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
    pod = json.loads(sys.stdin.read())
    assigned = Path(os.environ["ASSIGNMENT"]).exists()
    with Path(os.environ["POD"]).open("a") as log:
        log.write(json.dumps({"pod":pod,"assigned":assigned,"args":args}) + "\\n")
    mode = os.environ["MODE"]
    if not assigned and mode not in ("baseline-kyverno", "baseline-no-webhook"):
        raise SystemExit(0)
    if not assigned and mode == "baseline-no-webhook":
        print(os.environ["CANARY"], file=sys.stderr)
        raise SystemExit(1)
    if assigned and mode == "admitted":
        raise SystemExit(0)
    webhook = ("vpol.validate.kyverno.svc-fail" if mode in ("kyverno", "baseline-kyverno")
        else "other.example.com" if mode == "other-webhook" else "validation.gatekeeper.sh")
    constraint = "other-constraint" if mode == "wrong-constraint" else "azurepolicy-test"
    print('Error from server: admission webhook "' + webhook +
        '" denied the request: [' + constraint + '] ' + os.environ["CANARY"], file=sys.stderr)
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    stale_assignments = tmp_path / "stale-assignments.json"
    stale = []
    if mode in (
        "lease-expired",
        "lease-live",
        "lease-same-run",
        "lease-delete-fails",
        "lease-changed",
        "lease-invalid",
        "lease-regex-run",
        "lease-pagination-invalid",
        "lease-foreign",
        "lease-unlabelled",
    ):
        lease_until = (
            "invalid"
            if mode == "lease-invalid"
            else (
                datetime.now(UTC)
                + (
                    timedelta(minutes=10)
                    if mode in ("lease-live", "lease-same-run")
                    else -timedelta(minutes=10)
                )
            )
            .replace(microsecond=0)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )
        scope = (
            "/subscriptions/11111111-2222-4333-8444-555555555555/resourceGroups/rg-test"
            "/providers/Microsoft.Kubernetes/connectedClusters/aks-tb1a2b3c"
        )
        if mode in ("lease-foreign", "lease-unlabelled"):
            stale = [
                {
                    "id": scope
                    + "/providers/Microsoft.Authorization/policyAssignments/foreign-policy",
                    "name": "foreign-policy",
                    "properties": {
                        "metadata": (
                            {"cp-run": "r9a8b7c", "cp-lease-until": lease_until}
                            if mode == "lease-foreign"
                            else {}
                        )
                    },
                }
            ]
        else:
            lease_run = (
                RUN
                if mode == "lease-same-run"
                else "r9a8b7."
                if mode == "lease-regex-run"
                else "r9a8b7c"
            )
            name = f"cp-policy-{lease_run}-a1b2c3"
            stale = [
                {
                    "id": scope + "/providers/Microsoft.Authorization/policyAssignments/" + name,
                    "name": name,
                    "properties": {
                        "displayName": "Tier B approved-registry check",
                        "policyDefinitionId": (
                            "/providers/Microsoft.Authorization/policyDefinitions/"
                            "febd0533-8e55-448f-b837-bd0e06f16469"
                        ),
                        "metadata": {
                            "cp-owner": "agents-on-the-critical-path/tier-b-policy-check",
                            "cp-run": lease_run,
                            "cp-lease-until": lease_until,
                        },
                    },
                }
            ]
    stale_assignments.write_text(json.dumps(stale), encoding="utf-8")
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "EXTENSION": str(tmp_path / "extension"),
        "ASSIGNMENT": str(tmp_path / "assignment"),
        "STALE_ASSIGNMENTS": str(stale_assignments),
        "LIST_PAGE": str(tmp_path / "list-page"),
        "RUN_COMMAND": str(tmp_path / "run-command.json"),
        "ASSIGNMENT_BODY": str(tmp_path / "assignment-body"),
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
        ("other-webhook", 1, "Webhook: other.example.com"),
        ("wrong-constraint", 1, "Gatekeeper denial by the assigned constraint was not observed."),
        (
            "baseline-kyverno",
            1,
            "The probe is refused before the policy assignment; "
            "webhook: vpol.validate.kyverno.svc-fail.",
        ),
        (
            "baseline-no-webhook",
            1,
            "The probe is refused before the policy assignment; webhook: Unknown.",
        ),
        ("assignment-refused", 1, "AuthorizationFailed"),
        ("assignment-refused-json", 1, "PolicyDefinitionNotFound"),
        ("definition-not-found", 1, "The built-in policy definition could not be found."),
        ("definition-invalid", 0, "validation.gatekeeper.sh"),
        ("delete-fails", 1, "validation.gatekeeper.sh"),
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
        ["bash", str(COMMAND), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert text in result.stdout
    assert CANARY not in result.stdout + result.stderr
    assert Path(env["ASSIGNMENT"]).exists() == (mode == "delete-fails")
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
    assert not any(call[:2] == ["policy", "assignment"] for call in calls)
    puts = [call for call in calls if call[:3] == ["rest", "--method", "put"]]
    deletes = [call for call in calls if call[:3] == ["rest", "--method", "delete"]]
    if mode not in (
        "extension-fails",
        "build-read-fails",
        "definition-not-found",
        "baseline-kyverno",
        "baseline-no-webhook",
    ):
        if mode in ("assignment-refused", "assignment-refused-json"):
            assert len(puts) == 1 and not deletes
        else:
            assert len(puts) == len(deletes) == 1
            assert puts[0][puts[0].index("--url") + 1] == deletes[0][deletes[0].index("--url") + 1]
        body = json.loads(Path(env["ASSIGNMENT_BODY"]).read_text())
        assert body["properties"]["displayName"] == "Tier B approved-registry check"
        assert body["properties"]["metadata"]["cp-run"] == RUN
        assert body["properties"]["metadata"]["cp-owner"] == (
            "agents-on-the-critical-path/tier-b-policy-check"
        )
        assert re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ",
            body["properties"]["metadata"]["cp-lease-until"],
        )
        assert body["properties"]["policyDefinitionId"] == (
            "/providers/Microsoft.Authorization/policyDefinitions/"
            "febd0533-8e55-448f-b837-bd0e06f16469"
        )
        parameters = body["properties"]["parameters"]
        assert parameters["effect"]["value"] == "deny"
        assert parameters["namespaces"]["value"] == ["tier-a-tests"]
        allowed = parameters["allowedContainerImagesRegex"]["value"]
        assert not re.fullmatch(allowed, "registry.azurecr.io/tier-a-tests@sha256:" + "b" * 64)
        assert re.fullmatch(allowed, "registry.azurecr.io/decision-service@sha256:" + "a" * 64)
        assert re.fullmatch(allowed, "registry.azurecr.io/connector-host@sha256:" + "c" * 64)
        assert not re.fullmatch(allowed, "registryXazurecrXio/decision-service@sha256:" + "a" * 64)
        if mode in ("assignment-refused", "assignment-refused-json"):
            assert "| assignment removed | Yes |" in result.stdout
        if mode == "delete-fails":
            assert "| assignment removed | No |" in result.stdout
            assert "Policy assignment removal failed: AuthorizationFailed." in result.stdout
        if mode == "definition-invalid":
            assert "| Yes | Unknown | Unknown |" in result.stdout
        else:
            assert "| Yes | Microsoft.Kubernetes.Data | 1.0.0 |" in result.stdout
    elif mode == "definition-not-found":
        assert not puts and not deletes
        assert "| No | Unknown | Unknown |" in result.stdout
    elif mode in ("baseline-kyverno", "baseline-no-webhook"):
        assert not puts and not deletes
        assert "| probe admitted without constraint | No |" in result.stdout
        assert "| probe denied by Gatekeeper | Not run |" in result.stdout
        assert "| assignment removed | Not run |" in result.stdout
    if Path(env["POD"]).exists():
        probes = [json.loads(line) for line in Path(env["POD"]).read_text().splitlines()]
        assert probes[0]["assigned"] is False
        assert probes[0]["args"] == ["create", "--dry-run=server", "-f", "-"]
        assert probes[0]["pod"]["spec"]["containers"][0]["image"] == (
            "registry.azurecr.io/tier-a-tests@sha256:" + "b" * 64
        )
        if len(probes) == 2:
            assert probes[1] == probes[0] | {"assigned": True}
            assert "| probe admitted without constraint | Yes |" in result.stdout
    else:
        assert "| probe admitted without constraint | Not run |" in result.stdout
    if mode in ("build-stopped", "build-read-fails"):
        start = next(i for i, call in enumerate(calls) if call[:2] == ["vm", "start"])
        read = next(
            i for i, call in enumerate(calls) if call[:3] == ["vm", "run-command", "create"]
        )
        deallocate = next(i for i, call in enumerate(calls) if call[:2] == ["vm", "deallocate"])
        assert start < read < deallocate
    if mode == "build-stopped":
        assignment = next(
            i for i, call in enumerate(calls) if call[:3] == ["rest", "--method", "put"]
        )
        assert deallocate < assignment
        assert "| constraint present | Yes |" in result.stdout
        assert "| probe denied by Gatekeeper | Yes |" in result.stdout
        assert "| assignment removed | Yes |" in result.stdout
    if mode == "build-read-fails":
        assert not puts


def test_policy_check_accepts_separate_resource_groups(tmp_path: Path) -> None:
    env = _environment(tmp_path, "success")
    env.update(SITE_RESOURCE_GROUP="site-rg", PLATFORM_RESOURCE_GROUP="platform-rg")
    result = subprocess.run(
        ["bash", str(COMMAND), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    cluster = next(call for call in calls if call[:2] == ["connectedk8s", "show"])
    assert cluster[cluster.index("--resource-group") + 1] == "site-rg"
    platform = next(
        call
        for call in calls
        if call[:3] == ["stack", "group", "show"]
        and call[call.index("--name") + 1] == "cp-platform"
    )
    assert platform[platform.index("--resource-group") + 1] == "platform-rg"


@pytest.mark.parametrize(
    ("mode", "expected", "text", "removed"),
    [
        ("lease-expired", 0, "validation.gatekeeper.sh", True),
        ("lease-same-run", 0, "validation.gatekeeper.sh", True),
        ("lease-live", 1, "has a live lease; skipping.", False),
        ("lease-invalid", 1, "has an invalid lease; skipping.", False),
        ("lease-regex-run", 1, "has an invalid lease; skipping.", False),
        ("lease-pagination-invalid", 1, "Policy assignment pagination was invalid", False),
        ("lease-delete-fails", 1, "Policy assignment removal failed: AuthorizationFailed.", False),
        ("lease-changed", 1, "Policy assignment ownership changed", False),
    ],
)
def test_policy_check_reconciles_only_expired_assignment_leases(
    tmp_path: Path, mode: str, expected: int, text: str, removed: bool
) -> None:
    env = _environment(tmp_path, mode)
    env["CP_WAIT_INTERVAL"] = "0"
    result = subprocess.run(
        ["bash", str(COMMAND), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == expected, result.stdout + result.stderr
    assert text in result.stdout
    assert CANARY not in result.stdout + result.stderr
    stale = json.loads(Path(env["STALE_ASSIGNMENTS"]).read_text())
    assert bool(stale) is not removed
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    stale_deletes = [
        call
        for call in calls
        if call[:3] == ["rest", "--method", "delete"] and "a1b2c3" in call[call.index("--url") + 1]
    ]
    assert bool(stale_deletes) is (removed or mode == "lease-delete-fails")
    assert any(call[:3] == ["rest", "--method", "put"] for call in calls) is removed


def test_policy_check_expiry_uses_configured_maximum(tmp_path: Path) -> None:
    env = _environment(tmp_path, "success")
    env["CP_MAX_MINUTES"] = "20"
    started = int(datetime.now(UTC).timestamp())
    result = subprocess.run(
        ["bash", str(COMMAND), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    metadata = json.loads(Path(env["ASSIGNMENT_BODY"]).read_text())["properties"]["metadata"]
    expiry = int(
        datetime.strptime(metadata["cp-lease-until"], "%Y-%m-%dT%H:%M:%SZ")
        .replace(tzinfo=UTC)
        .timestamp()
    )
    assert started + 20 * 60 + 30 * 60 <= expiry <= started + 20 * 60 + 30 * 60 + 2


@pytest.mark.parametrize("mode", ["lease-foreign", "lease-unlabelled"])
def test_policy_check_does_not_claim_a_foreign_cp_run_assignment(tmp_path: Path, mode: str) -> None:
    env = _environment(tmp_path, mode)
    result = subprocess.run(
        ["bash", str(COMMAND), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Unattributed policy assignment foreign-policy: review manually." in result.stdout
    stale = json.loads(Path(env["STALE_ASSIGNMENTS"]).read_text())
    assert len(stale) == 1 and stale[0]["name"] == "foreign-policy"
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(
        call[:3] == ["rest", "--method", "delete"]
        and "foreign-policy" in call[call.index("--url") + 1]
        for call in calls
    )


def test_policy_check_reuses_a_succeeded_extension(tmp_path: Path) -> None:
    env = _environment(tmp_path, "success")
    Path(env["EXTENSION"]).touch()
    result = subprocess.run(
        ["bash", str(COMMAND), RUN],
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
