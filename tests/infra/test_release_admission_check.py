from __future__ import annotations

import json
import os
import shutil
import subprocess  # noqa: S404
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "scripts/tier-a/release_admission_check.sh"
COMMAND = ROOT / "scripts/azure-ops.d/release-admission-check.sh"
VERSION = "0123456-42"
DIGEST = "sha256:" + "a" * 64
PUBLIC_KEY_SPKI = (
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2cmiU3mz6Tx5v2yUMqHmZk2G/hKR"
    "F3LruOwsAIgo8x+EwPmBsxEF9zVWcERVweEqf6yRXrTMVkTkqo9Q4NiMcg=="
)
BASH = shutil.which("bash") or "/bin/bash"
PROBE_ID = "prb-0123456789ABCDEFGHJKMNPQRS"


def _executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _probe_path(tmp_path: Path) -> Path:
    probe = tmp_path / "probe.sh"
    probe.write_text(
        PROBE.read_text(encoding="utf-8").replace("/var/lib/cp-e2e", str(tmp_path / "state")),
        encoding="utf-8",
    )
    return probe


@pytest.mark.parametrize(
    ("actions", "expected"), [(["Deny"], "Deny"), (["Deny", "Audit"], "Deny,Audit"), (None, None)]
)
def test_release_admission_probe_reports_only_allowlisted_status(
    tmp_path: Path, actions: list[str] | None, expected: str | None
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _executable(
        fake_bin / "k3s",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys

            name = sys.argv[3]
            values = {
                "ocirepository": {
                    "status": {
                        "conditions": [{"type": "SourceVerified", "status": "True"}]
                    }
                },
                "kustomization": {
                    "status": {
                        "lastAppliedRevision": "sha256:applied",
                        "conditions": [{
                            "type": "Ready",
                            "status": "False",
                            "message": os.environ["PROBE_MESSAGE"],
                        }],
                    }
                },
                "configmap": {"data": {"version": "0123456-42"}},
                "pod": {},
                "validatingpolicies.policies.kyverno.io": {
                    "metadata": {"generation": 7},
                    "spec": {"validationActions": json.loads(os.environ["PROBE_ACTIONS"])},
                },
            }
            if name == "pod" and os.environ.get("PROBE_POD_EXISTS") == "1":
                values[name] = {"metadata": {"name": "admission-probe"}}
            print(json.dumps(values[name]))
            """
        ),
    )
    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PROBE_ACTIONS": json.dumps(actions),
        "PROBE_MESSAGE": (
            'admission webhook "vpol.validate.kyverno.svc-fail" denied the request: '
            "Policy restrict-unit-images failed: Images must be digest-pinned."
        ),
    }
    result = subprocess.run(  # noqa: S603
        [BASH, str(_probe_path(tmp_path)), "check", PROBE_ID],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    assert result.stdout.splitlines()[0] == "CHECK applied=unchanged"
    payload = json.loads(result.stdout.splitlines()[1])
    assert result.stderr == ""
    assert payload == {
        "marker": VERSION,
        "ready": "False",
        "reason": "admission-refused",
        "verified": "True",
        "podExists": False,
        "policyAction": expected,
        "policyGeneration": 7,
    }
    assert "admission webhook" not in result.stdout
    assert len(result.stdout.splitlines()) == 2


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (
            'validatingpolicies.policies.kyverno.io "restrict-unit-images" is forbidden: '
            'User "system:serviceaccount:release-check:flux-applier" cannot patch resource '
            '"validatingpolicies" at the cluster scope',
            "forbidden",
        ),
        (
            'admission webhook "vpol.validate.kyverno.svc-fail" denied the request: '
            "Policy another-policy failed: restrict-unit-images",
            "other",
        ),
        ("reconciliation failed: another failure", "other"),
    ],
)
def test_release_admission_probe_maps_refusal_reasons(
    tmp_path: Path, message: str, reason: str
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _executable(fake_bin / "k3s", "#!/usr/bin/env bash\nprintf '{}\\n'\n")
    environment = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "PROBE_MESSAGE": message,
    }
    _executable(
        fake_bin / "k3s",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys

            if sys.argv[3] == "kustomization":
                print(json.dumps({"status": {"conditions": [{
                    "type": "Ready", "status": "False",
                    "message": os.environ["PROBE_MESSAGE"],
                }]}}))
            else:
                print("{}")
            """
        ),
    )
    result = subprocess.run(  # noqa: S603
        [BASH, str(_probe_path(tmp_path)), "check", PROBE_ID],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )
    assert json.loads(result.stdout.splitlines()[1])["reason"] == reason
    assert message not in result.stdout


