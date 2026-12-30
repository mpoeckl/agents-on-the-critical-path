from __future__ import annotations

import ast
import json
import os
import re
import subprocess  # noqa: S404
import textwrap
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.infra.tools import require_tool

ROOT = Path(__file__).resolve().parents[2]
OVERLAY = ROOT / "deploy/overlays/cloud/tier-a-tests"
PLATFORM = ROOT / "deploy/platform/sites/cloud/infrastructure"
COMMAND = ROOT / "scripts/azure-ops.d/tier-a-test.sh"
SITE_RUN = "r1a2b3c"
RELEASE_CONFIGURATIONS = [
    {
        "name": "platform",
        "properties": {
            "ociRepository": {
                "url": "oci://registry.azurecr.io/releases/platform",
                "repositoryRef": {"tag": "abcdef0-42"},
                "verify": {"verificationConfig": {"cosign.pub": "platform-public-key"}},
            }
        },
    },
    {
        "name": "release-workflow-host",
        "properties": {
            "ociRepository": {
                "url": "oci://registry.azurecr.io/releases/local-zone",
                "repositoryRef": {"digest": "sha256:" + "a" * 64},
                "verify": {"verificationConfig": {"cosign.pub": "release-public-key"}},
            }
        },
    },
]
SERVICE_TOKEN_SERVICES = {
    "decision-service": ("SERVICE_TOKEN_AUDIENCE", "SERVICE_ACCOUNT_UNITS"),
    "tool-gateway": ("SERVICE_TOKEN_AUDIENCE", "SERVICE_ACCOUNT_UNITS"),
    "connector-host": ("CONNECTOR_AUDIENCE", "CONNECTOR_SERVICE_ACCOUNTS"),
}


