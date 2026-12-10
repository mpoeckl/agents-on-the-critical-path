# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "scripts/azure-ops.d/lib.sh"
REGISTRY_ID = "/subscriptions/test/registries/sample"
ENDPOINT_ID = "/subscriptions/test/privateEndpoints/registry"
ENDPOINT_NIC_ID = "/subscriptions/test/networkInterfaces/endpoint"
BUILD_NIC_ID = "/subscriptions/test/networkInterfaces/build"
ENDPOINT_ADDRESS = "10.20.30.40"
LOGIN = "sample.azurecr.io"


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

if args[:2] == ["acr", "show"]:
    print(os.environ.get("AZ_REGISTRY_ID", "/subscriptions/test/registries/sample"))
elif args[:3] == ["network", "private-endpoint-connection", "list"]:
    if os.environ.get("AZ_CONNECTIONS_FAIL"):
        raise SystemExit(1)
    print(os.environ.get("AZ_CONNECTIONS", '[{"properties":{"privateLinkServiceConnectionState":'
                         '{"status":"Approved"},"privateEndpoint":{"id":"'
                         '/subscriptions/test/privateEndpoints/registry"}}}]'))
elif args[:3] == ["network", "private-endpoint", "show"]:
    print(os.environ.get("AZ_ENDPOINT_NIC_ID", "/subscriptions/test/networkInterfaces/endpoint"))
elif args[:3] == ["network", "nic", "show"] and option("--ids").endswith("/endpoint"):
    address = os.environ.get("AZ_ENDPOINT_ADDRESS", "10.20.30.40")
    configurations = ([{"privateIPAddress": address,
                        "privateLinkConnectionProperties": {"fqdns": ["sample.azurecr.io"]}},
                       {"privateIPAddress": "10.20.30.99",
                        "privateLinkConnectionProperties": {"fqdns": ["sample.data.azurecr.io"]}}]
                      if address else [])
    print(json.dumps({"ipConfigurations": configurations}))
elif args[:3] == ["network", "private-dns", "record-set"]:
    if os.environ.get("AZ_DNS_NOT_FOUND"):
        print("ERROR: (" + os.environ["AZ_DNS_NOT_FOUND"] + ") record sample.azurecr.io "
              "10.20.30.40 /subscriptions/test", file=sys.stderr)
        raise SystemExit(1)
    if os.environ.get("AZ_DNS_FAIL"):
        raise SystemExit(1)
    print(os.environ.get("AZ_DNS_ADDRESSES", "10.20.30.40"))
elif args[:2] == ["vm", "show"]:
    print(os.environ.get("AZ_BUILD_NIC_ID", "/subscriptions/test/networkInterfaces/build"))
elif args[:3] == ["network", "nic", "show-effective-route-table"]:
    if os.environ.get("AZ_ROUTES_FAIL"):
        raise SystemExit(1)
    print(os.environ.get("AZ_ROUTES", '{"value":[]}'))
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
            "PATH": f"{binary}{os.pathsep}{os.environ['PATH']}",
            "PLATFORM_RESOURCE_GROUP": "platform",
            "AZURE_RESOURCE_GROUP": "platform",
            "AZURE_LOCATION": "swedencentral",
        },
        log,
    )


def _run(
    fake_az: tuple[dict[str, str], Path],
    *,
    login: str = LOGIN,
    machine: str = "build-vm",
    overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    environment, _ = fake_az
    environment = environment | (overrides or {})
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1"; RG_PLATFORM=platform; CP_DEADLINE=$((SECONDS + 60)); '
            'cp_registry_path_state "$2" "$3"',
            "bash",
            str(LIBRARY),
            login,
            machine,
        ],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=10,
    )
    diagnostic_output = result.stdout + result.stderr
    for private_value in (
        ENDPOINT_ADDRESS,
        "10.20.30.41",
        "10.20.30.99",
        LOGIN,
        "build-vm",
        "platform",
        REGISTRY_ID,
        ENDPOINT_ID,
        ENDPOINT_NIC_ID,
        BUILD_NIC_ID,
    ):
        assert private_value not in diagnostic_output
    return result


def _rows(output: str) -> dict[str, str]:
    return {
        cells[0]: cells[1]
        for line in output.splitlines()
        if line.startswith("|") and not line.startswith("| ---")
        if (cells := [cell.strip() for cell in line.strip("|").split("|")])
        and len(cells) == 2
        and cells[0] != "Registry path"
    }


@pytest.mark.parametrize(
    ("connections", "expected"),
    [
        (
            '[{"properties":{"privateLinkServiceConnectionState":{"status":"Approved"}}}]',
            "Approved",
        ),
        (
            '[{"properties":{"privateLinkServiceConnectionState":{"status":"Pending"}}}]',
            "Pending",
        ),
        (
            '[{"properties":{"privateLinkServiceConnectionState":{"status":"Disconnected"}}}]',
            "Disconnected",
        ),
        (
            '[{"properties":{"privateLinkServiceConnectionState":{"status":"Approved"}}},'
            '{"properties":{"privateLinkServiceConnectionState":{"status":"Pending"}}},'
            '{"properties":{"privateLinkServiceConnectionState":{"status":"Disconnected"}}}]',
            "Approved Pending Disconnected",
        ),
        ("[]", "none"),
    ],
)
def test_registry_path_reports_connection_states(
    fake_az: tuple[dict[str, str], Path], connections: str, expected: str
) -> None:
    result = _run(fake_az, overrides={"AZ_CONNECTIONS": connections})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(result.stdout)["private endpoint connections"] == expected


