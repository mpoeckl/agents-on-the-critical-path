from __future__ import annotations

import json
import os
import shutil
import subprocess  # noqa: S404
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "scripts/tier-a/release_signature_check.sh"
COMMAND = ROOT / "scripts/azure-ops.d/release-signature-check.sh"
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


def test_release_signature_probe_prints_only_selected_status_fields(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True)
    _executable(
        fake_bin / "k3s",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import sys

            args = sys.argv[1:]
            assert args[0:2] == ["kubectl", "get"]
            assert args[args.index("-n") + 1] == "release-check"
            name = args[2]
            if name == "kustomization":
                assert args[3] == "release-release-check-workload"
            values = {
                "ocirepository": {
                    "status": {
                        "conditions": [
                            {"type": "Ready", "status": "False", "reason": "VerificationFailed"},
                            {"type": "SourceVerified", "status": "False"},
                        ]
                    }
                },
                "kustomization": {"status": {"lastAppliedRevision": "sha256:applied"}},
                "configmap": {"data": {"version": "0123456-42"}},
            }
            print(json.dumps(values[name]))
            """
        ),
    )
    environment = os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"}
    result = subprocess.run(  # noqa: S603
        [BASH, str(_probe_path(tmp_path)), "check", PROBE_ID],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )
    assert result.stderr == ""
    assert result.stdout == (
        'CHECK applied=unchanged\n{"marker":"0123456-42",'
        '"ready":"False","reason":"VerificationFailed","verified":"False","failure":"other"}\n'
    )
    assert len(result.stdout.splitlines()) == 2
    assert "jq" not in PROBE.read_text(encoding="utf-8")


def test_release_signature_probe_uses_null_for_missing_status_values(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _executable(
        fake_bin / "k3s",
        "#!/usr/bin/env bash\nprintf '{}\\n'\n",
    )
    result = subprocess.run(  # noqa: S603
        [BASH, str(_probe_path(tmp_path)), "check", PROBE_ID],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"},
        timeout=10,
    )
    assert result.stdout.splitlines()[0] == "CHECK applied=missing"
    assert json.loads(result.stdout.splitlines()[1]) == {
        "marker": None,
        "ready": None,
        "reason": None,
        "verified": None,
        "failure": None,
    }


def test_release_signature_probe_compares_and_removes_revision(tmp_path: Path) -> None:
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


def _probe_failure(tmp_path: Path, message: str) -> str | None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    source = {
        "status": {
            "conditions": [
                {"type": "Ready", "status": "False", "reason": "VerificationError"},
                {"type": "SourceVerified", "status": "False", "message": message},
            ],
        },
    }
    _executable(
        fake_bin / "k3s",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import os
            import sys

            print(os.environ["SOURCE"] if sys.argv[3] == "ocirepository" else "{}")
            """
        ),
    )
    environment = os.environ | {"PATH": f"{fake_bin}:{os.environ['PATH']}"}
    environment["SOURCE"] = json.dumps(source)
    result = subprocess.run(  # noqa: S603
        [BASH, str(_probe_path(tmp_path)), "check", PROBE_ID],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
        timeout=10,
    )
    assert message not in result.stdout
    return json.loads(result.stdout.splitlines()[1])["failure"]


def test_release_signature_probe_classifies_a_missing_signature(tmp_path: Path) -> None:
    message = "failed to verify the signature using provider 'cosign': no matching signatures"
    assert _probe_failure(tmp_path, message) == "no-matching-signatures"


def test_release_signature_probe_classifies_an_unreadable_key(tmp_path: Path) -> None:
    message = "failed to verify the signature using provider 'cosign': PEM decoding failed"
    assert _probe_failure(tmp_path, message) == "key-invalid"


def test_release_signature_check_refuses_invalid_run_before_azure(
    tmp_path: Path,
) -> None:
    log = tmp_path / "azure.log"
    fake_az = tmp_path / "az"
    _executable(fake_az, '#!/usr/bin/env bash\necho called >>"$AZ_LOG"\n')
    result = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "invalid"],
        capture_output=True,
        text=True,
        env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "AZ_LOG": str(log)},
        timeout=10,
    )
    assert result.returncode == 1
    assert "Invalid site run ID" in result.stdout
    assert not log.exists()


