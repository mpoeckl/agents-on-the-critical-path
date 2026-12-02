# ruff: noqa: S603, S607

from __future__ import annotations

import json
import subprocess  # noqa: S404
from pathlib import Path

from critical_path.core.provisioning import load_provisioning_spec

from tests.infra.test_cloud_zone import fake_az as fake_az
from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = ROOT / "infra/cloud-zone/modules/apps-environment.bicep"
DNS = ROOT / "infra/cloud-zone/modules/apps-dns.bicep"
IDENTITIES = ROOT / "infra/cloud-zone/modules/identities.bicep"
APPS = ROOT / "infra/cloud-zone/modules/apps.bicep"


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
    dns_deployment = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Resources/deployments"
        and resource["name"] == "cloud-apps-dns"
    )
    dns_params = dns_deployment["properties"]["parameters"]
    assert "defaultDomain" in dns_params["defaultDomain"]["value"]
    assert "staticIp" in dns_params["staticIp"]["value"]


def test_private_dns_template() -> None:
    """The resolver's network alone links to the cloud environment's domain."""
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build", "--stdout", str(DNS)],
        capture_output=True,
        check=True,
        text=True,
    )
    resources = json.loads(result.stdout)["resources"]
    zone = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones"
    )
    assert zone["name"] == "[parameters('defaultDomain')]"
    records = next(
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones/A"
    )
    assert "*" in json.dumps(records)
    assert "@" in json.dumps(records)
    assert "staticIp" in str(records["properties"])
    links = [
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Network/privateDnsZones/virtualNetworkLinks"
    ]
    assert len(links) == 1
    assert "copy" not in links[0]
    assert links[0]["properties"]["virtualNetwork"]["id"] == "[parameters('platformVnetId')]"
    assert links[0]["properties"]["registrationEnabled"] is False


def test_identity_roles_are_scoped_to_resources() -> None:
    """Section 9.3 limits cloud identity roles to individual resources."""
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build", "--stdout", str(IDENTITIES)],
        capture_output=True,
        check=True,
        text=True,
    )
    template = json.loads(result.stdout)
    roles = [
        resource
        for resource in template["resources"]
        if resource["type"] == "Microsoft.Authorization/roleAssignments"
    ]
    assert len(roles) == 4
    assert all(role["properties"]["principalType"] == "ServicePrincipal" for role in roles)
    assert all("scope" in role for role in roles)
    assert all("guid(" in role["name"] for role in roles)
    compiled = json.dumps(template)
    for role_id in (
        "7f951dda-4ed3-4680-a7ca-43fe172d538d",
        "4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0",
        "69a216fc-b8fb-44d8-bc22-1f3c2cd27a39",
        "a97b65f3-24c7-4388-baec-2e87135dc908",
        "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd",
    ):
        assert role_id in compiled
    assert "l2c-" in compiled
    assert "c2l-" in compiled


def test_workers_mount_released_configuration() -> None:
    """Sections 8.2 and 8.3 mount released configuration into private workers."""
    bicep = require_tool("bicep")
    result = subprocess.run(
        [bicep, "build", "--stdout", str(APPS)],
        capture_output=True,
        check=True,
        text=True,
    )
    template = json.loads(result.stdout)
    expected = {
        "catalogue": "config/exchange/message-types.yaml",
        "model": "config/models/cloud-inner-loop.yaml",
        "chatProfile": "config/models/profiles/chat-tools-structured-v1.yaml",
        "embeddingsProfile": "config/models/profiles/embeddings-v1.yaml",
        "agent": "config/agents/hello-intake-1.yaml",
        "prompt": "config/agents/prompts/hello-intake-v1.txt",
    }
    for variable, path in expected.items():
        assert template["variables"][variable] == (ROOT / path).read_text(encoding="utf-8")
    app = template["resources"]["apps"]
    assert app["type"] == "Microsoft.App/containerApps"
    assert app["condition"] == "[parameters('deployApps')]"
    assert app["identity"]["type"] == "UserAssigned"
    assert app["properties"]["workloadProfileName"] == "Consumption"
    assert "ingress" not in app["properties"]["configuration"]
    assert app["properties"]["template"]["scale"] == {"minReplicas": 1, "maxReplicas": 1}
    container = app["properties"]["template"]["containers"][0]
    assert "validatedImages" in container["image"]
    assert "Authentication=ActiveDirectoryMSI" in container["env"]
    assert "OTEL_SDK_DISABLED" in container["env"]


