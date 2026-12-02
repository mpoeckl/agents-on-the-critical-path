# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from base64 import b64encode, urlsafe_b64encode
from io import BytesIO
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


@pytest.fixture
def mirror_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    log = tmp_path / "calls"
    az = tmp_path / "az"
    az.write_text(
        """#!/usr/bin/env python3
import base64, json, os, sys
args = sys.argv[1:]
with open(os.environ["MIRROR_LOG"], "a") as log:
    log.write(json.dumps(args[:3] if args[:3] == ["vm", "run-command", "invoke"] else args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    print(json.dumps({"registryLoginServer": {"value": "example.azurecr.io"},
                      "buildMachineName": {"value": "vm-cp-build"},
                      "buildIdentityClientId": {"value": "12345678-9abc-4def-8123-456789abcdef"}}))
elif args[:2] == ["vm", "get-instance-view"]:
    print(os.environ.get("MIRROR_STATE", "PowerState/deallocated"))
elif args[:3] == ["vm", "run-command", "invoke"]:
    if os.environ.get("MIRROR_RUN_FAIL"):
        sys.exit(1)
    i = args.index("--parameters")
    params = [arg.split("=", 1) if "=" in arg else ["", arg] for arg in args[i + 1:i + 4]]
    if [name for name, _ in params] != ["arg1", "arg2", "arg3"]:
        sys.exit(1)
    if os.environ.get("MIRROR_REQUIRE_PADDING") and not params[2][1].endswith("="):
        sys.exit(1)
    entries = json.loads(base64.b64decode(params[2][1], validate=True))
    statuses = [os.environ.get("MIRROR_FIRST", "absent")] + ["present"] * (len(entries) - 1)
    print(json.dumps({"value": [{"message": "[stdout]\\nMIRROR_RESULT="
                                + json.dumps(statuses) + "\\n[stderr]\\n"}]}))
elif args[:2] == ["acr", "import"] and os.environ.get("MIRROR_IMPORT_FAIL"):
    sys.exit(1)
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
    assert f"| thirdparty/mssql-server | {expected} |" in result.stdout
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    imports = [call for call in calls if call[:2] == ["acr", "import"]]
    assert len(imports) == (1 if first == "absent" else 0)
    if imports:
        args = imports[0]
        assert args[args.index("--source") + 1] == (
            "mcr.microsoft.com/mssql/server@sha256:"
            "a0940e0af6193bb62879290dc0f0546368e22389f34c4df1ddf9c6698068a228"
        )
        assert args[args.index("--repository") + 1] == "thirdparty/mssql-server"
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)
    assert "12345678-9abc-4def-8123-456789abcdef" not in result.stdout + result.stderr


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
        assert not any(call[:2] == ["acr", "import"] for call in calls)


def test_mirror_leaves_running_machine_running(mirror_az: tuple[dict[str, str], Path]) -> None:
    env, log = mirror_az
    env["MIRROR_STATE"] = "PowerState/running"
    result = run_azure("mirror-images", env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(call[:2] in (["vm", "start"], ["vm", "deallocate"]) for call in calls)


@pytest.mark.parametrize(
    ("http_status", "expected"), [(200, "present"), (404, "absent"), (403, "failed")]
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