def test_release_admission_probe_compares_and_removes_revision(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _executable(
        fake_bin / "k3s",
        "#!/usr/bin/env bash\n"
        'if [ "$3" = kustomization ]; then printf \'%s\\n\' "$KUSTOMIZATION"; '
        "else printf '{}\\n'; fi\n",
    )
    probe = _probe_path(tmp_path)
    environment = os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"}

    def run(action: str, revision: str) -> subprocess.CompletedProcess[str]:
        environment["KUSTOMIZATION"] = json.dumps(
            {"status": {"lastAppliedRevision": revision}} if revision else {}
        )
        return subprocess.run(  # noqa: S603
            [BASH, str(probe), action, PROBE_ID],
            capture_output=True,
            text=True,
            check=True,
            env=environment,
            timeout=10,
        )

    revision = "sha256:" + "a" * 64
    first = run("check", revision)
    state = tmp_path / "state" / f"{PROBE_ID}.revision"
    assert first.stdout.startswith("CHECK applied=unchanged\n")
    assert revision not in first.stdout
    assert state.read_text() == revision
    assert state.stat().st_mode & 0o777 == 0o600
    assert state.parent.stat().st_mode & 0o777 == 0o700
    assert run("check", "sha256:" + "b" * 64).stdout.startswith("CHECK applied=changed\n")
    assert run("check", "").stdout.startswith("CHECK applied=missing\n")
    run("remove", "")
    assert not state.exists()

    invalid = subprocess.run(  # noqa: S603
        [BASH, str(probe), "check", "../invalid"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
        check=False,
    )
    assert invalid.returncode == 2
    assert json.loads(invalid.stdout) == {"outcome": "arguments"}


def _command_environment(
    tmp_path: Path,
    *,
    failure_mode: str = "",
    missing_probes: bool = False,
    never_recovers: bool = False,
) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    state_path = tmp_path / "state.json"
    log_path = tmp_path / "azure.jsonl"
    summary = {
        "version": VERSION,
        "platformRepository": "oci://registry.azurecr.io/releases/platform",
        "releaseRepository": "oci://registry.azurecr.io/releases/local-zone",
        "platformArtefact": {"tag": VERSION, "digest": DIGEST},
        "releaseArtefact": {"tag": VERSION, "digest": DIGEST},
        "admissionProbeArtefacts": None
        if missing_probes
        else {
            "image": {"tag": f"{VERSION}-admission-image", "digest": DIGEST},
            "policy": {"tag": f"{VERSION}-admission-policy", "digest": DIGEST},
        },
    }
    configurations = [
        {
            "name": name,
            "complianceState": "Compliant",
            "properties": {
                "ociRepository": {
                    "url": "oci://registry.azurecr.io/releases/local-zone",
                    "repositoryRef": {"digest": DIGEST},
                    "verify": {"verificationConfig": {"cosign.pub": "public-key"}},
                }
            },
        }
        for name in ("release-workflow-host", "release-release-check")
    ]
    configurations.insert(
        0,
        {
            "name": "platform",
            "complianceState": "Compliant",
            "properties": {
                "ociRepository": {
                    "url": "oci://registry.azurecr.io/releases/platform",
                    "repositoryRef": {"tag": VERSION},
                    "verify": {"verificationConfig": {"cosign.pub": "platform-key"}},
                }
            },
        },
    )
    _executable(
        fake_bin / "az",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            state_path = Path(os.environ["AZ_STATE"])
            state = json.loads(state_path.read_text()) if state_path.exists() else {"updates": []}
            command_path = Path(os.environ["AZ_COMMAND_STATE"])
            commands = json.loads(command_path.read_text()) if command_path.exists() else {}
            with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as log:
                log.write(json.dumps(args) + "\\n")
            if args[:2] == ["resource", "list"]:
                print("[]")
                raise SystemExit(0)
            outputs = {
                "clusterConfigurationApplied": True,
                "identityMode": "workload-identity",
                "oidcIssuerUrl": "https://issuer.example",
                "clusterName": "arc-cp-r1a2b3c",
                "nodeName": "vm-cp-site-r1a2b3c-0",
                "platformVnetId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/"
                    "virtualNetworks/platform"
                ),
                "resolverInboundIp": "10.40.1.34",
                "privateEndpointPrefix": "10.40.2.0/24",
                "keyVaultId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.KeyVault/"
                    "vaults/kv-test"
                ),
                "keyVaultName": "kv-test",
                "logAnalyticsWorkspaceId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.OperationalInsights/"
                    "workspaces/logs"
                ),
                "serviceBusHost": "bus.example",
                "registryDataHost": "registry-data.example",
                "queueIds": {"l2c-test": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ServiceBus/"
                    "namespaces/bus/queues/l2c-test"
                )},
                "registryId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ContainerRegistry/"
                    "registries/registry"
                ),
                "registryLoginServer": "registry.azurecr.io",
                "pullTokenName": "registry-pull",
                "buildIdentityClientId": "11111111-2222-3333-4444-555555555555",
                "buildMachineName": "vm-build",
                "cloudVnetId": (
                    "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.Network/"
                    "virtualNetworks/cloud"
                ),
            }
            if args[:3] == ["stack", "group", "show"]:
                deployment_id = f"/deployments/deployment-{len(state['updates'])}"
                query = args[args.index("--query") + 1] if "--query" in args else None
                if query is None:
                    print(json.dumps({"provisioningState": "Succeeded",
                                      "deploymentId": deployment_id}))
                elif query == "deploymentId":
                    print(deployment_id)
                elif query == "provisioningState":
                    print("Succeeded")
                elif query == "tags.generation":
                    print("g1")
                elif query == "tags.createdAt":
                    print("2026-12-01T00:00:00Z")
                elif query == "outputs":
                    print(json.dumps({key: {"value": value} for key, value in outputs.items()}))
                elif query.startswith("outputs."):
                    key = query.removeprefix("outputs.").removesuffix(".value")
                    print(json.dumps(outputs[key]))
            elif args[:2] == ["account", "show"]:
                print("test-tenant" if "tenantId" in args else "test-subscription")
            elif args[:2] == ["vm", "list"]:
                print(json.dumps([{"name": "vm-cp-site-r1a2b3c-0"}]))
            elif args[:3] == ["vm", "get-instance-view", "--resource-group"]:
                print("PowerState/running")
            elif args[:3] == ["k8s-configuration", "flux", "list"]:
                configs = json.loads(os.environ["AZ_CONFIGS"])
                overrides = state["updates"][-1] if state["updates"] else {}
                stuck = len(state["updates"]) >= 2 and os.environ["AZ_NEVER_RECOVERS"] == "1"
                if overrides or stuck:
                    for item in configs:
                        if item["name"] == "release-release-check":
                            item["complianceState"] = "Non-compliant"
                print(json.dumps(configs))
            elif args[:3] == ["vm", "run-command", "show"]:
                command = commands.get(args[args.index("--run-command-name") + 1])
                if command is None:
                    print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
                    raise SystemExit(1)
                print(json.dumps({
                    "tags": {"cp-script-hash": command["hash"]},
                    "properties": {"provisioningState": "Succeeded", "instanceView": {
                        "executionState": "Succeeded", "exitCode": 0,
                        "output": command["output"], "error": "",
                    }},
                }))
            elif args[:3] == ["vm", "run-command", "create"]:
                run_name = args[args.index("--run-command-name") + 1]
                if run_name == "cp-release-admission-version":
                    stdout = "RELEASE_FIELD version=" + os.environ["AZ_VERSION"]
                elif run_name == "cp-release-admission-probe":
                    overrides = state["updates"][-1] if state["updates"] else {}
                    tag = overrides.get("release-check", {}).get("tag")
                    mode = os.environ.get("AZ_FAILURE_MODE", "")
                    payload = {
                        "marker": os.environ["AZ_VERSION"],
                        "ready": "True",
                        "reason": "other",
                        "verified": "True",
                        "podExists": False,
                        "policyAction": "Deny",
                        "policyGeneration": 7,
                    }
                    applied = "unchanged"
                    if tag and tag.endswith("-admission-image"):
                        if mode == "image-applied":
                            payload.update(marker=tag, podExists=True)
                            applied = "changed"
                        elif mode == "image-wrong-reason":
                            payload.update(ready="False", reason="other")
                        else:
                            payload.update(ready="False", reason="admission-refused")
                    elif tag and tag.endswith("-admission-policy"):
                        if mode == "policy-applied":
                            payload.update(
                                marker=tag, policyAction="Audit",
                                policyGeneration=8,
                            )
                            applied = "changed"
                        elif mode == "policy-wrong-reason":
                            payload.update(ready="False", reason="other")
                        else:
                            payload.update(ready="False", reason="forbidden")
                    stdout = "CHECK applied=" + applied + "\\n" + json.dumps(
                        payload, separators=(",", ":")
                    )
                elif run_name == "cp-release-admission-probe-remove":
                    stdout = '{"outcome":"removed"}'
                else:
                    summary = json.loads(os.environ["AZ_SUMMARY"])
                    markers = [
                        "RELEASE_FIELD version=" + summary["version"],
                        "CHECK tags=ok",
                        "CHECK repositories=ok",
                        "RELEASE_DIGEST platform=" + summary["platformArtefact"]["digest"],
                        "RELEASE_DIGEST release=" + summary["releaseArtefact"]["digest"],
                    ]
                    probes = summary.get("admissionProbeArtefacts")
                    if probes:
                        for name in ("image", "policy"):
                            if probes.get(name) is not None:
                                markers.append(
                                    "RELEASE_DIGEST admission-" + name + "="
                                    + probes[name]["digest"]
                                )
                    markers.extend([
                        "PUBLIC_KEY_SPKI platform=" + os.environ["AZ_PUBLIC_KEY_SPKI"],
                        "PUBLIC_KEY_SPKI release=" + os.environ["AZ_PUBLIC_KEY_SPKI"],
                    ])
                    stdout = "\\n".join(markers)
                commands[run_name] = {
                    "hash": args[args.index("--tags") + 1].split("=", 1)[1],
                    "output": stdout,
                }
                command_path.write_text(json.dumps(commands))
            elif args[:3] == ["vm", "run-command", "delete"]:
                commands.pop(args[args.index("--run-command-name") + 1], None)
                command_path.write_text(json.dumps(commands))
            elif args[:3] == ["stack", "group", "create"]:
                parameter_arg = next(arg for arg in args if arg.startswith("@"))
                parameters = json.loads(Path(parameter_arg[1:]).read_text())
                overrides = parameters["parameters"]["releaseArtefactOverrides"]["value"]
                state["updates"].append(overrides)
                state_path.write_text(json.dumps(state))
            else:
                raise SystemExit("unexpected fake az command: " + " ".join(args))
            """
        ),
    )
    _executable(
        fake_bin / "bicep",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os

            parameters = {"parameters": {"releaseArtefactOverrides": {
                "value": json.loads(os.environ["CP_RELEASE_ARTEFACT_OVERRIDES"])
            }}}
            print(json.dumps({"parametersJson": json.dumps(parameters)}))
            """
        ),
    )
    renderer = tmp_path / "render.sh"
    _executable(renderer, "#!/usr/bin/env bash\nprintf '#cloud-config\\n'\n")
    env = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
        "AZ_STATE": str(state_path),
        "AZ_COMMAND_STATE": str(tmp_path / "run-commands.json"),
        "AZ_LOG": str(log_path),
        "AZ_CONFIGS": json.dumps(configurations),
        "AZ_SUMMARY": json.dumps(summary),
        "AZ_PUBLIC_KEY_SPKI": PUBLIC_KEY_SPKI,
        "AZ_VERSION": VERSION,
        "AZ_FAILURE_MODE": failure_mode,
        "AZ_NEVER_RECOVERS": "1" if never_recovers else "0",
        "CP_FIRST_BOOT_RENDERER": str(renderer),
    }
    return env, state_path


