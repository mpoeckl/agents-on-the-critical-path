# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess  # noqa: S404
from pathlib import Path

import pytest
import yaml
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
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    template = json.loads(result.stdout)
    assert template["variables"]["units"] == [
        "workflow-host",
        "exchange-relay",
        "partner-exchange",
        "notification-service",
    ]
    unit_identities = json.dumps(template["outputs"]["unitIdentities"])
    for unit in template["variables"]["units"]:
        assert unit in unit_identities
    resources = template["resources"]
    if isinstance(resources, dict):
        resources = list(resources.values())
    roles = [
        resource
        for resource in resources
        if resource["type"] == "Microsoft.Authorization/roleAssignments"
    ]
    assert len(roles) == 5
    assert all(role["properties"]["principalType"] == "ServicePrincipal" for role in roles)
    assert all("scope" in role for role in roles)
    assert all("guid(" in role["name"] for role in roles)
    collector_role = next(
        role for role in roles if "telemetryDataCollectionRuleId" in json.dumps(role)
    )
    assert collector_role["condition"] == "[equals(parameters('mode'), 'platform-roles')]"
    assert "Microsoft.Insights/dataCollectionRules" in collector_role["scope"]
    assert collector_role["properties"]["principalId"] == (
        "[parameters('telemetryCollectorPrincipalId')]"
    )
    assert "telemetryCollectorIdentity" in template["outputs"]
    compiled = json.dumps(template)
    for role_id in (
        "7f951dda-4ed3-4680-a7ca-43fe172d538d",
        "3913510d-42f4-4e42-8a64-420c390055eb",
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
        "tierAModel": "config/models/cloud-tier-a.yaml",
        "chatProfile": "config/models/profiles/chat-tools-structured-v1.yaml",
        "chatCompletionProfile": "config/models/profiles/chat-tools-structured-completion-v1.yaml",
        "embeddingsProfile": "config/models/profiles/embeddings-v1.yaml",
        "agent": "config/agents/hello-intake-1.yaml",
        "prompt": "config/agents/prompts/hello-intake-v1.txt",
        "partners": "config/exchange/partners.yaml",
    }
    for variable, path in expected.items():
        assert template["variables"][variable] == (ROOT / path).read_text(encoding="utf-8")
    workers = {worker["name"]: worker for worker in template["variables"]["workers"]}
    assert set(workers) == {
        "workflow-host",
        "exchange-relay",
        "notification-service",
        "partner-exchange",
    }
    for worker in workers.values():
        secrets = {item["name"]: item["value"] for item in worker["secrets"]}
        mounts = {item["volumeName"]: item["mountPath"] for item in worker["mounts"]}
        for volume in worker["volumes"]:
            for item in volume["secrets"]:
                reference = re.fullmatch(r"\[variables\('(\w+)'\)\]", secrets[item["secretRef"]])
                assert reference is not None
                variable = reference.group(1)
                assert f"{mounts[volume['name']]}/{item['path']}" == f"/app/{expected[variable]}"
    assert {item["name"] for item in workers["workflow-host"]["extraEnvironment"]} == {
        "ZONE",
        "MODEL_ENVIRONMENT",
        "SCREENING",
        "CONTENT_SAFETY_ENDPOINT",
        "SCREENING_CLIENT_ID",
        "MODEL_ENDPOINT_EXTRACTION",
        "MODEL_CLIENT_ID",
    }
    assert {item["name"] for item in workers["exchange-relay"]["extraEnvironment"]} == {
        "SERVICEBUS_NAMESPACE",
        "EXCHANGE_CLIENT_ID",
    }
    assert {item["name"] for item in workers["notification-service"]["extraEnvironment"]} == {
        "NOTIFICATION_LINK_BASE",
        "NOTIFICATION_CHANNEL",
    }
    assert {item["name"] for item in workers["partner-exchange"]["extraEnvironment"]} == {
        "PARTNER_DIRECTORY_FILE",
        "PARTNER_TOKEN_ISSUER",
        "PARTNER_TOKEN_AUDIENCE",
        "PARTNER_JWKS_URL",
    }
    app = template["resources"]["apps"]
    assert app["type"] == "Microsoft.App/containerApps"
    assert "parameters('deployApps')" in app["condition"]
    assert "parameters('deployPartnerPath')" in app["condition"]
    assert app["identity"]["type"] == "UserAssigned"
    assert app["properties"]["workloadProfileName"] == "Consumption"
    ingress = app["properties"]["configuration"]["ingress"]
    assert "partner-exchange" in ingress
    assert "apiManagementSubnetPrefix" in ingress
    assert "allowInsecure" in ingress
    assert "ipSecurityRestrictions" in ingress
    assert app["properties"]["template"]["scale"] == {"minReplicas": 1, "maxReplicas": 1}
    container = app["properties"]["template"]["containers"][0]
    assert "validatedWorkerImages" in container["image"]
    assert "Authentication=ActiveDirectoryMSI" in container["env"]
    worker_environment = json.dumps(container["env"])
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" in worker_environment
    assert "DEPLOYMENT_ZONE" in worker_environment
    assert "DEPLOYMENT_ENVIRONMENT" in worker_environment
    assert "OTEL_SDK_DISABLED" not in worker_environment
    assert "telemetryCollectorEndpoint" in worker_environment
    assert "ENABLE_SENSITIVE_DATA" not in worker_environment
    assert "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT" not in worker_environment
    assert "internal." in template["variables"]["telemetryCollectorEndpoint"]
    assert "https://" in template["variables"]["telemetryCollectorEndpoint"]
    environment = container["env"] + json.dumps(
        [worker["extraEnvironment"] for worker in workers.values()]
    )
    assert not re.search(r"password|pwd|accountkey", environment, re.IGNORECASE)
    validated = template["variables"]["validatedImages"]
    assert "empty(parameters('images'))" in validated
    assert validated.count("fail(") == 4
    validated_workers = template["variables"]["validatedWorkerImages"]
    assert "parameters('workerImages')" in validated_workers
    assert validated_workers.count("fail(") == 4
    collector = template["resources"]["telemetryCollector"]
    assert collector["name"] == "[format('{0}-telemetry-collector', parameters('namePrefix'))]"
    assert collector["condition"] == "[parameters('deployApps')]"
    assert collector["identity"]["type"] == "UserAssigned"
    assert "parameters('telemetryCollectorIdentity').id" in json.dumps(collector["identity"])
    collector_properties = collector["properties"]
    ingress = collector_properties["configuration"]["ingress"]
    assert ingress == {"external": False, "targetPort": 4318, "transport": "http"}
    assert collector_properties["template"]["scale"] == {"minReplicas": 1, "maxReplicas": 1}
    collector_container = collector_properties["template"]["containers"][0]
    assert "validatedTelemetryCollectorImage" in collector_container["image"]
    assert collector_container["args"] == [
        "--config=/app/config/telemetry/collector.yaml",
        "--config=/app/config/telemetry/collector-cloud.yaml",
    ]
    assert collector_container["resources"] == {"cpu": "[json('0.5')]", "memory": "1Gi"}
    assert [probe["type"] for probe in collector_container["probes"]] == [
        "Liveness",
        "Readiness",
    ]
    assert all(probe["httpGet"]["port"] == 13133 for probe in collector_container["probes"])
    assert {mount["mountPath"] for mount in collector_container["volumeMounts"]} == {
        "/app/config/telemetry"
    }
    secret_volume = collector_properties["template"]["volumes"][0]
    assert secret_volume["storageType"] == "Secret"
    assert {secret["path"] for secret in secret_volume["secrets"]} == {
        "collector.yaml",
        "collector-cloud.yaml",
    }
    generated_expression = template["variables"]["generatedCollectorConfig"]
    generated_match = re.fullmatch(r"\[variables\('([^']+)'\)\]", generated_expression)
    assert generated_match is not None
    generated_object = template["variables"][generated_match.group(1)]
    generated_file = ROOT / "config/telemetry/collector.yaml"
    assert yaml.safe_load(json.dumps(generated_object)) == yaml.safe_load(
        generated_file.read_text(encoding="utf-8")
    )
    generated_text = json.dumps(generated_object, separators=(",", ":"))
    collector_secrets = {
        secret["name"]: secret["value"]
        for secret in collector_properties["configuration"]["secrets"]
    }
    assert collector_secrets["collector-generated-yaml"] == (
        "[string(variables('generatedCollectorConfig'))]"
    )
    assert collector_secrets["collector-cloud-yaml"] == "[variables('cloudCollectorConfig')]"
    expanded_resource = json.dumps(collector).replace(
        json.dumps(collector_secrets["collector-generated-yaml"]), json.dumps(generated_text)
    )
    expanded_resource = expanded_resource.replace(
        json.dumps(collector_secrets["collector-cloud-yaml"]),
        json.dumps((ROOT / "infra/cloud-zone/collector-cloud.yaml").read_text(encoding="utf-8")),
    )
    assert len(expanded_resource.encode("utf-8")) < 1_048_576
    collector_environment = {item["name"]: item["value"] for item in collector_container["env"]}
    assert collector_environment["TELEMETRY_CLIENT_ID"] == (
        "[parameters('telemetryCollectorIdentity').clientId]"
    )
    assert collector_environment["TELEMETRY_TRACES_ENDPOINT"] == (
        "[parameters('telemetryTracesEndpoint')]"
    )
    assert collector_environment["TELEMETRY_LOGS_ENDPOINT"] == (
        "[parameters('telemetryLogsEndpoint')]"
    )
    assert collector_environment["TELEMETRY_METRICS_ENDPOINT"] == (
        "[parameters('telemetryMetricsEndpoint')]"
    )
    assert collector_environment["DEPLOYMENT_ZONE"] == "cloud"
    assert (
        collector_environment["DEPLOYMENT_ENVIRONMENT"] == "[parameters('deploymentEnvironment')]"
    )
    smoke = next(
        resource
        for resource in template["resources"].values()
        if resource.get("name") == "[format('{0}-model-smoke', parameters('namePrefix'))]"
    )
    assert smoke["name"] == "[format('{0}-model-smoke', parameters('namePrefix'))]"
    assert smoke["condition"] == "[not(empty(parameters('images')))]"
    smoke_container = smoke["properties"]["template"]["containers"][0]
    smoke_environment = {item["name"]: item["value"] for item in smoke_container["env"]}
    assert smoke_environment["OTEL_SDK_DISABLED"] == "true"
    assert smoke_container["command"] == [
        "python",
        "-m",
        "critical_path.models.smoke",
        "--zone",
        "cloud",
    ]
    worker_client_id = next(
        item["value"]
        for item in workers["workflow-host"]["extraEnvironment"]
        if item["name"] == "MODEL_CLIENT_ID"
    )
    smoke_client_id = next(
        item["value"] for item in smoke_container["env"] if item["name"] == "MODEL_CLIENT_ID"
    )
    assert smoke_client_id == worker_client_id
    canary = template["resources"]["telemetryCanary"]
    assert "parameters('deployApps')" in canary["condition"]
    assert "parameters('deployTelemetryCanary')" in canary["condition"]
    canary_container = canary["properties"]["template"]["containers"][0]
    assert canary_container["image"] == "[variables('validatedWorkerImages')['workflow-host']]"
    assert canary_container["command"] == [
        "python",
        "-m",
        "critical_path.telemetry.canary",
    ]
    assert {item["name"]: item["value"] for item in canary_container["env"]} == {
        "DEPLOYMENT_ENVIRONMENT": "tier-a",
        "DEPLOYMENT_ZONE": "cloud",
        "OTEL_EXPORTER_OTLP_ENDPOINT": "[variables('telemetryCollectorEndpoint')]",
    }
    parameter_files = list((ROOT / "infra/cloud-zone").glob("*.bicepparam"))
    enabled_files = [
        path.name
        for path in parameter_files
        if "param deployTelemetryCanary = true" in path.read_text(encoding="utf-8")
    ]
    assert enabled_files == ["test.bicepparam"]


