# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode, urlsafe_b64encode
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

import pytest

from tests.infra.test_platform_layer import fake_az as platform_az_fixture  # noqa: F401
from tests.infra.test_platform_layer import (
    hold_build_machine_lease,
    read_az_calls,
    release_build_machine_lease,
    run_azure,
)
from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "infra/platform"


@pytest.fixture
def build_az(request: pytest.FixtureRequest) -> tuple[dict[str, str], Path]:
    env, log = request.getfixturevalue("platform_az_fixture")
    return env, log


def build_module() -> dict[str, Any]:
    bicep = require_tool("bicep")
    try:
        result = subprocess.run(
            [bicep, "build", "--stdout", str(PLATFORM / "modules/build-machine.bicep")],
            capture_output=True,
            check=False,
            text=True,
            timeout=20,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("Bicep AVM restore timed out.")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_build_machine_module_parameters() -> None:
    template = build_module()
    resources = template["resources"]
    if isinstance(resources, dict):
        resources = resources.values()
    deployment = next(
        resource for resource in resources if resource["type"] == "Microsoft.Resources/deployments"
    )
    params = {name: item["value"] for name, item in deployment["properties"]["parameters"].items()}
    assert params["name"] == "[format('vm-{0}-build', parameters('namePrefix'))]"
    assert params["computerName"] == "build"
    assert params["adminUsername"] == "builder"
    assert params["disablePasswordAuthentication"] is True
    key_data = params["publicKeys"][0]["keyData"]
    variable = re.fullmatch(r"\[variables\('([^']+)'\)\]", key_data)
    if variable:
        key_data = template["variables"][variable.group(1)]
    assert key_data == (PLATFORM / "build-machine-lock.pub").read_text(encoding="utf-8")
    assert params["publicKeys"][0]["path"] == "/home/builder/.ssh/authorized_keys"
    assert params["managedIdentities"] == {
        "userAssignedResourceIds": ["[parameters('buildIdentityId')]"]
    }
    assert params["nicConfigurations"] == [
        {
            "enableAcceleratedNetworking": True,
            "ipConfigurations": [
                {"name": "ipconfig", "subnetResourceId": "[parameters('buildSubnetId')]"}
            ],
            "nicSuffix": "-nic",
        }
    ]
    assert params["osDisk"]["diskSizeGB"] == 128
    assert params["osDisk"]["deleteOption"] == "Delete"
    assert params["osDisk"]["managedDisk"]["storageAccountType"] == "Premium_LRS"
    assert params["bootDiagnostics"] is True
    assert params["securityType"] == "TrustedLaunch"
    assert params["secureBootEnabled"] is True
    assert params["vTpmEnabled"] is True
    assert params["imageReference"] == "[parameters('buildMachineImage')]"
    assert not any(name.startswith("extension") for name in params)
    assert "name" in template["outputs"]


@pytest.mark.parametrize(
    ("state", "deallocate"),
    [
        ("PowerState/running", True),
        ("PowerState/stopped", True),
        ("PowerState/deallocated", False),
    ],
)
def test_platform_up_deallocates_build_machine(
    build_az: tuple[dict[str, str], Path], state: str, deallocate: bool
) -> None:
    env, log = build_az
    env["AZ_VM_STATE"] = state
    result = run_azure("platform-up", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "build machine power state" in result.stdout
    assert "deallocated" in result.stdout
    calls = read_az_calls(log)
    commands = [call for call in calls if call[:2] == ["vm", "deallocate"]]
    assert bool(commands) is deallocate
    if commands:
        assert "vm-cp-build" in commands[0]


def test_platform_up_continues_when_run_command_inventory_says_machine_is_missing(
    build_az: tuple[dict[str, str], Path],
) -> None:
    env, log = build_az
    env["AZ_RUN_COMMAND_LIST_NOT_FOUND"] = "1"

    result = run_azure("platform-up", env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "ResourceNotFound" not in result.stdout + result.stderr
    assert any(call[:3] == ["stack", "group", "create"] for call in read_az_calls(log))


@pytest.mark.parametrize("command", ["platform-up", "platform-down"])
def test_platform_commands_refuse_a_busy_build_machine_lease_before_mutation(
    build_az: tuple[dict[str, str], Path], command: str
) -> None:
    env, log = build_az
    holder = hold_build_machine_lease(env, "vm-cp-build")
    try:
        result = run_azure(command, env)
    finally:
        release_build_machine_lease(holder)

    assert result.returncode == 75, result.stdout + result.stderr
    assert "already leased by another local command" in result.stdout + result.stderr
    forbidden = {
        ("stack", "group", "create"),
        ("stack", "group", "delete"),
        ("vm", "deallocate"),
        ("vm", "run-command", "create"),
    }
    assert not any(
        tuple(call[: len(prefix)]) == prefix for call in read_az_calls(log) for prefix in forbidden
    )


@pytest.mark.parametrize("failure", ["missing", "unknown", "deallocate"])
def test_platform_up_fails_closed_for_machine_errors(
    build_az: tuple[dict[str, str], Path], failure: str
) -> None:
    env, log = build_az
    if failure == "missing":
        outputs = json.loads(env["AZ_STACK_OUTPUTS"])
        del outputs["buildMachineName"]
        env["AZ_STACK_OUTPUTS"] = json.dumps(outputs)
    elif failure == "unknown":
        env["AZ_VM_STATE"] = "None"
    else:
        env["AZ_DEALLOCATE_FAIL"] = "1"
    result = run_azure("platform-up", env)
    assert result.returncode != 0
    assert "build machine" in result.stdout.lower()
    if failure != "deallocate":
        assert not any(call[:2] == ["vm", "deallocate"] for call in read_az_calls(log))


@pytest.fixture
def mirror_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log = tmp_path / "calls"
    az = tmp_path / "az"
    python = tmp_path / "python3"
    python.write_text(
        """#!/usr/bin/python3
import json, os, sys
if len(sys.argv) < 2 or not sys.argv[1].endswith("/mirror-arm.py"):
    os.execv("/usr/bin/python3", ["/usr/bin/python3"] + sys.argv[1:])
request = json.load(sys.stdin)
action = request["action"]
with open(os.environ["MIRROR_LOG"], "a") as log:
    log.write(json.dumps(["arm", action, request.get("source"), request.get("mirror")]) + "\\n")
if action == "start":
    if (os.environ.get("MIRROR_IMPORT_REDACTED_RETRY")
            and not os.path.exists(os.environ["MIRROR_IMPORT_RETRIED"])):
        open(os.environ["MIRROR_IMPORT_RETRIED"], "w").close()
        print("ERROR: (Too<redacted>Requests) retry the import", file=sys.stderr)
        sys.exit(10)
    if (os.environ.get("MIRROR_CONFLICT_ONCE")
            and not os.path.exists(os.environ["MIRROR_THROTTLED"])):
        open(os.environ["MIRROR_THROTTLED"], "w").close()
        print(json.dumps({"state": "conflict"}))
        sys.exit(0)
    if (os.environ.get("MIRROR_RETRY_START_THROTTLE")
            and os.path.exists(os.environ["MIRROR_IMPORT_RETRIED"])
            and not os.path.exists(os.environ["MIRROR_THROTTLED"])):
        open(os.environ["MIRROR_THROTTLED"], "w").close()
        print("ERROR: (TooManyRequests) retry the import", file=sys.stderr)
        sys.exit(1)
    if (os.environ.get("MIRROR_IMPORT_RETRY_ONCE")
            and not os.path.exists(os.environ["MIRROR_IMPORT_RETRIED"])):
        open(os.environ["MIRROR_IMPORT_RETRIED"], "w").close()
        print("ERROR: (TooManyRequests) retry the import", file=sys.stderr)
        sys.exit(1)
    if os.environ.get("MIRROR_IMPORT_FAIL"):
        error = os.environ.get("MIRROR_IMPORT_ERROR", "ERROR: (ImportFailed) failed")
        if "operation is in progress" in error.lower():
            open(os.environ["MIRROR_IMPORTED"], "w").close()
            print(json.dumps({"state": "conflict"}))
            sys.exit(0)
        print(error, file=sys.stderr)
        sys.exit(1)
    if not os.environ.get("MIRROR_OUTCOME"):
        open(os.environ["MIRROR_IMPORTED"], "w").close()
    print(json.dumps({"state": "running", "url": "https://management.azure.com/operation",
                      "kind": "async"}))
else:
    outcome = os.environ["MIRROR_OUTCOME"]
    if outcome == "poll-retry" and not os.path.exists(os.environ["MIRROR_IMPORT_RETRIED"]):
        open(os.environ["MIRROR_IMPORT_RETRIED"], "w").close()
        print("ERROR: (TooManyRequests) retry the poll", file=sys.stderr)
        sys.exit(10)
    if outcome == "transient" and not os.path.exists(os.environ["MIRROR_IMPORT_RETRIED"]):
        open(os.environ["MIRROR_IMPORT_RETRIED"], "w").close()
        print(json.dumps({"state": "failed", "code": "ServiceUnavailable"}))
    elif outcome == "unauthorized":
        print(json.dumps({"state": "failed", "code": "Unauthorized"}))
    elif outcome == "running":
        print(json.dumps({"state": "running"}))
    else:
        open(os.environ["MIRROR_IMPORTED"], "w").close()
        print(json.dumps({"state": "succeeded"}))
""",
        encoding="utf-8",
    )
    python.chmod(0o755)
    az.write_text(
        """#!/usr/bin/env python3
import base64, json, os, sys
args = sys.argv[1:]
with open(os.environ["MIRROR_LOG"], "a") as log:
    log.write(json.dumps(args[:3] if args[:2] == ["vm", "run-command"] else args) + "\\n")
if args[:2] == ["resource", "list"]:
    present = os.environ.get("MIRROR_LIST_COMMAND") and os.path.exists(os.environ["MIRROR_RESULT"])
    print(json.dumps([{"id": "/virtualMachines/vm-cp-build/runCommands/cp-mirror-images",
                       "name": "cp-mirror-images"}] if present else []))
elif args[:3] == ["stack", "group", "show"]:
    print(json.dumps({"registryLoginServer": {"value": "example.azurecr.io"},
                      "registryId": {"value": "/subscriptions/12345678-9abc-4def-8123-456789abcdef/"
                                     "resourceGroups/rg-test/providers/Microsoft.ContainerRegistry/"
                                     "registries/example"},
                      "buildMachineName": {"value": "vm-cp-build"},
                      "buildIdentityClientId": {"value": "12345678-9abc-4def-8123-456789abcdef"}}))
elif args[:2] == ["vm", "get-instance-view"]:
    print(os.environ.get("MIRROR_STATE", "PowerState/deallocated"))
elif args[:3] == ["vm", "run-command", "show"]:
    if not os.path.exists(os.environ["MIRROR_RESULT"]):
        print("ERROR: (ResourceNotFound) absent", file=sys.stderr)
        sys.exit(1)
    with open(os.environ["MIRROR_RESULT"]) as result:
        output = result.read()
    if os.environ.get("MIRROR_RUN_PENDING"):
        print(json.dumps({"provisioningState": "Succeeded",
            "instanceView": {"executionState": os.environ["MIRROR_RUN_PENDING"]}}))
        sys.exit(0)
    if (os.environ.get("MIRROR_RUN_PENDING_ONCE")
            and not os.path.exists(os.environ["MIRROR_RUN_PENDING_ONCE"])):
        open(os.environ["MIRROR_RUN_PENDING_ONCE"], "w").close()
        print(json.dumps({"provisioningState": "Succeeded",
            "instanceView": {"executionState": "Running"}}))
        sys.exit(0)
    print(json.dumps({"provisioningState": "Succeeded",
        "instanceView": {"executionState": "Succeeded", "exitCode": 0, "output": output}}))
elif args[:3] == ["vm", "run-command", "delete"]:
    os.unlink(os.environ["MIRROR_RESULT"])
elif args[:3] == ["vm", "run-command", "create"]:
    if os.environ.get("MIRROR_RUN_FAIL"):
        sys.exit(1)
    if (args[args.index("--run-command-name") + 1] != "cp-mirror-images" or
            args[args.index("--async-execution") + 1] != "true"):
        sys.exit(1)
    if 'set -- "$arg1" "$arg2" "$arg3"' not in args[args.index("--script") + 1]:
        sys.exit(1)
    i = args.index("--parameters")
    params = [arg.split("=", 1) if "=" in arg else ["", arg] for arg in args[i + 1:i + 4]]
    if [name for name, _ in params] != ["arg1", "arg2", "arg3"]:
        sys.exit(1)
    if os.environ.get("MIRROR_REQUIRE_PADDING") and not params[2][1].endswith("="):
        sys.exit(1)
    entries = json.loads(base64.b64decode(params[2][1], validate=True))
    first = os.environ.get("MIRROR_FIRST", "absent")
    if (os.environ.get("MIRROR_THROTTLE_ONCE")
            and not os.path.exists(os.environ["MIRROR_THROTTLED"])):
        first = "throttled"
        open(os.environ["MIRROR_THROTTLED"], "w").close()
    elif os.path.exists(os.environ["MIRROR_IMPORTED"]):
        first = "present"
    statuses = [first] + ["present"] * (len(entries) - 1)
    with open(os.environ["MIRROR_RESULT"], "w") as result:
        result.write("MIRROR_RESULT=" + json.dumps(statuses))
elif args[:2] == ["vm", "deallocate"] and os.environ.get("MIRROR_DEALLOCATE_FAIL"):
    sys.exit(1)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return (
        os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "MIRROR_LOG": str(log),
            "MIRROR_RESULT": str(tmp_path / "mirror-result"),
            "MIRROR_IMPORTED": str(tmp_path / "mirror-imported"),
            "MIRROR_IMPORT_RETRIED": str(tmp_path / "mirror-import-retried"),
            "MIRROR_THROTTLED": str(tmp_path / "mirror-throttled"),
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "swedencentral",
        },
        log,
    )


@pytest.mark.parametrize(
    ("first", "import_failure", "expected", "exit_code"),
    [
        ("absent", False, "imported", 0),
        ("present", False, "present", 0),
        ("failed", False, "failed", 1),
        ("unauthorized", False, "unauthorized", 1),
        ("absent", True, "failed", 1),
    ],
)
def test_mirror_imports_only_verified_missing_entries(
    mirror_az: tuple[dict[str, str], Path],
    first: str,
    import_failure: bool,
    expected: str,
    exit_code: int,
) -> None:
    env, log = mirror_az
    env["MIRROR_FIRST"] = first
    if import_failure:
        env["MIRROR_IMPORT_FAIL"] = "1"
    result = run_azure("mirror-images", env)
    assert result.returncode == exit_code, result.stdout + result.stderr
    if first in ("failed", "unauthorized") or import_failure:
        assert "probe failed" in result.stderr
        if first == "unauthorized":
            assert "(Unauthorized)" in result.stderr
    else:
        assert f"| thirdparty/mssql-server | {expected} |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == (
        1 if first in ("failed", "unauthorized") or import_failure else 2
    )
    imports = [call for call in calls if call[:2] == ["arm", "start"]]
    assert len(imports) == (1 if first == "absent" else 0)
    if imports:
        assert imports[0][2:] == ["mcr.microsoft.com/mssql/server", "thirdparty/mssql-server"]
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)
    assert "12345678-9abc-4def-8123-456789abcdef" not in result.stdout + result.stderr


def test_mirror_import_reports_masked_error(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = mirror_az
    env["MIRROR_IMPORT_FAIL"] = "1"
    env["MIRROR_IMPORT_ERROR"] = (
        "ERROR: (ImportDenied) blocked 11111111-2222-4333-8444-555555555555 "
        + "eyJ"
        + "x" * 50
        + ".payload.signature "
        + "word " * 100
    )
    result = run_azure("mirror-images", env)
    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert lines[0].startswith(
        "starting image import thirdparty/mssql-server: probe failed (code ImportDenied)."
    )
    assert lines[1].startswith("ERROR: (ImportDenied) blocked <id> <token>")
    assert len(lines[1]) <= 240
    assert "11111111-2222-4333-8444-555555555555" not in result.stdout + result.stderr
    assert "eyJ" + "x" * 50 not in result.stdout + result.stderr


def test_mirror_retries_throttled_manifest_read(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env["MIRROR_THROTTLE_ONCE"] = "1"
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| thirdparty/mssql-server | imported |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == 3


def test_mirror_preserves_successful_vm_progress(
    mirror_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, _ = mirror_az
    env.update({"MIRROR_RUN_PENDING_ONCE": str(tmp_path / "pending"), "CP_WAIT_INTERVAL": "0"})
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "VM run command cp-mirror-images: waiting" in result.stderr
    assert "| thirdparty/mssql-server | imported |" in result.stdout


def test_mirror_replaces_finished_run_command_on_resume(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env["MIRROR_LIST_COMMAND"] = "1"
    env["CP_WAIT_INTERVAL"] = "0"
    Path(env["MIRROR_RESULT"]).write_text("previous result", encoding="utf-8")
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    deleted = calls.index(["vm", "run-command", "delete"])
    created = calls.index(["vm", "run-command", "create"])
    assert deleted < created
    assert "| thirdparty/mssql-server | imported |" in result.stdout


def test_mirror_retries_throttled_import_request(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env["MIRROR_IMPORT_RETRY_ONCE"] = "1"
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| thirdparty/mssql-server | imported |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    imports = [call for call in calls if call[:2] == ["arm", "start"]]
    assert len(imports) == 2


def test_mirror_retries_import_when_short_secret_masks_error_code(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env.update(
        {
            "CP_DOCKERHUB_USERNAME": "reader",
            "CP_DOCKERHUB_TOKEN": "Many",
            "MIRROR_IMPORT_REDACTED_RETRY": "1",
            "CP_WAIT_INTERVAL": "0",
        }
    )
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["arm", "start"] for call in calls) == 2
    assert result.stderr.count("Too<redacted>Requests") == 1
    assert "Target: thirdparty/mssql-server" in result.stderr
    assert "Many" not in result.stdout + result.stderr + log.read_text()
    assert "reader" not in result.stdout + result.stderr + log.read_text()


def test_mirror_reports_retryable_poll_error(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env.update({"MIRROR_OUTCOME": "poll-retry", "CP_WAIT_INTERVAL": "0"})
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stderr.count("ERROR: (TooManyRequests) retry the poll") == 1
    assert "thirdparty/mssql-server" in result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["arm", "poll"] for call in calls) == 2


def test_mirror_resumes_import_after_operation_conflict(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env["MIRROR_IMPORT_FAIL"] = "1"
    env["MIRROR_IMPORT_ERROR"] = "ERROR: (Conflict) Another operation is in progress."
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| thirdparty/mssql-server | imported |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    imports = [call for call in calls if call[:2] == ["arm", "start"]]
    assert len(imports) == 1


@pytest.mark.parametrize(("outcome", "expected"), [("transient", 0), ("unauthorized", 1)])
def test_mirror_observes_import_outcomes(
    mirror_az: tuple[dict[str, str], Path], outcome: str, expected: int
) -> None:
    env, log = mirror_az
    env.update({"MIRROR_OUTCOME": outcome, "CP_WAIT_INTERVAL": "1"})
    if outcome == "transient":
        env["MIRROR_RETRY_START_THROTTLE"] = "1"
    result = run_azure("mirror-images", env)
    assert result.returncode == expected, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["arm", "start"] for call in calls) == (3 if not expected else 1)
    if expected:
        assert "(Unauthorized)" in result.stderr
        assert "thirdparty/mssql-server" in result.stderr
    else:
        assert "| thirdparty/mssql-server | imported |" in result.stdout


def test_mirror_retries_conflict_without_operation_url(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env.update({"MIRROR_CONFLICT_ONCE": "1", "CP_WAIT_INTERVAL": "1"})
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["arm", "start"] for call in calls) == 2


def test_mirror_operation_without_manifest_progress_stalls(
    mirror_az: tuple[dict[str, str], Path],
) -> None:
    env, log = mirror_az
    env.update(
        {"MIRROR_OUTCOME": "running", "CP_WAIT_INTERVAL": "0", "CP_IMAGE_STALL_SECONDS": "1"}
    )
    result = run_azure("mirror-images", env)
    assert result.returncode == 4, result.stdout + result.stderr
    assert "stalled" in result.stderr
    assert not any(call[:2] == ["vm", "deallocate"] for call in read_az_calls(log))


@pytest.mark.parametrize(
    ("username", "password"), [("operator", None), (None, "pw"), ("", "pw"), ("operator", "")]
)
def test_mirror_rejects_partial_docker_credentials_before_azure(
    mirror_az: tuple[dict[str, str], Path], username: str | None, password: str | None
) -> None:
    env, log = mirror_az
    for key, value in (("CP_DOCKERHUB_USERNAME", username), ("CP_DOCKERHUB_TOKEN", password)):
        env.pop(key, None)
        if value is not None:
            env[key] = value
    result = run_azure("mirror-images", env)
    assert result.returncode != 0
    assert "both Docker Hub" in result.stderr
    assert not log.exists()
    assert all(
        value not in result.stdout + result.stderr for value in (username, password) if value
    )
    env["AZURE_SUBSCRIPTION_ID"] = "12345678-9abc-4def-8123-456789abcdef"
    for command in ("mirror-images", "up"):
        result = subprocess.run(
            ["bash", str(ROOT / "deploy.sh"), command],
            capture_output=True,
            check=False,
            text=True,
            env=env,
        )
        assert result.returncode != 0
        assert "both Docker Hub" in result.stderr
        assert not log.exists()
        assert all(
            value not in result.stdout + result.stderr for value in (username, password) if value
        )
    result = run_azure("up", env)
    assert result.returncode != 0
    assert not log.exists()


def test_mirror_service_errors_mask_short_credentials() -> None:
    env = os.environ | {"CP_DOCKERHUB_USERNAME": "alice", "CP_DOCKERHUB_TOKEN": "xyz"}
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; cp_mask_text',
            "bash",
            str(ROOT / "scripts/azure-ops.d/lib.sh"),
        ],
        input="ERROR: (Denied) alice xyz could not be authenticated\n",
        capture_output=True,
        check=True,
        text=True,
        env=env,
    )
    assert "alice" not in result.stdout
    assert "xyz" not in result.stdout
    assert "could not be authenticated" in result.stdout


def test_mirror_arm_requests_and_error_sanitisation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = runpy.run_path(str(ROOT / "scripts/azure-ops.d/mirror-arm.py"))
    registry_id = (
        "/subscriptions/12345678-9abc-4def-8123-456789abcdef/resourceGroups/rg-test"
        "/providers/Microsoft.ContainerRegistry/registries/example"
    )
    location = "https://management.azure.com/subscriptions/12345678-9abc-4def-8123-456789abcdef/operations/1"
    monkeypatch.setenv("CP_DOCKERHUB_USERNAME", "alice")
    monkeypatch.setenv("CP_DOCKERHUB_TOKEN", "xyz")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0, "armtoken\n"),
    )
    requests: list[Any] = []
    responses: list[Any] = []

    class Response(BytesIO):
        def __init__(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None):
            super().__init__(body)
            self.status = status
            self.headers = headers or {}

        def __enter__(self) -> Response:
            return self

    class Opener:
        def open(self, request: Any, timeout: int) -> Response:
            requests.append(request)
            response = responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: Opener())

    def invoke(data: dict[str, str]) -> dict[str, Any]:
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(data)))
        module["main"]()
        return json.loads(capsys.readouterr().out)

    start = {
        "action": "start",
        "registry_id": registry_id,
        "source": "docker.io/library/example",
        "digest": "sha256:" + "a" * 64,
        "mirror": "thirdparty/example",
    }
    responses.append(Response(202, headers={"Location": location}))
    operation = invoke(start)
    assert operation == {"state": "running", "url": location, "kind": "location"}
    assert json.loads(requests[-1].data)["source"] == {
        "registryUri": "docker.io",
        "sourceImage": "library/example@sha256:" + "a" * 64,
        "credentials": {"username": "alice", "password": "xyz"},
    }
    assert all(secret not in requests[-1].full_url for secret in ("alice", "xyz"))
    assert requests[-1].get_header("Authorization") == "Bearer " + "armtoken"
    poll = operation | {"action": "poll", "registry_id": registry_id}
    responses.extend([Response(202), Response(200)])
    assert invoke(poll)["state"] == "running"
    assert invoke(poll)["state"] == "succeeded"
    responses.append(Response(202, headers={"Azure-AsyncOperation": location}))
    assert invoke(start)["kind"] == "async"
    responses.append(Response(202, headers={"Location": "https://evil.example/xyz"}))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(start)))
    with pytest.raises(SystemExit):
        module["main"]()
    assert "xyz" not in capsys.readouterr().err
    for bad in [
        "http://management.azure.com/subscriptions/12345678-9abc-4def-8123-456789abcdef/x",
        location.replace("management.azure.com", "management.azure.com.evil.example"),
        location.replace("management.azure.com", "user@management.azure.com"),
        location.replace("12345678", "22345678"),
        location + "/../other",
        location + "/%2e%2e/other",
    ]:
        monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(poll | {"url": bad})))
        with pytest.raises(SystemExit):
            module["main"]()
        assert "InvalidArmResponse" in capsys.readouterr().err
    body = json.dumps(
        {
            "error": {
                "code": "Conflict",
                "details": [{"code": "DENIED", "message": "alice xyz armtoken cannot pull"}],
            }
        }
    ).encode()
    responses.append(urllib.error.HTTPError(location, 409, "", {}, BytesIO(body)))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(start)))
    with pytest.raises(SystemExit):
        module["main"]()
    output = capsys.readouterr()
    assert "(DENIED)" in output.err and "cannot pull" in output.err
    assert all(secret not in output.out + output.err for secret in ("alice", "xyz", "armtoken"))
    monkeypatch.setenv("CP_DOCKERHUB_TOKEN", "Many")
    throttle = json.dumps(
        {"error": {"code": "TooManyRequests", "message": "TooManyRequests"}}
    ).encode()
    responses.append(urllib.error.HTTPError(location, 429, "", {}, BytesIO(throttle)))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(start)))
    with pytest.raises(SystemExit) as failure:
        module["main"]()
    assert failure.value.code == 10
    assert "Many" not in capsys.readouterr().err
    denied = json.dumps(
        {"error": {"code": "DENIED", "details": [{"code": "TooManyRequests"}]}}
    ).encode()
    responses.append(urllib.error.HTTPError(location, 429, "", {}, BytesIO(denied)))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(start)))
    with pytest.raises(SystemExit) as failure:
        module["main"]()
    assert failure.value.code == 1
    output = capsys.readouterr()
    assert "DENIED" in output.err and "Many" not in output.err
    monkeypatch.setenv("CP_DOCKERHUB_TOKEN", "xyz")
    monkeypatch.setenv("CP_DOCKERHUB_USERNAME", "DENIED")
    responses.append(urllib.error.HTTPError(location, 403, "", {}, BytesIO(body)))
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps(start)))
    with pytest.raises(SystemExit):
        module["main"]()
    assert "DENIED" not in capsys.readouterr().err
    monkeypatch.setenv("CP_DOCKERHUB_USERNAME", "alice")
    responses.append(
        Response(
            200,
            json.dumps(
                {
                    "status": "Failed",
                    "error": {"code": "MANIFEST_UNKNOWN", "message": "alice xyz unavailable"},
                }
            ).encode(),
        )
    )
    failed = invoke(poll | {"kind": "async"})
    assert failed["code"] == "MANIFEST_UNKNOWN"
    assert "alice" not in failed["message"] and "xyz" not in failed["message"]
    nested = {
        "code": "UNAUTHORIZED",
        "message": "refused",
        "details": [{"code": "ServiceUnavailable", "message": "retry"}],
    }
    assert module["service_error"](nested, "") == ("Unauthorized", "refused")
    assert module["NoRedirect"]().redirect_request(None, None, 302, "", {}, location) is None
    responses.append(Response(200))
    invoke(start | {"source": "mcr.microsoft.com/example"})
    assert "credentials" not in json.loads(requests[-1].data)["source"]
    monkeypatch.delenv("CP_DOCKERHUB_USERNAME")
    monkeypatch.delenv("CP_DOCKERHUB_TOKEN")
    responses.append(Response(200))
    invoke(start)
    assert "credentials" not in json.loads(requests[-1].data)["source"]


@pytest.mark.parametrize("failure", ["run", "deallocate"])
def test_mirror_cleans_up_after_failure(
    mirror_az: tuple[dict[str, str], Path], failure: str
) -> None:
    env, log = mirror_az
    env[f"MIRROR_{failure.upper()}_FAIL"] = "1"
    result = run_azure("mirror-images", env)
    assert result.returncode != 0
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)
    if failure == "run":
        assert not any(call[:2] == ["arm", "start"] for call in calls)


def test_mirror_leaves_running_machine_running(mirror_az: tuple[dict[str, str], Path]) -> None:
    env, log = mirror_az
    env["MIRROR_STATE"] = "PowerState/running"
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(call[:2] in (["vm", "start"], ["vm", "deallocate"]) for call in calls)


@pytest.mark.parametrize(("exit_code", "state"), [(4, "Unknown"), (75, "Running")])
def test_mirror_wait_leaves_started_machine_running_for_resume(
    mirror_az: tuple[dict[str, str], Path], exit_code: int, state: str
) -> None:
    env, log = mirror_az
    env.update(
        {
            "MIRROR_RUN_PENDING": state,
            "CP_WAIT_INTERVAL": "0",
            "CP_VM_RUN_COMMAND_STALL_SECONDS": "1" if exit_code == 4 else "60",
        }
    )
    if exit_code == 75:
        env["CP_MAX_MINUTES"] = "1"
        env["CP_MAX_END_EPOCH"] = str(int(time.time()) + 5)
    result = run_azure("mirror-images", env)
    assert result.returncode == exit_code, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert any(call[:2] == ["vm", "start"] for call in calls)
    assert any(call[:3] == ["vm", "run-command", "create"] for call in calls)
    assert not any(call[:2] == ["vm", "deallocate"] for call in calls)


@pytest.mark.parametrize("maximum", [None, "1"])
def test_mirror_deadline_uses_only_caller_maximum(maximum: str | None) -> None:
    env = os.environ.copy()
    env.pop("CP_MAX_MINUTES", None)
    env.pop("CP_MAX_END_EPOCH", None)
    env["CP_LIBRARY"] = str(ROOT / "scripts/azure-ops.d/lib.sh")
    if maximum is not None:
        env["CP_MAX_MINUTES"] = maximum
    result = subprocess.run(
        ["bash", "-c", 'source "$CP_LIBRARY"; cp_deadline 90; echo "$CP_DEADLINE"'],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    deadline = int(result.stdout.strip())
    assert deadline == 0 if maximum is None else 0 < deadline <= 60


@pytest.mark.parametrize(
    ("http_status", "expected"),
    [
        (200, "present"),
        (404, "absent"),
        (401, "unauthorized"),
        (403, "forbidden"),
        (429, "throttled"),
        (503, "server-error"),
    ],
)
def test_mirror_vm_checks_authenticated_manifest(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    http_status: int,
    expected: str,
) -> None:
    tenant = "12345678-9abc-4def-8123-456789abcdef"
    claims = urlsafe_b64encode(json.dumps({"tid": tenant}).encode()).decode().rstrip("=")
    token = f"header.{claims}.signature"
    entries = [{"mirror": "thirdparty/example", "digest": "sha256:" + "a" * 64}]
    payload = b64encode(json.dumps(entries).encode()).decode()
    exchanged: list[dict[str, list[str]]] = []

    class Response(BytesIO):
        status = 200

        def __enter__(self) -> Response:
            return self

    class Opener:
        def open(self, request: Any, data: bytes | None = None, timeout: int = 0) -> Response:
            if isinstance(request, str):
                values = urllib.parse.parse_qs((data or b"").decode())
                exchanged.append(values)
                return Response(
                    json.dumps(
                        {"refresh_token": "private-refresh"}
                        if request.endswith("/oauth2/exchange")
                        else {"access_token": "private-registry-token"}
                    ).encode()
                )
            url = urllib.parse.urlsplit(request.full_url)
            if url.hostname == "169.254.169.254":
                assert urllib.parse.parse_qs(url.query)["resource"] == [
                    "https://containerregistry.azure.net"
                ]
                return Response(json.dumps({"access_token": token}).encode())
            assert request.method == "HEAD"
            assert request.get_header("Authorization") == "Bearer " + "private-registry-token"
            if http_status != 200:
                raise urllib.error.HTTPError(request.full_url, http_status, "", {}, None)
            return Response()

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_args: Opener())
    monkeypatch.setattr(sys, "argv", ["vm", "example.azurecr.io", tenant, payload])
    script = (ROOT / "scripts/azure-ops.d/mirror-images.sh").read_text()
    vm_code = script.split('python3 - "$1" "$2" "$3" <<\'"\'"\'PY\'"\'"\'\n', 1)[1]
    vm_code = vm_code.split("\nPY\n", 1)[0]
    exec(compile(vm_code, "<vm-script>", "exec"), {})  # noqa: S102
    output = capsys.readouterr()
    assert output.out == f'MIRROR_RESULT=["{expected}"]\n'
    assert not output.err
    assert exchanged[0]["tenant"] == [tenant]
    assert exchanged[1]["scope"] == ["repository:thirdparty/example:pull"]


def test_mirror_padded_payload_survives_cli_parameters(
    mirror_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    env, _ = mirror_az
    env["MIRROR_REQUIRE_PADDING"] = "1"
    root = tmp_path / "project"
    script_dir = root / "scripts/azure-ops.d"
    script_dir.mkdir(parents=True)
    (root / "infra").mkdir()
    original_script = (ROOT / "scripts/azure-ops.d/mirror-images.sh").read_text()
    (script_dir / "mirror-images.sh").write_text(original_script)
    (script_dir / "lib.sh").write_text((ROOT / "scripts/azure-ops.d/lib.sh").read_text())
    (script_dir / "_providers.sh").write_text(
        (ROOT / "scripts/azure-ops.d/_providers.sh").read_text()
    )
    bom = (ROOT / "infra/bom.yaml").read_text()
    parser = original_script.split("python3 - \"$root/infra/bom.yaml\" <<'PY'\n", 1)[1]
    parser = parser.split("\nPY\n", 1)[0]
    bom_path = root / "infra/bom.yaml"
    for suffix in ("", "x", "xx"):
        bom_path.write_text(bom.replace("mssql/server:2025", f"mssql/server{suffix}:2025"))
        parsed = subprocess.run(
            [sys.executable, "-c", parser, str(bom_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        if len(parsed.stdout.strip().encode()) % 3:
            break
    else:
        pytest.fail("Could not construct a padded payload.")
    result = subprocess.run(
        ["bash", str(script_dir / "mirror-images.sh")],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("oci://quay.io/owner/chart:v1", "quay.io/owner/chart"),
        ("registry.example:5000/org/image:tag", "registry.example:5000/org/image"),
        ("https://example.org/a", None),
        ("quay.io/owner/image;bad", None),
    ],
)
def test_mirror_parser_validates_source(tmp_path: Path, source: str, expected: str | None) -> None:
    bom = tmp_path / "bom.yaml"
    bom.write_text(
        "thirdParty:\n"
        "  - name: Example\n"
        f"    source: {source}\n"
        "    digest: sha256:" + "a" * 64 + "\n"
        "    mirror: thirdparty/example\n"
        "models:\n",
        encoding="utf-8",
    )
    script = (ROOT / "scripts/azure-ops.d/mirror-images.sh").read_text()
    parser = script.split("python3 - \"$root/infra/bom.yaml\" <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    result = subprocess.run(
        [sys.executable, "-c", parser, str(bom)], capture_output=True, text=True, check=False
    )
    assert (result.returncode == 0) is (expected is not None)
    if expected is not None:
        assert json.loads(result.stdout)[0]["source"] == expected


@pytest.fixture
def registry_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log = tmp_path / "registry-calls"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["REGISTRY_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["resource", "list"]:
    print("[]")
elif args[:3] == ["stack", "group", "show"]:
    print(json.dumps({key: {"value": value} for key, value in {
        "registryLoginServer": "example.azurecr.io",
        "registryDataHost": "example.westeurope.data.azurecr.io",
        "privateEndpointPrefix": "10.0.0.0/24",
        "buildIdentityClientId": "12345678-9abc-4def-8123-456789abcdef",
        "buildMachineName": "vm-cp-build"}.items()}))
elif args[:2] == ["account", "get-access-token"]:
    print("runner-entra-token-0123456789")
elif args[:2] == ["account", "show"]:
    print("87654321-9abc-4def-8123-456789abcdef")
elif args[:2] == ["acr", "show"]:
    if os.environ.get("REGISTRY_SHOW_FAIL"):
        print("private diagnostic", file=sys.stderr)
        sys.exit(1)
    print(os.environ.get("REGISTRY_PUBLIC_ACCESS", "Disabled"))
elif args[:2] == ["vm", "get-instance-view"]:
    print(os.environ.get("REGISTRY_STATE", "PowerState/deallocated"))
elif args[:2] == ["vm", "start"] and os.environ.get("REGISTRY_START_FAIL"):
    sys.exit(1)
elif args[:2] == ["vm", "deallocate"] and os.environ.get("REGISTRY_CLEANUP_FAIL"):
    sys.exit(1)
elif args[:3] == ["vm", "run-command", "show"]:
    calls = [json.loads(line) for line in open(os.environ["REGISTRY_LOG"], encoding="utf-8")]
    created = next((call for call in calls if call[:3] == ["vm", "run-command", "create"]), None)
    if created is None:
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        sys.exit(1)
    output = os.environ.get("REGISTRY_GUEST",
        "resolve-login-server private\\nresolve-data-endpoint private\\n"
        "authenticate ok\\ncatalogue 120 repositories\\n")
    print(json.dumps({"tags": {
        "cp-script-hash": created[created.index("--tags") + 1].split("=", 1)[1]},
        "provisioningState": "Succeeded", "instanceView": {
            "executionState": "Succeeded", "exitCode": 0, "output": output, "error": ""}}))
elif args[:3] == ["vm", "run-command", "create"]:
    print("{}")
elif args[:3] == ["vm", "run-command", "delete"]:
    print("{}")
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    curl = tmp_path / "curl"
    curl.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
data = args[args.index("--data") + 1]
body = open(data[1:], encoding="utf-8").read() if data.startswith("@") else ""
with open(os.environ["REGISTRY_LOG"], "a") as log:
    log.write(json.dumps(["curl", *args, "body=" + body]) + "\\n")
print(os.environ.get("REGISTRY_RUNNER_STATUS", "403"), end="")
sys.exit(int(os.environ.get("REGISTRY_RUNNER_EXIT", "0")))
""",
        encoding="utf-8",
    )
    curl.chmod(0o755)
    return (
        os.environ
        | {
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "REGISTRY_LOG": str(log),
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "westeurope",
        },
        log,
    )


@pytest.mark.parametrize("state", ["PowerState/running", "PowerState/deallocated"])
def test_registry_check_machine_lifecycle_and_parameters(
    registry_az: tuple[dict[str, str], Path], state: str
) -> None:
    env, log = registry_az
    env["REGISTRY_STATE"] = state
    result = run_azure("registry-check", env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| runner | refused |" in result.stdout
    assert "| catalogue | 120 repositories |" in result.stdout
    assert "12345678" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    for action in ("start", "deallocate"):
        assert any(call[:2] == ["vm", action] for call in calls) is (
            state == "PowerState/deallocated"
        )
    command = next(call for call in calls if call[:3] == ["vm", "run-command", "create"])
    index = command.index("--parameters")
    assert command[index + 1 : index + 5] == [
        "arg1=example.azurecr.io",
        "arg2=example.westeurope.data.azurecr.io",
        "arg3=10.0.0.0/24",
        "arg4=12345678-9abc-4def-8123-456789abcdef",
    ]


@pytest.mark.parametrize(
    ("status", "exit_code", "success"),
    [
        ("403", "0", True),
        ("401", "0", False),
        ("200", "0", False),
        ("404", "0", False),
        ("000", "28", False),
    ],
)
def test_registry_check_runner_refusal_is_the_registry_answer(
    registry_az: tuple[dict[str, str], Path], status: str, exit_code: str, success: bool
) -> None:
    env, log = registry_az
    env.update(REGISTRY_RUNNER_STATUS=status, REGISTRY_RUNNER_EXIT=exit_code)
    result = run_azure("registry-check", env)
    assert (result.returncode == 0) is success
    assert "example.azurecr.io" not in result.stdout + result.stderr
    assert "runner-entra-token" not in result.stdout + result.stderr
    if not success:
        assert "| runner | failed |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(call[:3] == ["acr", "repository", "list"] for call in calls)
    token_call = next(call for call in calls if call[:2] == ["account", "get-access-token"])
    assert token_call[token_call.index("--resource") + 1] == "https://containerregistry.azure.net"
    probe = next(call for call in calls if call[0] == "curl")
    assert probe[-2] == "https://example.azurecr.io/oauth2/exchange"
    assert probe[probe.index("--max-redirs") + 1] == "0"
    assert probe[probe.index("--proto") + 1] == "=https"
    assert probe[probe.index("--data") + 1].startswith("@")
    assert not any("runner-entra-token" in argument for argument in probe[:-1])
    assert probe[-1] == (
        "body=grant_type=access_token&service=example.azurecr.io"
        "&tenant=87654321-9abc-4def-8123-456789abcdef&access_token=runner-entra-token-0123456789"
    )
    assert not Path(probe[probe.index("--data") + 1][1:]).exists()
    assert any(call[:2] == ["vm", "run-command"] for call in calls) is success


@pytest.mark.parametrize(
    ("access", "fail", "success"),
    [
        ("Disabled", False, True),
        ("Enabled", False, False),
        ("", False, False),
        ("Disabled", True, False),
    ],
)
def test_registry_check_requires_disabled_public_access(
    registry_az: tuple[dict[str, str], Path], access: str, fail: bool, success: bool
) -> None:
    env, log = registry_az
    env["REGISTRY_PUBLIC_ACCESS"] = access
    if fail:
        env["REGISTRY_SHOW_FAIL"] = "1"
    result = run_azure("registry-check", env)
    assert (result.returncode == 0) is success
    assert "example.azurecr.io" not in result.stdout + result.stderr
    assert "private diagnostic" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    show = next(call for call in calls if call[:2] == ["acr", "show"])
    assert show[show.index("--query") + 1] == "publicNetworkAccess"
    assert show[show.index("--resource-group") + 1] == "rg-test"
    if not success:
        assert "| runner | failed |" in result.stdout
        assert not any(call[0] == "curl" for call in calls)


@pytest.mark.parametrize("failure", ["start", "cleanup", "guest"])
def test_registry_check_cleans_up_and_rejects_bad_guest_output(
    registry_az: tuple[dict[str, str], Path], failure: str
) -> None:
    env, log = registry_az
    if failure == "guest":
        env["REGISTRY_GUEST"] = "resolve-login-server private\\n"
    else:
        env[f"REGISTRY_{failure.upper()}_FAIL"] = "1"
    result = run_azure("registry-check", env)
    assert result.returncode != 0
    assert "| failed |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)


@pytest.mark.parametrize("passed", range(5))
def test_registry_check_reports_each_guest_prefix(
    registry_az: tuple[dict[str, str], Path], passed: int
) -> None:
    env, log = registry_az
    lines = [
        "resolve-login-server private",
        "resolve-data-endpoint private",
        "authenticate ok",
        "catalogue 120 repositories",
    ]
    env["REGISTRY_GUEST"] = "\n".join(lines[:passed]) + "\n"
    result = run_azure("registry-check", env)
    assert (result.returncode == 0) is (passed == 4), result.stdout + result.stderr
    for index, (check, success) in enumerate(
        [
            ("resolve-login-server", "private"),
            ("resolve-data-endpoint", "private"),
            ("authenticate", "ok"),
            ("catalogue", "120 repositories"),
        ]
    ):
        assert f"| {check} | {success if index < passed else 'failed'} |" in result.stdout
    if passed < 4:
        assert "Build machine checks did not all pass." in result.stdout + result.stderr
        assert "Registry path state: unavailable" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["vm", "start"] for call in calls) == 1
    assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1


@pytest.mark.parametrize(
    "guest",
    [
        "resolve-login-server public\nresolve-data-endpoint private\nauthenticate ok\n"
        "catalogue 120 repositories",
        "resolve-login-server private \nresolve-data-endpoint private\nauthenticate ok\n"
        "catalogue 120 repositories",
        "resolve-login-server private\nresolve-data-endpoint private\nAuthenticate ok\n"
        "catalogue 120 repositories",
        "resolve-login-server private\nresolve-data-endpoint private\nauthenticate ok\n"
        "catalogue 120 repositories extra",
        "resolve-login-server private\nresolve-data-endpoint private\nauthenticate ok\n"
        "catalogue 120 repositories\nunknown private message",
        r"resolve-login-server private\nresolve-data-endpoint private\nauthenticate ok\n"
        r"catalogue 120 repositories",
    ],
)
def test_registry_check_rejects_noncanonical_guest_lines(
    registry_az: tuple[dict[str, str], Path], guest: str
) -> None:
    env, log = registry_az
    env["REGISTRY_GUEST"] = guest + "\n"
    result = run_azure("registry-check", env)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "Build machine checks did not all pass." in output
    assert "unknown private message" not in output
    assert "example.azurecr.io" not in output
    assert "10.0.0." not in output
    for check, success in (
        ("resolve-login-server", "private"),
        ("resolve-data-endpoint", "private"),
        ("authenticate", "ok"),
        ("catalogue", "120 repositories"),
    ):
        expected = success if f"{check} {success}" in guest.splitlines() else "failed"
        assert f"| {check} | {expected} |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert sum(call[:2] == ["vm", "start"] for call in calls) == 1
    assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1


@pytest.mark.parametrize("failure", ["none", "public-address", "unsafe-link", "missing-tenant"])
def test_registry_guest_authenticates_and_counts_pages(tmp_path: Path, failure: str) -> None:
    tenant = "12345678-9abc-4def-8123-456789abcdef"
    getent = tmp_path / "getent"
    getent.write_text(
        "#!/bin/sh\n"
        'if [ "$GUEST_FAILURE" = public-address ]; then echo "192.0.2.1 STREAM"; '
        'else echo "10.0.0.4 STREAM"; fi\n'
    )
    curl = tmp_path / "curl"
    curl.write_text(
        """#!/usr/bin/env python3
import base64, json, os, shlex, sys, urllib.parse
assert sys.argv[1:4] == ["--disable", "--config", "-"]
config = {}
for line in sys.stdin:
    key, value = line.strip().split(" = ", 1)
    config[key] = shlex.split(value)[0]
url = urllib.parse.urlsplit(config["url"])
failure = os.environ["GUEST_FAILURE"]
tenant = "12345678-9abc-4def-8123-456789abcdef"
link = None
if url.hostname == "169.254.169.254":
    assert urllib.parse.parse_qs(url.query)["resource"] == ["https://containerregistry.azure.net"]
    claims = {} if failure == "missing-tenant" else {"tid": tenant}
    encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    body = {"access_token": "header." + encoded + ".signature"}
elif url.path == "/oauth2/exchange":
    assert urllib.parse.parse_qs(config["data"])["tenant"] == [tenant]
    body = {"refresh_token": "private-refresh"}
elif url.path == "/oauth2/token":
    assert urllib.parse.parse_qs(config["data"])["scope"] == ["registry:catalog:*"]
    body = {"access_token": "private-token"}
else:
    assert config["header"] == "Authorization: Bearer " + "private-token"
    if "last=" not in url.query:
        body = {"repositories": ["one", "two"]}
        host = "https://other.invalid" if failure == "unsafe-link" else ""
        link = '<' + host + '/v2/_catalog?n=100&last=two>; rel="next"'
    else:
        body = {"repositories": ["three"]}
print("HTTP/1.1 200 OK")
if link:
    print("Link: " + link)
print()
print(json.dumps(body))
print("200")
"""
    )
    getent.chmod(0o755)
    curl.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "scripts/build/registry-check.sh"),
            "example.azurecr.io",
            "example.westeurope.data.azurecr.io",
            "10.0.0.0/24",
            tenant,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "GUEST_FAILURE": failure},
    )
    if failure != "none":
        assert result.returncode == 1
        assert "catalogue" not in result.stdout
        assert not result.stderr
        return
    assert result.returncode == 0
    assert result.stdout == (
        "resolve-login-server private\nresolve-data-endpoint private\n"
        "authenticate ok\ncatalogue 3 repositories\n"
    )
    assert not result.stderr
