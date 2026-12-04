# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/link-loss-check.sh"
RUN = "r123abc"


@pytest.fixture
def fake_az(tmp_path: Path) -> tuple[dict[str, str], Path]:
    binary = tmp_path / "bin"
    binary.mkdir()
    log = tmp_path / "az.jsonl"
    az = binary / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as output:
    output.write(json.dumps(args) + "\\n")

def option(name):
    return args[args.index(name) + 1] if name in args else ""

if args[:3] == ["stack", "group", "show"]:
    name = option("--name")
    query = option("--query")
    if query == "provisioningState":
        print(os.environ.get("AZ_SITE_STATE" if name.startswith("cp-site-")
                             else "AZ_CLOUD_STATE", "Succeeded"))
    elif query == "outputs.clusterConfigurationApplied.value":
        print(os.environ.get("AZ_CONFIGURED", "true"))
    elif query == "outputs.serviceBusNamespaceId.value":
        print(json.dumps("/subscriptions/test/resourceGroups/rg-test/providers/"
                         "Microsoft.ServiceBus/namespaces/example"))
    elif query == "outputs.serviceBusHost.value":
        print(json.dumps("example.servicebus.windows.net"))
    elif query == "outputs.privateEndpointPrefix.value":
        print(json.dumps("10.40.3.0/24"))
    else:
        print("null")
elif args[:3] == ["network", "private-endpoint", "list"]:
    print(os.environ.get("AZ_ENDPOINTS", json.dumps([{
        "privateLinkServiceConnections": [{
            "privateLinkServiceId": "/subscriptions/test/resourceGroups/rg-test/providers/"
                                    "Microsoft.ServiceBus/namespaces/example"
        }],
        "networkInterfaces": [{"id": "/test/nic"}]
    }])))
elif args[:3] == ["network", "nic", "show"]:
    addresses = json.loads(os.environ.get("AZ_ADDRESSES", '["10.40.3.4"]'))
    print(json.dumps({"ipConfigurations": [{"privateIPAddress": a} for a in addresses]}))
elif args[:4] == ["network", "nsg", "rule", "update"]:
    Path(os.environ["AZ_RULE"]).write_text(json.dumps({
        "access": option("--access"),
        "destinationAddressPrefix": option("--destination-address-prefixes"),
        "destinationAddressPrefixes": [],
        "provisioningState": "Succeeded",
    }))
elif args[:4] == ["network", "nsg", "rule", "show"]:
    print(Path(os.environ["AZ_RULE"]).read_text())
elif args[:3] == ["vm", "run-command", "invoke"]:
    if os.environ.get("AZ_RUN_FAIL") == "true":
        raise SystemExit(1)
    print(json.dumps({"value": [{
        "code": "ProvisioningState/succeeded",
        "message": "[stdout]\\n" + os.environ.get("AZ_RUN_OUTPUT", "not-json") +
                   "\\n[stderr]\\n",
    }]}))
else:
    raise SystemExit(2)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    return (
        os.environ
        | {
            "AZ_LOG": str(log),
            "AZ_RULE": str(tmp_path / "rule.json"),
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "swedencentral",
            "PATH": f"{binary}:{os.environ['PATH']}",
            "TMPDIR": str(tmp_path),
        },
        log,
    )


def _run(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(COMMAND), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


def _calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _function(environment: dict[str, str], commands: str) -> subprocess.CompletedProcess[str]:
    source = COMMAND.read_text(encoding="utf-8")
    for name in ("_site.sh", "_partner.sh"):
        source = source.replace(
            f'source "$(dirname "${{BASH_SOURCE[0]}}")/{name}"',
            f'source "{ROOT / "scripts/azure-ops.d" / name}"',
        )
    source = source.replace(
        'SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"',
        f'SCRIPT_ROOT="{ROOT}"',
    )
    source = source.rsplit('main "$@" 2>&1 | cp_sanitise', 1)[0]
    return subprocess.run(
        ["bash", "-c", source + "\n" + commands],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


@pytest.mark.parametrize("arguments", [(), ("bad",), (RUN, "extra")])
def test_invalid_arguments_never_call_azure(
    fake_az: tuple[dict[str, str], Path], arguments: tuple[str, ...]
) -> None:
    environment, log = fake_az
    result = _run(environment, *arguments)
    assert result.returncode != 0
    assert _calls(log) == []


@pytest.mark.parametrize(
    "settings",
    [
        {"AZ_SITE_STATE": "Failed"},
        {"AZ_CONFIGURED": "false"},
        {"AZ_CLOUD_STATE": "Failed"},
    ],
)
def test_stack_preconditions_fail_before_changes(
    fake_az: tuple[dict[str, str], Path], settings: dict[str, str]
) -> None:
    environment, log = fake_az
    environment.update(settings)
    result = _run(environment, RUN)
    assert result.returncode != 0
    calls = _calls(log)
    assert calls
    assert all(call[:3] == ["stack", "group", "show"] for call in calls)


@pytest.mark.parametrize(
    ("endpoints", "addresses"),
    [
        ("[]", '["10.40.3.4"]'),
        (None, "[]"),
        (None, '["10.40.3.4", "10.40.3.5"]'),
        (None, '["10.41.3.4"]'),
        (None, '["2001:db8::1"]'),
    ],
)
def test_endpoint_precondition_rejects_missing_or_invalid_address(
    fake_az: tuple[dict[str, str], Path], endpoints: str | None, addresses: str
) -> None:
    environment, log = fake_az
    environment["AZ_ADDRESSES"] = addresses
    if endpoints is not None:
        environment["AZ_ENDPOINTS"] = endpoints
    result = _function(environment, "cp_init; find_endpoint")
    assert result.returncode != 0
    assert not any(call[:4] == ["network", "nsg", "rule", "update"] for call in _calls(log))


def test_endpoint_and_narrowed_rule_are_restored(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, log = fake_az
    result = _function(
        environment,
        "cp_init; NSG=test; find_endpoint; "
        'rule_set Deny "$SERVICE_BUS_IP/32"; rule_set Allow "10.40.3.0/24"',
    )
    assert result.returncode == 0, result.stderr
    updates = [call for call in _calls(log) if call[:4] == ["network", "nsg", "rule", "update"]]
    assert len(updates) == 2
    for call, access, destination in zip(
        updates, ("Deny", "Allow"), ("10.40.3.4/32", "10.40.3.0/24"), strict=True
    ):
        assert call[call.index("--access") + 1] == access
        assert call[call.index("--destination-address-prefixes") + 1] == destination
    assert json.loads(Path(environment["AZ_RULE"]).read_text())["access"] == "Allow"


@pytest.mark.parametrize("response", ["not-json", "{}", '{"outcome":"started"}'])
def test_unknown_phase_start_is_not_repeated(
    fake_az: tuple[dict[str, str], Path], response: str
) -> None:
    environment, log = fake_az
    environment["AZ_RUN_OUTPUT"] = response
    result = _function(
        environment,
        "cp_init; CP_RUN_ID=r123abc; RUN_ID=t123abc; REMOTE_DIR=/node; phase_start pause",
    )
    assert result.returncode != 0
    calls = [call for call in _calls(log) if call[:3] == ["vm", "run-command", "invoke"]]
    assert len(calls) == 1
