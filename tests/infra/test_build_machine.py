# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.infra.test_platform_layer import fake_az as platform_az_fixture  # noqa: F401
from tests.infra.test_platform_layer import read_az_calls, run_azure
from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "infra/platform"


@pytest.fixture
def build_az(request: pytest.FixtureRequest) -> tuple[dict[str, str], Path]:
    env, log = request.getfixturevalue("platform_az_fixture")
    outputs = json.loads(env["AZ_STACK_OUTPUTS"])
    outputs["buildMachineName"] = {"value": "vm-cp-build"}
    env["AZ_STACK_OUTPUTS"] = json.dumps(outputs)
    az = Path(env["PATH"].split(os.pathsep)[0]) / "az"
    text = az.read_text(encoding="utf-8").replace(
        '  "resource show "*)',
        '  "vm get-instance-view "*) printf \'%s\\n\' "${AZ_VM_STATE:-PowerState/running}" ;;\n'
        '  "vm deallocate "*) [ "${AZ_DEALLOCATE_FAIL:-0}" != 1 ] || exit 1 ;;\n'
        '  "resource show "*)',
    )
    az.write_text(text, encoding="utf-8")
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
    deployment = next(
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Resources/deployments"
    )
    params = {name: item["value"] for name, item in deployment["properties"]["parameters"].items()}
    assert params["name"] == "[format('vm-{0}-build', parameters('namePrefix'))]"
    assert params["computerName"] == "build"
    assert params["adminUsername"] == "builder"
    assert params["disablePasswordAuthentication"] is True
    assert params["publicKeys"][0]["keyData"] == (PLATFORM / "build-machine-lock.pub").read_text(
        encoding="utf-8"
    )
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