def _render(kustomize: str, path: Path) -> list[dict[str, Any]]:
    result = subprocess.run(  # noqa: S603
        [kustomize, "build", "--load-restrictor", "LoadRestrictionsNone", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return [document for document in yaml.safe_load_all(result.stdout) if document]


@pytest.fixture(scope="module")
def kustomize() -> str:
    return require_tool("kustomize")


def test_incident_drill_cronjob_is_suspended_and_uses_test_identity(kustomize: str) -> None:
    resources = _render(kustomize, OVERLAY)
    cron = next(
        item
        for item in resources
        if item["kind"] == "CronJob" and item["metadata"]["name"] == "tier-a-incident-drill"
    )
    assert cron["spec"]["suspend"] is True
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"
    job = cron["spec"]["jobTemplate"]["spec"]
    assert job["activeDeadlineSeconds"] == 2100
    assert job["backoffLimit"] == 0
    pod = job["template"]["spec"]
    assert pod["serviceAccountName"] == "tier-a-tests"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    container = pod["containers"][0]
    assert container["command"] == ["python", "-m", "tier_a.incident_drill"]
    assert container["image"] == "${SITE_REGISTRY}/tier-a-tests"
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    environment = {entry["name"]: entry["value"] for entry in container["env"]}
    assert {
        "SITE_TEST_RUN",
        "INCIDENT_DRILL_STARTED_AT",
        "INCIDENT_DRILL_DECISION_TYPE",
        "INCIDENT_DRILL_CASE_ID",
        "INCIDENT_DRILL_DECISION_ID",
        "INCIDENT_DRILL_HOLD_ID",
        "INCIDENT_DRILL_SWITCH_AGENTSTEP",
        "INCIDENT_DRILL_SWITCH_R3",
        "INCIDENT_DRILL_SWITCH_INTAKE",
        "INCIDENT_DRILL_SWITCH_SUSPENDED",
        "INCIDENT_DRILL_UNIT",
        "INCIDENT_DRILL_CLEARANCE",
    } <= set(environment)
    assert environment["INCIDENT_DRILL_DECISION_TYPE"] == "hello-decision"
    assert environment["INCIDENT_DRILL_UNIT"] == "sample"
    assert environment["INCIDENT_DRILL_CLEARANCE"] == "DC2"


def _model_audience(path: Path) -> str:
    deployment = yaml.safe_load(path.read_text(encoding="utf-8"))
    volumes = deployment["spec"]["template"]["spec"]["volumes"]
    model_volume = next(volume for volume in volumes if volume["name"] == "token-model-serving")
    return next(
        source["serviceAccountToken"]["audience"]
        for source in model_volume["projected"]["sources"]
        if "serviceAccountToken" in source
    )


def _permission_matrix(path: Path) -> dict[str, Any]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "PermissionMatrix"
            and node.args
        ):
            matrix = ast.literal_eval(node.args[0])
            assert isinstance(matrix, dict)
            return matrix
    raise AssertionError(f"Permission matrix not found in {path}")


def test_tier_a_image_includes_evaluation_runner_and_gate_reports() -> None:
    dockerfile = (ROOT / "tests/tier_a/Dockerfile").read_text(encoding="utf-8")
    assert (
        "uv sync --locked --no-dev --no-editable --package decision-service "
        "--package evaluation-runner"
    ) in dockerfile
    for report in (
        "hello-v1.hello-explorer.report.json",
        "hello-v1.rules-only.report.json",
    ):
        assert (
            f"COPY samples/hello-world/evaluation/{report} "
            f"/app/samples/hello-world/evaluation/{report}"
        ) in dockerfile


def test_tier_a_image_writes_unbuffered_output() -> None:
    dockerfile = (ROOT / "tests/tier_a/Dockerfile").read_text(encoding="utf-8")
    environment = [line for line in dockerfile.splitlines() if line.startswith("ENV ")]
    assert any("PYTHONUNBUFFERED=1" in line.split() for line in environment)


def test_tier_a_job_overlay_matches_base_model_audiences_and_settings(
    kustomize: str,
) -> None:
    resources = _render(kustomize, OVERLAY)
    job = next(item for item in resources if item["kind"] == "Job")
    assert job["metadata"]["name"] == "tier-a-tests-${SITE_TEST_RUN}"
    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["activeDeadlineSeconds"] == 900
    assert job["spec"]["ttlSecondsAfterFinished"] == 3600
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == "tier-a-tests"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["containers"][0]["image"] == "${SITE_REGISTRY}/tier-a-tests"
    assert pod["containers"][0]["resources"]["requests"]
    assert pod["containers"][0]["resources"]["limits"]

    projected = {
        source["serviceAccountToken"]["audience"]
        for volume in pod["volumes"]
        if volume.get("projected")
        for source in volume["projected"]["sources"]
        if "serviceAccountToken" in source
    }
    base_audiences = {
        _model_audience(ROOT / f"deploy/base/{unit}/deployment.yaml")
        for unit in ("workflow-host", "tool-gateway")
    }
    assert len(base_audiences) == 1
    service_audiences = set(SERVICE_TOKEN_SERVICES)
    assert projected == {*base_audiences, "tier-a-tests-other", *service_audiences}

    mounts = {mount["name"]: mount for mount in pod["containers"][0]["volumeMounts"]}
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    for audience in service_audiences:
        volume_name = f"{audience}-token"
        assert volumes[volume_name]["projected"] == {
            "defaultMode": 288,
            "sources": [
                {
                    "serviceAccountToken": {
                        "audience": audience,
                        "expirationSeconds": 3600,
                        "path": "token",
                    }
                }
            ],
        }
        assert mounts[volume_name] == {
            "name": volume_name,
            "mountPath": f"/var/run/secrets/tokens/{audience}",
            "readOnly": True,
        }

    settings = {item["name"]: item.get("value") for item in pod["containers"][0]["env"]}
    assert {
        "SITE_TEST_RUN",
        "SITE_PRIVATE_ENDPOINT_PREFIX",
        "SITE_EXCHANGE_NAMESPACE",
        "SITE_REGISTRY",
        "SITE_MODEL_ENDPOINTS_REASONING",
        "SITE_MODEL_ENDPOINTS_EMBEDDING",
        "SITE_REGISTRY_DATA_HOST",
    } <= set(settings)
    assert settings["MODEL_ENVIRONMENT"] == "tier-a"
    assert settings["MODEL_TOKEN_FILE"] == "/var/run/secrets/tokens/model/token"  # noqa: S105
    assert settings["MODEL_CA_FILE"] == "/var/run/trust/ca.crt"
    assert settings["TIER_A_SERVICE_TOKEN_DIR"] == "/var/run/secrets/tokens"  # noqa: S105


def test_tier_a_e2e_and_committer_templates_mount_test_signing_keys(kustomize: str) -> None:
    resources = _render(kustomize, OVERLAY)
    jobs = {item["metadata"]["name"]: item for item in resources}
    commit_pod = jobs["sample-commit"]["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    commit_init = next(
        item for item in commit_pod["initContainers"] if item["name"] == "committer-token"
    )
    assert commit_init["args"] == [
        "--role",
        "HelloCommitter",
        "--unit",
        "sample",
        "--clearance",
        "DC2",
        "--out",
        "/var/run/secrets/tokens/committer/token",
    ]
    commit_secret = next(
        item for item in commit_pod["volumes"] if item["name"] == "user-token-signing"
    )
    assert commit_secret["secret"]["secretName"] == "tier-a-user-token-signing"
    assert commit_secret["secret"]["optional"] is True

    e2e = jobs["tier-a-e2e"]
    assert e2e["spec"]["suspend"] is True
    pod = e2e["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["automountServiceAccountToken"] is False
    assert pod["containers"][0]["command"] == ["python", "-m", "tier_a.e2e"]
    assert "initContainers" not in pod
    assert "TIER_A_REQUESTER_TOKEN_FILE" not in {
        item["name"] for item in pod["containers"][0]["env"]
    }
    assert not any(item["name"] == "requester-token" for item in pod["volumes"])
    token_secret = next(item for item in pod["volumes"] if item["name"] == "user-token-signing")
    assert token_secret["secret"]["secretName"] == "tier-a-user-token-signing"
    assert token_secret["secret"]["optional"] is True
    assert pod["containers"][0]["resources"]["limits"]


def test_link_loss_template_is_suspended_and_uses_optional_test_keys(kustomize: str) -> None:
    resources = _render(kustomize, OVERLAY)
    job = next(item for item in resources if item["metadata"]["name"] == "tier-a-link-loss")
    assert job["kind"] == "CronJob"
    assert job["spec"]["suspend"] is True
    assert job["spec"]["concurrencyPolicy"] == "Forbid"
    spec = job["spec"]["jobTemplate"]["spec"]
    assert spec["backoffLimit"] == 0
    assert spec["activeDeadlineSeconds"] == 4500
    assert spec["ttlSecondsAfterFinished"] == 3600
    pod = spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["serviceAccountName"] == "tier-a-tests"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    container = pod["containers"][0]
    assert container["image"] == "${SITE_REGISTRY}/tier-a-tests"
    assert container["command"] == ["python", "-m", "tier_a.link_loss"]
    assert container["resources"]["requests"]
    assert container["resources"]["limits"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    env = {item["name"]: item.get("value") for item in container["env"]}
    assert {
        "SITE_TEST_RUN": "",
        "LINK_LOSS_STARTED_AT": "",
        "LINK_LOSS_CLOSED_AT": "",
        "LINK_LOSS_DECISION_TYPE": "hello-decision",
        "LINK_LOSS_DECISION_ID": "",
        "LINK_LOSS_HOLD_SECONDS": "300",
        "LINK_LOSS_UNIT": "sample",
        "LINK_LOSS_CLEARANCE": "DC2",
        "LINK_LOSS_RESTORE_BUDGET": "",
    }.items() <= env.items()
    secret = next(item for item in pod["volumes"] if item["name"] == "user-token-signing")
    assert secret["secret"]["secretName"] == "tier-a-user-token-signing"
    assert secret["secret"]["optional"] is True
    mount = next(item for item in container["volumeMounts"] if item["name"] == "user-token-signing")
    assert mount["readOnly"] is True
    assert mount["mountPath"] == env["TIER_A_USER_TOKEN_KEY_DIR"]


def test_tier_a_service_token_identities_have_no_permissions() -> None:
    test_account = "system:serviceaccount:tier-a-tests:tier-a-tests"
    for service, (audience_name, accounts_name) in SERVICE_TOKEN_SERVICES.items():
        deployment_path = ROOT / f"deploy/base/{service}/deployment.yaml"
        deployment = yaml.safe_load(deployment_path.read_text(encoding="utf-8"))
        environment = {
            item["name"]: item.get("value")
            for item in deployment["spec"]["template"]["spec"]["containers"][0]["env"]
        }
        assert environment[audience_name] == service
        accounts = json.loads(environment[accounts_name])
        assert accounts[test_account] == "tier-a-tests"
        assert "tier-a-tests" not in _permission_matrix(
            ROOT / "src/services" / service / service.replace("-", "_") / "app.py"
        )


def test_tier_a_namespace_image_annotation_and_deployment_scope(kustomize: str) -> None:
    resources = _render(kustomize, PLATFORM)
    namespace = next(
        item
        for item in resources
        if item["kind"] == "Namespace" and item["metadata"]["name"] == "tier-a-tests"
    )
    assert namespace["metadata"]["annotations"]["critical-path/images"] == "tier-a-tests"
    model_binding = next(
        item
        for item in resources
        if item["kind"] == "RoleBinding" and item["metadata"]["name"] == "model-caller"
    )
    assert {(subject["namespace"], subject["name"]) for subject in model_binding["subjects"]} >= {
        ("tier-a-tests", "tier-a-tests")
    }

    cloud_site = (ROOT / "infra/sites/cloud/main.bicep").read_text(encoding="utf-8")
    configured = cloud_site.split("applicationNamespaces: [", 1)[1].split("]", 1)[0]
    assert "'tier-a-tests'" not in configured
    assert "containerLogNamespaces: [\n      'tier-a-tests'\n    ]" in cloud_site
    local_zone = (ROOT / "infra/local-zone/modules/flux-configurations.bicep").read_text(
        encoding="utf-8"
    )
    assert "extraNamespaceVariables object = {}" in local_zone
    # Safe access, because Azure Resource Manager refuses a missing property of an object.
    assert "extraNamespaceVariables[?namespace] ?? {}" in local_zone


@pytest.fixture
def tier_command_environment(tmp_path: Path) -> dict[str, str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "az.log"
    bicep_log = tmp_path / "bicep.log"
    release_log = tmp_path / "release-configurations.jsonl"
    rest_log = tmp_path / "rest-requests.jsonl"
    az = fake_bin / "az"
    az.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import os
            import re
            import sys
            from pathlib import Path

            args = sys.argv[1:]
            Path(os.environ["AZ_LOG"]).open("a").write(json.dumps(args) + "\\n")
            joined = " ".join(args)
            if args[:2] == ["extension", "show"]:
                versions = {"connectedk8s": "1.11.6", "k8s-configuration": "2.3.0",
                            "k8s-extension": "1.9.5"}
                print(versions[args[args.index("--name") + 1]])
            elif args[:2] == ["account", "show"]:
                print("test-subscription" if "id" in args else "test-tenant")
            elif args[:3] == ["stack", "group", "show"]:
                calls = Path(os.environ["AZ_LOG"]).read_text().splitlines()
                count = sum(json.loads(call)[:3] == ["stack", "group", "create"]
                            for call in calls)
                state_file = Path(os.environ["AZ_RUN_COMMAND_STATE"] + ".stack")
                state = os.environ.get("AZ_STACK_STATE", "Succeeded")
                if os.environ.get("AZ_SIMULATE_INFLIGHT") and state_file.exists():
                    state = state_file.read_text()
                    if "--query" not in args and os.environ.get("AZ_COMPLETE_INFLIGHT"):
                        state = os.environ["AZ_COMPLETE_INFLIGHT"]
                        state_file.write_text(state)
                deployment_id = f"/deployments/tier-{count}"
                if "--query" not in args:
                    if state == "Deploying" and os.environ.get("AZ_EXPIRE_ON_ACTIVE"):
                        clock = Path(os.environ["AZ_TEST_CLOCK"])
                        clock.write_text(str(int(clock.read_text()) + 120))
                    print(json.dumps({"properties": {"provisioningState": state,
                                                     "deploymentId": deployment_id}}))
                    raise SystemExit(0)
                query = args[args.index("--query") + 1]
                if query == "provisioningState":
                    print(state)
                    if state == "Deploying" and os.environ.get("AZ_EXPIRE_ON_ACTIVE"):
                        clock = Path(os.environ["AZ_TEST_CLOCK"])
                        clock.write_text(str(int(clock.read_text()) + 120))
                elif query == "deploymentId":
                    print(deployment_id)
                elif query == "tags.createdAt":
                    print("2026-12-01T00:00:00Z")
                elif query.startswith("outputs."):
                    key = query.removeprefix("outputs.").removesuffix(".value")
                    values = {
                        "clusterConfigurationApplied": "true",
                        "identityMode": '"workload-identity"',
                        "oidcIssuerUrl": '"https://issuer.test"',
                        "clusterName": '"arc-cp-r1a2b3c"',
                        "nodeName": '"vm-cp-site-r1a2b3c-0"',
                        "platformVnetId": (
                            '"/subscriptions/sub/resourceGroups/rg-platform/'
                            'providers/Microsoft.Network/virtualNetworks/platform"'
                        ),
                        "resolverInboundIp": '"10.40.1.34"',
                        "privateEndpointPrefix": '"10.40.2.0/24"',
                        "keyVaultId": (
                            '"/subscriptions/sub/resourceGroups/rg-platform/'
                            'providers/Microsoft.KeyVault/vaults/kv-test"'
                        ),
                        "keyVaultName": '"kv-test"',
                        "logAnalyticsWorkspaceId": (
                            '"/subscriptions/sub/resourceGroups/rg-platform/'
                            'providers/Microsoft.OperationalInsights/workspaces/logs"'
                        ),
                        "logAnalyticsCustomerId": '"00000000-0000-0000-0000-000000000001"',
                        "serviceBusHost": '"sb-test.servicebus.windows.net"',
                        "queueIds": '{"l2c-test":"queue-id"}',
                        "registryId": (
                            '"/subscriptions/sub/resourceGroups/rg-platform/'
                            'providers/Microsoft.ContainerRegistry/registries/registry"'
                        ),
                        "registryLoginServer": '"registry.azurecr.io"',
                        "registryDataHost": '"registry-data.azurecr.io"',
                        "pullTokenName": '"registry-pull"',
                        "cloudVnetId": (
                            '"/subscriptions/sub/resourceGroups/rg-cloud/'
                            'providers/Microsoft.Network/virtualNetworks/cloud"'
                        ),
                    }
                    print(values.get(key, "{}"))
                else:
                    print("{}")
            elif args[:3] == ["k8s-configuration", "flux", "list"]:
                print(os.environ["AZ_RELEASE_CONFIGURATIONS"])
            elif args[:3] == ["k8s-configuration", "flux", "show"]:
                sequence = json.loads(os.environ.get("AZ_FLUX_STATE_SEQUENCE", "[]"))
                if sequence:
                    calls = Path(os.environ["AZ_LOG"]).read_text().splitlines()
                    shown = sum(
                        json.loads(call)[:3] == ["k8s-configuration", "flux", "show"]
                        for call in calls
                    )
                    state = sequence[min(shown - 1, len(sequence) - 1)]
                else:
                    state = os.environ.get("AZ_FLUX_STATE", "Compliant")
                print(json.dumps({"complianceState": state}))
            elif args[:3] == ["rest", "--method", "get"]:
                url = args[args.index("--url") + 1]
                if url.endswith("/extensions/azuremonitor-containers?api-version=2025-03-01"):
                    print(json.dumps({"properties": {
                        "provisioningState": "Succeeded",
                        "currentVersion": "3.9.1",
                        "configurationSettings": {"amalogs.useAADAuth": "true"},
                        "statuses": [{"code": "Healthy", "level": "Information",
                                      "message": "message-canary"}],
                    }}))
                else:
                    print(json.dumps({"value": [{
                        "name": "ContainerInsightsExtension",
                        "properties": {"dataCollectionRuleId": (
                            "/subscriptions/sub/resourceGroups/rg-site/providers/"
                            "Microsoft.Insights/dataCollectionRules/"
                            "container-insights-arc-cp-r1a2b3c")},
                    }]}))
            elif args[:2] == ["rest", "--method"]:
                body_path = Path(args[args.index("--body") + 1].removeprefix("@"))
                request = json.loads(body_path.read_text(encoding="utf-8"))
                mode = body_path.stat().st_mode & 0o777
                with Path(os.environ["AZ_REST_LOG"]).open("a", encoding="utf-8") as log:
                    log.write(json.dumps({
                        "url": args[args.index("--url") + 1],
                        "resource": args[args.index("--resource") + 1],
                        "body": request,
                        "mode": mode,
                        "path": str(body_path),
                    }) + "\\n")
                query = request["query"]
                if "KubePodInventory" in query:
                    rows = json.loads(os.environ.get("AZ_WORKSPACE_ROWS", "[]"))
                    print(json.dumps({"tables": [{"rows": rows}]}))
                    raise SystemExit(0)
                if "AZ_EXPIRE_AFTER_RESULTS" in os.environ and "Line has" in query:
                    calls_file = Path(os.environ["AZ_TEST_DATE_CALLS"])
                    calls = int(calls_file.read_text()) if calls_file.exists() else 0
                    Path(os.environ["AZ_TEST_EXPIRE_AT_DATE_CALL"]).write_text(str(calls + 2))
                test_run = re.search(r"t[0-9a-f]{6}", query).group()
                records = json.loads(os.environ["AZ_RESULT_RECORDS"])
                rows = []
                for record in records:
                    record["run"] = test_run
                    rows.append([json.dumps(record, separators=(",", ":"))])
                print(json.dumps({"tables": [{"rows": rows}]}))
            elif args[:2] == ["connectedk8s", "show"]:
                print(
                    "/subscriptions/sub/resourceGroups/rg-site/providers/"
                    "Microsoft.Kubernetes/connectedClusters/arc-cp-r1a2b3c"
                )
            elif args[:2] == ["vm", "list"]:
                print(json.dumps([{"name": "vm-cp-site-r1a2b3c-0"}]))
            elif args[:2] == ["vm", "get-instance-view"]:
                print(os.environ.get("AZ_NODE_POWER_STATE", "PowerState/running"))
            elif args[:2] == ["resource", "list"]:
                print("[]")
            elif args[:3] == ["vm", "run-command", "show"]:
                state_path = Path(os.environ["AZ_RUN_COMMAND_STATE"])
                if not state_path.exists():
                    print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
                    raise SystemExit(1)
                command = json.loads(state_path.read_text())
                print(json.dumps({
                    "tags": {"cp-script-hash": command["hash"]},
                    "properties": {"provisioningState": "Succeeded", "instanceView": {
                        "executionState": "Succeeded", "exitCode": 0,
                        "output": command["output"], "error": "",
                    }},
                }))
            elif args[:3] == ["vm", "run-command", "create"]:
                Path(os.environ["AZ_RUN_COMMAND_STATE"]).write_text(json.dumps({
                    "hash": args[args.index("--tags") + 1].split("=", 1)[1],
                    "output": "\\n".join(
                        f"Node {part}:\\nnode lines"
                        for part in (
                            "states",
                            "flux",
                            "workloads",
                            "verify",
                            "logs",
                            "monitoring",
                            "agent",
                        )
                    ),
                }))
            elif args[:3] == ["vm", "run-command", "delete"]:
                Path(os.environ["AZ_RUN_COMMAND_STATE"]).unlink(missing_ok=True)
            elif args[:4] == ["deployment", "operation", "group", "list"]:
                print("[]")
            elif args[:3] == ["stack", "group", "create"]:
                calls = Path(os.environ["AZ_LOG"]).read_text().splitlines()
                create_count = sum(
                    json.loads(call)[:3] == ["stack", "group", "create"] for call in calls
                )
                if os.environ.get("AZ_FAIL_CLEANUP_CREATE") and create_count >= 2:
                    print(
                        "ERROR: (Conflict) simulated cleanup failure "
                        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
                        file=sys.stderr,
                    )
                    raise SystemExit(1)
                if os.environ.get("AZ_FAIL_CREATE_EXPIRED") and create_count == 1:
                    clock = Path(os.environ["AZ_TEST_CLOCK"])
                    clock.write_text(str(int(clock.read_text()) + 120))
                    print("ERROR: (InvalidInput) simulated failure", file=sys.stderr)
                    raise SystemExit(1)
                if os.environ.get("AZ_SIMULATE_INFLIGHT"):
                    state_file = Path(os.environ["AZ_RUN_COMMAND_STATE"] + ".stack")
                    if state_file.exists() and state_file.read_text() == "Deploying":
                        raise SystemExit("stack still deploying")
                    if not state_file.exists():
                        state_file.write_text("Deploying")
                    else:
                        state_file.write_text("Succeeded")
            else:
                raise SystemExit("unexpected fake az call: " + joined)
            """
        ),
        encoding="utf-8",
    )
    az.chmod(0o755)
    date = fake_bin / "date"
    date.write_text(
        """#!/usr/bin/env bash
if [ "$*" = "+%s" ] && [ -n "${AZ_TEST_CLOCK:-}" ]; then
  calls=0
  if [ -f "$AZ_TEST_DATE_CALLS" ]; then calls="$(cat "$AZ_TEST_DATE_CALLS")"; fi
  calls=$((calls + 1))
  printf '%s\\n' "$calls" > "$AZ_TEST_DATE_CALLS"
  if [ -f "$AZ_TEST_EXPIRE_AT_DATE_CALL" ] &&
    (( calls >= $(cat "$AZ_TEST_EXPIRE_AT_DATE_CALL") )); then
    printf '%s\\n' "$(( $(cat "$AZ_TEST_CLOCK") + 120 ))" > "$AZ_TEST_CLOCK"
    rm -f "$AZ_TEST_EXPIRE_AT_DATE_CALL"
  fi
  cat "$AZ_TEST_CLOCK"
else
  exec /usr/bin/date "$@"
fi
""",
        encoding="utf-8",
    )
    date.chmod(0o755)
    bicep = fake_bin / "bicep"
    bicep.write_text(
        """#!/usr/bin/env bash
printf '%s\\n' "${CP_EXTRA_NAMESPACE_VARIABLES:-}" >> "$BICEP_LOG"
printf '%s\\n' "${CP_RELEASE_JSON:-}" >> "$RELEASE_LOG"
printf '{"parametersJson":"{}","templateSpecId":null}\\n'
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    renderer = tmp_path / "renderer"
    renderer.write_text("#!/usr/bin/env bash\nprintf '#cloud-config\\n'\n", encoding="utf-8")
    renderer.chmod(0o755)
    return os.environ | {
        "PATH": f"{fake_bin}:{ROOT / '.tools/bin'}:{os.environ['PATH']}",
        "AZ_LOG": str(log),
        "AZ_RUN_COMMAND_STATE": str(tmp_path / "run-command.json"),
        "AZ_TEST_DATE_CALLS": str(tmp_path / "date-calls"),
        "AZ_TEST_EXPIRE_AT_DATE_CALL": str(tmp_path / "expire-at-date-call"),
        "BICEP_LOG": str(bicep_log),
        "RELEASE_LOG": str(release_log),
        "AZ_REST_LOG": str(rest_log),
        "AZURE_RESOURCE_GROUP": "rg-site",
        "AZURE_LOCATION": "swedencentral",
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
        "CP_FIRST_BOOT_RENDERER": str(renderer),
        "AZ_RELEASE_CONFIGURATIONS": json.dumps(RELEASE_CONFIGURATIONS),
        "AZ_RESULT_RECORDS": json.dumps(
            [
                {"check": "resolve-service-bus", "outcome": "passed", "code": None},
                {"summary": "tier-a-tests", "passed": 1, "failed": 0},
            ]
        ),
    }


def _run_command(
    environment: dict[str, str],
    *arguments: str,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(COMMAND), *arguments],  # noqa: S607
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=timeout,
    )


def test_tier_a_test_refuses_invalid_or_unconfigured_site(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    assert _run_command(environment, "invalid").returncode == 1
    assert not Path(environment["AZ_LOG"]).exists()
    environment["AZ_STACK_STATE"] = "Failed"
    refused = _run_command(environment, SITE_RUN)
    assert refused.returncode == 1
    assert "must have succeeded" in refused.stdout
    assert "k8s-configuration" not in Path(environment["AZ_LOG"]).read_text()


@pytest.mark.parametrize(
    ("job_state", "record", "summary", "expected_status"),
    [
        ("Compliant", "passed", (1, 0), 0),
        ("Non-compliant", "failed", (0, 1), 1),
    ],
)
def test_tier_a_test_applies_waits_collects_and_removes_configuration(
    tier_command_environment: dict[str, str],
    job_state: str,
    record: str,
    summary: tuple[int, int],
    expected_status: int,
) -> None:
    environment = tier_command_environment
    environment["AZ_FLUX_STATE"] = job_state
    environment["AZ_RESULT_RECORDS"] = json.dumps(
        [
            {
                "check": "resolve-service-bus",
                "outcome": record,
                "code": None if record == "passed" else "resolution-failed",
            },
            {"summary": "tier-a-tests", "passed": summary[0], "failed": summary[1]},
        ]
    )
    result = _run_command(environment, SITE_RUN)
    assert result.returncode == expected_status, result.stdout + result.stderr
    assert f"Tier A test configuration: {job_state.lower()}" in result.stdout
    assert "| Check | Outcome | Code |" in result.stdout
    assert f"Passed: {summary[0]}  Failed: {summary[1]}" in result.stdout
    assert not re.search(r"\bt[0-9a-f]{6}\b", result.stdout)
    assert not re.search(r"\b[0-9a-f]{8}-[0-9a-f-]{27}\b", result.stdout, re.IGNORECASE)

    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    configurations = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    assert len(configurations) == 2
    assert all("--no-wait" in call for call in configurations)
    flux_wait = next(call for call in calls if call[:3] == ["k8s-configuration", "flux", "show"])
    assert "--name" in flux_wait and "release-tier-a-tests" in flux_wait
    substitutions = Path(environment["BICEP_LOG"]).read_text(encoding="utf-8").splitlines()
    assert len(substitutions) == 2
    test_variables = json.loads(substitutions[0])
    assert set(test_variables) == {"tier-a-tests"}
    test_run = test_variables["tier-a-tests"]["SITE_TEST_RUN"]
    assert re.fullmatch(r"t[0-9a-f]{6}", test_run)
    assert test_variables["tier-a-tests"]["SITE_REGISTRY_DATA_HOST"] == ("registry-data.azurecr.io")
    assert substitutions[1] == "{}"

    rest_requests = [
        json.loads(line)
        for line in Path(environment["AZ_REST_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    rest_request = next(
        request for request in rest_requests if "Line has" in request["body"]["query"]
    )
    assert rest_request["url"] == (
        "https://api.loganalytics.io/v1/workspaces/00000000-0000-0000-0000-000000000001/query"
    )
    assert rest_request["resource"] == "https://api.loganalytics.io"
    assert rest_request["mode"] == 0o600
    assert not Path(rest_request["path"]).exists()
    query = rest_request["body"]["query"]
    assert rest_request["body"]["timespan"] == "P1D"
    assert "PodNamespace == 'tier-a-tests'" in query
    assert f"Line has '{test_run}'" in query
    assert "extend Line = tostring(LogMessage)" in query
    assert query.index("order by TimeGenerated asc") < query.index("project Line")

    release_configurations = [
        json.loads(line)
        for line in Path(environment["RELEASE_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    assert len(release_configurations) == 2
    assert release_configurations[0] == {
        "platformRepository": "oci://registry.azurecr.io/releases/platform",
        "releaseRepository": "oci://registry.azurecr.io/releases/local-zone",
        "platformArtefact": {"tag": "abcdef0-42"},
        "releaseArtefact": {"tag": "release", "digest": "sha256:" + "a" * 64},
        "platformPublicKey": "platform-public-key",
        "releasePublicKey": "release-public-key",
    }
    assert release_configurations[1] == release_configurations[0]


def test_tier_a_test_reports_state_when_result_logs_do_not_arrive(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    environment["AZ_RESULT_RECORDS"] = "[]"
    environment["CP_STALL_SECONDS"] = "1"
    environment["AZ_WORKSPACE_ROWS"] = json.dumps(
        [
            ["Table", "KubePodInventory", "120 records, newest 2026-12-05 11:40"],
            ["Table, all clusters", "KubeEvents", "7 records"],
            ["Tier A test pods", "this run", "1 Succeeded"],
            ["Tier A container log records", "other runs", "3"],
            ["Unexpected", "row", "value"],
        ]
    )
    result = _run_command(environment, SITE_RUN)
    assert result.returncode == 4, result.stdout + result.stderr
    assert "Tier A test configuration: compliant" in result.stdout
    assert "Tier A result logs: stalled" in result.stdout
    assert "Tier A test configuration state: compliant" in result.stdout
    assert "| Table | KubePodInventory | 120 records, newest 2026-12-05 11:40 |" in result.stdout
    assert "| Table, all clusters | KubeEvents | 7 records |" in result.stdout
    assert "| Tier A test pods | this run | 1 Succeeded |" in result.stdout
    assert "| Tier A container log records | other runs | 3 |" in result.stdout
    assert "Unexpected" not in result.stdout
    assert "| extension | azuremonitor-containers | Succeeded, 3.9.1 |" in result.stdout
    assert "| extension settings | keys | amalogs.useAADAuth |" in result.stdout
    assert "| extension status | Healthy | Information |" in result.stdout
    assert (
        "| association | ContainerInsightsExtension | container-insights-arc-cp-r1a2b3c |"
        in result.stdout
    )
    assert "message-canary" not in result.stdout
    assert "Node states:\nnode lines" in result.stdout
    assert "Node monitoring:\nnode lines" in result.stdout
    assert not re.search(r"\bt[0-9a-f]{6}\b", result.stdout)

    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    configurations = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    assert len(configurations) == 2
    requests = [
        json.loads(line)
        for line in Path(environment["AZ_REST_LOG"]).read_text(encoding="utf-8").splitlines()
    ]
    workspace = [r for r in requests if "KubePodInventory" in r["body"]["query"]]
    assert len(workspace) == 1
    query = workspace[0]["body"]["query"]
    assert "union isfuzzy=true" in query
    assert "tolower(_ResourceId) == cluster" in query
    assert "LogMessage" not in query


@pytest.mark.parametrize("progress", [True, False])
def test_tier_a_test_wait_tracks_individual_object_compliance(progress: bool) -> None:
    script = """
source "$1"
eval "$(sed -n '/^tier_configuration_terminal() {/,/^}/p' "$2")"
CP_WAIT_INTERVAL=0
CP_PROGRESS_SECONDS=1
RG_SITE=rg-site
polls=0
site_cluster_name() { echo arc-cp-r111111; }
site_nodes_running() { polls=$((polls + 1)); SECONDS=$((SECONDS + 2)); }
tier_query_logs() { return 1; }
az() {
  local count=0 state=Non-Compliant
  if [ "$PROGRESS" = true ]; then
    count=$((polls - 1))
    [ "$count" -lt 3 ] || state=Compliant
  fi
  jq -cn --arg state "$state" --argjson count "$count" '{
    complianceState:$state,
    statuses:[range(0;3) | {
      complianceState:(if . < $count then "Compliant" else "Non-Compliant" end)
    }]
  }'
}
site_wait_progress "Tier A test Job" 3 tier_configuration_terminal
"""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(ROOT / "scripts/azure-ops.d/_site.sh"), str(COMMAND)],  # noqa: S607
        env=os.environ | {"PROGRESS": str(progress).lower()},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if progress:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 4
        assert "Tier A test Job: stalled" in result.stderr


@pytest.mark.parametrize(
    ("error", "retry"),
    [
        ("ERROR: (Conflict) Resource already exists", False),
        ("ERROR: (Conflict) attempt 4\nERROR: OperationInProgress private", True),
    ],
)
def test_tier_a_test_wait_classifies_flux_read_errors(
    tmp_path: Path, error: str, retry: bool
) -> None:
    script = """
source "$1"
eval "$(sed -n '/^tier_configuration_terminal() {/,/^}/p' "$2")"
CP_WAIT_INTERVAL=0
RG_SITE=rg-site
site_cluster_name() { echo arc-cp-r111111; }
site_nodes_running() { :; }
az() {
  if [ ! -f "$SEEN" ]; then
    : > "$SEEN"; printf '%s\\n' "$ERROR" >&2; return 1
  fi
  echo '{"complianceState":"Compliant"}'
}
site_wait_progress "Tier A test Job" 3 tier_configuration_terminal
"""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(ROOT / "scripts/azure-ops.d/_site.sh"), str(COMMAND)],  # noqa: S607
        env=os.environ | {"ERROR": error, "SEEN": str(tmp_path / "seen")},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == (0 if retry else 1), result.stdout + result.stderr
    assert "private" not in result.stdout + result.stderr
    if not retry:
        assert result.stderr.count("probe failed") == 1


def test_tier_a_test_wait_ignores_retry_notice_on_success() -> None:
    script = """
source "$1"
eval "$(sed -n '/^tier_configuration_terminal() {/,/^}/p' "$2")"
RG_SITE=rg-site
site_cluster_name() { echo arc-cp-r111111; }
site_nodes_running() { :; }
az() {
  echo 'ERROR: (429) attempt 1' >&2
  echo '{"complianceState":"Compliant"}'
}
site_wait_progress "Tier A test Job" 3 tier_configuration_terminal
"""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(ROOT / "scripts/azure-ops.d/_site.sh"), str(COMMAND)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "429" not in result.stdout + result.stderr


@pytest.mark.parametrize("progress", [True, False])
def test_tier_a_result_log_wait_tracks_valid_check_records(progress: bool) -> None:
    script = """
source "$1"
eval "$(sed -n '/^tier_query_logs() {/,/^}/p' "$2")"
eval "$(sed -n '/^tier_logs_ready() {/,/^}/p' "$2")"
CP_WAIT_INTERVAL=0
CP_PROGRESS_SECONDS=1
TIER_TEST_RUN=t111111
TIER_LOG_PROGRESS=0
polls=0
site_nodes_running() { polls=$((polls + 1)); SECONDS=$((SECONDS + 2)); }
tier_workspace_query() {
  local count=0
  if [ "$PROGRESS" = true ]; then count=$((polls - 1)); fi
  jq -cn --argjson count "$count" '
    [range(0; $count) | {run:"t111111",check:("check-" + tostring),outcome:"passed"}] as $checks |
    ($checks + (if $count >= 3 then
        [{run:"t111111",summary:"tier-a-tests",passed:$count,failed:0}]
       else [{run:"t111111",check:"invalid secret",outcome:"passed"}] end)) |
    {tables:[{rows:map([tojson])}]}'
}
cp_wait_progress "Tier A result logs" 3 tier_logs_ready
"""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(ROOT / "scripts/azure-ops.d/_site.sh"), str(COMMAND)],  # noqa: S607
        env=os.environ | {"PROGRESS": str(progress).lower()},
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if progress:
        assert result.returncode == 0, result.stdout + result.stderr
    else:
        assert result.returncode == 4
        assert "Tier A result logs: stalled" in result.stderr
    assert "invalid secret" not in result.stdout + result.stderr


def test_tier_a_result_log_progress_ignores_invalid_and_duplicate_records() -> None:
    script = """
eval "$(sed -n '/^tier_query_logs() {/,/^}/p' "$1")"
TIER_TEST_RUN=t111111
TIER_LOG_PROGRESS=0
tier_workspace_query() {
  jq -cn '{tables:[{rows:[
    [{run:"t111111",check:"one",outcome:"passed"} | tojson],
    [{run:"t111111",check:"one",outcome:"passed"} | tojson],
    [{run:"t111111",check:"invalid secret",outcome:"passed"} | tojson],
    [{run:"t222222",check:"other",outcome:"passed"} | tojson]
  ]}]}'
}
tier_query_logs || :
printf '%s\\n' "$TIER_LOG_PROGRESS"
tier_workspace_query() { return 1; }
tier_query_logs || :
printf '%s\\n' "$TIER_LOG_PROGRESS"
"""
    result = subprocess.run(  # noqa: S603
        ["bash", "-c", script, "bash", str(COMMAND)],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["1", "1"]


def test_tier_a_test_waits_through_non_compliant_configuration_state(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    environment["AZ_FLUX_STATE_SEQUENCE"] = json.dumps(["Pending", "Non-Compliant", "Compliant"])
    environment["AZ_RESULT_RECORDS"] = json.dumps(
        [
            {"check": "resolve-service-bus", "outcome": "passed", "code": None},
            {"summary": "tier-a-tests", "passed": 1, "failed": 0},
        ]
    )

    result = _run_command(environment, SITE_RUN)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tier A test configuration: compliant" in result.stdout
    assert "Passed: 1  Failed: 0" in result.stdout
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    flux_waits = [call for call in calls if call[:3] == ["k8s-configuration", "flux", "show"]]
    assert len(flux_waits) == 3


def test_tier_a_test_stops_when_site_node_is_deallocated(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    environment["AZ_NODE_POWER_STATE"] = "PowerState/deallocated"

    result = _run_command(environment, SITE_RUN)

    assert result.returncode == 1, result.stdout + result.stderr
    assert (
        "ERROR: node vm-cp-site-r1a2b3c-0 is PowerState/deallocated "
        "(stopped outside the pipeline)." in result.stdout
    )
    assert "| Node | Power state |" in result.stdout
    assert "Tier A test configuration: compliant" not in result.stdout


def test_tier_a_test_can_retain_configuration_for_parent_flow(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    environment["TIER_A_TEST_KEEP_CONFIGURATION"] = "true"
    environment["TIER_A_TEST_RUN"] = "t1a2b3c"
    result = _run_command(environment, SITE_RUN)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    configurations = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    assert len(configurations) == 1
    variables = json.loads(Path(environment["BICEP_LOG"]).read_text(encoding="utf-8"))
    assert variables["tier-a-tests"]["SITE_TEST_RUN"] == "t1a2b3c"


@pytest.mark.parametrize("settled_state", ["Succeeded", "Failed"])
def test_tier_a_test_resumes_only_after_prior_stack_settles(
    tier_command_environment: dict[str, str], settled_state: str
) -> None:
    environment = tier_command_environment
    clock = Path(environment["AZ_RUN_COMMAND_STATE"] + ".clock")
    clock.write_text("1800000000")
    environment.update(
        AZ_SIMULATE_INFLIGHT="true",
        AZ_EXPIRE_ON_ACTIVE="true",
        AZ_TEST_CLOCK=str(clock),
        CP_TIER_A_TEST_BUDGET_SECONDS="30",
        CP_STALL_SECONDS="30",
    )
    if settled_state == "Failed":
        environment["CP_MAX_MINUTES"] = "1"
    stopped = _run_command(environment, SITE_RUN, timeout=10)
    assert stopped.returncode == 75, stopped.stdout + stopped.stderr
    assert "configuration retained" in stopped.stdout
    assert "Tier A test configuration state:" not in stopped.stdout
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 1
    assert Path(environment["AZ_RUN_COMMAND_STATE"] + ".stack").read_text() == "Deploying"
    assert len(Path(environment["BICEP_LOG"]).read_text().splitlines()) == 1

    waiting = _run_command(environment, SITE_RUN, timeout=10)
    assert waiting.returncode == 75, waiting.stdout + waiting.stderr
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 1

    environment["CP_TIER_A_TEST_BUDGET_SECONDS"] = "25"
    del environment["AZ_EXPIRE_ON_ACTIVE"]
    environment["AZ_COMPLETE_INFLIGHT"] = settled_state
    resumed = _run_command(environment, SITE_RUN, timeout=10)
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    creates = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    if settled_state == "Failed":
        assert resumed.returncode == 1, resumed.stdout + resumed.stderr
        assert "must have succeeded" in resumed.stdout
        assert len(creates) == 1
    else:
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert "Passed: 1  Failed: 0" in resumed.stdout
        assert len(creates) == 3
        substitutions = Path(environment["BICEP_LOG"]).read_text().splitlines()
        assert len(substitutions) == 3
        assert substitutions[-1] == "{}"


def test_tier_a_test_cleans_up_after_create_failure_and_deadline_expiry(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    clock = Path(environment["AZ_RUN_COMMAND_STATE"] + ".clock")
    clock.write_text("1800000000")
    environment.update(
        AZ_FAIL_CREATE_EXPIRED="true",
        AZ_TEST_CLOCK=str(clock),
        CP_TIER_A_TEST_BUDGET_SECONDS="30",
    )
    result = _run_command(environment, SITE_RUN, timeout=10)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "configuration retained" not in result.stdout
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 2
    substitutions = Path(environment["BICEP_LOG"]).read_text().splitlines()
    assert len(substitutions) == 2
    assert substitutions[-1] == "{}"


def test_tier_a_test_cleans_up_after_success_deadline_expires(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    clock = Path(environment["AZ_RUN_COMMAND_STATE"] + ".clock")
    clock.write_text("1800000000")
    environment.update(
        AZ_EXPIRE_AFTER_RESULTS="true",
        AZ_TEST_CLOCK=str(clock),
        CP_TIER_A_TEST_BUDGET_SECONDS="30",
    )

    result = _run_command(environment, SITE_RUN, timeout=10)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Passed: 1  Failed: 0" in result.stdout
    assert "configuration retained" not in result.stdout
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    configurations = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    assert len(configurations) == 2
    assert all("--no-wait" in call for call in configurations)
    substitutions = Path(environment["BICEP_LOG"]).read_text(encoding="utf-8").splitlines()
    assert len(substitutions) == 2
    assert substitutions[-1] == "{}"


def test_tier_a_test_preserves_pass_and_reports_cleanup_failure_without_untrusted_diagnostic(
    tier_command_environment: dict[str, str],
) -> None:
    environment = tier_command_environment
    clock = Path(environment["AZ_RUN_COMMAND_STATE"] + ".clock")
    clock.write_text("1800000000")
    environment.update(
        AZ_EXPIRE_AFTER_RESULTS="true",
        AZ_FAIL_CLEANUP_CREATE="true",
        AZ_TEST_CLOCK=str(clock),
        CP_TIER_A_TEST_BUDGET_SECONDS="30",
    )

    result = _run_command(environment, SITE_RUN, timeout=10)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Tier A tests passed, but the Flux configuration cleanup failed." in result.stdout
    assert "ERROR: (Conflict) simulated cleanup failure <redacted>" in result.stdout
    assert "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" not in (
        result.stdout + result.stderr
    )
    assert "<redacted>" in result.stdout + result.stderr
    assert "removed" not in result.stdout.lower()
    calls = [json.loads(line) for line in Path(environment["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 2


def test_tier_a_test_command_has_no_direct_azure_resources_or_domain_behavior() -> None:
    source = COMMAND.read_text(encoding="utf-8")
    assert "az stack group create" not in source
    assert "infra/sites/cloud/main.bicep" in source
    assert "cp_sanitise" in source