def _run_command(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), *arguments],
        capture_output=True,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


def test_release_admission_check_overrides_each_probe_and_restores(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path)
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| release applied | Applied |" in result.stdout
    assert "| other unit's image refused | Refused |" in result.stdout
    assert "| admission policy change refused | Refused |" in result.stdout
    assert "| configuration restored | Restored |" in result.stdout
    for internal_message in ("admission webhook", "validatingpolicies", "forbidden", "Flux"):
        assert internal_message not in result.stdout
    assert json.loads(state_path.read_text())["updates"] == [
        {"release-check": {"tag": f"{VERSION}-admission-image"}},
        {},
        {"release-check": {"tag": f"{VERSION}-admission-policy"}},
        {},
    ]
    _assert_probe_removed(environment)


def _assert_probe_removed(environment: dict[str, str]) -> None:
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    calls = [
        call
        for call in calls
        if call[:3] == ["vm", "run-command", "create"]
        and call[call.index("--run-command-name") + 1]
        in {"cp-release-admission-probe", "cp-release-admission-probe-remove"}
    ]
    checks = [call for call in calls if "action=check" in call]
    removes = [call for call in calls if "action=remove" in call]
    assert checks and len(removes) == 1
    ids = {arg for call in calls for arg in call if arg.startswith("probe=")}
    assert len(ids) == 1