@pytest.mark.parametrize(
    ("dns", "endpoint", "expected"),
    [
        (ENDPOINT_ADDRESS, ENDPOINT_ADDRESS, "matches the private endpoint"),
        ("10.20.30.41", ENDPOINT_ADDRESS, "differs from the private endpoint"),
        ("", ENDPOINT_ADDRESS, "missing"),
        ("10.20.30.40", "", "no endpoint address to compare"),
    ],
)
def test_registry_path_compares_dns_and_endpoint_addresses(
    fake_az: tuple[dict[str, str], Path], dns: str, endpoint: str, expected: str
) -> None:
    result = _run(
        fake_az,
        overrides={"AZ_DNS_ADDRESSES": dns, "AZ_ENDPOINT_ADDRESS": endpoint},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(result.stdout)["private DNS record"] == expected


@pytest.mark.parametrize("error_code", ["ResourceNotFound", "RecordSetNotFound"])
def test_registry_path_reports_missing_dns_for_not_found_errors(
    fake_az: tuple[dict[str, str], Path], error_code: str
) -> None:
    result = _run(fake_az, overrides={"AZ_DNS_NOT_FOUND": error_code})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(result.stdout)["private DNS record"] == "missing"


def test_registry_path_rejects_invalid_login_or_empty_machine_before_azure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    for login, machine in (("INVALID.azurecr.io", "build-vm"), (LOGIN, "")):
        result = _run(fake_az, login=login, machine=machine)
        assert result.returncode == 1
    assert not fake_az[1].exists()


def test_registry_path_uses_build_machine_nic_and_best_active_route(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    routes = {
        "value": [
            {
                "state": "Active",
                "addressPrefix": ["10.20.30.0/24"],
                "source": "Default",
                "nextHopType": "VnetLocal",
            },
            {
                "state": "Active",
                "addressPrefix": ["10.20.30.40/32"],
                "source": "User",
                "nextHopType": "None",
            },
            {
                "state": "Inactive",
                "addressPrefix": ["10.20.30.40/32"],
                "source": "User",
                "nextHopType": "VirtualAppliance",
            },
        ]
    }
    result = _run(fake_az, overrides={"AZ_ROUTES": json.dumps(routes)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(result.stdout)["build machine route"] == "User None"
    calls = [json.loads(line) for line in fake_az[1].read_text(encoding="utf-8").splitlines()]
    vm_call = next(call for call in calls if call[:2] == ["vm", "show"])
    route_call = next(
        call for call in calls if call[:3] == ["network", "nic", "show-effective-route-table"]
    )
    assert vm_call[vm_call.index("--query") + 1] == "networkProfile.networkInterfaces[0].id"
    assert route_call[route_call.index("--ids") + 1] == BUILD_NIC_ID


@pytest.mark.parametrize(
    ("routes", "expected"),
    [
        (
            {
                "value": [
                    {
                        "state": "Active",
                        "addressPrefix": ["10.20.30.0/24"],
                        "source": "Default",
                        "nextHopType": "VnetLocal",
                    },
                    {
                        "state": "Inactive",
                        "addressPrefix": ["10.20.30.40/32"],
                        "source": "User",
                        "nextHopType": "None",
                    },
                ]
            },
            "Default VnetLocal",
        ),
        (
            {
                "value": [
                    {
                        "state": "Active",
                        "addressPrefix": ["10.20.31.0/24"],
                        "source": "Default",
                        "nextHopType": "VnetLocal",
                    }
                ]
            },
            "none",
        ),
    ],
)
def test_registry_path_ignores_inactive_routes_and_reports_no_match(
    fake_az: tuple[dict[str, str], Path], routes: dict[str, object], expected: str
) -> None:
    result = _run(fake_az, overrides={"AZ_ROUTES": json.dumps(routes)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert _rows(result.stdout)["build machine route"] == expected


@pytest.mark.parametrize(
    ("overrides", "row"),
    [
        ({"AZ_CONNECTIONS": "not-json"}, "private endpoint connections"),
        ({"AZ_CONNECTIONS_FAIL": "1"}, "private endpoint connections"),
        ({"AZ_DNS_FAIL": "1"}, "private DNS record"),
        ({"AZ_ROUTES_FAIL": "1"}, "build machine route"),
        ({"AZ_ROUTES": "not-json"}, "build machine route"),
    ],
)
def test_registry_path_unreadable_responses_are_unavailable(
    fake_az: tuple[dict[str, str], Path], overrides: dict[str, str], row: str
) -> None:
    result = _run(fake_az, overrides=overrides)
    assert _rows(result.stdout)[row] == "unavailable"


def test_registry_path_allowlist_drops_invalid_row_shapes(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    long_status = "A" * 81
    connections = json.dumps(
        [{"properties": {"privateLinkServiceConnectionState": {"status": long_status}}}]
    )
    result = _run(fake_az, overrides={"AZ_CONNECTIONS": connections})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "private endpoint connections" not in _rows(result.stdout)