def test_image_digest_validation() -> None:
    """Section 13.1 deploys only the requested registry's digest-pinned images."""
    bicep = require_tool("bicep")
    prefix = "registry.example.test/workflow-host@sha256:"
    for image, expected in (
        (prefix + "a" * 64, True),
        (prefix + "A" * 64, True),
        (prefix + "a" * 63, False),
        (prefix + "g" * 64, False),
        ("other.example.test/workflow-host@sha256:" + "a" * 64, False),
        ("registry.example.test/workflow-host:latest", False),
    ):
        result = subprocess.run(
            [
                bicep,
                "build-params",
                "--stdout",
                str(ROOT / "infra/cloud-zone/images-test.bicepparam"),
            ],
            capture_output=True,
            check=True,
            text=True,
            env=os.environ | {"TEST_CLOUD_IMAGE": image},
        )
        parameters = json.loads(json.loads(result.stdout)["parametersJson"])
        assert parameters["parameters"]["valid"]["value"] is expected


def test_telemetry_collector_image_digest_validation() -> None:
    """Section 13.1 deploys the collector from its pinned registry mirror."""
    bicep = require_tool("bicep")
    prefix = "registry.example.test/thirdparty/opentelemetry-collector-contrib@sha256:"
    for image, expected in (
        (prefix + "a" * 64, True),
        (prefix + "A" * 64, True),
        (prefix + "a" * 63, False),
        (prefix + "g" * 64, False),
        ("other.example.test/thirdparty/opentelemetry-collector-contrib@sha256:" + "a" * 64, False),
        ("registry.example.test/other/collector@sha256:" + "a" * 64, False),
    ):
        result = subprocess.run(
            [
                bicep,
                "build-params",
                "--stdout",
                str(ROOT / "infra/cloud-zone/images-test.bicepparam"),
            ],
            capture_output=True,
            check=True,
            text=True,
            env=os.environ | {"TEST_TELEMETRY_COLLECTOR_IMAGE": image},
        )
        parameters = json.loads(json.loads(result.stdout)["parametersJson"])
        assert parameters["parameters"]["collectorValid"]["value"] is expected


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
    assert {item["name"]: item["value"] for item in container["env"]}["OTEL_SDK_DISABLED"] == "true"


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