@pytest.mark.parametrize(
    ("failure_mode", "expected_message"),
    [
        ("image-applied", "probe was applied"),
        ("policy-applied", "protected state"),
        ("image-wrong-reason", "unexpected reason"),
    ],
)
def test_release_admission_check_fails_unsafe_or_unexpected_probe(
    tmp_path: Path, failure_mode: str, expected_message: str
) -> None:
    environment, state_path = _command_environment(tmp_path, failure_mode=failure_mode)
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 1
    assert expected_message in result.stdout
    updates = json.loads(state_path.read_text())["updates"]
    assert updates[0] == {"release-check": {"tag": f"{VERSION}-admission-image"}}
    assert updates[1] == {}
    if failure_mode == "policy-applied":
        assert updates[2] == {"release-check": {"tag": f"{VERSION}-admission-policy"}}
        assert updates[3] == {}
    assert "| configuration restored | Restored |" in result.stdout
    _assert_probe_removed(environment)


def test_release_admission_check_reports_flux_state_when_recovery_times_out(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path, never_recovers=True)
    environment["ADMISSION_RESTORE_SECONDS"] = "0"
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 1
    assert "Timed out waiting for the release configuration to recover." in result.stdout
    assert "Flux platform: Compliant (0 objects)" in result.stdout
    assert "Flux release-release-check: Non-compliant (0 objects)" in result.stdout
    source_state = (
        "Release check source: ready True, reason other, verified True, probe pod false, "
        "admission policy Deny"
    )
    assert source_state in result.stdout
    assert "| other unit's image refused | Refused |" in result.stdout
    assert "| configuration restored | Timed out or failed |" in result.stdout
    assert json.loads(state_path.read_text())["updates"] == [
        {"release-check": {"tag": f"{VERSION}-admission-image"}},
        {},
    ]