def test_provisioning_spec_and_job(tmp_path: Path) -> None:
    """Section 9.3 gives each cloud unit only its own database role."""
    bicep = require_tool("bicep")
    result = subprocess.run(
        [
            bicep,
            "build-params",
            "--stdout",
            str(ROOT / "infra/cloud-zone/provisioning-test.bicepparam"),
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    parameters = json.loads(json.loads(result.stdout)["parametersJson"])
    spec_path = tmp_path / "cloud.json"
    spec_path.write_text(json.dumps(parameters["parameters"]["spec"]["value"]), encoding="utf-8")
    spec = load_provisioning_spec(spec_path)
    assert spec.zone == "cloud"
    assert spec.database == "exchange"
    assert spec.create_database is False
    assert {unit.unit: unit.writes_audit for unit in spec.units} == {
        "workflow-host": True,
        "exchange-relay": True,
        "partner-exchange": True,
        "notification-service": False,
    }
    assert all(unit.principal.type == "managed-identity" for unit in spec.units)

    template = json.loads(
        subprocess.run(
            [bicep, "build", "--stdout", str(APPS)],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    )
    job = template["resources"]["provisioning"]
    assert job["condition"] == "[not(empty(parameters('images')))]"
    assert job["identity"]["type"] == "UserAssigned"
    configuration = job["properties"]["configuration"]
    assert configuration["triggerType"] == "Manual"
    assert configuration["replicaTimeout"] == 1800
    assert configuration["replicaRetryLimit"] == 0
    container = job["properties"]["template"]["containers"][0]
    assert "critical_path.core.provisioning" in container["command"]
    assert "/app/config/provisioning/cloud.json" in container["command"]


def _run_up(env: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/cloud-zone-up.sh"), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        cwd=ROOT,
    )


def _release_stub(tmp_path: Path, env: dict[str, str]) -> None:
    references = {
        unit: f"registry.example.test/{unit}@sha256:{'a' * 64}"
        for unit in ("workflow-host", "exchange-relay", "partner-exchange", "notification-service")
    }
    stub = tmp_path / "release-lookup"
    stub.write_text(
        f"cp_release_images() {{ printf '%s\\n' '{json.dumps(references)}'; }}\n",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(stub)


def test_missing_platform_service_outputs_refuse_deployment(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    env["AZ_MISSING_OUTPUT"] = "queueIds"
    result = _run_up(env)
    assert result.returncode == 1
    assert "/azure platform-up" in result.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_unversioned_deploy_has_no_images_or_job(fake_az: tuple[dict[str, str], Path]) -> None:
    env, log = fake_az
    result = _run_up(env)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert commands.count("stack group create") == 1
    assert "containerapp job start" not in commands
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert parameters["parameters"]["images"]["value"] == {}
    assert parameters["parameters"]["deployApps"]["value"] is False


def test_bad_version_and_missing_release_helper_do_not_call_azure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    for version in ("BAD-1", "123abcd-1"):
        result = _run_up(env, version)
        assert result.returncode == 1
        assert not log.exists()
    assert "without a version" in result.stdout


def test_release_provisions_before_deploying_workers(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    first = commands.index("stack group create")
    job = commands.index("containerapp job start")
    wait = commands.index("containerapp job execution")
    second = commands.index("stack group create", first + 1)
    health = commands.index("containerapp revision show")
    assert first < job < wait < second < health
    assert "CP_DEPLOY_APPS=false" in commands[first:job]
    assert "CP_DEPLOY_APPS=true" in commands[second:health]
    assert "Healthy" in result.stdout
    assert "sha256" not in result.stdout


def test_failed_provisioning_never_deploys_workers(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["AZ_EXECUTION_STATUS"] = "Failed"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    commands = log.read_text(encoding="utf-8")
    assert commands.count("stack group create") == 1
    assert "containerapp job logs" in commands
    assert "Provisioning execution status: Failed" in result.stdout
    assert "failed:provisioning step=connection error=RuntimeError" in result.stdout
