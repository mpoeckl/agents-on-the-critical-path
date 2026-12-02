# ruff: noqa: S603, S607

from __future__ import annotations

import json
import subprocess  # noqa: S404
from pathlib import Path

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = ROOT / "infra/cloud-zone/modules/apps-environment.bicep"


def test_environment_and_private_dns_template() -> None:
    """The cloud environment keeps system logs only and resolves through private DNS."""
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build", "--stdout", str(ENVIRONMENT)],
        capture_output=True,
        check=True,
        text=True,
    )
    template = json.loads(result.stdout)
    resources = template["resources"]
    deployment = next(
        resource for resource in resources if resource["type"] == "Microsoft.Resources/deployments"
    )
    params = deployment["properties"]["parameters"]
    assert params["internal"]["value"] is True
    assert params["workloadProfiles"]["value"] == [
        {"name": "Consumption", "workloadProfileType": "Consumption"}
    ]
    assert params["appLogsConfiguration"]["value"] == {"destination": "azure-monitor"}
    diagnostic = params["diagnosticSettings"]["value"]
    assert len(diagnostic) == 1
    assert diagnostic[0]["logCategoriesAndGroups"] == [{"category": "ContainerAppSystemLogs"}]
    assert diagnostic[0]["metricCategories"] == [{"category": "AllMetrics"}]
    zone = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones"
    )
    assert "defaultDomain" in zone["name"]
    records = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones/A"
    )
    assert "*" in json.dumps(template)
    assert "@" in json.dumps(template)
    assert "staticIp" in str(records["properties"])
    links = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones/virtualNetworkLinks"
    )
    assert "cloudVnetId" in json.dumps(template)
    assert "platformVnetId" in json.dumps(template)
    assert links["properties"]["registrationEnabled"] is False