def test_release_admission_check_requires_new_release_summary(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path, missing_probes=True)
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 1
    assert "build a new release" in result.stdout
    assert not state_path.exists()
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    version_create = next(
        call
        for call in calls
        if call[:3] == ["vm", "run-command", "create"] and "cp-release-admission-version" in call
    )
    assert version_create[version_create.index("--script") + 1].startswith("#!/usr/bin/env bash\n")
    assert not any(
        call[:3] == ["vm", "run-command", "create"] and "cp-release-admission-probe" in call
        for call in calls
    )


@pytest.mark.parametrize("admission", [None, {}])
def test_release_admission_check_refuses_empty_admission_summary(
    tmp_path: Path, admission: dict[str, object] | None
) -> None:
    environment, state_path = _command_environment(tmp_path, missing_probes=True)
    summary = json.loads(environment["AZ_SUMMARY"])
    summary["admissionProbeArtefacts"] = admission
    environment["AZ_SUMMARY"] = json.dumps(summary)
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 1
    assert "The release has no admission probe copies; build a new release." in result.stdout
    assert not state_path.exists()


def test_release_admission_check_rejects_invalid_state_version(tmp_path: Path) -> None:
    environment, _ = _command_environment(tmp_path)
    environment["AZ_VERSION"] = "1.2.3.4"
    result = _run_command(environment, "r1a2b3c")
    assert result.returncode == 1
    assert "The site release marker is unavailable." in result.stdout
    assert "Invalid release version." not in result.stdout + result.stderr


def test_release_admission_check_rejects_wrong_arguments_before_azure(
    tmp_path: Path,
) -> None:
    environment, _ = _command_environment(tmp_path)
    result = _run_command(environment, "invalid")
    assert result.returncode == 1
    assert "Invalid site run ID" in result.stdout
    assert not (tmp_path / "azure.jsonl").exists()