def test_provisioning_stream_reads_logs_without_timeout(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    for command in ("date", "rm"):
        executable = shutil.which(command)
        assert executable is not None
        (tools / command).symlink_to(executable)
    az = tools / "az"
    az.write_text(
        "#!/bin/sh\n"
        'printf \'%s\\n\' "$*" >"$AZ_STREAM_ARGUMENTS"\n'
        "printf 'database: present\\nmigrations: 3 applied\\n' >\"$AZ_STREAM_CAPTURE\"\n",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = os.environ | {
        "PATH": str(tools),
        "AZ_STREAM_ARGUMENTS": str(tmp_path / "arguments"),
        "AZ_STREAM_CAPTURE": str(tmp_path / "stream"),
        "CP_LIBRARY": str(ROOT / "scripts/azure-ops.d/lib.sh"),
        "CP_PROVISIONING_LIBRARY": str(ROOT / "scripts/azure-ops.d/_provisioning.sh"),
        "CP_PROVISIONING_JOB": "cp-provision-cloud",
        "RG_CLOUD": "rg-test",
    }
    result = subprocess.run(
        [
            "/bin/bash",
            "-c",
            'source "$CP_LIBRARY"; source "$CP_PROVISIONING_LIBRARY"; '
            "CP_PROVISIONING_JOB=cp-provision-cloud; "
            "CP_PROVISIONING_EXTENSION_DIR=extension; "
            'cp_provisioning_stream execution-1 "$AZ_STREAM_CAPTURE" 0 false',
        ],
        capture_output=True,
        check=False,
        text=True,
        env=env,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "stream").read_text(encoding="utf-8").splitlines() == [
        "database: present",
        "migrations: 3 applied",
    ]
    assert "--follow false" in (tmp_path / "arguments").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "output",
    [
        "serviceBusHost",
        "queueIds",
        "registryId",
        "registryLoginServer",
        "telemetryDataCollectionRuleId",
        "telemetryTracesEndpoint",
        "telemetryLogsEndpoint",
        "telemetryMetricsEndpoint",
    ],
)
def test_missing_platform_service_outputs_refuse_deployment(
    fake_az: tuple[dict[str, str], Path], output: str
) -> None:
    env, log = fake_az
    env["AZ_MISSING_OUTPUT"] = output
    result = _run_up(env)
    assert result.returncode == 1
    assert "./deploy.sh platform-up" in result.stdout
    assert "stack group create" not in log.read_text(encoding="utf-8")


def test_unversioned_deploy_has_no_images_or_job(fake_az: tuple[dict[str, str], Path]) -> None:
    env, log = fake_az
    result = _run_up(env)
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert commands.count("stack group create") == 2
    assert "API Management public network access" in result.stdout
    assert "containerapp job start" not in commands
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text(encoding="utf-8"))
    assert parameters["parameters"]["images"]["value"] == {}
    assert parameters["parameters"]["deployApps"]["value"] is False
    assert parameters["parameters"]["telemetryCollectorImage"]["value"] == (
        "registry.example.test/thirdparty/opentelemetry-collector-contrib@"
        "sha256:3e18fe04181de50bdd72e23ad4a4d6214b54351e63d496f1c58127cc4541ad7f"
    )
    assert parameters["parameters"]["telemetryDataCollectionRuleId"]["value"].endswith(
        "/dataCollectionRules/dcr-platform"
    )
    assert parameters["parameters"]["telemetryTracesEndpoint"]["value"] == (
        "https://telemetry.example.test/traces"
    )