def _command_environment(
    tmp_path: Path,
    *,
    marker_invalid: bool = False,
    missing_copy: bool = False,
    stack_state: str = "Succeeded",
    missing_release_check: bool = False,
    initial_unready: bool = False,
    never_recovers: bool = False,
) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True)
    state_path = tmp_path / "state.json"
    log_path = tmp_path / "azure.jsonl"
    summary = {
        "version": VERSION,
        "platformRepository": "oci://registry.azurecr.io/releases/platform",
        "releaseRepository": "oci://registry.azurecr.io/releases/local-zone",
        "platformArtefact": {"tag": VERSION, "digest": DIGEST},
        "releaseArtefact": {"tag": VERSION, "digest": DIGEST},
        "invalidReleaseArtefact": None
        if missing_copy
        else {"tag": f"{VERSION}-invalid", "digest": DIGEST},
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
    if missing_release_check:
        configurations.pop()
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
    azure = f"""#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
state_file = Path(os.environ["AZ_STATE"])
command_file = state_file.with_name("run-command.json")
if state_file.exists():
    state = json.loads(state_file.read_text())
else:
    state = {{"updates": [], "probes": 0}}
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")

if args[:2] == ["resource", "list"]:
    print("[]")
    raise SystemExit(0)

outputs = {{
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
    "queueIds": {{"l2c-test": (
        "/subscriptions/sub/resourceGroups/rg/providers/Microsoft.ServiceBus/"
        "namespaces/bus/queues/l2c-test"
    )}},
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
}}
if args[:3] == ["stack", "group", "show"]:
    deployment_id = f"/deployments/deployment-{{len(state['updates'])}}"
    query = args[args.index("--query") + 1] if "--query" in args else None
    if query is None:
        print(json.dumps({{"provisioningState": os.environ["AZ_STACK_STATE"],
                          "deploymentId": deployment_id}}))
    elif query == "deploymentId":
        print(deployment_id)
    elif query == "provisioningState":
        print(os.environ["AZ_STACK_STATE"])
    elif query == "tags.generation":
        print("g1")
    elif query == "tags.createdAt":
        print("2026-12-01T00:00:00Z")
    elif query == "outputs":
        print(json.dumps({{key: {{"value": value}} for key, value in outputs.items()}}))
    elif query.startswith("outputs."):
        key = query.removeprefix("outputs.").removesuffix(".value")
        print(json.dumps(outputs[key]))
elif args[:2] == ["account", "show"]:
    print("test-tenant" if "tenantId" in args else "test-subscription")
elif args[:2] == ["vm", "list"]:
    print(json.dumps([{{"name": "vm-cp-site-r1a2b3c-0"}}]))
elif args[:3] == ["vm", "get-instance-view", "--resource-group"]:
    print("PowerState/running")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    configs = json.loads(os.environ["AZ_CONFIGS"])
    stuck = len(state["updates"]) >= 2 and os.environ["AZ_NEVER_RECOVERS"] == "1"
    if len(state["updates"]) == 1 or stuck:
        for item in configs:
            if item["name"] == "release-release-check":
                item["complianceState"] = "Non-compliant"
    print(json.dumps(configs))
elif args[:3] == ["vm", "run-command", "show"]:
    if not command_file.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    command = json.loads(command_file.read_text())
    print(json.dumps({{
        "tags": {{"cp-script-hash": command["hash"]}},
        "properties": {{"provisioningState": "Succeeded", "instanceView": {{
            "executionState": "Succeeded", "exitCode": 0,
            "output": command["output"], "error": "",
        }}}},
    }}))
elif args[:3] == ["vm", "run-command", "create"]:
    run_name = args[args.index("--run-command-name") + 1]
    if run_name == "cp-release-signature-probe":
        state["probes"] += 1
        invalid_phase = len(state["updates"]) == 1
        not_ready = invalid_phase or (
            not state["updates"] and os.environ["AZ_INITIAL_UNREADY"] == "1"
        ) or (len(state["updates"]) >= 2 and os.environ["AZ_NEVER_RECOVERS"] == "1")
        marker = (
            "{VERSION}-invalid"
            if invalid_phase and os.environ["AZ_MARKER_INVALID"] == "1"
            else "{VERSION}"
        )
        payload = {{
            "marker": marker,
            "ready": "False" if not_ready else "True",
            "reason": (
                "VerificationFailed"
                if invalid_phase
                else "NotReady"
                if not_ready
                else "Succeeded"
            ),
            "verified": "False" if invalid_phase else "True",
            "failure": "no-matching-signatures" if invalid_phase else None,
        }}
        stdout = "CHECK applied=unchanged\\n" + json.dumps(payload, separators=(",", ":"))
    elif run_name == "cp-release-signature-probe-remove":
        stdout = '{{"outcome":"removed"}}'
    else:
        summary = json.loads(os.environ["AZ_SUMMARY"])
        markers = [
            "RELEASE_FIELD version=" + summary["version"],
            "CHECK tags=ok",
            "CHECK repositories=ok",
            "RELEASE_DIGEST platform=" + summary["platformArtefact"]["digest"],
            "RELEASE_DIGEST release=" + summary["releaseArtefact"]["digest"],
        ]
        if summary.get("invalidReleaseArtefact") is not None:
            markers.append(
                "RELEASE_DIGEST invalid-release="
                + summary["invalidReleaseArtefact"]["digest"]
            )
        markers.extend([
            "PUBLIC_KEY_SPKI platform=" + os.environ["AZ_PUBLIC_KEY_SPKI"],
            "PUBLIC_KEY_SPKI release=" + os.environ["AZ_PUBLIC_KEY_SPKI"],
        ])
        stdout = "\\n".join(markers)
    command = {{
        "hash": args[args.index("--tags") + 1].split("=", 1)[1],
        "output": stdout,
    }}
    command_file.write_text(json.dumps(command))
elif args[:3] == ["vm", "run-command", "delete"]:
    command_file.unlink(missing_ok=True)
elif args[:3] == ["stack", "group", "create"]:
    parameter_arg = next(arg for arg in args if arg.startswith("@"))
    parameters = json.loads(Path(parameter_arg[1:]).read_text())
    overrides = parameters["parameters"]["releaseArtefactOverrides"]["value"]
    state["updates"].append(overrides)
    state_file.write_text(json.dumps(state))
else:
    raise SystemExit("unexpected fake az command: " + " ".join(args))
"""
    _executable(fake_bin / "az", azure)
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
    environment = os.environ | {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
        "AZ_STACK_STATE": stack_state,
        "AZ_MARKER_INVALID": "1" if marker_invalid else "0",
        "AZ_INITIAL_UNREADY": "1" if initial_unready else "0",
        "AZ_NEVER_RECOVERS": "1" if never_recovers else "0",
        "AZ_STATE": str(state_path),
        "AZ_LOG": str(log_path),
        "AZ_CONFIGS": json.dumps(configurations),
        "AZ_SUMMARY": json.dumps(summary),
        "AZ_PUBLIC_KEY_SPKI": PUBLIC_KEY_SPKI,
        "CP_FIRST_BOOT_RENDERER": str(renderer),
    }
    return environment, state_path


def test_release_signature_check_overrides_then_restores_configuration(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path)
    result = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| release applied | Applied |" in result.stdout
    assert "| invalid copy refused | Refused |" in result.stdout
    assert "| marker unchanged | Unchanged |" in result.stdout
    assert "| configuration restored | Restored |" in result.stdout
    assert "r1a2b3c" not in result.stdout
    assert "Flux" not in result.stdout
    state = json.loads(state_path.read_text())
    assert state["updates"] == [
        {"release-check": {"tag": f"{VERSION}-invalid"}},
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
        in {"cp-release-signature-probe", "cp-release-signature-probe-remove"}
    ]
    checks = [call for call in calls if "action=check" in call]
    removes = [call for call in calls if "action=remove" in call]
    assert checks and len(removes) == 1
    ids = {arg for call in calls for arg in call if arg.startswith("probe=")}
    assert len(ids) == 1


def test_release_signature_check_reports_flux_state_when_recovery_times_out(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path, never_recovers=True)
    environment["SIGNATURE_RESTORE_SECONDS"] = "0"
    result = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Timed out waiting for the release configuration to recover." in result.stdout
    assert "Flux platform: Compliant (0 objects)" in result.stdout
    assert "Flux release-release-check: Non-compliant (0 objects)" in result.stdout
    assert "Release check source: ready False, reason NotReady, verified True" in result.stdout
    assert "| configuration restored | Timed out or failed |" in result.stdout
    assert json.loads(state_path.read_text())["updates"] == [
        {"release-check": {"tag": f"{VERSION}-invalid"}},
        {},
    ]


def test_release_signature_check_fails_if_invalid_marker_is_applied_and_restores(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path, marker_invalid=True)
    result = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 1
    assert "A release with an invalid signature was applied." in result.stdout
    assert json.loads(state_path.read_text())["updates"] == [
        {"release-check": {"tag": f"{VERSION}-invalid"}},
        {},
    ]
    _assert_probe_removed(environment)


def test_release_signature_check_refuses_stack_and_legacy_release(
    tmp_path: Path,
) -> None:
    environment, state_path = _command_environment(tmp_path, stack_state="Failed")
    failed_stack = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert failed_stack.returncode == 1
    assert "site stack must have succeeded" in failed_stack.stdout
    assert not state_path.exists()

    legacy_env, legacy_state = _command_environment(tmp_path / "legacy", missing_copy=True)
    legacy = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=legacy_env,
        timeout=30,
    )
    assert legacy.returncode == 1
    assert "The release has no invalid copy; build a new release." in legacy.stdout
    assert not legacy_state.exists()

    missing_env, missing_state = _command_environment(
        tmp_path / "missing-config", missing_release_check=True
    )
    missing = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=missing_env,
        timeout=30,
    )
    assert missing.returncode == 1
    assert "site has no release configuration" in missing.stdout
    assert not missing_state.exists()

    unready_env, unready_state = _command_environment(tmp_path / "unready", initial_unready=True)
    unready = subprocess.run(  # noqa: S603
        [BASH, str(COMMAND), "r1a2b3c"],
        capture_output=True,
        text=True,
        env=unready_env,
        timeout=30,
    )
    assert unready.returncode == 1
    assert "deployed release is not ready or verified" in unready.stdout
    assert not unready_state.exists()