def _existing_cloud_apps(env: dict[str, str]) -> None:
    env["AZ_CLOUD_STACK_RESOURCES"] = json.dumps(
        [
            {
                "id": "/subscriptions/test/resourceGroups/rg-test/providers/"
                f"Microsoft.App/containerApps/cp-{unit}"
            }
            for unit in (
                "workflow-host",
                "exchange-relay",
                "notification-service",
                "partner-exchange",
                "telemetry-collector",
            )
        ]
    )


def test_cloud_parameter_worker_images_default_to_release_images() -> None:
    bicep = require_tool("bicep")
    env = os.environ | {"CP_CLOUD_IMAGES": '{"workflow-host":"release"}'}
    env.pop("CP_WORKER_IMAGES", None)
    result = subprocess.run(
        [bicep, "build-params", "--stdout", str(ROOT / "infra/cloud-zone/test.bicepparam")],
        capture_output=True,
        check=True,
        text=True,
        env=env,
    )
    parameters = json.loads(json.loads(result.stdout)["parametersJson"])["parameters"]
    assert parameters["workerImages"]["value"] == parameters["images"]["value"]


def test_existing_workers_keep_images_until_provisioning_succeeds(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    _existing_cloud_apps(env)
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    parameters = [
        json.loads(Path(f"{env['AZ_PARAMETER_CAPTURE']}.{number}").read_text())["parameters"]
        for number in (1, 2, 3)
    ]
    for phase in parameters[:2]:
        assert phase["deployApps"]["value"] is True
        assert phase["images"]["value"]["exchange-relay"].endswith("a" * 64)
        assert phase["workerImages"]["value"]["exchange-relay"].endswith("b" * 64)
        assert phase["telemetryCollectorImage"]["value"].endswith("b" * 64)
    assert parameters[2]["workerImages"]["value"] == parameters[2]["images"]["value"]
    assert not parameters[2]["telemetryCollectorImage"]["value"].endswith("b" * 64)


def test_partial_worker_deployment_resumes_with_release_images_for_missing_apps(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    env["AZ_CLOUD_STACK_RESOURCES"] = json.dumps(
        [
            {
                "id": "/subscriptions/test/resourceGroups/rg-test/providers/"
                "Microsoft.App/containerApps/cp-workflow-host"
            },
            {
                "id": "/subscriptions/test/resourceGroups/rg-test/providers/"
                "Microsoft.App/containerApps/cp-telemetry-collector"
            },
        ]
    )
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    parameters = [
        json.loads(Path(f"{env['AZ_PARAMETER_CAPTURE']}.{number}").read_text())["parameters"]
        for number in (1, 2, 3)
    ]
    for phase in parameters[:2]:
        assert phase["deployApps"]["value"] is True
        assert phase["workerImages"]["value"]["workflow-host"].endswith("b" * 64)
        assert phase["workerImages"]["value"]["exchange-relay"].endswith("a" * 64)
        assert phase["workerImages"]["value"]["notification-service"].endswith("a" * 64)
        assert phase["workerImages"]["value"]["partner-exchange"].endswith("a" * 64)
        assert phase["telemetryCollectorImage"]["value"].endswith("b" * 64)
    assert parameters[2]["workerImages"]["value"] == parameters[2]["images"]["value"]


def test_existing_worker_image_read_retries_throttling(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    _existing_cloud_apps(env)
    env["AZ_APP_THROTTLE_ONCE"] = "cp-workflow-host"
    env["CP_AZ_RETRY_DELAYS"] = "0 0 0"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text().count("containerapp show --name cp-workflow-host") >= 2
    assert Path(env["AZ_APP_THROTTLE_STATE"]).exists()
    assert "network application-gateway show-backend-health" in log.read_text()
    assert int(Path(env["CURL_READINESS_COUNT"]).read_text()) >= 1


def test_existing_workers_refuse_unversioned_update(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    _existing_cloud_apps(env)
    result = _run_up(env)
    assert result.returncode == 1
    assert "./deploy.sh cloud-zone-up <version>" in result.stdout + result.stderr
    assert "stack group create" not in log.read_text()
    assert "secret set" not in log.read_text()


def test_explicit_remove_apps_allows_unversioned_update(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, _ = fake_az
    _existing_cloud_apps(env)
    result = _run_up(env, "--remove-apps")
    assert result.returncode == 0, result.stdout + result.stderr
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text())["parameters"]
    assert parameters["deployApps"]["value"] is False
    assert parameters["images"]["value"] == {}


def test_existing_workers_refuse_when_an_image_cannot_be_read(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    _existing_cloud_apps(env)
    env["AZ_APP_IMAGE_FAIL"] = "cp-exchange-relay"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    assert "Could not read the deployed image for cp-exchange-relay" in (
        result.stdout + result.stderr
    )
    assert "stack group create" not in log.read_text()


@pytest.mark.parametrize(
    "overrides",
    [{"AZ_CLOUD_STACK_READ_FAIL": "1"}, {"AZ_CLOUD_STACK_RESOURCES": "null"}],
)
def test_existing_stack_resources_must_be_read_before_deployment(
    fake_az: tuple[dict[str, str], Path], overrides: dict[str, str]
) -> None:
    env, log = fake_az
    env.update(overrides)
    result = _run_up(env)
    assert result.returncode == 1
    assert "Cloud stack resources" in result.stdout + result.stderr or (
        "Could not read cloud stack resources" in result.stdout + result.stderr
    )
    assert "stack group create" not in log.read_text()
    assert "secret set" not in log.read_text()


def test_failed_provisioning_preserves_existing_worker_images(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, _ = fake_az
    _release_stub(tmp_path, env)
    _existing_cloud_apps(env)
    env["AZ_EXECUTION_STATUS"] = "Failed"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    parameters = json.loads(Path(env["AZ_PARAMETER_CAPTURE"]).read_text())["parameters"]
    assert parameters["deployApps"]["value"] is True
    assert parameters["workerImages"]["value"]["workflow-host"].endswith("b" * 64)
    assert not Path(f"{env['AZ_PARAMETER_CAPTURE']}.3").exists()


def test_invalid_release_version_does_not_call_azure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    env, log = fake_az
    for version in ("invalid/version", "1.2.3.4"):
        result = _run_up(env, version)
        assert result.returncode == 3
        assert not log.exists()
        assert "Invalid release version" in result.stderr


def test_release_provisions_before_deploying_workers(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["AZ_REMAINING_RESOURCES"] = (
        '[{"name":"resource-00000000-0000-0000-0000-000000000001","type":"Example/resource"}]'
    )
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    first = commands.index("stack group create")
    job = commands.index("containerapp job start")
    wait = commands.index("containerapp job execution show")
    second = commands.index("stack group create", first + 1)
    third = commands.index("stack group create", second + 1)
    health = commands.index("containerapp revision show")
    assert first < second < job < wait < third < health
    assert "CP_DEPLOY_APPS=false" in commands[first:job]
    assert "CP_DEPLOY_APPS=true" in commands[third:health]
    assert "Healthy" in result.stdout
    assert "sha256" not in result.stdout
    assert not re.search(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", result.stdout)


def test_failed_provisioning_never_deploys_workers(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["AZ_EXECUTION_LIST"] = json.dumps(
        [
            {
                "name": "execution-running",
                "properties": {
                    "status": "Running",
                    "startTime": "2026-12-22T00:00:00Z",
                    "template": {
                        "containers": [{"image": "registry.example.test/provision:current"}]
                    },
                },
            }
        ]
    )
    env["AZ_EXECUTION_STATUS"] = "Failed"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 1
    commands = log.read_text(encoding="utf-8")
    assert commands.count("stack group create") == 2
    assert "containerapp job start" not in commands
    assert "--job-execution-name execution-running" in commands
    assert "containerapp job logs" in commands
    assert "Provisioning execution status: Failed" in result.stdout
    assert "failed:provisioning step=connection error=RuntimeError" in result.stdout
    assert "test-token-canary" not in result.stdout
    assert not re.search(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", result.stdout)


def test_release_reuses_running_provisioning_execution(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["AZ_EXECUTION_LIST"] = json.dumps(
        [
            {
                "name": "execution-running",
                "properties": {
                    "status": "Running",
                    "startTime": "2026-12-22T00:00:00Z",
                    "template": {
                        "containers": [{"image": "registry.example.test/provision:current"}]
                    },
                },
            }
        ]
    )
    env["AZ_EXECUTION_SEQUENCE"] = "Running,Running,Succeeded"
    env["CP_WAIT_INTERVAL"] = "1"
    env["CP_PROVISIONING_STALL_SECONDS"] = "1"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert "containerapp job execution list" in commands
    assert "containerapp job execution show" in commands
    assert "--job-execution-name execution-running" in commands
    assert "containerapp job start" not in commands


def test_release_waits_for_different_image_before_starting_provisioning(
    tmp_path: Path, fake_az: tuple[dict[str, str], Path]
) -> None:
    env, log = fake_az
    _release_stub(tmp_path, env)
    env["AZ_EXECUTION_LIST"] = json.dumps(
        [
            {
                "name": "execution-old",
                "properties": {
                    "status": "Running",
                    "template": {"containers": [{"image": "registry.example.test/provision:old"}]},
                },
            }
        ]
    )
    env["AZ_EXECUTION_SEQUENCE"] = "Running,Succeeded,Succeeded"
    env["CP_WAIT_INTERVAL"] = "0"
    result = _run_up(env, "123abcd-1")
    assert result.returncode == 0, result.stdout + result.stderr
    commands = log.read_text(encoding="utf-8")
    assert commands.count("containerapp job start") == 1
    assert commands.index("--job-execution-name execution-old") < commands.index(
        "containerapp job start"
    )
    assert "--job-execution-name execution-1" in commands
