"""Tests for the Azure Local site lifecycle commands."""

# ruff: noqa: S603, S607

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from critical_path.core.configuration import load_yaml

ROOT = Path(__file__).resolve().parents[2]
RUN = "r1a2b3c"
RELEASE_VERSION = "abcdef0-1"
NOT_FOUND_ERRORS = json.loads(
    (Path(__file__).parent / "fixtures/azure_not_found.json").read_text(encoding="utf-8")
)["cases"]
# Supported keywords: https://learn.microsoft.com/dotnet/api/system.data.sqlclient.sqlconnectionstringbuilder
SQL_CONNECTION_KEYWORDS = {
    "Data Source",
    "Initial Catalog",
    "User ID",
    "Password",
    "Application Name",
    "Connect Timeout",
    "Pooling",
    "Encrypt",
    "TrustServerCertificate",
}
WINDOWS_ONLY_SQL_TYPES = {
    "System.Data.SqlClient.SqlConnection",
    "System.Data.SqlClient.SqlConnectionStringBuilder",
    "System.Data.SqlClient.SqlException",
}
PUBLIC_KEY = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2cmiU3mz6Tx5v2yUMqHmZk2G/hKR\n"
    "F3LruOwsAIgo8x+EwPmBsxEF9zVWcERVweEqf6yRXrTMVkTkqo9Q4NiMcg==\n"
    "-----END PUBLIC KEY-----\n"
)
RELEASE_SUMMARY = {
    "version": RELEASE_VERSION,
    "platformRepository": "oci://registry.azurecr.io/releases/platform",
    "releaseRepository": "oci://registry.azurecr.io/releases/local-zone",
    "platformArtefact": {"tag": RELEASE_VERSION, "digest": "sha256:" + "a" * 64},
    "releaseArtefact": {"tag": RELEASE_VERSION, "digest": "sha256:" + "b" * 64},
    "invalidReleaseArtefact": None,
    "admissionProbeArtefacts": None,
    "platformPublicKey": PUBLIC_KEY,
    "releasePublicKey": PUBLIC_KEY,
}


def _release_markers(summary: dict[str, object]) -> str:
    version = str(summary["version"])
    expected_tags = {
        "platform": version,
        "release": version,
        "invalid": f"{version}-invalid",
    }
    artefacts = {
        "platform": summary["platformArtefact"],
        "release": summary["releaseArtefact"],
        "invalid-release": summary["invalidReleaseArtefact"],
    }
    tags_match = all(
        artefact is None
        or isinstance(artefact, dict)
        and artefact.get("tag") == expected_tags[name]
        for name, artefact in (
            ("platform", artefacts["platform"]),
            ("release", artefacts["release"]),
            ("invalid", artefacts["invalid-release"]),
        )
    )
    key = "".join(PUBLIC_KEY.splitlines()[1:-1])
    lines = [
        f"RELEASE_FIELD version={version}",
        f"CHECK tags={'ok' if tags_match else 'mismatch'}",
        "CHECK repositories=ok",
        f"PUBLIC_KEY_SPKI platform={key}",
        f"PUBLIC_KEY_SPKI release={key}",
    ]
    for name, artefact in artefacts.items():
        if artefact is not None:
            lines.append(f"RELEASE_DIGEST {name}={artefact['digest']}")
    return "\n".join(lines)


def _environment(tmp_path: Path, az_script: str) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(az_script, encoding="utf-8")
    az.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "CP_STALL_SECONDS": "3",
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
    }


def _full_site_environment(
    tmp_path: Path,
    *,
    fail: str = "",
    site_state: str = "absent",
    configured: bool = False,
    suspended: bool = True,
    extra_namespace_variables: dict[str, object] | None = None,
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    state_file = tmp_path / "site-state.json"
    state_file.write_text(
        json.dumps(
            {
                "site_state": site_state,
                "configured": configured,
                "image": False,
                "disk": False,
                "token": False,
                "suspended": suspended,
                "release": RELEASE_SUMMARY,
                "run_command": False,
                "run_command_deleted": False,
                "stages": [],
                "key_vault_values": [],
                "secret_version": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "secret_version_reads": 0,
                "secret_expiries": [],
                "extra_namespace_variables": extra_namespace_variables or {},
            }
        ),
        encoding="utf-8",
    )
    kube_state = tmp_path / "kube-state.json"
    kube_state.write_text(json.dumps({"namespaces": [], "secrets": {}, "values": []}))
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
state_path = Path(os.environ["SITE_STATE"])
state = json.loads(state_path.read_text())
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
def save():
    state_path.write_text(json.dumps(state))
def output(value):
    print(value if isinstance(value, str) else json.dumps(value))
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default

if args[:2] == ["extension", "show"]:
    versions = {
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }
    output(versions[option("--name")])
elif args[:2] in (["extension", "remove"], ["extension", "add"]):
    pass
elif args[:3] == ["stack", "group", "show"]:
    name = option("--name")
    query = option("--query")
    if name in ("cp-platform", "cp-cloud"):
        fail_name = os.environ.get("SITE_FAIL", "")
        failed = (fail_name == "platform" and name == "cp-platform") or (
            fail_name == "cloud" and name == "cp-cloud"
        )
        status = "Failed" if failed else "Succeeded"
    elif name == "cp-tierb-r1a2b3c":
        status = "Succeeded"
    elif name == "cp-tierb-site-r1a2b3c":
        if state["site_state"] == "absent":
            print(os.environ.get(
                "SITE_STACK_ERROR", "ERROR: (DeploymentStackNotFound) not found"
            ), file=sys.stderr)
            raise SystemExit(3)
        status = state["site_state"]
        if query == "provisioningState" and status == "Initializing":
            state["site_state"] = (
                "Failed" if os.environ.get("SITE_RESUME_CONFLICT") else "Succeeded"
            )
            save()
    else:
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
    if query == "provisioningState":
        output(status)
    elif query == "deploymentId":
        output("/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/"
               "deployments/site-" + str(len(state["stages"])))
    elif query == "parameters.release.value":
        release_read = os.environ.get("SITE_RELEASE_READ", "")
        if release_read == "unreadable":
            raise SystemExit(4)
        output({} if release_read == "empty" else state["release"])
    elif query == "parameters":
        output({
            "extraNamespaceVariables": {"value": state["extra_namespace_variables"]},
            "sqlAdminPassword": {"value": None},
            "configureCluster": {"value": state["configured"]},
            "releasesSuspended": {"value": state["suspended"]},
            "release": {"value": state["release"]},
            "oidcIssuerUrl": {"value": "https://issuer.invalid"},
        })
    elif query == "tags.generation":
        output("generation-1")
    elif query == "parameters.configureCluster.value":
        output(str(state["configured"]).lower())
    elif query == "parameters.releasesSuspended.value":
        output(str(state["suspended"]).lower())
    elif query == "parameters.sshPublicKey.value":
        output("None")
    elif query == "outputs":
        output({
            "registryLoginServer": {"value": "registry.azurecr.io"},
            "buildIdentityClientId": {"value": "11111111-2222-4333-8444-555555555555"},
            "buildMachineName": {"value": "buildmachine"},
        })
    elif query.startswith("outputs.") and query.endswith(".value"):
        key = query[len("outputs.") : -len(".value")]
        values = {
            "platformVnetId": (
                "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Network/"
                "virtualNetworks/platform"
            ),
            "resolverInboundIp": "10.40.0.4",
            "keyVaultId": (
                "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.KeyVault/"
                "vaults/platform"
            ),
            "keyVaultName": "platform-vault",
            "logAnalyticsWorkspaceId": (
                "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft."
                "OperationalInsights/workspaces/logs"
            ),
            "registryLoginServer": "registry.azurecr.io",
            "privateEndpointPrefix": "10.40.0.0/24",
            "serviceBusHost": "bus.servicebus.windows.net",
            "queueIds": {"sample": "/subscriptions/sub/queues/sample"},
            "pullTokenName": "pull-token",
            "azureLocalInstanceLocation": "westeurope",
            "clusterConfigurationApplied": state["configured"],
        }
        print(json.dumps(values[key]))
    elif not query:
        output({
            "provisioningState": status,
            "deploymentId": (
                "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/"
                "deployments/site-" + str(len(state["stages"]))
            ),
            "resources": [],
        })
    else:
        output({})
elif args[:4] == ["deployment", "operation", "group", "list"]:
    output([{"properties": {
        "provisioningState": "Failed",
        "targetResource": {"resourceType": "Microsoft.HybridCompute/machines/extensions",
                           "resourceName": "sql-tb1a2b3c/WindowsAgent.SqlServer"},
        "statusMessage": {"error": {"code": os.environ.get("SITE_RESUME_CODE", "HCRP409")}}
    }}] if os.environ.get("SITE_RESUME_CONFLICT") and state["site_state"] == "Failed" else [])
elif args[:2] == ["group", "show"]:
    output({
        "cpAzureLocalProviderObjectId": "11111111-2222-4333-8444-555555555555",
        "cpKubernetesRuntimeObjectId": "66666666-7777-4888-8999-aaaaaaaaaaaa",
    })
elif args[:2] == ["keyvault", "show"]:
    output("false" if os.environ.get("SITE_FAIL") == "vault" else "true")
elif args[:2] == ["resource", "show"]:
    if "--resource-type" in args:
        output("/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.ExtendedLocation/customLocations/jumpstart")
    else:
        resource_id = option("--ids")
        if "/galleryImages/" in resource_id:
            if not state["image"]:
                raise SystemExit(3)
            if "--query" in args:
                output("Deleting" if os.environ.get("SITE_IMAGE_DELETING") else "Succeeded")
            else:
                output({"properties": {"provisioningState": "Succeeded"}})
        elif "virtualMachineInstances/default" in resource_id:
            if "--query" in args:
                output("Succeeded")
            else:
                output({"properties": {"status": {"powerState": "VM running"}}})
        else:
            raise SystemExit(3)
elif args[:2] == ["account", "show"]:
    output("sub")
elif args[:2] == ["vm", "get-instance-view"]:
    output("PowerState/running")
elif args[:3] == ["vm", "run-command", "show"]:
    command = state.get("managed_run_command")
    if command is None:
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    output({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": "Succeeded", "exitCode": 0,
            "output": command["output"], "error": "",
        }},
    })
elif args[:3] == ["vm", "run-command", "create"]:
    run_name = option("--run-command-name")
    if run_name == "cp-release-signature-probe":
        guest_output = json.dumps(json.loads(os.environ["SITE_RELEASE_JSON"]))
    elif run_name == "cp-tier-b-status":
        guest_output = ""
    elif os.environ.get("SITE_FAIL") == "release":
        guest_output = ""
    else:
        guest_output = os.environ["SITE_RELEASE_MARKERS"]
    state["managed_run_command"] = {
        "hash": option("--tags").split("=", 1)[1],
        "output": guest_output,
    }
    save()
elif args[:3] == ["vm", "run-command", "delete"]:
    state.pop("managed_run_command", None)
    save()
elif args[:3] == ["stack", "group", "create"]:
    if os.environ.get("FAIL_ON_POLICY_EXTENSION") and Path(os.environ["POLICY_EXTENSION"]).exists():
        raise SystemExit(8)
    if os.environ.get("SITE_FAIL") == "stack-create":
        raise SystemExit(7)
    parameter_arg = option("--parameters")
    parameter_file = Path(parameter_arg.removeprefix("@"))
    parameters = json.loads(parameter_file.read_text())
    state["site_state"] = "Succeeded"
    state["configured"] = parameters["parameters"]["configureCluster"]["value"]
    state["suspended"] = parameters["parameters"]["releasesSuspended"]["value"]
    state["release"] = parameters["parameters"]["release"]["value"]
    state["extra_namespace_variables"] = (
        parameters["parameters"]["extraNamespaceVariables"]["value"]
    )
    if not state["extra_namespace_variables"]:
        state["test_namespace_reset"] = True
    state["stages"].append({
        "configureCluster": state["configured"],
        "releasesSuspended": state["suspended"],
        "oidcIssuerUrl": parameters["parameters"]["oidcIssuerUrl"]["value"],
        "release": state["release"],
    })
    save()
elif args[:3] == ["vm", "image", "show"]:
    if os.environ.get("SITE_SQL_IMAGE_AVAILABLE", "true") != "true":
        print("ERROR: (ResourceNotFound) SQL image unavailable", file=sys.stderr)
        raise SystemExit(3)
    output({"urn": option("--urn")})
elif args[:2] == ["resource", "list"]:
    output([{"id": "/subscriptions/sub/resourceGroups/rg-test/providers/"
                   "Microsoft.AzureStackHCI/galleryImages/sql-1a2b3c"}]
           if os.environ.get("SITE_IMAGE_DELETING") else [])
elif args[:2] == ["rest", "--method"]:
    url = option("--url")
    method = option("--method")
    if "/extensionTypes/" in url:
        output(json.loads(os.environ.get(
            "CLUSTER_EXTENSION_RESPONSE",
            '{"value":[{"properties":{"version":"0.2.15"}}]}'
        )))
    elif "/runCommands/" in url:
        if method == "put":
            body_file = Path(option("--body").removeprefix("@"))
            body = json.loads(body_file.read_text())
            Path(os.environ["RUN_COMMAND_BODY"]).write_text(json.dumps(body))
            state["run_command"] = True
            state["run_command_deleted"] = False
            save()
        elif method == "get":
            if "$expand=instanceView" not in url:
                raise SystemExit(91)
            fail = os.environ.get("SITE_FAIL", "")
            run_state = "TimedOut" if fail == "sql-timeout" else (
                "Failed" if fail == "sql-run-command" else "Succeeded"
            )
            output({"properties": {
                "provisioningState": run_state,
                "instanceView": {
                    "executionState": run_state,
                    "exitCode": 7 if run_state == "Failed" else 0,
                    "output": (
                        "sql-config login: changed\\nsql-config check: passed\\nsecret-output"
                    ),
                },
            }})
        elif method == "delete":
            state["run_command_deleted"] = True
            save()
        else:
            raise SystemExit(92)
    elif "/secrets/" in url:
        if method == "get":
            state["secret_version_reads"] += 1
            failure = os.environ.get("SITE_SECRET_READ_FAILURE", "")
            if failure == "before" and not state["secret_expiries"]:
                save()
                raise SystemExit(7)
            if failure == "after" and state["secret_expiries"]:
                save()
                raise SystemExit(7)
            save()
            output({"properties": {
                "secretUriWithVersion": (
                    "https://platform-vault.vault.azure.net/secrets/"
                    "tierb-r1a2b3c-sql/" + state["secret_version"]
                )
            }})
        elif method == "patch":
            body = json.loads(option("--body"))
            state["secret_expiries"].append(body["properties"]["attributes"]["exp"])
            if os.environ.get("SITE_SECRET_VERSION_CHANGES") == "true":
                state["secret_version"] = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
            save()
        elif method == "put":
            if os.environ.get("SITE_FAIL") == "password":
                raise SystemExit(7)
            body_file = Path(option("--body").removeprefix("@"))
            body = json.loads(body_file.read_text())
            state["key_vault_values"].append(body["properties"]["value"])
            state["secret_created_expiry"] = body["properties"]["attributes"]["exp"]
            Path(os.environ["SECRET_VALUES"]).write_text(json.dumps(state["key_vault_values"]))
            save()
        else:
            raise SystemExit(93)
    elif "/galleryImages/" in url:
        state["image"] = True
    save()
elif args[:2] == ["acr", "token"]:
    operation = args[2]
    name = option("--name")
    if operation == "show":
        if name == "pull-token":
            output("/subscriptions/sub/scopeMaps/pull-map")
        elif not state["token"]:
            raise SystemExit(1)
        else:
            output({})
    elif operation == "create":
        state["token"] = True
        save()
    elif operation == "credential" and args[3:4] == ["generate"]:
        # The response holds the generated passwords at its top level.
        assert "--password1" in args
        assert option("--query") == "passwords[?name=='password1'].value | [0]"
        output("FAKE_REGISTRY_TOKEN_PASSWORD")
    else:
        raise SystemExit(90)
elif args[:2] == ["disk", "show"]:
    if state["disk"]:
        output({})
    else:
        raise SystemExit(3)
elif args[:2] == ["disk", "create"]:
    state["disk"] = True
    save()
elif args[:2] == ["disk", "grant-access"]:
    output("https://storage.invalid/disk.vhdx?sig=FAKE_SQL_IMAGE_SAS")
elif args[:2] == ["disk", "revoke-access"]:
    pass
elif args[:2] == ["disk", "delete"]:
    state["disk"] = False
    save()
elif args[:2] == ["aksarc", "get-versions"]:
    output({
        "id": "kubernetesVersions/default",
        "name": "default",
        "properties": {
            "provisioningState": "Succeeded",
            "values": [{
                "version": "1.33",
                "isPreview": False,
                "patchVersions": {
                    "1.33.5": {
                        "readiness": [{
                            "osSku": "CBLMariner", "osType": "Linux",
                            "ready": True, "errorMessage": ""
                        }],
                        "upgrades": []
                    }
                }
            }]
        }
    })
elif args[:2] == ["k8s-extension", "extension-types"]:
    output([{"version": "0.2.15"}])
elif args[:3] == ["connectedmachine", "extension", "image"]:
    output([{"version": "1.1.3518.465"}])
elif args[:3] == ["connectedmachine", "extension", "show"]:
    print("ResourceNotFound", file=sys.stderr)
    raise SystemExit(3)
elif args[:2] == ["connectedk8s", "proxy"]:
    Path(option("--file")).write_text("apiVersion: v1\\n")
    while True:
        time.sleep(1)
elif args[:2] == ["connectedk8s", "show"]:
    query = option("--query")
    output("issuer-url" if query == "oidcIssuerProfile.issuerUrl" else "Connected")
elif args[:2] == ["connectedmachine", "show"]:
    output("Connected")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    if state.get("test_namespace_reset") and os.environ.get("SITE_RESET_FLUX_STATE"):
        if (
            os.environ.get("SITE_FLUX_STATE")
            and state.get("reset_flux_checked")
        ):
            compliance = os.environ["SITE_FLUX_STATE"]
        else:
            state["reset_flux_checked"] = True
            save()
            compliance = os.environ["SITE_RESET_FLUX_STATE"]
        output([{"name": "test", "complianceState": compliance}])
        raise SystemExit(0)
    if (
        state.get("test_namespace_reset")
        and state.get("reset_flux_checked")
        and os.environ.get("SITE_FLUX_STATE")
    ):
        state["flux_calls"] = state.get("flux_calls", 0) + 1
        save()
        output([{"name": "test", "complianceState": os.environ["SITE_FLUX_STATE"]}])
        raise SystemExit(0)
    state["flux_calls"] = state.get("flux_calls", 0) + 1
    configurations = [{"name": "platform", "complianceState": "Compliant"}]
    if not state["suspended"]:
        local_data_state = (
            "Pending"
            if os.environ.get("SITE_FAIL") == "flux" and state["flux_calls"] == 1
            else "Compliant"
        )
        configurations.extend([
            {"name": "local-data", "complianceState": local_data_state},
            {"name": "model-serving", "complianceState": "Compliant"},
        ])
    save()
    output(configurations)
elif args[:2] == ["aksarc", "show"]:
    output({"properties": {"provisioningState": "Succeeded"}})
elif args[:3] == ["aksarc", "nodepool", "list"]:
    output([])
else:
    print("Unexpected fake az command: " + json.dumps(args), file=sys.stderr)
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    bicep = fakebin / "bicep"
    bicep.write_text(
        """#!/usr/bin/env python3
import json
import os
import re
import sys
from pathlib import Path
if os.environ.get("SITE_FAIL") == "bicep":
    raise SystemExit(7)
if sys.argv[1:3] == ["build", "--stdout"]:
    source = (Path(os.environ["REPOSITORY_ROOT"]) / "infra/tier-b/site.bicep").read_text()
    network = re.search(r"addressPrefix:\\s*'([^']+)'", source).group(1)
    pod = re.search(r"podCidr:\\s*'([^']+)'", source).group(1)
    print(json.dumps({"resources": [{
        "type": "Microsoft.Resources/deployments",
        "properties": {"parameters": {
            "addressPrefix": {"value": network},
            "podCidr": {"value": pod},
        }},
    }]}))
    raise SystemExit(0)
with Path(os.environ["SITE_EXTENSION_VERSION_CAPTURE"]).open("a") as capture:
    capture.write(json.dumps({
        "flux": os.environ.get("CP_FLUX_EXTENSION_VERSION"),
        "policy": os.environ.get("CP_POLICY_EXTENSION_VERSION"),
    }) + "\\n")
parameters = {
    "parameters": {
        "configureCluster": {"value": os.environ["CP_CONFIGURE_CLUSTER"] == "true"},
        "releasesSuspended": {"value": os.environ["CP_RELEASES_SUSPENDED"] == "true"},
        "oidcIssuerUrl": {"value": os.environ["CP_OIDC_ISSUER_URL"]},
        "release": {"value": json.loads(os.environ["CP_RELEASE_JSON"])},
        "extraNamespaceVariables": {"value": {}},
    }
}
print(json.dumps({"parametersJson": json.dumps(parameters)}))
""",
        encoding="utf-8",
    )
    bicep.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import base64
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["KUBECTL_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
path = Path(os.environ["KUBE_STATE"])
state = json.loads(path.read_text())
def save():
    path.write_text(json.dumps(state))
def capture(value):
    state["values"].append(value.decode("utf-8", "replace"))
    Path(os.environ["KUBE_VALUES"]).write_text(json.dumps(state["values"]))
namespace = args[args.index("-n") + 1] if "-n" in args else "default"
if "--kubeconfig" in args:
    kubeconfig_index = args.index("--kubeconfig")
    args = args[:kubeconfig_index] + args[kubeconfig_index + 2 :]
if "-n" in args:
    namespace_index = args.index("-n")
    args = args[:namespace_index] + args[namespace_index + 2 :]
if args[:1] == ["get"] and args[1:2] == ["--raw=/readyz"]:
    pass
elif args[:2] == ["auth", "can-i"]:
    print("yes")
elif args[:1] == ["get"] and args[1:2] == ["namespace"]:
    name = args[2]
    print("namespace/" + name if name in state["namespaces"] else "")
elif args[:1] == ["create"] and args[1:2] == ["namespace"]:
    state["namespaces"].append(args[2])
    save()
elif args[:1] == ["get"] and args[1:2] == ["secret"]:
    name = args[2]
    secret = state["secrets"].get(namespace + "/" + name)
    if not secret:
        print("")
    elif "-o" in args and args[args.index("-o") + 1] == "json":
        print(json.dumps({"data": {key: base64.b64encode(value.encode()).decode()
                                   for key, value in secret.items()}}))
    elif any(value.startswith("jsonpath=") for value in args):
        expression = next(value for value in args if value.startswith("jsonpath="))
        key = expression.removeprefix("jsonpath={.data.").removesuffix("}").replace("\\\\.", ".")
        sys.stdout.write(base64.b64encode(secret.get(key, "").encode()).decode())
    else:
        print("secret/" + name)
elif args[:1] == ["create"] and args[1:3] == ["secret", "tls"]:
    name = args[3]
    cert_path = next(value.split("=", 1)[1] for value in args if value.startswith("--cert="))
    key_path = next(value.split("=", 1)[1] for value in args if value.startswith("--key="))
    cert = Path(cert_path).read_bytes()
    key = Path(key_path).read_bytes()
    capture(cert)
    capture(key)
    state["secrets"][namespace + "/" + name] = {
        "tls.crt": cert.decode("utf-8", "replace"),
        "tls.key": key.decode("utf-8", "replace"),
    }
    save()
elif args[:1] == ["create"] and args[1:3] == ["secret", "generic"]:
    name = args[3]
    data = {}
    for argument in args:
        if not argument.startswith("--from-file="):
            continue
        spec = argument.removeprefix("--from-file=")
        key, separator, filename = spec.partition("=")
        if not separator:
            filename, key = key, Path(key).name
        content = Path(filename).read_bytes()
        capture(content)
        data[key] = content.decode("utf-8", "replace")
    if "--dry-run=client" not in args:
        state["secrets"][namespace + "/" + name] = data
        save()
    else:
        print("apiVersion: v1")
elif args[:1] == ["apply"]:
    filename = args[args.index("-f") + 1]
    manifest = sys.stdin.read() if filename == "-" else Path(filename).read_text()
    if "name: sql-server" in manifest:
        state["certificates"] = ["local-data/sql-server"]
        state["secrets"]["local-data/sql-server-tls"] = {
            "tls.key": "FAKE_SQL_SERVER_PRIVATE_KEY",
            "tls.crt": "FAKE_SQL_SERVER_CERT",
            "ca.crt": "FAKE_OPERATOR_CA_CERT",
        }
        save()
elif args[:1] == ["wait"]:
    pass
elif args[:1] == ["delete"]:
    kind, name = args[1], args[2]
    if kind == "certificate":
        state.get("certificates", []).remove("local-data/" + name) if \
            "local-data/" + name in state.get("certificates", []) else None
    elif kind == "secret":
        state["secrets"].pop("local-data/" + name, None)
    save()
elif args[:1] == ["patch"]:
    pass
else:
    print("Unexpected fake kubectl command: " + json.dumps(args), file=sys.stderr)
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    openssl = fakebin / "openssl"
    openssl.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
if args[:3] == ["pkey", "-pubin", "-inform"]:
    os.execv("/usr/bin/openssl", ["/usr/bin/openssl", *args])
with Path(__import__("os").environ["OPENSSL_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[0] == "rand":
    print("FAKE_PFX_PASSWORD")
elif args[0] == "pkcs12":
    target = Path(args[args.index("-out") + 1])
    target.write_text("FAKE_SQL_SERVER_PFX")
elif args[0] == "x509":
    target = Path(args[args.index("-out") + 1])
    target.write_bytes(b"FAKE_OPERATOR_CA_DER")
elif args[0] == "ecparam":
    target = Path(args[args.index("-out") + 1])
    target.write_text("FAKE_OPERATOR_CA_PRIVATE_KEY")
elif args[0] == "req":
    target = Path(args[args.index("-out") + 1])
    target.write_text("FAKE_OPERATOR_CA_CERT")
elif args[0] == "genpkey":
    target = Path(args[args.index("-out") + 1])
    target.write_text("FAKE_SIGNING_PRIVATE_KEY")
elif args[0] == "pkey":
    target = Path(args[args.index("-out") + 1])
    target.write_text("FAKE_SIGNING_PUBLIC_KEY")
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    openssl.chmod(0o755)
    ssh_keygen = fakebin / "ssh-keygen"
    ssh_keygen.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
with Path(os.environ["SSH_LOG"]).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
target = Path(sys.argv[sys.argv.index("-f") + 1])
target.write_text("FAKE_SSH_PRIVATE_KEY")
target.with_suffix(".pub").write_text("ssh-ed25519 FAKE_SSH_PUBLIC_KEY")
""",
        encoding="utf-8",
    )
    ssh_keygen.chmod(0o755)
    timeout = fakebin / "timeout"
    timeout.write_text(
        """#!/usr/bin/env python3
import os
import sys
args = sys.argv[1:]
if any(argument.endswith("tier-b-status.sh") for argument in args):
    print("deployed")
    raise SystemExit(0)
os.execv("/usr/bin/timeout", ["timeout", *args])
""",
        encoding="utf-8",
    )
    timeout.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "REPOSITORY_ROOT": str(ROOT),
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "SITE_STATE": str(state_file),
        "RUN_COMMAND_BODY": str(tmp_path / "run-command.json"),
        "SECRET_VALUES": str(tmp_path / "secret-values.json"),
        "KUBE_STATE": str(kube_state),
        "KUBE_VALUES": str(tmp_path / "kube-values.json"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "OPENSSL_LOG": str(tmp_path / "openssl.jsonl"),
        "SSH_LOG": str(tmp_path / "ssh-keygen.jsonl"),
        "TMPDIR": str(temporary),
        "SITE_FAIL": fail,
        "SITE_EXTENSION_VERSION_CAPTURE": str(tmp_path / "extension-versions.jsonl"),
        "CP_FLUX_EXTENSION_VERSION": "",
        "CP_POLICY_EXTENSION_VERSION": "",
        "SITE_RELEASE_JSON": json.dumps(RELEASE_SUMMARY),
        "SITE_RELEASE_MARKERS": _release_markers(RELEASE_SUMMARY),
        "SITE_RELEASE_READ": "",
        "CP_WAIT_INTERVAL": "1",
        "CP_STALL_SECONDS": "3",
    }


def _site_down_environment(tmp_path: Path, resources: list[dict[str, object]]) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if os.environ.get("AZ_LOG"):
   with open(os.environ["AZ_LOG"], "a") as log:
       log.write(json.dumps(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    name = args[args.index("--name") + 1]
    query = args[args.index("--query") + 1]
    if name == "cp-platform":
        if query == "provisioningState":
            print("Succeeded")
        else:
            output = query.removeprefix("outputs.").removesuffix(".value")
            values = {
                "platformVnetId": "/subscriptions/sub/virtualNetworks/platform",
                "resolverInboundIp": "10.40.0.4",
                "keyVaultId": "/subscriptions/sub/vaults/platform",
                "logAnalyticsWorkspaceId": "/subscriptions/sub/workspaces/logs",
                "registryLoginServer": "registry.azurecr.io",
            }
            print(json.dumps(values[output]))
    else:
        state_file = os.environ.get("DOWN_STATE")
        if state_file and not __import__("pathlib").Path(state_file).exists():
            __import__("pathlib").Path(state_file).touch()
            print("Deleting")
            raise SystemExit(0)
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
elif args[:2] == ["resource", "list"]:
    from pathlib import Path
    path = Path(os.environ["SITE_RESOURCES_FILE"])
    resources = json.loads(path.read_text())
    state_path = os.environ.get("SQL_STATE")
    if state_path:
        state = json.loads(Path(state_path).read_text())
        for resource_id in list(state):
            state[resource_id]["polls"] += 1
            entry = state[resource_id]
            delay = int(os.environ.get("SQL_POLL_DELAY", "0"))
            if delay >= 0 and entry["polls"] > delay and (
                not os.environ.get("SQL_REQUIRE_RETRY") or entry["deletes"] >= 2
            ):
                resources = [r for r in resources if r["id"] != resource_id]
        Path(state_path).write_text(json.dumps(state))
        path.write_text(json.dumps(resources))
    if os.environ.get("SQL_LIST_NOTICE"):
        print("NOTICE: diagnostic text", file=sys.stderr)
    print(json.dumps(resources))
elif args[:2] == ["resource", "delete"]:
    from pathlib import Path
    if os.environ.get("SQL_DELETE_FAIL"):
        print("ERROR: (Forbidden) private details", file=sys.stderr)
        print("(ResourceNotFound) misleading standard output")
        raise SystemExit(1)
    resource_id = args[args.index("--ids") + 1]
    path = Path(os.environ["SITE_RESOURCES_FILE"])
    resources = json.loads(path.read_text())
    if os.environ.get("SQL_NOT_FOUND"):
        path.write_text(json.dumps([r for r in resources if r["id"] != resource_id]))
        print("NOTICE: (NewVersion) diagnostic text", file=sys.stderr)
        print("ERROR: (ResourceNotFound) private details", file=sys.stderr)
        raise SystemExit(1)
    if os.environ.get("SQL_STATE"):
        state_path = Path(os.environ["SQL_STATE"])
        state = json.loads(state_path.read_text())
        entry = state.setdefault(resource_id, {"polls": 0, "deletes": 0})
        entry["deletes"] += 1
        state_path.write_text(json.dumps(state))
    else:
        path.write_text(json.dumps([r for r in resources if r["id"] != resource_id]))
elif args[:2] == ["lock", "list"]:
    print("[]")
elif args[:1] == ["stack-hci-vm"]:
    from pathlib import Path
    resource_id = args[args.index("--ids") + 1]
    path = Path(os.environ["SITE_RESOURCES_FILE"])
    resources = json.loads(path.read_text())
    path.write_text(json.dumps([r for r in resources if r["id"] != resource_id]))
elif args[:2] == ["disk", "show"]:
    raise SystemExit(3)
elif args[:2] == ["connectedk8s", "show"]:
    if not os.environ.get("POLICY_EXTENSION"):
        raise SystemExit(3)
elif args[:2] == ["k8s-extension", "list"]:
    from pathlib import Path
    present = Path(os.environ["POLICY_EXTENSION"]).exists()
    print(json.dumps([{"name": "azurepolicy"}] if present else []))
elif args[:2] == ["k8s-extension", "delete"]:
    from pathlib import Path
    Path(os.environ["POLICY_EXTENSION"]).unlink()
elif args[:3] == ["acr", "token", "show"] and os.environ.get("SQL_LATE_INSTANCE"):
    from pathlib import Path
    late_path = Path(os.environ["SQL_LATE_INSTANCE"])
    if late_path.exists():
        path = Path(os.environ["SITE_RESOURCES_FILE"])
        resources = json.loads(path.read_text())
        resources.append(json.loads(late_path.read_text()))
        path.write_text(json.dumps(resources))
        late_path.unlink()
    raise SystemExit(3)
elif args[:2] == ["aksarc", "show"] or args[:2] == ["acr", "token"]:
    raise SystemExit(3)
elif args[0] == "rest":
    print("ERROR: (ResourceNotFound) 404", file=sys.stderr)
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    resource_file = tmp_path / "resources.json"
    resource_file.write_text(json.dumps(resources), encoding="utf-8")
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "SITE_RESOURCES_FILE": str(resource_file),
        "AZ_LOG": str(tmp_path / "az.jsonl"),
    }


def test_sql_vm_configuration_script_enforces_its_bootstrap_contract() -> None:
    source = (ROOT / "infra/tier-b/sql/configure-sql.ps1").read_text(encoding="utf-8")
    assert "Set-StrictMode -Version Latest" in source
    assert "$ErrorActionPreference = 'Stop'" in source
    assert "Instance Names\\SQL" in source
    assert "MSSQLSERVER" in source
    assert "Version" in source and "17." in source
    assert "net.exe start MSSQLSERVER '/mCP_SQL_CONFIG_BOOTSTRAP'" in source
    assert "Start-Process -FilePath $Instance.Binary" not in source
    assert "CP_SQL_CONFIG_BOOTSTRAP" in source
    assert re.search(
        r"Get-ItemPropertyValue -LiteralPath \$Instance\.RegistryPath -Name LoginMode\s*`"
        r"\s*-ErrorAction SilentlyContinue",
        source,
    )
    assert "LoginMode -Value 2 -Type DWord" in source
    assert "ALTER SERVER ROLE [sysadmin] ADD MEMBER [cpadmin]" in source
    assert "Parameters.Add('@password'" in source
    assert "QUOTENAME(@password, '''')" in source
    assert "SHUTDOWN" in source
    assert "Wait-SqlServiceStopped" in source
    assert "Stop-Service -Name 'MSSQLSERVER' -Force" in source
    assert "Start-SqlDependents $dependentServices" in source
    assert "Exception.Number -eq 18456" in source
    assert "$builder['Pooling'] = $false" in source
    assert not re.search(r"\$builder\.\w+\s*=", source, re.IGNORECASE)
    for function in ("New-SqlConnection", "Test-SqlServer"):
        body = source.split(f"function {function}", 1)[1].split("\nfunction ", 1)[0]
        keywords = re.findall(r"\$builder\['([^']+)'\]\s*=", body)
        assert len(keywords) == len(SQL_CONNECTION_KEYWORDS)
        assert set(keywords) == SQL_CONNECTION_KEYWORDS
    assert "Pooling=False" in source
    assert "Get-NetFirewallPortFilter -Protocol TCP" in source
    assert "Where-Object { @($_.LocalPort) -contains '1433' }" in source
    assert "ForEach-Object { Get-NetFirewallRule -AssociatedNetFirewallPortFilter $_ }" in source
    assert "Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' }" in source
    compact_source = " ".join(source.split())
    assert "-AssociatedNetFirewallPortFilter $_ -Direction" not in compact_source
    assert "-AssociatedNetFirewallPortFilter $_ -Action" not in compact_source
    assert "ConvertTo-SqlFirewallAddress" in source
    assert "catch [System.Data.SqlClient.SqlException]" not in source
    assert "Get-NetFirewallPortFilter -AssociatedNetFirewallRule $rule" not in source
    assert "New-NetFirewallRule" in source
    assert "NetworkPrefix" in source and "PodPrefix" in source
    assert "ForceEncryption" in source
    assert "KeyNumber]::Exchange" in source
    assert "Key.KeySize -ne 2048" in source
    assert "1.3.6.1.5.5.7.3.1" in source
    assert "2.5.29.17" in source
    assert "2.5.29.37" in source
    assert "X509EnhancedKeyUsageExtension]::new(" in source
    assert ".EnhancedKeyUsageList" not in source
    assert "CspKeyContainerInfo+KeyNumber" not in source
    assert "[System.Security.Cryptography.KeyNumber]::Exchange" in source
    assert "$_.Issuer -eq $certificate.Issuer" in source
    assert "@($_.DnsNameList | ForEach-Object { $_.Unicode }) -contains $HostName" in source
    assert "Import-PfxCertificate @importParameters" in source
    assert "Certificate -Value $thumbprint" in source
    assert "$script:CertificateThumbprint.ToLowerInvariant()" in source
    assert "Remove-Item -LiteralPath $old.PSPath -DeleteKey" in source
    assert "sql-config ${Name}: ${state}" in source
    failure_lines = [
        line for line in source.splitlines() if "Write-ConfigLine" in line and ": failed" in line
    ]
    assert len(failure_lines) == 3
    assert all("$(Get-FailureDetail $_)" in line for line in failure_lines)
    assert ".Message" not in source
    assert not re.search(r"\.ToString\s*\(\s*\)", source)
    assert not re.search(r"(?:Write-\w+|Out-\w+)\s+\$_(?:\s|$)", source)
    assert not re.search(r"\[Console\]::(?:Out\.)?Write(?:Line)?\(\s*\$_\s*\)", source)
    assert not re.search(
        r'Write-ConfigLine\s+["\'][^"\n]*\$_', source.replace("$(Get-FailureDetail $_)", "")
    )
    assert "******" not in source


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_sql_vm_configuration_script_parses_with_powershell() -> None:
    script = ROOT / "infra/tier-b/sql/configure-sql.ps1"
    result = subprocess.run(
        [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-Command",
            "$tokens = $null; $errors = $null; "
            "[System.Management.Automation.Language.Parser]::ParseFile("
            "$env:SQL_SCRIPT_PATH, [ref]$tokens, [ref]$errors) > $null; "
            "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_ }; exit 1 }",
        ],
        env=os.environ | {"SQL_SCRIPT_PATH": str(script)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_sql_vm_configuration_script_dotnet_types_resolve_with_powershell() -> None:
    source = (ROOT / "infra/tier-b/sql/configure-sql.ps1").read_text(encoding="utf-8")
    type_names = sorted(set(re.findall(r"\[(System\.[A-Za-z0-9_.+]+)\]", source)))
    result = subprocess.run(
        [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-Command",
            """
$types = ConvertFrom-Json $env:SQL_TYPE_NAMES
$resolved = @()
$unresolved = @()
foreach ($name in $types) {
    try {
        $type = ([scriptblock]::Create("[$name]")).InvokeReturnAsIs()
        if ($type -is [type] -and $type.FullName -eq $name) {
            $resolved += $name
        } else {
            $unresolved += $name
        }
    }
    catch {
        $unresolved += $name
    }
}
@{ resolved = $resolved; unresolved = $unresolved } |
    ConvertTo-Json -Compress -Depth 3
""",
        ],
        env=os.environ
        | {
            "SQL_TYPE_NAMES": json.dumps(type_names),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    outcome = json.loads(result.stdout)
    resolved = set(outcome["resolved"])
    unresolved = set(outcome["unresolved"])
    assert resolved.isdisjoint(unresolved)
    assert resolved | unresolved == set(type_names)
    assert unresolved <= WINDOWS_ONLY_SQL_TYPES
    if unresolved:
        pytest.skip(
            "System.Data.SqlClient types are Windows-only and unavailable in this PowerShell "
            f"runtime: {', '.join(sorted(unresolved))}"
        )


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_sql_failure_details_are_allowlisted_without_error_messages(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-Command",
            """
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:SQL_SCRIPT_PATH, [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) { exit 1 }
$function = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'Get-FailureDetail'
}, $false)
. ([scriptblock]::Create($function.Extent.Text))
$actions = @(
    { Write-Error -Message $env:FAILURE_MESSAGE -ErrorAction Stop },
    { throw [System.InvalidOperationException]::new($env:FAILURE_MESSAGE) },
    { [int]::Parse($env:FAILURE_MESSAGE) }
)
foreach ($action in $actions) {
    try { & $action }
    catch { Write-Output "sql-config login: failed 1 $(Get-FailureDetail $_)" }
}
""",
        ],
        env=os.environ
        | {
            "SQL_SCRIPT_PATH": str(ROOT / "infra/tier-b/sql/configure-sql.ps1"),
            "FAILURE_MESSAGE": "FAKE_PROTECTED_SQL_PASSWORD",
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert len(lines) == 3
    for line, exception_type in zip(
        lines,
        (
            "Microsoft.PowerShell.Commands.WriteErrorException",
            "System.InvalidOperationException",
            "System.FormatException",
        ),
        strict=True,
    ):
        assert re.fullmatch(
            r"sql-config login: failed 1 line [0-9]+ [A-Za-z0-9_.+]{1,120} [A-Za-z0-9_.-]{1,80}",
            line,
        )
        assert line.split()[-2] == exception_type
    assert "FAKE_PROTECTED_SQL_PASSWORD" not in result.stdout
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    env["RUN_COMMAND_OUTPUT"] = result.stdout
    filtered = _run_sql_command(env, work)
    assert filtered.returncode == 0, filtered.stdout + filtered.stderr
    assert filtered.stdout.splitlines() == [
        *lines,
        "SQL configuration run command: state=Succeeded code=0",
    ]


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell is unavailable")
def test_sql_connection_builder_keywords_and_values_with_powershell() -> None:
    result = subprocess.run(
        [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-Command",
            """
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$provider = $null
foreach ($candidate in @('System.Data.SqlClient', 'Microsoft.Data.SqlClient')) {
    try {
        Add-Type -AssemblyName $candidate
        $null = New-Object "$candidate.SqlConnectionStringBuilder"
        $provider = $candidate
        break
    }
    catch {}
}
if (-not $provider) { Write-Output 'SQL_CLIENT_UNAVAILABLE'; exit 0 }
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:SQL_SCRIPT_PATH, [ref]$tokens, [ref]$errors)
if ($errors.Count -gt 0) { exit 1 }
$function = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -eq 'New-SqlConnection'
}, $false)
$definition = $function.Extent.Text.Replace('System.Data.SqlClient', $provider)
. ([scriptblock]::Create($definition))
$SqlAdminPassword = 'FAKE_SQL_BUILDER_PASSWORD'
$results = foreach ($encrypt in @($true, $false)) {
    $connection = New-SqlConnection 'sql.invalid' $encrypt (-not $encrypt)
    try {
        $builder = New-Object "$provider.SqlConnectionStringBuilder" $connection.ConnectionString
        $values = @{}
        foreach ($keyword in ($env:SQL_KEYWORDS | ConvertFrom-Json)) {
            if (-not $builder.ShouldSerialize($keyword)) { exit 1 }
            $values[$keyword] = $builder[$keyword]
        }
        @{ provider = $provider; values = $values; state = [string]$connection.State }
    }
    finally { $connection.Dispose() }
}
ConvertTo-Json -InputObject @($results) -Depth 3 -Compress
""",
        ],
        env=os.environ
        | {
            "SQL_SCRIPT_PATH": str(ROOT / "infra/tier-b/sql/configure-sql.ps1"),
            "SQL_KEYWORDS": json.dumps(sorted(SQL_CONNECTION_KEYWORDS)),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    if result.stdout.strip() == "SQL_CLIENT_UNAVAILABLE":
        pytest.skip("PowerShell cannot load System.Data.SqlClient or Microsoft.Data.SqlClient")
    results = json.loads(result.stdout)
    assert len(results) == 2
    for row, encrypt in zip(results, (True, False), strict=True):
        assert row["provider"] in ("System.Data.SqlClient", "Microsoft.Data.SqlClient")
        assert row["state"] == "Closed"
        assert row["values"] == {
            "Data Source": "sql.invalid",
            "Initial Catalog": "master",
            "User ID": "cpadmin",
            "Password": "FAKE_SQL_BUILDER_PASSWORD",
            "Application Name": "CP_SQL_CONFIG_BOOTSTRAP",
            "Connect Timeout": 10,
            "Pooling": False,
            "Encrypt": encrypt,
            "TrustServerCertificate": not encrypt,
        }


def test_tier_b_site_up_requires_a_succeeded_host_stack(tmp_path: Path) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:2] == ["extension", "show"]:
    name = args[args.index("--name") + 1]
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[name])
elif args[:3] == ["stack", "group", "show"]:
    print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
    raise SystemExit(3)
elif args[:3] == ["vm", "image", "show"]:
    print("{}")
else:
    raise SystemExit(90)
""",
    ) | {"TMPDIR": str(temp)}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "The Tier B run must report deployed" in result.stdout
    assert not Path(env["AZ_LOG"]).exists()
    assert not list(temp.iterdir())


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("platform", "The platform stack must have succeeded."),
        ("cloud", "The cloud-zone stack must have succeeded."),
        ("release", "The requested release is unavailable."),
        ("vault", "The platform vault must allow template deployment."),
    ],
)
def test_tier_b_site_up_read_only_preconditions_refuse_before_changes(
    tmp_path: Path, failure: str, message: str
) -> None:
    env = _full_site_environment(tmp_path, fail=failure)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert message in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(
        call[:3] == ["stack", "group", "create"]
        or (
            call[:2] == ["rest", "--method"]
            and not (
                len(call) > 2
                and call[2] == "get"
                and "/extensionTypes/" in call[call.index("--url") + 1]
            )
        )
        or call[:2] == ["disk", "create"]
        or call[:3] == ["acr", "token", "create"]
        or call[:2] in (["vm", "start"], ["vm", "deallocate"])
        for call in calls
    )
    assert not list(Path(env["TMPDIR"]).iterdir())


@pytest.mark.parametrize("error", NOT_FOUND_ERRORS.values(), ids=NOT_FOUND_ERRORS)
def test_first_site_deployment_passes_missing_stack_read(tmp_path: Path, error: str) -> None:
    env = _full_site_environment(tmp_path, fail="password") | {"SITE_STACK_ERROR": error}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode != 0
    assert "Failed step: write the SQL VM administrator password" in result.stdout
    assert "Tier B site stack was not found; preparing a new deployment." in result.stdout
    assert "ERROR:" not in result.stdout + result.stderr
    assert "Unable to read deployment stack state" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(
        call[:3] == ["rest", "--method", "put"] and "/secrets/" in call[call.index("--url") + 1]
        for call in calls
    )
    assert not list(Path(env["TMPDIR"]).iterdir())


@pytest.mark.parametrize("code", ["AuthorizationFailed", "UnrecognisedCode"])
def test_site_stack_read_failure_reports_its_own_step(tmp_path: Path, code: str) -> None:
    env = _full_site_environment(tmp_path) | {
        "SITE_STACK_ERROR": f"ERROR: ({code}) private response"
    }
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode != 0
    assert "Failed step: read the site stack state" in result.stdout
    assert "Failed step: pinned versions" not in result.stdout
    expected_code = code
    assert f"Unable to read deployment stack state (code {expected_code})." in result.stdout
    assert "Tier B site stack was not found" not in result.stdout
    assert "private response" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(
        call[:3] == ["rest", "--method", "put"] or call[:3] == ["stack", "group", "create"]
        for call in calls
    )
    assert not list(Path(env["TMPDIR"]).iterdir())


def test_tier_b_site_up_creates_configured_site_and_reuses_it_without_leaking_secrets(
    tmp_path: Path,
) -> None:
    env = _full_site_environment(tmp_path)
    expiry_days = 3
    env["CP_TIER_B_SECRET_EXPIRY_DAYS"] = str(expiry_days)
    start = int(time.time())
    command = ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"]
    first = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr + first.stdout
    assert "SQL configuration run command: state=Succeeded code=0" in first.stdout
    assert "Flux configurations: Compliant" in first.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["site_state"] == "Succeeded"
    assert state["configured"] is True
    assert state["suspended"] is False
    assert state["stages"] == [
        {
            "configureCluster": False,
            "releasesSuspended": True,
            "oidcIssuerUrl": "",
            "release": RELEASE_SUMMARY,
        },
        {
            "configureCluster": True,
            "releasesSuspended": True,
            "oidcIssuerUrl": "issuer-url",
            "release": RELEASE_SUMMARY,
        },
        {
            "configureCluster": True,
            "releasesSuspended": False,
            "oidcIssuerUrl": "issuer-url",
            "release": RELEASE_SUMMARY,
        },
    ]
    assert state["run_command_deleted"] is True
    body = json.loads(Path(env["RUN_COMMAND_BODY"]).read_text())
    properties = body["properties"]
    assert (
        properties["source"]["script"] == (ROOT / "infra/tier-b/sql/configure-sql.ps1").read_text()
    )
    assert properties["asyncExecution"] is False
    assert properties["timeoutInSeconds"] == 1800
    assert {item["name"] for item in properties["parameters"]} == {
        "HostName",
        "NetworkPrefix",
        "PodPrefix",
    }
    public_values = {item["name"]: item["value"] for item in properties["parameters"]}
    site_template = (ROOT / "infra/tier-b/site.bicep").read_text(encoding="utf-8")
    logical_network_prefix = re.search(r"addressPrefix:\s*'([^']+)'", site_template).group(1)
    pod_range = re.search(r"podCidr:\s*'([^']+)'", site_template).group(1)
    assert public_values == {
        "HostName": "sql-r1a2b3c.cp-tierb.internal",
        "NetworkPrefix": logical_network_prefix,
        "PodPrefix": pod_range,
    }
    assert {item["name"] for item in properties["protectedParameters"]} == {
        "SqlAdminPassword",
        "CertificatePfx",
        "CertificatePassword",
        "CaCertificate",
    }
    protected_values = {item["name"]: item["value"] for item in properties["protectedParameters"]}
    kube_state = json.loads(Path(env["KUBE_STATE"]).read_text())
    assert not kube_state["secrets"].get("local-data/sql-server-tls")
    assert kube_state.get("certificates", []) == []
    assert len(state["key_vault_values"]) == 1
    assert (
        start + expiry_days * 86400
        <= state["secret_created_expiry"]
        <= int(time.time()) + expiry_days * 86400
    )
    assert not list(Path(env["TMPDIR"]).iterdir())
    openssl_calls = [json.loads(line) for line in Path(env["OPENSSL_LOG"]).read_text().splitlines()]
    pfx_export = next(call for call in openssl_calls if call[:1] == ["pkcs12"])
    assert pfx_export[pfx_export.index("-CSP") + 1] == (
        "Microsoft Enhanced Cryptographic Provider v1.0"
    )
    assert "-certfile" not in pfx_export
    assert "-LMK" in pfx_export

    calls_before = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    run_command_calls = [
        call
        for call in calls_before
        if call[:2] == ["rest", "--method"] and "/runCommands/" in call[call.index("--url") + 1]
    ]
    assert [call[call.index("--method") + 1] for call in run_command_calls] == [
        "put",
        "get",
        "delete",
    ]
    assert all(
        "api-version=2026-09-01" in call[call.index("--url") + 1] for call in run_command_calls
    )
    assert "$expand=instanceView" in run_command_calls[1][run_command_calls[1].index("--url") + 1]
    secret_writes = [
        call
        for call in calls_before
        if call[:3] == ["rest", "--method", "put"]
        and "/secrets/tierb-r1a2b3c-sql?" in call[call.index("--url") + 1]
    ]
    assert len(secret_writes) == 1
    secret_version_methods = [
        call[call.index("--method") + 1]
        for call in calls_before
        if call[:2] == ["rest", "--method"]
        and "--url" in call
        and "/secrets/tierb-r1a2b3c-sql?" in call[call.index("--url") + 1]
        and call[call.index("--method") + 1] in {"get", "patch"}
    ]
    assert secret_version_methods == ["get", "patch", "get"] * len(state["stages"])
    secret_expiry_indices = [
        index
        for index, call in enumerate(calls_before)
        if call[:3] == ["rest", "--method", "patch"]
        and "/secrets/tierb-r1a2b3c-sql?" in call[call.index("--url") + 1]
    ]
    stack_apply_indices = [
        index for index, call in enumerate(calls_before) if call[:3] == ["stack", "group", "create"]
    ]
    assert len(secret_expiry_indices) == len(stack_apply_indices) == len(state["stages"])
    assert all(
        expiry < apply
        for expiry, apply in zip(secret_expiry_indices, stack_apply_indices, strict=True)
    )
    assert any(
        call[:2] == ["resource", "show"]
        and call[call.index("--resource-type") + 1] == "Microsoft.ExtendedLocation/customLocations"
        for call in calls_before
    )
    assert not any(call[:2] == ["customlocation", "show"] for call in calls_before)
    second = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stderr + second.stdout
    assert "Tier B site stack: cp-tierb-site-r1a2b3c" in second.stdout
    assert "Flux configurations: Compliant" in second.stdout
    calls_after = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    new_calls = calls_after[len(calls_before) :]
    assert not any(
        call[:3] == ["stack", "group", "create"]
        or call[:2] == ["rest", "--method"]
        or call[:2] == ["disk", "create"]
        or call[:3] == ["acr", "token", "create"]
        for call in new_calls
    )
    assert (
        len(
            [
                call
                for call in calls_after
                if call[:3] == ["rest", "--method", "put"]
                and "/secrets/tierb-r1a2b3c-sql?" in call[call.index("--url") + 1]
            ]
        )
        == 1
    )
    assert not list(Path(env["TMPDIR"]).iterdir())

    logs = first.stdout + first.stderr
    for log_name in ("AZ_LOG", "KUBECTL_LOG", "OPENSSL_LOG", "SSH_LOG"):
        logs += Path(env[log_name]).read_text()
    generated_values = json.loads(Path(env["SECRET_VALUES"]).read_text())
    generated_values += json.loads(Path(env["KUBE_VALUES"]).read_text())
    for value in generated_values:
        assert value not in logs
    for value in (
        "FAKE_SQL_SERVER_PRIVATE_KEY",
        "FAKE_SQL_SERVER_PFX",
        "FAKE_PFX_PASSWORD",
        "secret-output",
        *protected_values.values(),
    ):
        assert value not in logs
    assert "FAKE_REGISTRY_TOKEN_PASSWORD" not in logs
    assert "FAKE_SQL_IMAGE_SAS" not in logs
    assert "FAKE_OPERATOR_CA_PRIVATE_KEY" not in logs

    status = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-status.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert status.returncode == 0, status.stderr + status.stdout
    assert "Releases suspended" in status.stdout
    assert "false" in status.stdout
    for configuration in ("platform", "local-data", "model-serving"):
        assert configuration in status.stdout


def test_tier_b_site_up_fast_path_resets_test_namespace_variables(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path,
        site_state="Succeeded",
        configured=True,
        suspended=False,
        extra_namespace_variables={"tier-a-tests": {"SITE_TEST_RUN": "t123abc"}},
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["extra_namespace_variables"] == {}
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    create_index = next(
        i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    )
    flux_index = next(
        i for i, call in enumerate(calls) if call[:3] == ["k8s-configuration", "flux", "list"]
    )
    assert create_index < flux_index


def test_tier_b_site_up_missing_sql_image_stops_before_password_write(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="absent")
    env["SITE_SQL_IMAGE_AVAILABLE"] = "false"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode != 0
    assert "The pinned SQL marketplace image is unavailable" in result.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["key_vault_values"] == []
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(call[:3] == ["vm", "image", "show"] for call in calls)
    assert not any(
        call[:2] == ["rest", "--method"] and "secret" in " ".join(call) for call in calls
    )


def test_site_sql_secret_expiry_extension_preserves_version(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="Succeeded")
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; "
        "tier_b_site_extend_sql_secret_expiry "
        "'/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.KeyVault/"
        "vaults/platform' "
        f"'tierb-{RUN}-sql'"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["secret_version"] == "a" * 32
    assert len(state["secret_expiries"]) == 1
    assert state["secret_expiries"][0] > int(time.time())
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [
        call[call.index("--method") + 1] for call in calls if call[:2] == ["rest", "--method"]
    ] == [
        "get",
        "patch",
        "get",
    ]


@pytest.mark.parametrize(
    ("environment", "message"),
    [
        ("SITE_SECRET_VERSION_CHANGES", "version changed"),
        (
            "SITE_SECRET_READ_FAILURE_BEFORE",
            "Could not verify the SQL administrator secret version",
        ),
        ("SITE_SECRET_READ_FAILURE", "Could not verify the SQL administrator secret version"),
    ],
)
def test_site_sql_secret_expiry_extension_requires_unchanged_version_reads(
    tmp_path: Path, environment: str, message: str
) -> None:
    env = _full_site_environment(tmp_path, site_state="Succeeded")
    if environment == "SITE_SECRET_READ_FAILURE_BEFORE":
        env["SITE_SECRET_READ_FAILURE"] = environment.removeprefix(
            "SITE_SECRET_READ_FAILURE_"
        ).lower()
    else:
        env[environment] = "true" if environment == "SITE_SECRET_VERSION_CHANGES" else "after"
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; "
        "tier_b_site_extend_sql_secret_expiry "
        "'/subscriptions/sub/resourceGroups/rg-platform/providers/Microsoft.KeyVault/"
        "vaults/platform' "
        f"'tierb-{RUN}-sql'"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert message in result.stdout
    if environment == "SITE_SECRET_READ_FAILURE_BEFORE":
        calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
        assert not any(call[:3] == ["rest", "--method", "patch"] for call in calls)


@pytest.mark.parametrize("version_changes", [False, True])
def test_resumed_site_updates_expiry_before_stack_apply(
    tmp_path: Path, version_changes: bool
) -> None:
    env = _full_site_environment(tmp_path, site_state="Succeeded", configured=True, suspended=True)
    expiry_days = 3
    env["CP_TIER_B_SECRET_EXPIRY_DAYS"] = str(expiry_days)
    if version_changes:
        env["SITE_SECRET_VERSION_CHANGES"] = str(version_changes).lower()
    start = int(time.time())
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    patch_index = next(
        i for i, call in enumerate(calls) if call[:3] == ["rest", "--method", "patch"]
    )
    creates = [i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]]
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert (
        start + expiry_days * 86400
        <= state["secret_expiries"][0]
        <= int(time.time()) + expiry_days * 86400
    )
    if version_changes:
        assert result.returncode == 1
        assert "secret version changed" in result.stdout
        assert not creates
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert creates and patch_index < creates[0]


@pytest.mark.parametrize(
    ("stop", "expected_status"),
    [("stalled", 4), ("deadline", 75)],
)
def test_tier_b_site_up_fast_path_preserves_reset_wait_status(
    tmp_path: Path, stop: str, expected_status: int
) -> None:
    env = _full_site_environment(
        tmp_path,
        site_state="Succeeded",
        configured=True,
        suspended=False,
        extra_namespace_variables={"tier-a-tests": {"SITE_TEST_RUN": "t123abc"}},
    )
    env["SITE_RESET_FLUX_STATE"] = "NonCompliant"
    env["CP_WAIT_INTERVAL"] = "1"
    hook = tmp_path / "clock.sh"
    hook.write_text(
        "unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + ${1:-0})); }\n",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(hook)
    if stop == "stalled":
        env["CP_STALL_SECONDS"] = "1"
        command = ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"]
    else:
        import time

        env["CP_STALL_SECONDS"] = "1200"
        env["AZURE_SUBSCRIPTION_ID"] = "sub"
        env["CP_LOG_DIR"] = str(tmp_path / "command-log")
        env["CP_MAX_END_EPOCH"] = str(int(time.time()) + 20)
        command = [
            str(ROOT / "deploy.sh"),
            "--max-minutes",
            "1",
            "tier-b-site-up",
            RUN,
            "abcdef0-1",
        ]
    result = subprocess.run(
        command,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    if stop == "deadline":
        assert (
            f"RESULT command=tier-b-site-up status=incomplete exit=75 "
            f'resume="tier-b-site-up {RUN} abcdef0-1"' in result.stdout + result.stderr
        )


def test_tier_b_site_up_preserves_stall_status_for_flux_wait(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path,
        site_state="Succeeded",
        configured=True,
        suspended=False,
        extra_namespace_variables={"tier-a-tests": {"SITE_TEST_RUN": "t123abc"}},
    )
    env["SITE_RESET_FLUX_STATE"] = "Compliant"
    env["SITE_FLUX_STATE"] = "NonCompliant"
    env["CP_WAIT_INTERVAL"] = "1"
    env["CP_STALL_SECONDS"] = "1"
    hook = tmp_path / "clock.sh"
    hook.write_text(
        "unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + ${1:-0})); }\n",
        encoding="utf-8",
    )
    env["BASH_ENV"] = str(hook)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 4, result.stdout + result.stderr


def test_resumed_releases_only_wait_for_flux_compliance(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path,
        fail="flux",
        site_state="Succeeded",
        configured=True,
        suspended=False,
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "Flux configurations: Compliant" in result.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert len(state["stages"]) == 0
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(call[:3] == ["stack", "group", "create"] for call in calls)
    assert not any(
        call[:2] == ["rest", "--method"] and "/runCommands/" in call[call.index("--url") + 1]
        for call in calls
    )
    assert state["flux_calls"] >= 2
    assert not Path(env["KUBECTL_LOG"]).exists()
    assert not Path(env["OPENSSL_LOG"]).exists()
    assert not list(Path(env["TMPDIR"]).iterdir())


def test_resumed_stack_reapplies_after_transient_extension_conflict(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="Initializing", configured=True)
    env["SITE_RESUME_CONFLICT"] = "1"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Resuming after transient deployment failure (HCRP409)." in result.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert [
        (stage["configureCluster"], stage["releasesSuspended"]) for stage in state["stages"]
    ] == [
        (True, True),
        (True, False),
    ]


def test_resumed_stack_does_not_reapply_after_permanent_failure(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="Initializing", configured=True)
    env.update(SITE_RESUME_CONFLICT="1", SITE_RESUME_CODE="QuotaExceeded")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert result.stdout.count("Tier B site stack deployment did not succeed.") == 1
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert not state["stages"]
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert not any(call[:3] == ["stack", "group", "create"] for call in calls)


@pytest.mark.parametrize(
    ("release_matches", "suspended", "expected_suspension_stages", "expected_creates"),
    [
        (True, True, [False], 1),
        (True, False, [], 0),
        (False, True, [True, False], 2),
        (False, False, [True, False], 2),
    ],
)
def test_site_up_reuses_or_updates_site_for_requested_release(
    tmp_path: Path,
    release_matches: bool,
    suspended: bool,
    expected_suspension_stages: list[bool],
    expected_creates: int,
) -> None:
    env = _full_site_environment(
        tmp_path, site_state="Succeeded", configured=True, suspended=suspended
    )
    requested_release = dict(RELEASE_SUMMARY)
    if not release_matches:
        requested_release["version"] = "abcdef1-1"
        requested_release["platformArtefact"] = {
            **requested_release["platformArtefact"],
            "tag": "abcdef1-1",
        }
        requested_release["releaseArtefact"] = {
            **requested_release["releaseArtefact"],
            "tag": "abcdef1-1",
        }
    env["SITE_RELEASE_JSON"] = json.dumps(requested_release)
    env["SITE_RELEASE_MARKERS"] = _release_markers(requested_release)

    result = subprocess.run(
        [
            "bash",
            str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"),
            RUN,
            requested_release["version"],
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert [stage["releasesSuspended"] for stage in state["stages"]] == (expected_suspension_stages)
    assert all(stage["configureCluster"] for stage in state["stages"])
    assert all(stage["release"] == requested_release for stage in state["stages"])
    assert state["release"] == requested_release
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    creates = [call for call in calls if call[:3] == ["stack", "group", "create"]]
    assert len(creates) == expected_creates
    create_indices = [
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    ]
    assert any(
        call[:3] == ["stack", "group", "show"]
        and "--query" in call
        and call[call.index("--query") + 1] == "parameters.release.value"
        for call in calls
    )
    credential_indices = [
        index
        for index, call in enumerate(calls)
        if call[:4] == ["acr", "token", "credential", "generate"]
    ]
    if expected_creates:
        assert len(credential_indices) == 1
        platform_wait_start = credential_indices[0] if release_matches else create_indices[0]
        platform_wait_index = next(
            index
            for index, call in enumerate(calls)
            if index > platform_wait_start and call[:3] == ["k8s-configuration", "flux", "list"]
        )
        sql_configure_index = next(
            index
            for index, call in enumerate(calls)
            if call[:3] == ["rest", "--method", "put"]
            and "/runCommands/" in call[call.index("--url") + 1]
        )
        assert (
            credential_indices[0] < platform_wait_index < sql_configure_index < create_indices[-1]
        )
        assert result.stdout.index("| Operator secrets | Renewed |") < result.stdout.index(
            "| Platform Flux configuration | Compliant |"
        )
        assert result.stdout.index(
            "| Platform Flux configuration | Compliant |"
        ) < result.stdout.index("| SQL Server configuration | Succeeded |")
        assert result.stdout.index(
            "| SQL Server configuration | Succeeded |"
        ) < result.stdout.index("| Workload releases | Resumed |")
        if release_matches:
            assert "| Platform configuration | Updated |" not in result.stdout
            assert create_indices[0] > sql_configure_index
        else:
            assert "| Platform configuration | Updated |" in result.stdout
            assert result.stdout.index(
                "| Platform configuration | Updated |"
            ) < result.stdout.index("| Platform Flux configuration | Compliant |")
            assert create_indices[0] < platform_wait_index
    else:
        assert credential_indices == []


@pytest.mark.parametrize("release_read", ["unreadable", "empty"])
def test_unreadable_or_empty_deployed_release_is_updated(tmp_path: Path, release_read: str) -> None:
    env = _full_site_environment(tmp_path, site_state="Succeeded", configured=True)
    env["SITE_RELEASE_READ"] = release_read

    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert [stage["releasesSuspended"] for stage in state["stages"]] == [True, False]
    assert all(stage["release"] == RELEASE_SUMMARY for stage in state["stages"])
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 2


@pytest.mark.parametrize(
    ("policy_override", "expected_policy"),
    [(None, ""), ("", ""), ("1.21.0", "1.21.0")],
)
def test_tier_b_site_up_uses_empty_policy_default_or_explicit_override_and_flux_default(
    tmp_path: Path, policy_override: str | None, expected_policy: str
) -> None:
    env = _full_site_environment(tmp_path)
    if policy_override is None:
        env.pop("CP_POLICY_EXTENSION_VERSION")
    else:
        env["CP_POLICY_EXTENSION_VERSION"] = policy_override

    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr + result.stdout
    versions = [
        json.loads(line)
        for line in Path(env["SITE_EXTENSION_VERSION_CAPTURE"]).read_text().splitlines()
    ]
    assert versions
    bom = load_yaml(ROOT / "infra/bom.yaml")
    flux_default = next(
        entry["version"]
        for entry in bom["cluster"]
        if entry["name"] == "Azure Arc Flux extension (microsoft.flux)"
    )
    assert {(item["flux"], item["policy"]) for item in versions} == {
        (flux_default, expected_policy)
    }


def test_tier_b_site_up_removes_temporary_files_after_failure(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, fail="bicep")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Failed step: create Azure Local infrastructure" in result.stdout
    assert not list(Path(env["TMPDIR"]).iterdir())


@pytest.mark.parametrize(
    ("failure", "state_code"),
    [
        ("sql-run-command", "state=Failed code=7"),
        ("sql-timeout", "state=TimedOut code=0"),
    ],
)
def test_tier_b_site_up_cleans_sql_command_and_certificate_after_error_or_timeout(
    tmp_path: Path, failure: str, state_code: str
) -> None:
    env = _full_site_environment(tmp_path, fail=failure)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert state_code in result.stdout
    assert "secret-output" not in result.stdout
    site_state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert site_state["run_command_deleted"] is True
    kube_state = json.loads(Path(env["KUBE_STATE"]).read_text())
    assert kube_state.get("certificates", []) == []
    assert "local-data/sql-server-tls" not in kube_state["secrets"]
    assert not list(Path(env["TMPDIR"]).iterdir())


def test_failed_sql_configuration_retries_before_releases_resume(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, fail="sql-run-command")
    env["CP_WAIT_INTERVAL"] = "0"
    command = ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"]
    first = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert first.returncode != 0
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["suspended"] is True
    assert state["run_command_deleted"] is True

    env["SITE_FAIL"] = ""
    second = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stderr + second.stdout
    assert "SQL configuration run command: state=Succeeded code=0" in second.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["suspended"] is False
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    run_command_calls = [
        call
        for call in calls
        if call[:2] == ["rest", "--method"] and "/runCommands/" in call[call.index("--url") + 1]
    ]
    assert [call[call.index("--method") + 1] for call in run_command_calls] == [
        "put",
        "get",
        "delete",
        "put",
        "get",
        "delete",
    ]
    stack_updates = [
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    ]
    assert len(stack_updates) == 3
    second_run = next(
        index
        for index, call in enumerate(calls)
        if call[:3] == ["rest", "--method", "put"]
        and "/runCommands/" in call[call.index("--url") + 1]
        and index > stack_updates[1]
    )
    assert stack_updates[1] < second_run < stack_updates[2]
    assert state["stages"][-1]["releasesSuspended"] is False
    assert not list(Path(env["TMPDIR"]).iterdir())


def test_tier_b_site_stack_name_gets_the_site_layer_tag(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    print("None")
""",
    )
    parameters = tmp_path / "parameters.json"
    parameters.write_text("{}", encoding="utf-8")
    command = (
        "source scripts/azure-ops.d/lib.sh; "
        f"CP_RUN_ID={RUN}; export CP_RUN_ID; "
        "CP_NEW_GENERATION=abcdef; export CP_NEW_GENERATION; "
        "cp_stack_up cp-tierb-site-r1a2b3c rg-test template.bicep "
        f"{parameters} none"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    create = next(call for call in calls if call[:3] == ["stack", "group", "create"])
    assert create[create.index("--name") + 1] == "cp-tierb-site-r1a2b3c"
    tags = create[create.index("--tags") + 1 : create.index("--yes")]
    assert "layer=tier-b-site" in tags
    assert f"run={RUN}" in tags


def test_tier_b_site_versions_are_read_from_the_bom(tmp_path: Path) -> None:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "tier_b_site_bom_version 'aksarc Azure CLI extension'; "
        "tier_b_site_bom_version 'k8s-extension Azure CLI extension'; "
        "tier_b_site_bom_version 'connectedmachine Azure CLI extension'; "
        "tier_b_site_bom_version 'AKS on Azure Local Kubernetes'; "
        "tier_b_site_bom_version 'Azure Arc networking extension'; "
        "tier_b_site_bom_version 'WindowsAgent.SqlServer extension'"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "1.5.117",
        "1.9.5",
        "3.1.0",
        "1.33.5",
        "0.2.15",
        "1.1.3518.465",
    ]


def _kubernetes_versions(
    patches: dict[str, bool], *, upgrades: list[str] | None = None
) -> dict[str, object]:
    return {
        "id": "kubernetesVersions/default",
        "name": "default",
        "properties": {
            "provisioningState": "Succeeded",
            "values": [
                {
                    "version": "1.33",
                    "isPreview": False,
                    "patchVersions": {
                        version: {
                            "readiness": [
                                {
                                    "osSku": "Windows",
                                    "osType": "Windows",
                                    "ready": True,
                                    "errorMessage": "",
                                },
                                {
                                    "osSku": "CBLMariner",
                                    "osType": "Linux",
                                    "ready": ready,
                                    "errorMessage": "" if ready else "Image pending",
                                },
                            ],
                            "upgrades": upgrades or [],
                        }
                        for version, ready in patches.items()
                    },
                }
            ],
        },
    }


def _version_check_environment(tmp_path: Path, responses: list[object]) -> dict[str, str]:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

args = sys.argv[1:]
log = Path(os.environ["AZ_LOG"])
calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
with log.open("a") as output:
    output.write(json.dumps(args) + "\\n")
if args[:2] == ["aksarc", "get-versions"]:
    responses = json.loads(os.environ["KUBERNETES_RESPONSES"])
    count = sum(call[:2] == ["aksarc", "get-versions"] for call in calls)
    response = responses[min(count, len(responses) - 1)]
    Path(os.environ["AZ_SETTINGS"]).write_text(json.dumps({
        "telemetry": os.environ.get("AZURE_CORE_COLLECT_TELEMETRY"),
        "survey": os.environ.get("AZURE_CORE_SURVEY_MESSAGE"),
    }))
    if os.environ.get("KUBERNETES_PRIVACY_NOTICE"):
        print("Azure CLI extension privacy notice", file=sys.stderr)
    kind = "kubernetes"
elif args[:4] == ["k8s-extension", "extension-types", "list-versions-by-location", "--location"]:
    response = [{"version": "0.2.15"}]
    kind = "networking"
elif args[:4] == ["connectedmachine", "extension", "image", "list"]:
    response = [{"version": "1.1.3518.465"}]
    kind = "sql"
else:
    raise SystemExit(90)
errors = json.loads(os.environ.get("VERSION_ERRORS", "{}"))
if kind in errors:
    print(errors[kind], file=sys.stderr)
    raise SystemExit(1)
if os.environ.get("VERSION_WARNING"):
    print("WARNING: notice for " + kind, file=sys.stderr)
    print("second line", file=sys.stderr)
if os.environ.get("FAILED_VERSION_RESPONSE") == kind:
    raise SystemExit(1)
if os.environ.get("INVALID_VERSION_RESPONSE") == kind:
    print("not JSON")
elif kind == "kubernetes" and "KUBERNETES_RAW" in os.environ:
    print(os.environ["KUBERNETES_RAW"])
else:
    response = json.loads(os.environ.get("VERSION_LISTINGS", "{}")).get(kind, response)
    print(json.dumps(response))
""",
    )
    env["KUBERNETES_RESPONSES"] = json.dumps(responses)
    env["AZ_SETTINGS"] = str(tmp_path / "az-settings.json")
    return env


def _run_version_check(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; "
        "tier_b_site_check_versions westeurope "
        "/subscriptions/sub/customLocations/jumpstart"
    )
    return subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _cluster_extension_environment(
    tmp_path: Path, responses: list[dict[str, object]]
) -> dict[str, str]:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
log = Path(os.environ["AZ_LOG"])
calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
with log.open("a") as output:
    output.write(json.dumps(args) + "\\n")
responses = json.loads(os.environ["CLUSTER_RESPONSES"])
response = responses[min(len(calls), len(responses) - 1)]
if response.get("fail"):
    print("listing unavailable", file=sys.stderr)
    raise SystemExit(1)
print(json.dumps(response))
""",
    )
    env["CLUSTER_RESPONSES"] = json.dumps(responses)
    return env


def _run_cluster_extension_check(
    env: dict[str, str], function_call: str
) -> subprocess.CompletedProcess[str]:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; CP_RUN_ID=r1a2b3c; TIER_B_SITE_CLUSTER=aks-tb1a2b3c; "
        f"{function_call}"
    )
    return subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cluster_extension_check_accepts_newer_response_shape(tmp_path: Path) -> None:
    env = _cluster_extension_environment(
        tmp_path, [{"value": [{"properties": {"version": "0.2.15"}}]}]
    )
    result = _run_cluster_extension_check(
        env,
        "tier_b_site_require_cluster_extension_version microsoft.arcnetworking 0.2.15",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1
    assert "api-version=2024-11-01-preview" in calls[0][calls[0].index("--url") + 1]
    assert "releaseTrain=stable" in calls[0][calls[0].index("--url") + 1]


def test_cluster_extension_check_accepts_older_stable_train_shape(tmp_path: Path) -> None:
    env = _cluster_extension_environment(
        tmp_path,
        [
            {
                "versions": [
                    {"releaseTrain": "PREVIEW", "versions": ["0.2.15-preview.1"]},
                    {"releaseTrain": "StAbLe", "versions": ["0.2.15"]},
                ]
            }
        ],
    )
    result = _run_cluster_extension_check(
        env,
        "tier_b_site_require_cluster_extension_version microsoft.arcnetworking 0.2.15",
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("first_response", [{"fail": True}, {"value": []}])
def test_cluster_extension_check_falls_back_to_2023_api(
    tmp_path: Path, first_response: dict[str, object]
) -> None:
    env = _cluster_extension_environment(
        tmp_path,
        [
            first_response,
            {"versions": [{"releaseTrain": "stable", "versions": ["0.2.15"]}]},
        ],
    )
    result = _run_cluster_extension_check(
        env,
        "tier_b_site_require_cluster_extension_version microsoft.arcnetworking 0.2.15",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    versions = [call[call.index("--url") + 1] for call in calls]
    assert "api-version=2024-11-01-preview" in versions[0]
    assert "api-version=2023-05-01-preview" in versions[1]


@pytest.mark.parametrize(
    "responses",
    [
        [{"fail": True}, {"fail": True}],
        [{"value": []}, {"versions": []}],
    ],
)
def test_cluster_extension_listing_without_versions_defers_validation(
    tmp_path: Path, responses: list[dict[str, object]]
) -> None:
    env = _cluster_extension_environment(tmp_path, responses)
    result = _run_cluster_extension_check(
        env,
        "tier_b_site_require_cluster_extension_version microsoft.arcnetworking 0.2.15",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "The microsoft.arcnetworking versions offered for the cluster cannot be listed; "
        "the deployment validates version 0.2.15."
    ) in result.stdout.splitlines()
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 2
    assert all(
        "api-version=" in call[call.index("--url") + 1]
        and "releaseTrain=stable" in call[call.index("--url") + 1]
        for call in calls
    )


def test_cluster_extension_versions_drop_non_versions_and_keep_suffixes(
    tmp_path: Path,
) -> None:
    env = _cluster_extension_environment(
        tmp_path,
        [
            {
                "value": [
                    {"properties": {"version": "garbage"}},
                    {"properties": {"version": "0.2.15"}},
                    {"properties": {"version": "1.2.3-preview.1"}},
                    {"properties": {"version": "1.2.not-a-version"}},
                ]
            }
        ],
    )
    result = _run_cluster_extension_check(
        env, "tier_b_site_cluster_extension_versions microsoft.arcnetworking"
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["0.2.15", "1.2.3-preview.1"]


def test_missing_cluster_extension_pin_stops_before_stack_creation(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="Failed")
    env["CLUSTER_EXTENSION_RESPONSE"] = json.dumps(
        {
            "value": [
                {"properties": {"version": "0.2.14"}},
                {"properties": {"version": "0.2.13"}},
            ]
        }
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    expected = (
        "Pinned microsoft.arcnetworking version 0.2.15 is not offered for the cluster "
        "on the stable release train. Offered versions: 0.2.13, 0.2.14"
    )
    assert expected in result.stdout.splitlines()
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(
        call[:2] == ["rest", "--method"] and "/extensionTypes/" in call[call.index("--url") + 1]
        for call in calls
    )
    assert not any(call[:3] == ["stack", "group", "create"] for call in calls)


@pytest.mark.parametrize(("site_state", "expect_listing"), [("Failed", True), ("absent", False)])
def test_site_up_checks_cluster_extension_versions_only_when_resuming_a_connected_cluster(
    tmp_path: Path, site_state: str, expect_listing: bool
) -> None:
    env = _full_site_environment(tmp_path, fail="stack-create", site_state=site_state)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    listing_indexes = [
        index
        for index, call in enumerate(calls)
        if call[:2] == ["rest", "--method"] and "/extensionTypes/" in call[call.index("--url") + 1]
    ]
    create_indexes = [
        index for index, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]
    ]
    assert len(create_indexes) == 1
    before_create = [index for index in listing_indexes if index < create_indexes[0]]
    assert bool(before_create) is expect_listing
    if expect_listing:
        assert before_create[0] < create_indexes[0]


def test_pinned_extension_versions_use_documented_cli_commands(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    result = _run_version_check(env)
    assert result.returncode == 0, result.stderr + result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ]
    assert all(call[0] != "rest" for call in calls)
    assert calls[1][calls[1].index("--extension-type") + 1] == "microsoft.arcnetworking"
    assert calls[2][calls[2].index("--publisher") + 1] == "Microsoft.AzureData"


def test_missing_pinned_version_reports_available_values_without_writes(tmp_path: Path) -> None:
    env = _version_check_environment(
        tmp_path, [_kubernetes_versions({"1.33.4": True, "1.33.3": False})]
    )
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "1.33.4 (ready)" in result.stdout
    assert "1.33.3 (not-ready)" in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1
    assert all(call[0] not in {"rest", "stack", "disk"} for call in calls)


def test_version_read_warnings_do_not_affect_results(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_WARNING"] = "1"
    result = _run_version_check(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ]
    assert json.loads(Path(env["AZ_SETTINGS"]).read_text()) == {
        "telemetry": "no",
        "survey": "no",
    }


def test_kubernetes_version_response_suppresses_privacy_notice_and_parses_json(
    tmp_path: Path,
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["KUBERNETES_RAW"] = "Azure CLI extension privacy notice\n" + json.dumps(
        _kubernetes_versions({"1.33.5": True})
    )
    env["KUBERNETES_PRIVACY_NOTICE"] = "1"
    result = _run_version_check(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Azure CLI extension privacy notice" not in result.stdout + result.stderr
    assert "not plain JSON" not in result.stdout
    assert "1.33.5" not in result.stdout
    assert json.loads(Path(env["AZ_SETTINGS"]).read_text()) == {
        "telemetry": "no",
        "survey": "no",
    }


@pytest.mark.parametrize(
    "networking_error",
    ["InvalidResourceType", "InvalidApiVersionParameter"],
)
def test_unavailable_extension_listings_defer_validation(
    tmp_path: Path, networking_error: str
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_ERRORS"] = json.dumps(
        {
            "networking": f"ERROR: ({networking_error}) Listing is unavailable.",
            "sql": "ERROR: (NoRegisteredProviderFound) Listing is unavailable.",
        }
    )
    result = _run_version_check(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (
        "The microsoft.arcnetworking versions cannot be listed here; "
        "the site deployment validates version 0.2.15."
    ) in result.stdout.splitlines()
    assert (
        "The WindowsAgent.SqlServer versions cannot be listed here; "
        "the site deployment validates version 1.1.3518.465."
    ) in result.stdout.splitlines()
    assert "ERROR:" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ]


@pytest.mark.parametrize(
    "error",
    [
        "ERROR: (AuthorizationFailed) Access denied.",
        "ERROR: (AuthorizationFailed) Access denied.\nERROR: (InvalidResourceType) unavailable",
    ],
)
def test_other_extension_listing_errors_stop_before_sql(tmp_path: Path, error: str) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_ERRORS"] = json.dumps({"networking": error})
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "Azure CLI: ERROR: (AuthorizationFailed) Access denied." in result.stdout.splitlines()
    assert "Available microsoft.arcnetworking versions: none reported" in result.stdout.splitlines()
    assert "site deployment validates" not in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
    ]


@pytest.mark.parametrize(
    "error",
    [
        "request mentions InvalidResourceType but is not an unsupported listing",
        "ERROR: (InvalidResourceType) unsupported listing\n"
        "ERROR: (AuthorizationFailed) private response",
        'ERROR: (InvalidResourceType) unsupported listing {"code":"AuthorizationFailed"}',
    ],
)
def test_competing_or_unanchored_extension_errors_are_not_quieted(
    tmp_path: Path, error: str
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_ERRORS"] = json.dumps({"networking": error})
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "site deployment validates" not in result.stdout
    assert "Available microsoft.arcnetworking versions: none reported" in result.stdout


def test_extension_listing_resource_not_found_remains_a_failure(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_ERRORS"] = json.dumps(
        {"networking": "ERROR: (ResourceNotFound) listing is unavailable"}
    )
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "Azure CLI: ERROR: (ResourceNotFound) listing is unavailable" in result.stdout
    assert "site deployment validates" not in result.stdout


@pytest.mark.parametrize(
    ("kind", "component", "expected", "count"),
    [
        ("networking", "microsoft.arcnetworking", "0.2.15", 2),
        ("sql", "WindowsAgent.SqlServer", "1.1.3518.465", 3),
    ],
)
def test_extension_listing_without_pinned_version_stops(
    tmp_path: Path, kind: str, component: str, expected: str, count: int
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_LISTINGS"] = json.dumps({kind: [{"version": "9.8.7"}]})
    result = _run_version_check(env)
    assert result.returncode != 0
    assert f"Pinned {component} version {expected} is unavailable. Available versions:" in (
        result.stdout.splitlines()
    )
    assert "9.8.7" in result.stdout.splitlines()
    assert "site deployment validates" not in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ][:count]


@pytest.mark.parametrize(
    ("kind", "description", "count"),
    [
        ("kubernetes", "the Kubernetes versions offered by the custom location", 1),
        ("networking", "the published Azure Arc networking extension versions", 2),
        ("sql", "the published WindowsAgent.SqlServer extension versions", 3),
    ],
)
def test_invalid_version_json_reports_first_stdout_line_without_writes(
    tmp_path: Path, kind: str, description: str, count: int
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_WARNING"] = "1"
    env["INVALID_VERSION_RESPONSE"] = kind
    result = _run_version_check(env)
    assert result.returncode != 0
    expected_error = (
        f"The response for {description} is not plain JSON."
        if kind == "kubernetes"
        else f"The response for {description} is not JSON; its first line starts with: not JSON"
    )
    assert expected_error in result.stdout.splitlines()
    assert "WARNING" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == count
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ][:count]


@pytest.mark.parametrize(
    ("kind", "description", "count"),
    [
        ("kubernetes", "the Kubernetes versions offered by the custom location", 1),
        ("networking", "the published Azure Arc networking extension versions", 2),
        ("sql", "the published WindowsAgent.SqlServer extension versions", 3),
    ],
)
def test_failed_version_read_reports_first_stderr_line_without_writes(
    tmp_path: Path, kind: str, description: str, count: int
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["VERSION_WARNING"] = "1"
    env["FAILED_VERSION_RESPONSE"] = kind
    result = _run_version_check(env)
    assert result.returncode != 0
    assert f"Could not read {description}." in result.stdout.splitlines()
    assert f"Azure CLI: WARNING: notice for {kind}" in result.stdout.splitlines()
    assert "second line" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [
        ["aksarc", "get-versions"],
        ["k8s-extension", "extension-types"],
        ["connectedmachine", "extension"],
    ][:count]


def _failure_report_environment(
    tmp_path: Path,
    *,
    stack_state: str = "Failed",
    connection: str = "Connected",
    stack_error: dict[str, object] | None = None,
) -> dict[str, str]:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default
if args[:3] == ["stack", "group", "show"]:
    query = option("--query")
    if query == "provisioningState":
        print(os.environ["REPORT_STACK_STATE"])
    elif query == "parameters.releasesSuspended.value":
        print("true")
    elif query == "deploymentId":
        print("/subscriptions/sub/resourceGroups/rg-test/providers/"
              "Microsoft.Resources/deployments/site-deployment")
    elif query.startswith("{error:"):
        print(os.environ["REPORT_STACK_ERROR"])
    else:
        print("None")
elif args[:2] == ["connectedk8s", "show"]:
    print(os.environ["REPORT_CONNECTION"])
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print("[]")
elif args[:2] == ["aksarc", "show"]:
    if os.environ.get("REPORT_CLUSTER_FAIL") == "true":
        raise SystemExit(1)
    print(os.environ["REPORT_CLUSTER"])
elif args[:3] == ["aksarc", "nodepool", "list"]:
    print(os.environ["REPORT_NODE_POOLS"])
elif args[:2] == ["resource", "show"] or args[:2] == ["connectedmachine", "show"]:
    print("Succeeded")
elif args[:4] == ["deployment", "operation", "group", "list"]:
    print(os.environ.get("REPORT_DEPLOYMENT_OPERATIONS", "[]"))
elif args[:2] == ["rest", "--method"]:
    print(json.dumps({"value": [{"properties": {"version": "0.2.15"}}]}))
else:
    raise SystemExit(90)
""",
    )
    env["REPORT_STACK_STATE"] = stack_state
    env["REPORT_CONNECTION"] = connection
    env["REPORT_STACK_ERROR"] = json.dumps(stack_error or {})
    env["REPORT_CLUSTER"] = json.dumps({"properties": {"provisioningState": "Succeeded"}})
    env["REPORT_NODE_POOLS"] = "[]"
    return env


def _run_failure_report(
    env: dict[str, str], function_call: str = "tier_b_site_report_failure"
) -> subprocess.CompletedProcess[str]:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "CP_RUN_ID=r1a2b3c; RG_SITE=rg-test; TIER_B_SITE_STACK=cp-tierb-site-r1a2b3c; "
        "TIER_B_SITE_SQL_VM_ID=/subscriptions/sub/machines/sql; "
        "TIER_B_SITE_SQL_VM_NAME=sql-r1a2b3c; "
        f"{function_call}"
    )
    return subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_failed_stack_report_sanitises_deduplicates_and_bounds_tables(
    tmp_path: Path,
) -> None:
    errors = {
        "error": {
            "code": "ZRoot",
            "message": "root",
            "details": [
                {
                    "code": f"A{index:02}",
                    "message": (
                        "x" * 1300
                        if index == 0
                        else "tab\tnewline\npipe|tick`"
                        if index == 1
                        else f"message {index}"
                    ),
                }
                for index in range(14)
            ],
        },
        "failedResources": [
            {
                "id": f"/subscriptions/sub/providers/Microsoft.Example/widgets/r{index:02}",
                "error": {
                    "code": f"R{index:02}",
                    "message": (
                        "y" * 1300
                        if index == 0
                        else "tab\tnewline\npipe|tick`"
                        if index == 1
                        else f"resource {index}"
                    ),
                },
            }
            for index in range(14)
        ],
    }
    errors["error"]["details"].append(errors["error"]["details"][0])
    errors["failedResources"].append(errors["failedResources"][0])
    env = _failure_report_environment(tmp_path, stack_error=errors)
    result = _run_failure_report(
        env,
        "tier_b_site_report_stack_error cp-tierb-site-r1a2b3c",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    stack_section, resource_section = result.stdout.split("| Failed resource |", 1)
    stack_section = stack_section.split("| Stack error code |", 1)[1]
    stack_rows = [
        line for line in stack_section.splitlines() if line.startswith("| ") and "---" not in line
    ]
    resource_rows = [
        line
        for line in resource_section.splitlines()
        if line.startswith("| ") and "---" not in line
    ]
    assert len(stack_rows) == len(resource_rows) == 12
    assert all(len(line.strip().split("|")) == 3 for line in stack_rows)
    assert all(len(line.strip().split("|")) == 4 for line in resource_rows)
    assert "| A00 |" in stack_rows[0]
    assert sum("| A00 |" in line for line in stack_rows) == 1
    assert "root" not in result.stdout
    assert "message 2" not in result.stdout
    assert "resource 2" not in result.stdout
    assert "| R00 |" in result.stdout
    assert sum("| widgets/r00 | R00 |" in line for line in resource_rows) == 1
    assert "Message" not in result.stdout
    assert "tab" not in result.stdout
    assert "newline" not in result.stdout
    failure_result = _run_failure_report(env)
    assert failure_result.returncode == 0, failure_result.stdout + failure_result.stderr
    assert "| Stack error code |" in failure_result.stdout
    assert "| Failed resource | Code |" in failure_result.stdout
    assert failure_result.stdout.count("| A00 |") == 1
    assert failure_result.stdout.count("| widgets/r00 | R00 |") == 1


@pytest.mark.parametrize("connection", ["Connected", "Disconnected"])
def test_failure_report_lists_cluster_extension_versions_only_when_connected(
    tmp_path: Path, connection: str
) -> None:
    env = _failure_report_environment(tmp_path, connection=connection)
    result = _run_failure_report(env)
    assert result.returncode == 0, result.stdout + result.stderr
    offered = "Azure Arc networking extension versions offered for the cluster: 0.2.15"
    assert (offered in result.stdout) is (connection == "Connected")
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    listing_calls = [
        call
        for call in calls
        if call[:2] == ["rest", "--method"] and "/extensionTypes/" in call[call.index("--url") + 1]
    ]
    assert bool(listing_calls) is (connection == "Connected")


def test_failure_report_normalises_aksarc_responses_with_privacy_notice(tmp_path: Path) -> None:
    env = _failure_report_environment(tmp_path, connection="Disconnected")
    notice = "Azure CLI extension privacy notice"
    env["REPORT_CLUSTER"] = (
        notice + "\n" + json.dumps({"properties": {"provisioningState": "Succeeded"}})
    )
    env["REPORT_NODE_POOLS"] = (
        notice
        + "\n"
        + json.dumps(
            [
                {"name": "system", "properties": {"provisioningState": "Succeeded"}},
                {"name": "workload", "provisioningState": "Updating"},
            ]
        )
    )
    result = _run_failure_report(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Cluster | Succeeded |" in result.stdout
    assert "| system | Succeeded |" in result.stdout
    assert "| workload | Updating |" in result.stdout
    assert notice not in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    for prefix in (["aksarc", "show"], ["aksarc", "nodepool", "list"]):
        call = next(call for call in calls if call[: len(prefix)] == prefix)
        assert call[call.index("-o") + 1] == "json"
        assert "--query" not in call


@pytest.mark.parametrize("cluster_response", ["not JSON", "{}", "command failure"])
def test_failure_report_marks_unreadable_cluster_unavailable(
    tmp_path: Path, cluster_response: str
) -> None:
    env = _failure_report_environment(tmp_path, connection="Disconnected")
    env["REPORT_CLUSTER"] = cluster_response
    if cluster_response == "command failure":
        env["REPORT_CLUSTER_FAIL"] = "true"
    result = _run_failure_report(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Cluster | unavailable |" in result.stdout


def test_successful_stack_failure_report_omits_error_tables(tmp_path: Path) -> None:
    env = _failure_report_environment(
        tmp_path,
        stack_state="Succeeded",
        connection="Disconnected",
        stack_error={
            "error": {"code": "Unexpected", "message": "not a failed stack"},
            "failedResources": [{"error": {"code": "Unexpected", "message": "not failed"}}],
        },
    )
    result = _run_failure_report(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Stack error code" not in result.stdout
    assert "Failed resource" not in result.stdout


def _sql_run_command_environment(tmp_path: Path, *, fail_start: bool = False) -> dict[str, str]:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
url = args[args.index("--url") + 1]
method = args[args.index("--method") + 1]
if os.environ.get("RETRY_TRACE"):
    with Path(os.environ["RETRY_TRACE"]).open("a") as trace:
        trace.write(method + ":" + os.environ.get("CP_AZ_RETRY_NOT_FOUND", "false") + "\\n")
if method == "put" and os.environ.get("RUN_COMMAND_START_FAIL") == "1":
    print('{"error":{"code":"InvalidRunCommand",'
          '"message":"FAKE_PROTECTED_SQL_PASSWORD"}}', file=sys.stderr)
    raise SystemExit(1)
if method == "get" and "$expand=instanceView" in url:
    raise SystemExit(1)
if method == "get":
    counter = Path(os.environ["RUN_COMMAND_READ_COUNT"])
    count = int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(count + 1))
    states = json.loads(os.environ.get("RUN_COMMAND_READ_STATES", '["Succeeded"]'))
    state = states[min(count, len(states) - 1)]
    if state == "error":
        print('{"error":{"code":"ResourceNotFound",'
              '"message":"FAKE_PROTECTED_SQL_PASSWORD"}}', file=sys.stderr)
        raise SystemExit(1)
    print(json.dumps({"properties": {
        "provisioningState": "Succeeded",
        "instanceView": {
            "executionState": state,
            "exitCode": 0,
            "output": os.environ.get(
                "RUN_COMMAND_OUTPUT", "sql-config login: changed\\nnot-allowlisted output"
            )
        }
    }}))
""",
    )
    env["RUN_COMMAND_START_FAIL"] = "1" if fail_start else "0"
    env["RUN_COMMAND_READ_COUNT"] = str(tmp_path / "read-count")
    env["CP_WAIT_INTERVAL"] = "1"
    return env


def _run_sql_command(
    env: dict[str, str], work: Path, *, retry: bool = False
) -> subprocess.CompletedProcess[str]:
    # Unsetting SECONDS makes it an ordinary variable, advanced only by the fake sleep.
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        + ("export CP_AZ_RETRY=true; cp_enable_az_retries; " if retry else "")
        + 'if [ "${TEST_COMMAND_CLOCK:-0}" = 1 ]; then '
        "unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + $1)); }; fi; "
        "CP_RUN_ID=r1a2b3c; RG_SITE=rg-test; TIER_B_SITE_SUBSCRIPTION_ID=sub; "
        "TIER_B_SITE_SQL_VM_NAME=sqlvm; CP_DEADLINE=$((SECONDS + ${TEST_COMMAND_SECONDS:-120})); "
        f"tier_b_site_run_sql_command westeurope sqlvm {work / 'configure.ps1'} "
        f"{work} 10.10.0.0/24 10.244.0.0/16"
    )
    return subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def _sql_run_command_workdir(tmp_path: Path) -> Path:
    work = tmp_path / "sql-command"
    work.mkdir()
    for name, value in {
        "configure.ps1": "Write-Output 'SQL configuration'",
        "sql-admin-password": "FAKE_PROTECTED_SQL_PASSWORD",
        "sql-server.pfx.base64": "FAKE_PFX",
        "sql-server-pfx-password": "FAKE_PFX_PASSWORD",
        "sql-server-ca.base64": "FAKE_CA",
    }.items():
        (work / name).write_text(value, encoding="utf-8")
    return work


def test_sql_run_command_falls_back_without_instance_view_expand(tmp_path: Path) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    result = _run_sql_command(env, work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SQL configuration run command: state=Succeeded code=0" in result.stdout
    assert "sql-config login: changed" in result.stdout
    assert "not-allowlisted output" not in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    gets = [
        call
        for call in calls
        if call[:2] == ["rest", "--method"] and call[call.index("--method") + 1] == "get"
    ]
    assert len(gets) == 2
    assert "$expand=instanceView" in gets[0][gets[0].index("--url") + 1]
    assert "$expand=instanceView" not in gets[1][gets[1].index("--url") + 1]


def test_sql_run_command_retries_not_found_only_on_reads(tmp_path: Path) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    trace = tmp_path / "retry-trace"
    env["RETRY_TRACE"] = str(trace)
    result = _run_sql_command(env, work)
    assert result.returncode == 0, result.stderr + result.stdout
    assert trace.read_text().splitlines() == [
        "put:false",
        "get:true",
        "get:true",
        "delete:false",
    ]


def test_wrapped_sql_run_command_retries_expected_not_found(tmp_path: Path) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    env["RETRY_TRACE"] = str(tmp_path / "retry-trace")
    env["RUN_COMMAND_READ_STATES"] = json.dumps(["error", "Succeeded"])
    (tmp_path / "sitecustomize.py").write_text(
        "import sys, time\nif sys.argv[0] == '-c': time.sleep = lambda seconds: None\n",
        encoding="utf-8",
    )
    env["PYTHONPATH"] = str(tmp_path)
    result = _run_sql_command(env, work, retry=True)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "ERROR:" not in result.stdout + result.stderr
    assert Path(env["RETRY_TRACE"]).read_text().splitlines() == [
        "put:false",
        "get:true",
        "get:true",
        "get:true",
        "delete:false",
    ]


def test_sql_run_command_start_failure_reports_only_error_code(tmp_path: Path) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path, fail_start=True)
    result = _run_sql_command(env, work)
    assert result.returncode != 0
    assert "Run command error code: InvalidRunCommand" in result.stdout.splitlines()
    assert "FAKE_PROTECTED_SQL_PASSWORD" not in result.stdout + result.stderr
    assert "message" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert (
        sum(
            call[:2] == ["rest", "--method"] and call[call.index("--method") + 1] == "get"
            for call in calls
        )
        == 0
    )


def _assert_sql_run_command_removed(env: dict[str, str], work: Path) -> None:
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    methods = [call[call.index("--method") + 1] for call in calls]
    assert methods[0] == "put"
    assert methods[-1] == "delete"
    assert methods.count("delete") == 1
    assert calls[0][calls[0].index("--url") + 1] == calls[-1][calls[-1].index("--url") + 1]
    assert not (work / "run-command.json").exists()
    assert not (work / "run-command-response.json").exists()
    assert not (work / "run-command-error.log").exists()


@pytest.mark.parametrize(
    ("states", "read_window"),
    [
        (["error", "error", "Succeeded"], "10"),
        (["error", "Running", "error", "Succeeded"], "2"),
    ],
    ids=["transient-errors", "successful-read-resets-window"],
)
def test_sql_run_command_recovers_from_failed_status_reads(
    tmp_path: Path, states: list[str], read_window: str
) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    env["RUN_COMMAND_READ_STATES"] = json.dumps(states)
    env["TIER_B_SITE_RUN_COMMAND_READ_SECONDS"] = read_window
    env["TEST_COMMAND_CLOCK"] = "1"
    result = _run_sql_command(env, work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        "sql-config login: changed",
        "SQL configuration run command: state=Succeeded code=0",
    ]
    assert result.stderr == ""
    assert int(Path(env["RUN_COMMAND_READ_COUNT"]).read_text()) == len(states)
    _assert_sql_run_command_removed(env, work)


@pytest.mark.parametrize(
    ("read_window", "budget"),
    [("2", "120"), ("120", "3")],
    ids=["read-window-expires", "command-budget-expires"],
)
def test_sql_run_command_stops_failed_reads_and_prints_only_error_code(
    tmp_path: Path, read_window: str, budget: str
) -> None:
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    env["RUN_COMMAND_READ_STATES"] = '["error"]'
    env["TIER_B_SITE_RUN_COMMAND_READ_SECONDS"] = read_window
    env["TEST_COMMAND_SECONDS"] = budget
    env["TEST_COMMAND_CLOCK"] = "1"
    result = _run_sql_command(env, work)
    assert result.returncode != 0
    assert result.stdout.splitlines() == [
        "Run command status is not available yet.",
        "SQL configuration run command: state=unavailable code=unknown",
        "SQL VM configuration did not succeed.",
    ]
    assert result.stderr == ""
    assert "FAKE_PROTECTED_SQL_PASSWORD" not in result.stdout + result.stderr
    assert "message" not in result.stdout + result.stderr
    assert int(Path(env["RUN_COMMAND_READ_COUNT"]).read_text()) == 3
    _assert_sql_run_command_removed(env, work)


def test_sql_run_command_prints_only_allowlisted_results_and_failure_details(
    tmp_path: Path,
) -> None:
    accepted = [
        "sql-config login: changed",
        "sql-config network: unchanged",
        "sql-config firewall: failed 1",
        "sql-config certificate: failed 2147024809 line 234 "
        "System.ArgumentException Set-ItemProperty",
        "sql-config check: passed",
        "sql-config instance: failed 1 line 0 Namespace.Outer+Inner command_name.ps1",
        f"sql-config login: failed 1 line 1 {'T' * 120} {'C' * 80}",
    ]
    rejected = [
        "not-allowlisted output FAKE_PROTECTED_SQL_PASSWORD",
        "sql-config unknown: failed 1",
        "sql-config login: failed -1",
        "sql-config login: failed 1 FAKE_PROTECTED_SQL_PASSWORD",
        "sql-config login: failed 1 line 2 System.Argument Exception Set-ItemProperty",
        "sql-config login: failed 1 line 2 System.ArgumentException Set ItemProperty",
        "sql-config login: failed 1 line 2 System.ArgumentException Set-ItemProperty extra",
        "sql-config login: failed 1 line 2 System.ArgumentException Set-ItemProperty: message",
        "sql-config login: failed 1 line -2 System.ArgumentException Set-ItemProperty",
        "sql-config login: failed 1 line 2 System.Bad-Type Set-ItemProperty",
        "sql-config login: failed 1 line 2 System.Bad[Type] Set-ItemProperty",
        "sql-config login: failed 1 line 2 System.ArgumentException path/command",
        "sql-config login: failed 1 line 2 System.ArgumentException $command",
        "sql-config login: failed 1 line 2 System.ArgumentException Méthod",
        f"sql-config login: failed 1 line 2 {'T' * 121} command",
        f"sql-config login: failed 1 line 2 System.ArgumentException {'C' * 81}",
        "sql-config check: passed line 2 System.ArgumentException command",
        " sql-config login: changed",
        "sql-config login: changed ",
    ]
    work = _sql_run_command_workdir(tmp_path)
    env = _sql_run_command_environment(tmp_path)
    env["RUN_COMMAND_OUTPUT"] = "\r\n".join([*accepted, *rejected])
    result = _run_sql_command(env, work)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines() == [
        *accepted,
        "SQL configuration run command: state=Succeeded code=0",
    ]
    assert result.stderr == ""
    _assert_sql_run_command_removed(env, work)


@pytest.mark.parametrize("credential", ["", "None"])
def test_empty_registry_credentials_are_refused_and_use_documented_query(
    tmp_path: Path, credential: str
) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
sys.stdout.write(os.environ["CREDENTIAL_RESPONSE"])
""",
    )
    env["CREDENTIAL_RESPONSE"] = credential
    work = tmp_path / "credential-work"
    work.mkdir()
    command = (
        "source scripts/azure-ops.d/tier-b-site-up.sh >/dev/null 2>&1 || true; "
        "set +e +u; "
        f"TIER_B_SITE_TEMP_DIR={work}; RG_PLATFORM=rg-platform; "
        "TIER_B_SITE_REGISTRY_LOGIN_SERVER=registry.azurecr.io; "
        "TIER_B_SITE_TOKEN=tierb-token; tier_b_site_credentials"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "The registry pull credential is empty." in result.stdout.splitlines()
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1
    assert "--password1" in calls[0]
    assert calls[0][calls[0].index("--query") + 1] == ("passwords[?name=='password1'].value | [0]")


def test_site_password_helper_writes_a_short_lived_run_secret() -> None:
    command = (
        "source scripts/azure-ops.d/tier-b-site-up.sh >/dev/null 2>&1 || true; "
        "set +e +u; "
        'tier_b_write_admin_secret() { printf \'%s\\n\' "$1" "$2"; }; '
        "CP_RUN_ID=r1a2b3c; tier_b_site_write_password"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    values = result.stdout.splitlines()
    assert values[0] == "tierb-r1a2b3c-sql"
    expiry = values[1]
    assert expiry.isdigit()
    assert abs(int(expiry) - (int(time.time()) + 2 * 24 * 60 * 60)) <= 5


def _secret_staging_environment(
    tmp_path: Path, *, can_i_answers: list[str], fail_namespace_create: bool = False
) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
log = Path(os.environ["KUBECTL_LOG"])
calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
with log.open("a") as output:
    output.write(json.dumps(args) + "\\n")
if args[:2] == ["auth", "can-i"]:
    count = sum(call[:2] == ["auth", "can-i"] for call in calls)
    answers = json.loads(os.environ["CAN_I_ANSWERS"])
    print(answers[min(count, len(answers) - 1)])
elif args[:1] == ["get"] and args[1:2] == ["secret"] and "operator-ca" in args:
    print("secret/operator-ca")
elif args[:1] == ["get"] and args[1:2] == ["namespace"]:
    print("")
elif args[:1] == ["create"] and args[1:2] == ["namespace"]:
    if os.environ.get("FAIL_NAMESPACE_CREATE") == "1":
        print("namespace creation failed", file=sys.stderr)
        raise SystemExit(1)
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "CAN_I_ANSWERS": json.dumps(can_i_answers),
        "FAIL_NAMESPACE_CREATE": "1" if fail_namespace_create else "0",
        "SITE_TEMP_DIR": str(tmp_path / "stage-work"),
    }


def _run_secret_staging(
    env: dict[str, str], *, wait_seconds: int = 2, fail_in_shared_script: bool = False
) -> subprocess.CompletedProcess[str]:
    Path(env["SITE_TEMP_DIR"]).mkdir()
    command = (
        "source scripts/azure-ops.d/tier-b-site-up.sh >/dev/null 2>&1 || true; "
        "set +e +u; "
        "tier_b_site_connect_cluster() { :; }; "
        "tier_b_site_credentials() { "
        'printf "FAKE_PROTECTED_STAGING_VALUE" >"$TIER_B_SITE_TEMP_DIR/registry-password"; }; '
        f"TIER_B_SITE_TEMP_DIR={env['SITE_TEMP_DIR']}; "
        f"CP_CLUSTER_ACCESS_WAIT_SECONDS={wait_seconds}; CP_WAIT_INTERVAL=1; "
        "RG_PLATFORM=rg-platform; TIER_B_SITE_REGISTRY_LOGIN_SERVER=registry.azurecr.io; "
        "TIER_B_SITE_TOKEN=tierb-token; "
    )
    if not fail_in_shared_script:
        command += "tier_b_site_run_secret_staging() { echo staging-reached; }; "
    command += "tier_b_site_stage_secrets"
    return subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_secret_staging_waits_for_cluster_administrator_access(tmp_path: Path) -> None:
    env = _secret_staging_environment(tmp_path, can_i_answers=["no", "yes", "yes"])
    result = _run_secret_staging(env, wait_seconds=3)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "staging-reached" in result.stdout
    calls = [json.loads(line) for line in Path(env["KUBECTL_LOG"]).read_text().splitlines()]
    access_checks = [call for call in calls if call[:2] == ["auth", "can-i"]]
    assert len(access_checks) == 3
    assert access_checks[0] == ["auth", "can-i", "create", "namespaces"]
    assert access_checks[-1] == [
        "auth",
        "can-i",
        "create",
        "secrets",
        "--all-namespaces",
    ]


def test_secret_staging_reports_missing_cluster_administrator_access(
    tmp_path: Path,
) -> None:
    env = _secret_staging_environment(tmp_path, can_i_answers=["no"])
    result = _run_secret_staging(env, wait_seconds=1)
    assert result.returncode != 0
    assert (
        "The deployment identity has no administrator access to the cluster yet."
        in result.stdout.splitlines()
    )


def test_shared_secret_staging_failure_reports_location_without_values(
    tmp_path: Path,
) -> None:
    env = _secret_staging_environment(
        tmp_path, can_i_answers=["yes", "yes"], fail_namespace_create=True
    )
    result = _run_secret_staging(env, fail_in_shared_script=True)
    assert result.returncode != 0
    assert "Secret staging stopped in infra/sites/cloud/first-boot/site-secrets.sh:" in (
        result.stdout
    )
    assert re.search(r"line \d+ in main", result.stdout)
    kubectl_log = Path(env["KUBECTL_LOG"]).read_text()
    assert "FAKE_PROTECTED_STAGING_VALUE" not in result.stdout + result.stderr + kubectl_log


@pytest.mark.parametrize(
    ("raw", "failed", "status", "json_value", "text_value"),
    [
        ('{"version":"1.33.5"}', False, 0, '{"version": "1.33.5"}', ""),
        ("not JSON", False, 2, "", "not JSON"),
        ("ignored", True, 1, "", ""),
    ],
)
def test_json_read_returns_status_and_response_variables(
    tmp_path: Path, raw: str, failed: bool, status: int, json_value: str, text_value: str
) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["KUBERNETES_RAW"] = raw
    if failed:
        env["FAILED_VERSION_RESPONSE"] = "kubernetes"
        env["VERSION_WARNING"] = "1"
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; "
            "TIER_B_SITE_JSON=old; TIER_B_SITE_TEXT=old; "
            "tier_b_site_json_read test az aksarc get-versions; status=$?; "
            'printf "STATUS:%s\\nJSON:%s\\nTEXT:%s\\n" "$status" '
            '"$TIER_B_SITE_JSON" "$TIER_B_SITE_TEXT"',
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert f"STATUS:{status}\nJSON:{json_value}\nTEXT:{text_value}\n" in result.stdout


def test_notice_before_json_is_normalised(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["KUBERNETES_RAW"] = "NOTICE: versions follow\n" + json.dumps(
        _kubernetes_versions({"1.33.5": True})
    )
    result = _run_version_check(env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "NOTICE: versions follow" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 3


def test_python_literal_is_not_accepted_as_kubernetes_json(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    response = _kubernetes_versions({"1.33.5": True})
    literal = (
        repr([response]).replace("patchVersions", "patch_versions").replace("osType", "os_type")
    )
    assert "True" in literal
    env["KUBERNETES_RAW"] = literal
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; RG_SITE=rg-test; "
            "tier_b_site_read_kubernetes_versions location",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "VERSIONS:" not in result.stdout
    assert "is not plain JSON" in result.stdout


def test_plain_version_lines_are_not_accepted_as_kubernetes_json(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": True})])
    env["KUBERNETES_RAW"] = "1.33.4\n1.33.5"
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "not plain JSON" in result.stdout
    assert "1.33.4" not in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1


def test_first_line_sanitises_and_truncates() -> None:
    text = " \nAZaz09 ._:,;=(){}[]/-!@#$%+" + "x" * 100 + "\nignored"
    result = subprocess.run(
        ["bash", "-c", "source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_first_line"],
        cwd=ROOT,
        input=text,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    expected = "AZaz09 ._:,;=(){}[]/-??????" + "x" * 100
    assert result.stdout == expected[:80] + "\n"


def test_upgrade_version_is_not_offered(tmp_path: Path) -> None:
    env = _version_check_environment(
        tmp_path, [_kubernetes_versions({"1.33.4": True}, upgrades=["1.33.5"])]
    )
    result = _run_version_check(env)
    assert result.returncode != 0
    assert "Pinned Kubernetes version 1.33.5 is unavailable." in result.stdout
    assert "1.33.4 (ready)" in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert [call[:2] for call in calls] == [["aksarc", "get-versions"]]


def test_legacy_version_list_falls_back_to_unknown_readiness(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [[{"kubernetesVersion": "1.33.5"}]])
    result = _run_version_check(env)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 3


@pytest.mark.parametrize("eventually_ready", [True, False])
def test_kubernetes_image_waits_for_linux_readiness(tmp_path: Path, eventually_ready: bool) -> None:
    responses = [_kubernetes_versions({"1.33.5": False})]
    if eventually_ready:
        responses.extend(
            [_kubernetes_versions({"1.33.5": False}), _kubernetes_versions({"1.33.5": True})]
        )
    env = _version_check_environment(tmp_path, responses)
    env["CP_WAIT_INTERVAL"] = "1"
    env["CP_KUBERNETES_IMAGE_STALL_SECONDS"] = "2"
    env["BASH_ENV"] = str(_wait_clock_hook(tmp_path))
    result = _run_version_check(env)
    assert "Pinned Kubernetes version 1.33.5 is offered, but its Linux image is not ready." in (
        result.stdout
    )
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    kubernetes_calls = [call for call in calls if call[:2] == ["aksarc", "get-versions"]]
    assert len(kubernetes_calls) >= 3
    if eventually_ready:
        assert result.returncode == 0, result.stdout + result.stderr
        assert [call[:2] for call in calls[-2:]] == [
            ["k8s-extension", "extension-types"],
            ["connectedmachine", "extension"],
        ]
    else:
        assert result.returncode != 0
        assert "the Linux image of Kubernetes version 1.33.5: stalled" in result.stderr
        assert len(calls) == len(kubernetes_calls)


@pytest.mark.parametrize(("eventually_ready", "expected"), [(True, 0), (False, 4)])
def test_kubernetes_image_wait_with_unchanged_readiness(
    tmp_path: Path, eventually_ready: bool, expected: int
) -> None:
    responses = [_kubernetes_versions({"1.33.5": False})] * 6
    if eventually_ready:
        responses.append(_kubernetes_versions({"1.33.5": True}))
    env = _version_check_environment(tmp_path, responses)
    hook = tmp_path / "clock.sh"
    hook.write_text(
        "unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + 600)); }\n",
        encoding="utf-8",
    )
    env.update(BASH_ENV=str(hook), CP_WAIT_INTERVAL="1")
    result = _run_version_check(env)
    assert result.returncode == expected, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:2] == ["aksarc", "get-versions"] for call in calls) >= 7


def test_kubernetes_image_wait_returns_75_at_maximum_runtime(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": False})])
    env["CP_MAX_MINUTES"] = "0"
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
RG_SITE=rg-test
tier_b_site_read_kubernetes_versions() {
  TIER_B_SITE_KUBERNETES_VERSIONS=$'1.33.5\\tnot-ready'
}
tier_b_site_check_versions westeurope location
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 75, result.stdout + result.stderr


def test_kubernetes_version_read_returns_75_at_maximum_runtime(tmp_path: Path) -> None:
    env = _version_check_environment(tmp_path, [_kubernetes_versions({"1.33.5": False})])
    env["CP_MAX_MINUTES"] = "0"
    result = _run_version_check(env)
    assert result.returncode == 75, result.stdout + result.stderr
    assert "none reported" not in result.stdout


def test_site_installs_versioned_and_auto_installed_cli_extensions(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["extension", "show"]:
    name = args[args.index("--name") + 1]
    raise SystemExit(1)
elif args[:2] == ["extension", "add"]:
    pass
else:
    raise SystemExit(90)
""",
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_install_extensions",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    additions = [
        (
            call[call.index("--name") + 1],
            call[call.index("--version") + 1],
        )
        for call in calls
        if call[:2] == ["extension", "add"]
    ]
    assert additions == [
        ("aksarc", "1.5.117"),
        ("connectedk8s", "1.11.6"),
        ("k8s-configuration", "2.3.0"),
        ("k8s-extension", "1.9.5"),
        ("connectedmachine", "3.1.0"),
    ]


def test_failed_site_stack_replays_the_configured_stage(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("true")
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "tier_b_site_stack_configure_cluster"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_running_stack_wait_near_maximum_run_time_marks_resumable_state(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("Deploying")
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "TIER_B_SITE_ROWS=''; TIER_B_SITE_CONTINUATION=false; CP_WAIT_INTERVAL=1; "
        "CP_DEADLINE=$((SECONDS + 2)); "
        "tier_b_site_wait_stack abcdef0-1; "
        'test "$TIER_B_SITE_CONTINUATION" = true'
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "Continue with ./deploy.sh" not in result.stdout


@pytest.mark.parametrize(
    ("state", "final"),
    [
        ("initializing", False),
        ("validating", False),
        ("waiting", False),
        ("deploying", False),
        ("updatingdenyassignments", False),
        ("deletingresources", False),
        ("canceling", False),
        ("deleting", False),
        ("succeeded", True),
        ("failed", True),
        ("canceled", True),
        ("not-found", True),
        ("unknown", True),
    ],
)
def test_site_stack_final_states(state: str, final: bool) -> None:
    result = subprocess.run(
        [
            "bash",
            "-c",
            'source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_stack_state_final "$1"',
            "bash",
            state,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is final


def test_site_stack_apply_waits_through_transient_states(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:3] == ["stack", "group", "create"]:
    Path(os.environ["STACK_CREATED"]).touch()
elif args[:3] == ["connectedmachine", "extension", "show"]:
    print("ResourceNotFound", file=sys.stderr)
    raise SystemExit(3)
elif args[:3] == ["stack", "group", "show"]:
    query = args[args.index("--query") + 1] if "--query" in args else ""
    if query == "tags.generation":
        print("generation-1")
    elif query == "deploymentId":
        print("/deployments/" + ("new" if Path(os.environ["STACK_CREATED"]).exists() else "old"))
    else:
        path = Path(os.environ["STACK_READS"])
        count = int(path.read_text()) if path.exists() else 0
        path.write_text(str(count + 1))
        status = ["Initializing", "Validating", "Deploying", "Succeeded"][min(count, 3)]
        if query:
            print(status)
        else:
            print(json.dumps({"provisioningState": status, "deploymentId": "/deployments/new",
                              "resources": []}))
elif args[:4] == ["deployment", "operation", "group", "list"]:
    print("[]")
else:
    raise SystemExit(90)
""",
    )
    env["STACK_READS"] = str(tmp_path / "stack-reads")
    env["STACK_CREATED"] = str(tmp_path / "stack-created")
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; "
        "CP_WAIT_INTERVAL=1; CP_DEADLINE=$((SECONDS + 30)); "
        "tier_b_site_apply_stack abcdef0-1 . /tmp/parameters.json"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert int(Path(env["STACK_READS"]).read_text()) >= 5
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 1


def test_site_up_resumes_initializing_stack_without_resubmitting(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path, site_state="Initializing", configured=True, suspended=False
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    states = [
        call
        for call in calls
        if call[:3] == ["stack", "group", "show"]
        and f"cp-tierb-site-{RUN}" in call
        and "provisioningState" in call
    ]
    assert len(states) >= 3
    assert not any(call[:3] == ["stack", "group", "create"] for call in calls)


def test_resumed_site_run_handles_missing_sql_extension(tmp_path: Path) -> None:
    env = _full_site_environment(
        tmp_path, site_state="Initializing", configured=True, suspended=True
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SQL Server extension provisioning state: not-found" in result.stdout
    assert "SQL configuration run command: state=Succeeded code=0" in result.stdout
    assert "ERROR:" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(call[:3] == ["connectedmachine", "extension", "show"] for call in calls)


def test_site_down_waits_for_deleting_stack(tmp_path: Path) -> None:
    env = _site_down_environment(tmp_path, [])
    env.update(DOWN_STATE=str(tmp_path / "down-state"), AZ_LOG=str(tmp_path / "az.jsonl"))
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    states = [
        call
        for call in calls
        if call[:3] == ["stack", "group", "show"]
        and f"cp-tierb-site-{RUN}" in call
        and "provisioningState" in call
    ]
    assert len(states) >= 3
    assert not any(call[:3] == ["stack", "group", "delete"] for call in calls)


@pytest.mark.parametrize("state", ["deleting", "succeeded"])
def test_site_down_stack_wait_is_resumable(state: str) -> None:
    command = f"""
source scripts/azure-ops.d/_tier_b_site.sh
source <(sed '/^source .*_tier_b_site.sh/d; $d' scripts/azure-ops.d/tier-b-site-down.sh)
cp_init() {{ RG_SITE=rg; }}
cp_deadline() {{ :; }}
tier_b_load_platform() {{ :; }}
cp_stack_state() {{ echo {state}; }}
cp_stack_settle() {{ echo settling; return 75; }}
tier_b_site_cleanup_import_disk() {{ :; }}
az() {{ return 1; }}
cp_stack_down() {{ echo "no-wait=$CP_STACK_NO_WAIT"; return 75; }}
status=0
main {RUN} || status=$?
printf 'status=%s\\n' "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "status=75" in result.stdout
    assert ("settling" if state == "deleting" else "no-wait=true") in result.stdout


@pytest.mark.parametrize(
    ("stdout", "stderr", "exit_code", "expected", "status"),
    [
        ("Deleting", "notice", 0, "deleting", 0),
        ("", "ERROR: (DeploymentStackNotFound) private", 3, "not-found", 0),
        ("", "ERROR: (AuthorizationFailed) private", 3, "", 1),
        ("ResourceNotFound", "ERROR: (AuthorizationFailed) private", 3, "", 1),
    ],
)
def test_site_stack_wait_state_separates_output_and_errors(
    tmp_path: Path, stdout: str, stderr: str, exit_code: int, expected: str, status: int
) -> None:
    env = _environment(
        tmp_path,
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "print(os.environ['FAKE_STDOUT'])\n"
        "print(os.environ['FAKE_STDERR'], file=sys.stderr)\n"
        "sys.exit(int(os.environ['FAKE_EXIT']))\n",
    )
    env.update(FAKE_STDOUT=stdout, FAKE_STDERR=stderr, FAKE_EXIT=str(exit_code))
    result = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; "
            "TIER_B_SITE_STACK=site; RG_SITE=rg-test; tier_b_site_stack_wait_state",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == status
    assert result.stdout.strip() == expected
    assert not result.stderr


def test_site_failure_reports_failed_deployment_operations(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    query = args[args.index("--query") + 1]
    print({"provisioningState": "Failed", "parameters.releasesSuspended.value": "true",
        "deploymentId": "/subscriptions/sub/resourceGroups/rg-test/providers/"
                        "Microsoft.Resources/deployments/site-deployment"}[query])
elif args[:4] == ["deployment", "operation", "group", "list"]:
    assert args[args.index("--name") + 1] == "site-deployment"
    print(json.dumps([{"properties": {
        "provisioningState": "Failed", "targetResource": {
            "resourceType": "Microsoft.Example/widgets", "resourceName": "widget"
        }, "statusCode": "BadRequest", "statusMessage": {
            "error": {"code": "InvalidWidget", "message": "Invalid configuration "
                      "11111111-2222-4333-8444-555555555555"}
        }
    }}]))
elif args[:3] == ["connectedmachine", "extension", "show"]:
    assert args[args.index("--query") + 1] == "provisioningState"
    print("Creating")
elif args[:3] in (["k8s-configuration", "flux", "list"], ["aksarc", "nodepool", "list"]):
    print("[]")
else:
    raise SystemExit(1)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_STACK=cp-tierb-site-{RUN}; RG_SITE=rg-test; "
        "TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; "
        "tier_b_site_report_failure"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Microsoft.Example/widgets | widget | BadRequest | InvalidWidget |" in result.stdout
    assert result.stdout.count("| Resource type | Name | Status | Code | Message |") == 1
    assert "Invalid configuration <id>" in result.stdout
    assert "11111111-2222-4333-8444-555555555555" not in result.stdout + result.stderr
    assert "| SQL Server extension | Creating |" in result.stdout


def test_sql_step_maximum_run_time_marks_resumable_before_configuration(tmp_path: Path) -> None:
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_ROWS=''; TIER_B_SITE_CONTINUATION=false; "
        "CP_DEADLINE=$((SECONDS + 1)); "
        "if tier_b_site_sql_budget_available abcdef0-1; then exit 90; fi; "
        'test "$TIER_B_SITE_CONTINUATION" = true'
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "configure SQL Server" in result.stdout
    assert "Continue with ./deploy.sh" not in result.stdout


def test_release_check_has_no_running_build_machine_precondition() -> None:
    source = (ROOT / "scripts/azure-ops.d/tier-b-site-up.sh").read_text(encoding="utf-8")
    assert "tier_b_site_require_running_build_machine" not in source


def test_tier_b_site_down_is_idempotent_and_retains_gallery_image(tmp_path: Path) -> None:
    image = {
        "type": "Microsoft.AzureStackHCI/galleryImages",
        "name": f"sql-{RUN[1:]}",
        "id": (
            "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.AzureStackHCI/"
            f"galleryImages/sql-{RUN[1:]}"
        ),
        "tags": {"layer": "tier-b-site", "run": RUN},
    }
    env = _site_down_environment(tmp_path, [image])
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "already removed" in result.stdout
    assert image["name"] not in result.stdout


def test_tier_b_site_down_removes_leftovers_without_site_stack(tmp_path: Path) -> None:
    nic = {
        "type": "Microsoft.AzureStackHCI/networkInterfaces",
        "name": "site-nic",
        "id": "/subscriptions/sub/resourceGroups/rg-test/providers/"
        "Microsoft.AzureStackHCI/networkInterfaces/site-nic",
        "tags": {"layer": "tier-b-site", "run": RUN},
        "extendedLocation": {
            "name": "/subscriptions/sub/resourceGroups/rg-test/"
            "providers/Microsoft.ExtendedLocation/customLocations/jumpstart"
        },
    }
    logical_network = {
        "type": "Microsoft.AzureStackHCI/logicalNetworks",
        "name": "site-lnet",
        "id": "/subscriptions/sub/resourceGroups/rg-test/providers/"
        "Microsoft.AzureStackHCI/logicalNetworks/site-lnet",
        "tags": {"layer": "tier-b-site", "run": RUN},
        "extendedLocation": nic["extendedLocation"],
    }
    custom_location = {
        "type": "Microsoft.ExtendedLocation/customLocations",
        "name": "jumpstart",
        "id": nic["extendedLocation"]["name"],
        "tags": {},
        "properties": {"provisioningState": "Succeeded"},
    }
    bridge = {
        "type": "Microsoft.ResourceConnector/appliances",
        "name": "jumpstartbridge",
        "id": "/subscriptions/sub/resourceGroups/rg-test/providers/"
        "Microsoft.ResourceConnector/appliances/jumpstartbridge",
        "tags": {},
    }
    env = _site_down_environment(tmp_path, [logical_network, nic, custom_location, bridge])
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = json.loads("[" + ",".join(Path(env["AZ_LOG"]).read_text().splitlines()) + "]")
    removed = [
        call[call.index("--ids") + 1] for call in calls if call[:2] == ["resource", "delete"]
    ]
    assert removed.index(nic["id"]) < removed.index(logical_network["id"])


@pytest.mark.parametrize("delete_fails", [False, True])
def test_tier_b_site_down_removes_only_its_arc_sql_instances(
    tmp_path: Path, delete_fails: bool
) -> None:
    resources = [
        {
            "type": "Microsoft.AzureArcData/SqlServerInstances",
            "name": name,
            "id": f"/subscriptions/sub/resourceGroups/rg-test/providers/"
            f"Microsoft.AzureArcData/SqlServerInstances/{name}-{index}",
            "tags": tags,
        }
        for index, (name, tags) in enumerate(
            [
                (f"sql-t{RUN[1:]}", {}),
                (f"sql-t{RUN[1:]}_SSIS_2025", {"layer": "tier-b-site", "run": RUN}),
                (f"sql-tb{RUN[1:]}", {}),
                (f"sql-tb{RUN[1:]}_MSAS17_MSSQLSERVER", {}),
                ("sql-tffffff", {}),
                ("sql-tbffffff_SSIS_2025", {}),
                (f"sql-t{RUN[1:]}extra", {}),
                (f"sql-t{RUN[1:]}", {"layer": "platform"}),
                (f"sql-t{RUN[1:]}", {"layer": "tier-b-site", "run": "rffffff"}),
            ]
        )
    ]
    env = _site_down_environment(tmp_path, resources)
    env.update(POLICY_EXTENSION=str(tmp_path / "extension"), AZ_LOG=str(tmp_path / "az.jsonl"))
    if delete_fails:
        env["SQL_DELETE_FAIL"] = "true"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if delete_fails:
        assert result.returncode != 0
        assert (
            "Could not remove resource: Microsoft.AzureArcData/SqlServerInstances" in result.stdout
        )
        assert "[Forbidden]" in result.stdout
        assert "private details" not in result.stdout + result.stderr
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        remaining = json.loads(Path(env["SITE_RESOURCES_FILE"]).read_text())
        assert remaining == resources[4:]
        assert "Tier B site resources removed" in result.stdout


def _site_sql_instance(suffix: str = "") -> dict[str, object]:
    name = f"sql-tb{RUN[1:]}{suffix}"
    return {
        "type": "Microsoft.AzureArcData/SqlServerInstances",
        "name": name,
        "id": f"/subscriptions/sub/resourceGroups/rg-test/providers/"
        f"Microsoft.AzureArcData/SqlServerInstances/{name}",
        "tags": {},
    }


@pytest.mark.parametrize(
    ("delay", "require_retry", "suffixes"),
    [
        (1, False, [""]),
        (3, False, ["_MSAS17_MSSQLSERVER", "_SSIS_2025"]),
        (1, True, ["_SSIS_2025"]),
    ],
)
def test_tier_b_site_down_waits_for_sql_instances(
    tmp_path: Path, delay: int, require_retry: bool, suffixes: list[str]
) -> None:
    resources = [_site_sql_instance(suffix) for suffix in suffixes]
    env = _site_down_environment(tmp_path, resources)
    state = tmp_path / "sql-state.json"
    state.write_text("{}")
    clock = tmp_path / "clock.sh"
    clock.write_text("unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + $1)); }\n")
    env.update(
        BASH_ENV=str(clock),
        SQL_STATE=str(state),
        SQL_POLL_DELAY=str(delay),
        TIER_B_SQL_DELETE_WAIT_SECONDS="16",
        CP_WAIT_INTERVAL="2",
        SQL_LIST_NOTICE="1",
    )
    if require_retry:
        env["SQL_REQUIRE_RETRY"] = "1"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    counts = json.loads(state.read_text())
    for resource in resources:
        assert result.stdout.count(f"Removed resource: {resource['type']} {resource['name']}") == 1
        assert counts[resource["id"]]["deletes"] == (2 if require_retry else 1)


def test_tier_b_site_down_reports_sql_instance_remaining_at_deadline(tmp_path: Path) -> None:
    resource = _site_sql_instance("_SSIS_2025")
    env = _site_down_environment(tmp_path, [resource])
    state = tmp_path / "sql-state.json"
    state.write_text("{}")
    clock = tmp_path / "clock.sh"
    clock.write_text("unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + $1)); }\n")
    env.update(
        BASH_ENV=str(clock),
        SQL_STATE=str(state),
        SQL_POLL_DELAY="-1",
        TIER_B_SQL_DELETE_WAIT_SECONDS="8",
        CP_WAIT_INTERVAL="2",
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode != 0
    assert f"Remaining Tier B site resource: {resource['type']} {resource['name']}" in result.stdout
    assert "Tier B site cleanup is incomplete." in result.stdout
    assert json.loads(state.read_text())[resource["id"]]["deletes"] == 4


def test_tier_b_site_down_reports_wait_progress(tmp_path: Path) -> None:
    resource = _site_sql_instance()
    env = _site_down_environment(tmp_path, [resource])
    state = tmp_path / "sql-state.json"
    state.write_text("{}")
    clock = tmp_path / "clock.sh"
    clock.write_text("unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + $1)); }\n")
    env.update(
        BASH_ENV=str(clock),
        SQL_STATE=str(state),
        SQL_POLL_DELAY="1",
        SQL_REQUIRE_RETRY="1",
        TIER_B_SQL_DELETE_WAIT_SECONDS="150",
        CP_WAIT_INTERVAL="15",
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("Waiting for SQL Server instance removal (60s elapsed).") == 1
    assert json.loads(state.read_text())[resource["id"]]["deletes"] == 2


def test_tier_b_site_down_removes_late_sql_instance(tmp_path: Path) -> None:
    resource = _site_sql_instance("_SSIS_2025")
    env = _site_down_environment(tmp_path, [])
    late = tmp_path / "late.json"
    late.write_text(json.dumps(resource))
    state = tmp_path / "sql-state.json"
    state.write_text("{}")
    clock = tmp_path / "clock.sh"
    clock.write_text("unset SECONDS; SECONDS=0; sleep() { SECONDS=$((SECONDS + $1)); }\n")
    env.update(
        BASH_ENV=str(clock),
        SQL_LATE_INSTANCE=str(late),
        SQL_STATE=str(state),
        SQL_POLL_DELAY="1",
        TIER_B_SQL_DELETE_WAIT_SECONDS="8",
        CP_WAIT_INTERVAL="2",
    )
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Removed resource: {resource['type']} {resource['name']}" in result.stdout
    assert json.loads(state.read_text())[resource["id"]]["polls"] >= 2


def test_tier_b_site_down_accepts_sql_resource_not_found(tmp_path: Path) -> None:
    resource = _site_sql_instance()
    env = _site_down_environment(tmp_path, [resource]) | {"SQL_NOT_FOUND": "1"}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"Removed resource: {resource['type']} {resource['name']}" in result.stdout
    assert "private details" not in result.stdout + result.stderr


def test_tier_b_site_down_removes_external_policy_before_redeployment(tmp_path: Path) -> None:
    down_dir = tmp_path / "down"
    up_dir = tmp_path / "up"
    down_dir.mkdir()
    up_dir.mkdir()
    extension = tmp_path / "policy-extension"
    extension.touch()
    down_env = _site_down_environment(down_dir, []) | {
        "POLICY_EXTENSION": str(extension),
        "AZ_LOG": str(down_dir / "az.jsonl"),
    }
    down = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=down_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert down.returncode == 0, down.stdout + down.stderr
    assert not extension.exists()
    calls = [json.loads(line) for line in Path(down_env["AZ_LOG"]).read_text().splitlines()]
    deleted = next(call for call in calls if call[:2] == ["k8s-extension", "delete"])
    assert deleted[deleted.index("--name") + 1] == "azurepolicy"
    assert deleted[deleted.index("--cluster-name") + 1] == "aks-tb1a2b3c"
    up_env = _full_site_environment(up_dir) | {
        "POLICY_EXTENSION": str(extension),
        "FAIL_ON_POLICY_EXTENSION": "1",
    }
    up = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=up_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up.returncode == 0, up.stdout + up.stderr


def test_tier_b_site_up_keeps_external_policy_extension(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path, site_state="Succeeded", configured=True, suspended=False)
    extension = tmp_path / "policy-extension"
    extension.touch()
    env.update(POLICY_EXTENSION=str(extension), SITE_RELEASE_READ="empty")
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert extension.exists()
    versions = [
        json.loads(line)
        for line in Path(env["SITE_EXTENSION_VERSION_CAPTURE"]).read_text().splitlines()
    ]
    assert versions and all(version["policy"] == "" for version in versions)
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(call[:3] == ["stack", "group", "create"] for call in calls)
    assert not any(call[:2] == ["k8s-extension", "delete"] for call in calls)


def test_tier_b_site_down_fails_when_a_tagged_site_resource_remains(tmp_path: Path) -> None:
    resource = {
        "type": "Microsoft.AzureStackHCI/virtualMachines",
        "name": "sql-tb1a2b3c",
        "id": (
            "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.AzureStackHCI/"
            "virtualMachines/sql-tb1a2b3c"
        ),
        "tags": {"layer": "tier-b-site", "run": RUN},
    }
    env = _site_down_environment(tmp_path, [resource]) | {"SQL_DELETE_FAIL": "1"}
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-down.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Tier B site cleanup is incomplete" in result.stdout
    assert f"Remaining Tier B site resource: {resource['type']} {resource['name']}" in result.stdout


def test_sql_image_import_keeps_sas_in_private_body_file(tmp_path: Path) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["account", "show"]:
    print("00000000-1111-2222-3333-444444444444")
elif args[:2] == ["resource", "show"]:
    if not Path(os.environ["IMAGE_CREATED"]).exists():
        raise SystemExit(3)
    if "--query" in args:
        print("Succeeded")
    else:
        print("{}")
elif args[:2] == ["disk", "show"]:
    print("{}")
elif args[:2] == ["disk", "grant-access"]:
    response = {"accessSAS": "https://storage.invalid/disk.vhdx?sig=private-test-sas"}
    query = args[args.index("--query") + 1]
    assert query == "accessSAS || accessSas"
    sys.stdout.write(response.get("accessSAS") or response.get("accessSas") or "")
elif args[0] == "rest" and "--method" in args and args[args.index("--method") + 1] == "put":
    body = args[args.index("--body") + 1][1:]
    Path(os.environ["IMAGE_BODY"]).write_text(Path(body).read_text())
    Path(os.environ["IMAGE_CREATED"]).touch()
elif args[:2] in (["disk", "revoke-access"], ["disk", "delete"]):
    pass
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    image_body = tmp_path / "image-request.json"
    created = tmp_path / "image-created"
    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "IMAGE_BODY": str(image_body),
        "IMAGE_CREATED": str(created),
    }
    work = tmp_path / "secure-work"
    work.mkdir(mode=0o700)
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; RG_SITE=rg-test; CP_LOCATION=westeurope; "
        f"TIER_B_SITE_TEMP_DIR={work}; CP_DEADLINE=$((SECONDS + 30)); "
        "tier_b_site_create_sql_image westeurope /subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    request = json.loads(image_body.read_text(encoding="utf-8"))
    assert request["properties"]["osType"] == "Windows"
    assert request["properties"]["hyperVGeneration"] == "V2"
    assert "private-test-sas" in request["properties"]["imagePath"]
    assert request["tags"] == {
        "project": "agents-on-the-critical-path",
        "layer": "tier-b-site",
        "run": RUN,
    }
    assert (work / "sql-image-sas").stat().st_mode & 0o777 == 0o600
    assert (work / "sql-image-request.json").stat().st_mode & 0o777 == 0o600
    assert "private-test-sas" not in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert all("private-test-sas" not in argument for call in calls for argument in call)
    assert any(call[:2] == ["disk", "revoke-access"] for call in calls)
    assert any(call[:2] == ["disk", "delete"] for call in calls)
    assert not any(call[:3] == ["stack-hci-vm", "image", "create"] for call in calls)


def test_sql_image_import_resumes_an_in_progress_image(tmp_path: Path) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["account", "show"]:
    print("00000000-1111-2222-3333-444444444444")
elif args[:2] == ["resource", "show"]:
    if "--query" not in args:
        print('{"properties":{"provisioningState":"Accepted"}}')
    else:
        state_file = Path(os.environ["IMAGE_STATE"])
        count = int(state_file.read_text()) + 1 if state_file.exists() else 1
        state_file.write_text(str(count))
        print("Succeeded" if count >= 3 else "Accepted")
elif args[:2] == ["disk", "show"]:
    print("{}")
elif args[:2] in (["disk", "revoke-access"], ["disk", "delete"]):
    pass
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "IMAGE_STATE": str(tmp_path / "image-state"),
    }
    work = tmp_path / "secure-work"
    work.mkdir(mode=0o700)
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; RG_SITE=rg-test; CP_LOCATION=westeurope; "
        f"CP_WAIT_INTERVAL=1; TIER_B_SITE_TEMP_DIR={work}; "
        "CP_DEADLINE=$((SECONDS + 30)); "
        "tier_b_site_create_sql_image westeurope /subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:2] == ["resource", "show"] for call in calls) >= 3
    assert not any(call[:2] == ["disk", "grant-access"] for call in calls)
    assert not any(call[:2] == ["rest", "--method"] for call in calls)
    assert any(call[:2] == ["disk", "delete"] for call in calls)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("success", 0), ("empty", 1), ("failed", 1), ("deadline", 2), ("retry", 0), ("unknown", 1)],
)
def test_sql_image_import_progress_and_failures(tmp_path: Path, mode: str, expected: int) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path
args = sys.argv[1:]
mode = os.environ["IMAGE_MODE"]
with Path(os.environ["IMAGE_RETRY_LOG"]).open("a") as log:
    log.write(json.dumps([args[:2], os.environ.get("CP_AZ_RETRY_NOT_FOUND", "false")]) + "\\n")
state_file = Path(os.environ["IMAGE_STATE"])
state = json.loads(state_file.read_text())
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
def save():
    state_file.write_text(json.dumps(state))
if args[:2] == ["account", "show"]:
    print("sub")
elif args[:2] == ["resource", "show"]:
    if not state["exists"]:
        raise SystemExit(3)
    if "--query" in args:
        state["reads"] += 1
        save()
        if mode == "retry" and not state["imported"]:
            print("Failed")
        elif mode == "unknown":
            print("Unrecognised")
        elif mode == "failed" and state["reads"] >= 2:
            print("Failed")
        elif mode in ("success", "retry") and state["reads"] >= 3:
            print("Succeeded")
        else:
            print("Accepted")
    else:
        status = "Failed" if mode in ("failed", "retry") else "Accepted"
        print(json.dumps({"properties": {"provisioningState": status, "status": {
            "progressPercentage": 42, "downloadStatus": {"downloadSizeInMB": 512},
            "errorCode": "ImportFailed", "errorMessage": os.environ["IMAGE_URL"]
        }}}))
elif args[:2] == ["resource", "delete"]:
    state["exists"] = False
    save()
elif args[:2] == ["resource", "list"]:
    print(json.dumps([]))
elif args[:2] == ["disk", "show"]:
    print("{}")
elif args[:2] == ["disk", "grant-access"]:
    response = {"accessSAS": "" if mode == "empty" else os.environ["IMAGE_URL"]}
    assert args[args.index("--query") + 1] == "accessSAS || accessSas"
    print(response.get("accessSAS") or response.get("accessSas") or "")
elif args[0] == "rest":
    body = Path(args[args.index("--body") + 1][1:])
    Path(os.environ["IMAGE_BODY"]).write_text(body.read_text())
    state.update(exists=True, imported=True, reads=0)
    save()
elif args[:2] in (["disk", "revoke-access"], ["disk", "delete"]):
    pass
else:
    raise SystemExit(90)
""",
    )
    state = tmp_path / "image-state.json"
    state.write_text(
        json.dumps({"exists": mode in ("retry", "unknown"), "imported": False, "reads": 0})
    )
    work = tmp_path / "work"
    work.mkdir()
    url = "https://storage.invalid/disk.vhdx?sig=private-test-sas"
    env.update(
        IMAGE_MODE=mode,
        IMAGE_STATE=str(state),
        IMAGE_BODY=str(tmp_path / "body.json"),
        IMAGE_URL=url,
        IMAGE_RETRY_LOG=str(tmp_path / "image-retry.jsonl"),
        CP_WAIT_INTERVAL="1",
        CP_IMAGE_PROGRESS_INTERVAL="1",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; RG_SITE=rg-test; CP_LOCATION=westeurope; "
        f"TIER_B_SITE_TEMP_DIR={work}; "
        f"CP_DEADLINE=$((SECONDS + {6 if mode == 'deadline' else 30})); "
        "tier_b_site_create_sql_image westeurope /subscriptions/sub/customLocations/jumpstart"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == expected, result.stdout + result.stderr
    output = result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    retry_calls = [
        json.loads(line) for line in Path(env["IMAGE_RETRY_LOG"]).read_text().splitlines()
    ]
    if mode == "success":
        put_index = next(i for i, call in enumerate(retry_calls) if call[0] == ["rest", "--method"])
        assert retry_calls[put_index][1] == "false"
        image_reads = [
            call for call in retry_calls[put_index + 1 :] if call[0] == ["resource", "show"]
        ]
        assert image_reads and all(call[1] == "true" for call in image_reads)
    assert url not in output
    assert all(url not in argument for call in calls for argument in call)
    if mode == "empty":
        assert "The SQL image disk returned no access URL." in output
        assert not any(call[0] == "rest" for call in calls)
    elif mode == "unknown":
        assert "SQL gallery image state is unavailable" in output
        assert not any(call[:2] == ["disk", "grant-access"] for call in calls)
    else:
        assert json.loads(Path(env["IMAGE_BODY"]).read_text())["properties"]["imagePath"] == url
        if mode in ("success", "deadline"):
            assert "state Accepted, progress 42 percent, downloaded 512 MB" in output
        if mode == "failed":
            assert "error code ImportFailed" in output
            assert json.loads(state.read_text())["reads"] == 2
        if mode == "retry":
            assert any(call[:2] == ["resource", "delete"] for call in calls)
        assert any(call[:2] == ["disk", "delete"] for call in calls) == (expected == 0)


def test_sql_image_reimport_waits_for_deletion(tmp_path: Path) -> None:
    count = tmp_path / "count"
    command = f"""
source scripts/azure-ops.d/_tier_b_site.sh
CP_RUN_ID={RUN}; RG_SITE=rg; CP_LOCATION=westeurope
CP_DEADLINE=$((SECONDS + 60)); TIER_B_SITE_TEMP_DIR={shlex.quote(str(tmp_path))}
az() {{
  case "$1 $2" in
    'account show') echo sub ;;
    'resource show') echo '{{}}' ;;
    'resource delete') echo delete ;;
    'disk show') echo '{{}}' ;;
    'disk grant-access') echo https://example.invalid/image ;;
    'rest --method')
      cat {shlex.quote(str(count))} > {shlex.quote(str(tmp_path / "put-count"))}
      return 1 ;;
    *) return 1 ;;
  esac
}}
tier_b_site_image_state() {{ echo Failed; }}
tier_b_site_image_progress() {{ :; }}
tier_b_resource_absent_id() {{
  n=0; [ ! -f {shlex.quote(str(count))} ] || n="$(cat {shlex.quote(str(count))})"
  n=$((n + 1)); echo "$n" > {shlex.quote(str(count))}
  echo "poll $n" >&2
  (( n >= 3 ))
}}
cp_sleep() {{ :; }}
tier_b_site_create_sql_image westeurope location
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 1
    assert count.read_text().strip() == "3"
    assert (tmp_path / "put-count").read_text().strip() == "3"
    assert "poll 3" in result.stderr
    assert "SQL gallery image import could not be started." in result.stdout


def test_site_up_resumes_when_image_deletion_reaches_deadline(tmp_path: Path) -> None:
    env = _full_site_environment(tmp_path)
    state_file = Path(env["SITE_STATE"])
    state = json.loads(state_file.read_text())
    state["image"] = True
    state_file.write_text(json.dumps(state))
    clock = tmp_path / "deadline-hook"
    clock.write_text(
        "set -T\ntrap 'if [[ ${FUNCNAME[0]-} == tier_b_site_wait_image_deletion ]]; then "
        "CP_DEADLINE=$((SECONDS + 1)); trap - DEBUG; fi' DEBUG\n"
    )
    env.update(
        {
            "SITE_IMAGE_DELETING": "1",
            "BASH_ENV": str(clock),
            "CP_WAIT_INTERVAL": "0",
            "AZURE_SUBSCRIPTION_ID": "sub",
            "CP_LOG_DIR": str(tmp_path / "logs"),
        }
    )
    result = subprocess.run(
        ["bash", str(ROOT / "deploy.sh"), "tier-b-site-up", RUN, "abcdef0-1"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 75, result.stdout + result.stderr
    assert (
        f"RESULT command=tier-b-site-up status=incomplete exit=75 "
        f'resume="tier-b-site-up {RUN} abcdef0-1"' in result.stdout
    )
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert any(call[:2] == ["resource", "list"] for call in calls)
    assert not any(
        call[:3] == ["rest", "--method", "put"] and "/galleryImages/" in " ".join(call)
        for call in calls
    )


@pytest.mark.parametrize(
    ("mode", "starts", "expected_renewals", "step_runs"),
    [("age", 2, 2, True), ("readiness", 2, 2, True), ("unavailable", 1, 2, False)],
)
def test_cluster_connect_proxy_renews_before_steps(
    tmp_path: Path, mode: str, starts: int, expected_renewals: int, step_runs: bool
) -> None:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    checks = tmp_path / "proxy-checks"
    starts_log = tmp_path / "proxy-starts"
    stops_log = tmp_path / "proxy-stops"
    children_log = tmp_path / "proxy-children"
    renewal_log = tmp_path / "sign-in-renewals"
    kubeconfig = tmp_path / "proxy.kubeconfig"
    kubeconfig.write_text("test\n", encoding="utf-8")
    fake_az = fakebin / "az"
    fake_az.write_text(
        """#!/usr/bin/env python3
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

starts = Path(os.environ["PROXY_STARTS"])
stops = Path(os.environ["PROXY_STOPS"])
children = Path(os.environ["PROXY_CHILDREN"])
args = sys.argv[1:]
if args[:2] != ["connectedk8s", "proxy"]:
    raise SystemExit(90)
if children.exists():
    child_pid, old_group, stopped = children.read_text().splitlines()[-1].split()
    if not Path(stopped).exists():
        raise SystemExit(91)
    processes = subprocess.check_output(["ps", "-eo", "pgid="], text=True).split()
    if old_group in processes:
        raise SystemExit(92)
group = str(os.getpgrp())
start_count = len(starts.read_text().splitlines()) if starts.exists() else 0
stopped = str(children.parent / f"child-stopped-{start_count + 1}")
ready = str(children.parent / f"child-ready-{start_count + 1}")
child_source = '''
import signal
import sys
import time
from pathlib import Path
def stop(signum, frame):
    Path(sys.argv[1]).touch()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[2]).touch()
while True:
    time.sleep(1)
'''
child = subprocess.Popen([sys.executable, "-c", child_source, stopped, ready])
deadline = time.monotonic() + 30
while not Path(ready).exists() and time.monotonic() < deadline:
    time.sleep(0.01)
if not Path(ready).exists():
    raise SystemExit(93)
with children.open("a") as stream:
    stream.write(f"{child.pid} {group} {stopped}\\n")
with starts.open("a") as stream:
    stream.write(f"{group}\\n")
def stop(signum, frame):
    child.wait(timeout=30)
    with stops.open("a") as stream:
        stream.write("stop\\n")
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
while True:
    time.sleep(1)
""",
        encoding="utf-8",
    )
    fake_az.chmod(0o755)
    command = """
source "$TIER_B_SITE_SOURCE"
TIER_B_SITE_CLUSTER=aks-test
RG_SITE=rg-test
TIER_B_SITE_PROXY_PID=""
kubectl() {
  local checks
  checks="$(cat "$PROXY_CHECKS" 2>/dev/null || printf 0)"
  checks=$((checks + 1))
  printf '%s\\n' "$checks" >"$PROXY_CHECKS"
  if (( checks == 1 )); then
    while [[ ! -s "$PROXY_STARTS" ]]; do /bin/sleep 0.01; done
  elif (( checks >= 3 )) || [[ "$PROXY_MODE" == age && "$checks" == 2 ]]; then
    while (( $(wc -l <"$PROXY_STARTS") < 2 )); do /bin/sleep 0.01; done
  fi
  if [[ "$PROXY_MODE" == unavailable ]] ||
    [[ "$PROXY_MODE" == readiness && "$checks" == 2 ]]; then
    return 1
  fi
  return 0
}
sleep() { SECONDS=$((SECONDS + 120)); }
cp_keep_signed_in() { printf 'renew\\n' >>"$SIGN_IN_RENEWALS"; }
cleanup_proxy() {
  tier_b_site_stop_proxy
}
trap cleanup_proxy EXIT
if [[ "$PROXY_MODE" == unavailable ]]; then
  if tier_b_site_renew_proxy "$KUBECONFIG" "$PROXY_LOG"; then
    echo step-ran
  fi
else
  tier_b_site_renew_proxy "$KUBECONFIG" "$PROXY_LOG" || exit 1
  if [[ "$PROXY_MODE" == age ]]; then
    TIER_B_SITE_PROXY_STARTED_AT=$((SECONDS - 2400))
  fi
  tier_b_site_renew_proxy "$KUBECONFIG" "$PROXY_LOG" || exit 1
  echo step-ran
fi
"""
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ
        | {
            "PATH": f"{fakebin}:{os.environ['PATH']}",
            "TIER_B_SITE_SOURCE": str(ROOT / "scripts/azure-ops.d/_tier_b_site.sh"),
            "PROXY_CHECKS": str(checks),
            "PROXY_STARTS": str(starts_log),
            "PROXY_STOPS": str(stops_log),
            "PROXY_CHILDREN": str(children_log),
            "SIGN_IN_RENEWALS": str(renewal_log),
            "PROXY_LOG": str(tmp_path / "proxy.log"),
            "KUBECONFIG": str(kubeconfig),
            "PROXY_MODE": mode,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=90,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.count("step-ran") == int(step_runs)
    assert len(starts_log.read_text().splitlines()) == starts
    assert len(renewal_log.read_text().splitlines()) == expected_renewals
    assert len(stops_log.read_text().splitlines()) == starts
    children = [line.split() for line in children_log.read_text().splitlines()]
    assert len(children) == starts
    for _child_pid, group, stopped in children:
        assert Path(stopped).exists()
        processes = subprocess.check_output(["ps", "-eo", "pgid="], text=True).split()
        assert group not in processes


def test_cluster_connect_proxy_stop_is_bounded_when_group_does_not_disappear() -> None:
    command = """
source "$TIER_B_SITE_SOURCE"
TIER_B_SITE_PROXY_PID=12345
KILLED=false
kill() {
  if [[ "$1" == -KILL ]]; then KILLED=true; fi
}
tier_b_site_proxy_group_running() {
  SECONDS=$((SECONDS + 10))
  [[ "$KILLED" == false ]]
}
tier_b_site_proxy_group_exists() {
  SECONDS=$((SECONDS + 10))
  return 0
}
if ! tier_b_site_stop_proxy; then exit 1; fi
printf 'pid=%s\\n' "$TIER_B_SITE_PROXY_PID"
"""
    started = time.monotonic()
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=os.environ | {"TIER_B_SITE_SOURCE": str(ROOT / "scripts/azure-ops.d/_tier_b_site.sh")},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert time.monotonic() - started < 30
    assert result.stdout.splitlines() == [
        "The cluster-connect proxy did not stop.",
        "pid=",
    ]


def test_standalone_diagnostics_redacts_staged_values_in_free_text(tmp_path: Path) -> None:
    staged_data = "c3ludGhldGljLXN0YWdlZC1zZWNyZXQtbWFya2VyLTAxMjM0NTY3ODlhYmNkZWY="
    staged_token = ".".join(
        base64.urlsafe_b64encode(part).decode().rstrip("=")
        for part in (b'{"alg":"HS256","typ":"JWT"}', b'{"sub":"staged"}', b"synthetic-signature")
    )
    readable_message = (
        f"Platform reconciliation failed for a staged credential: {staged_data} and {staged_token}"
    )
    kube_state = tmp_path / "kube-state.json"
    kube_state.write_text(
        json.dumps(
            {
                "secrets": {
                    "local-data/sql-admin": {"password": staged_data},
                    "local-data/api-token": {"token": staged_token},
                }
            }
        ),
        encoding="utf-8",
    )
    configuration = {
        "name": "platform",
        "complianceState": "Noncompliant",
        "errorMessage": readable_message,
        "statuses": [
            {
                "complianceState": "Noncompliant",
                "kind": "Kustomization",
                "namespace": "flux-system",
                "name": "platform",
                "statusConditions": [
                    {
                        "type": "Ready",
                        "status": "False",
                        "reason": "ReconciliationFailed",
                        "message": readable_message,
                    }
                ],
            }
        ],
    }
    event = {
        "type": "Warning",
        "reason": "FailedScheduling",
        "message": readable_message,
        "involvedObject": {
            "kind": "Pod",
            "namespace": "flux-system",
            "name": "controller",
        },
    }
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json
import os
import signal
import sys
from pathlib import Path

args = sys.argv[1:]
resource_types = (
    "ocirepositories.source.toolkit.fluxcd.io,"
    "helmcharts.source.toolkit.fluxcd.io,"
    "kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io"
)
if args[:2] == ["extension", "show"]:
    name = args[args.index("--name") + 1]
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[name])
elif args[:3] == ["stack", "group", "show"]:
    print("Succeeded")
elif args[:2] == ["connectedk8s", "show"]:
    print("Connected")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print(json.dumps([json.loads(os.environ["DIAGNOSTIC_CONFIGURATION"])]))
elif args[:2] == ["connectedk8s", "proxy"]:
    target = Path(args[args.index("--file") + 1])
    target.write_text("apiVersion: v1\\n")
    signal.pause()
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    kubectl = fakebin / "kubectl"
    kubectl.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
resource_types = (
    "ocirepositories.source.toolkit.fluxcd.io,"
    "helmcharts.source.toolkit.fluxcd.io,"
    "kustomizations.kustomize.toolkit.fluxcd.io,"
    "helmreleases.helm.toolkit.fluxcd.io"
)
state = json.loads(Path(os.environ["DIAGNOSTIC_KUBE_STATE"]).read_text())
staged_data = state["secrets"]["local-data/sql-admin"]["password"]
staged_token = state["secrets"]["local-data/api-token"]["token"]
readable_message = (
    "Platform reconciliation failed for a staged credential: "
    + staged_data
    + " and "
    + staged_token
)
if args[:2] == ["get", "--raw=/readyz"]:
    raise SystemExit(0)
if args[:2] == ["get", "pods"]:
    print(json.dumps({"items": [{
        "kind": "Pod",
        "metadata": {"namespace": "flux-system", "name": "controller"},
        "status": {
            "phase": "Pending",
            "conditions": [{
                "status": "False",
                "message": readable_message,
            }],
        },
    }]}))
elif args[:2] == ["get", resource_types]:
    print(json.dumps({"items": [{
        "kind": "Kustomization",
        "metadata": {"namespace": "flux-system", "name": "platform"},
        "status": {"conditions": [{
            "type": "Ready",
            "status": "False",
            "reason": "ReconciliationFailed",
            "message": readable_message,
        }]},
    }]}))
elif args[:2] == ["get", "events"]:
    print(json.dumps({"items": [json.loads(os.environ["DIAGNOSTIC_EVENT"])]}))
else:
    raise SystemExit(90)
""",
        encoding="utf-8",
    )
    kubectl.chmod(0o755)
    env = os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "DIAGNOSTIC_KUBE_STATE": str(kube_state),
        "DIAGNOSTIC_CONFIGURATION": json.dumps(configuration),
        "DIAGNOSTIC_EVENT": json.dumps(event),
    }

    direct_object_rows = subprocess.run(
        ["bash", "-c", "source scripts/azure-ops.d/_tier_b.sh; tier_b_flux_object_rows"],
        cwd=ROOT,
        env=env,
        input=json.dumps([configuration]),
        capture_output=True,
        text=True,
        check=False,
    )
    direct_event_rows = subprocess.run(
        [
            "bash",
            "-c",
            "source scripts/azure-ops.d/_tier_b_site.sh; tier_b_site_cluster_rows events",
        ],
        cwd=ROOT,
        env=env,
        input=json.dumps({"items": [event]}),
        capture_output=True,
        text=True,
        check=False,
    )
    assert direct_object_rows.returncode == direct_event_rows.returncode == 0
    for staged_value in (staged_data, staged_token):
        assert staged_value not in direct_object_rows.stdout + direct_object_rows.stderr
        assert staged_value not in direct_event_rows.stdout + direct_event_rows.stderr
    assert "<data>" in direct_object_rows.stdout
    assert "<token>" in direct_object_rows.stdout
    assert "Platform reconciliation failed for a staged credential:" in direct_object_rows.stdout
    assert "ReconciliationFailed" in direct_object_rows.stdout
    assert "<data>" in direct_event_rows.stdout
    assert "<token>" in direct_event_rows.stdout
    assert "FailedScheduling" in direct_event_rows.stdout

    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-diagnostics.sh"), RUN],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    for staged_value in (staged_data, staged_token):
        assert staged_value not in result.stdout + result.stderr
    assert "<data>" in result.stdout
    assert "<token>" in result.stdout
    assert "Platform reconciliation failed for a staged credential:" in result.stdout
    assert "ReconciliationFailed" in result.stdout
    assert "FailedScheduling" in result.stdout
    assert "Kustomization flux-system/platform" in result.stdout
    assert "flux-system/controller" in result.stdout
    assert "Ready" in result.stdout


def _wait_clock_hook(tmp_path: Path) -> Path:
    hook = tmp_path / "wait-clock.sh"
    hook.write_text(
        """unset SECONDS; SECONDS=0
sleep() {
  SECONDS=$((SECONDS + $1))
  if [ "${ADVANCE_COMMAND_DEADLINE:-false}" = true ]; then
    CP_DEADLINE=$((CP_DEADLINE + 60))
  fi
}
""",
        encoding="utf-8",
    )
    return hook


@pytest.mark.parametrize(
    ("states", "notice"),
    [
        (["Creating", "Succeeded"], False),
        ([], False),
        (["Succeeded"], False),
        (["Failed"], False),
        (["Canceled"], False),
        (["Succeeded"], True),
    ],
)
def test_site_stack_waits_for_existing_sql_extension(
    tmp_path: Path, states: list[str], notice: bool
) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:3] == ["connectedmachine", "extension", "show"]:
    path = Path(os.environ["STATES"])
    states = json.loads(path.read_text())
    if not states:
        print("ResourceNotFound", file=sys.stderr)
        raise SystemExit(3)
    if os.environ["SQL_EXTENSION_NOTICE"] == "true":
        print("Please see the privacy statement for more information", file=sys.stderr)
        print("Azure CLI output")
    print(states.pop(0))
    print("   ")
    path.write_text(json.dumps(states))
elif args[:3] == ["stack", "group", "create"]:
    pass
else:
    raise SystemExit(1)
""",
    )
    states_file = tmp_path / "states.json"
    states_file.write_text(json.dumps(states), encoding="utf-8")
    env["STATES"] = str(states_file)
    env["SQL_EXTENSION_NOTICE"] = str(notice).lower()
    env["BASH_ENV"] = str(_wait_clock_hook(tmp_path))
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; "
        "RG_SITE=rg-test; TIER_B_SITE_STACK=site; CP_DEADLINE=$((SECONDS + 1800)); "
        "cp_stack_up() { az stack group create; }; tier_b_site_wait_progress() { return 0; }; "
        "tier_b_site_stack_succeeded() { return 0; }; "
        "tier_b_site_apply_stack abcdef0-1 . params"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert sum(call[:3] == ["stack", "group", "create"] for call in calls) == 1
    assert sum(call[:3] == ["connectedmachine", "extension", "show"] for call in calls) == max(
        len(states), 1
    )
    expected_states = (
        [
            "SQL Server extension provisioning state: Creating (elapsed ",
            "SQL Server extension provisioning state: Succeeded (elapsed ",
        ]
        if states == ["Creating", "Succeeded"]
        else [
            f"SQL Server extension provisioning state: {states[0] if states else 'not-found'} "
            "(elapsed "
        ]
    )
    state_lines = [
        line
        for line in result.stdout.splitlines()
        if "SQL Server extension provisioning state:" in line
    ]
    assert len(state_lines) == len(expected_states)
    for line, prefix in zip(state_lines, expected_states, strict=True):
        assert line.startswith(prefix)
        assert re.fullmatch(r".+\(elapsed [0-9]+s\)", line)
    if states == ["Creating", "Succeeded"]:
        elapsed = [int(re.search(r"elapsed ([0-9]+)s", line).group(1)) for line in state_lines]
        assert 60 <= elapsed[1] - elapsed[0] <= 61
    if notice:
        assert "privacy statement" not in result.stdout + result.stderr
    assert "settings" not in result.stdout + result.stderr


def test_site_sql_extension_wait_deadline_before_stall_renews_sign_in(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
print("Creating")
""",
    )
    env["BASH_ENV"] = str(_wait_clock_hook(tmp_path))
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; RG_SITE=rg-test; "
        "unset SECONDS; SECONDS=0; "
        "CP_DEADLINE=$((SECONDS + 1800)); "
        'echo 0 >"$RENEWAL_STATE"; cp_keep_signed_in() { '
        'last_renewal=$(<"$RENEWAL_STATE"); '
        "if (( SECONDS - last_renewal >= 60 )); then "
        'echo renewed >>"$RENEWALS"; echo "$SECONDS" >"$RENEWAL_STATE"; fi; }; '
        "started=$SECONDS; status=0; tier_b_site_wait_sql_extension || status=$?; "
        'echo "Elapsed: $((SECONDS - started)) status=$status"'
    )
    env["RENEWALS"] = str(tmp_path / "renewals")
    env["RENEWAL_STATE"] = str(tmp_path / "renewal-state")
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Elapsed: 1800 status=2" in result.stdout
    assert (
        result.stdout.splitlines().count(
            "SQL Server extension provisioning state: Creating (elapsed 0s)"
        )
        == 1
    )
    assert len(Path(env["RENEWALS"]).read_text().splitlines()) == 30


def test_site_sql_extension_active_for_over_thirty_minutes() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_DEADLINE=2400; CP_STALL_SECONDS=1200
cp_sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_sql_extension_state() {
  if (( SECONDS < 1860 )); then echo Creating; else echo Succeeded; fi
}
tier_b_site_wait_sql_extension
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Succeeded (elapsed 1860s)" in result.stdout


def test_site_stack_waits_for_active_sql_extension_before_applying() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_DEADLINE=2400; CP_STALL_SECONDS=1200
TIER_B_SITE_STACK=site; RG_SITE=rg
cp_sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_sql_extension_state() {
  if (( SECONDS < 1860 )); then echo Creating; else echo Succeeded; fi
}
cp_stack_up() { echo "apply at $SECONDS"; }
tier_b_site_wait_progress() { return 0; }
tier_b_site_stack_succeeded() { return 0; }
tier_b_site_apply_stack abcdef0-1 . params
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "apply at 1860" in result.stdout


def test_site_sql_extension_stalls_without_an_active_operation() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_DEADLINE=60; CP_SQL_EXTENSION_STALL_SECONDS=2
cp_sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_sql_extension_state() { echo unknown; }
tier_b_site_wait_sql_extension
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "SQL Server extension stalled" in result.stderr


def test_site_sql_extension_stalls_if_creating_does_not_change() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_DEADLINE=7200
cp_sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_sql_extension_state() { echo Creating; }
tier_b_site_wait_sql_extension
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 4, result.stdout + result.stderr
    assert "SQL Server extension stalled in state Creating." in result.stderr


@pytest.mark.parametrize(
    ("extension_state", "codes", "expected_status", "expected_applies"),
    [
        ("Creating", "HCRP409", 0, 5),
        ("Creating", "HCRP409, Conflict", 0, 5),
        ("Succeeded", "HCRP409", 1, 4),
    ],
)
def test_site_stack_retries_hcrp409_beyond_budget_while_sql_extension_is_active(
    extension_state: str, codes: str, expected_status: int, expected_applies: int
) -> None:
    command = f"""
source scripts/azure-ops.d/_tier_b_site.sh
CP_RUN_ID=r1a2b3c; CP_DEADLINE=$((SECONDS + 60)); TIER_B_SITE_STACK=site; RG_SITE=rg
attempts=0
tier_b_site_wait_sql_extension() {{ return 0; }}
tier_b_site_sql_extension_state() {{ echo {shlex.quote(extension_state)}; }}
cp_stack_up() {{ attempts=$((attempts + 1)); }}
tier_b_site_wait_progress() {{ return 0; }}
tier_b_site_stack_succeeded() {{ (( attempts >= 5 )); }}
tier_b_site_has_transient_failures() {{ TIER_B_SITE_TRANSIENT_CODES={shlex.quote(codes)}; }}
cp_az_retry_delay() {{ return 0; }}
status=0
tier_b_site_apply_stack abcdef0-1 . params || status=$?
echo "applies=$attempts"
exit "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    assert f"applies={expected_applies}" in result.stdout


def test_site_stack_stops_after_bounded_sql_extension_conflicts() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_DEADLINE=10000; TIER_B_SITE_STACK=site; RG_SITE=rg
attempts=0
cp_sleep() { SECONDS=$((SECONDS + 1)); }
tier_b_site_sql_extension_state() {
  if (( SECONDS % 2 == 0 )); then echo Creating; else echo Succeeded; fi
}
cp_stack_up() { attempts=$((attempts + 1)); SECONDS=$((SECONDS + 1)); }
tier_b_site_wait_progress() { return 0; }
tier_b_site_stack_succeeded() { return 1; }
tier_b_site_has_transient_failures() { TIER_B_SITE_TRANSIENT_CODES=HCRP409; }
cp_az_retry_delay() { return 0; }
status=0
tier_b_site_apply_stack abcdef0-1 . params || status=$?
echo "applies=$attempts"
exit "$status"
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "applies=6" in result.stdout
    assert "attempt 5." in result.stderr
    assert result.stdout.count("Tier B site stack deployment did not succeed.") == 1


def test_site_sql_extension_wait_preserves_interruption() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
CP_DEADLINE=$((SECONDS + 60))
cp_sleep() { return 75; }
tier_b_site_sql_extension_state() { echo Creating; }
tier_b_site_wait_sql_extension
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False, timeout=10
    )
    assert result.returncode == 75, result.stdout + result.stderr


def test_site_sql_extension_read_failure_does_not_print_response(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env bash
echo 'private extension settings' >&2
exit 1
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; RG_SITE=rg-test; "
        "CP_DEADLINE=$((SECONDS + 1800)); tier_b_site_wait_sql_extension"
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "Could not read the SQL Server extension state." in result.stderr
    assert "settings" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("code", "resource", "deadline", "conflicts", "applies", "success", "resumable"),
    [
        ("HCRP409", "sql-tb1a2b3c/WindowsAgent.SqlServer", False, 1, 2, True, False),
        ("HCRP409", "sql-tb1a2b3c/WindowsAgent.SqlServer", False, 2, 3, True, False),
        ("HCRP409", "sql-tb1a2b3c/WindowsAgent.SqlServer", False, 3, 4, True, False),
        ("Conflict", "flux", False, 1, 2, True, False),
        ("OperationInProgress", "fluxConfiguration", False, 1, 2, True, False),
        ("InvalidTemplate", "sql-tb1a2b3c/WindowsAgent.SqlServer", False, 1, 1, False, False),
        ("HCRP409", "sql-tb1a2b3c/WindowsAgent.SqlServer", True, 1, 1, True, True),
        ("HCRP409", "sql-tb1a2b3c/WindowsAgent.SqlServer", False, 4, 4, False, False),
    ],
)
def test_site_stack_retries_transient_operation_failures(
    tmp_path: Path,
    code: str,
    resource: str,
    deadline: bool,
    conflicts: int,
    applies: int,
    success: bool,
    resumable: bool,
) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
counter = Path(os.environ["APPLIES"])
if args[:3] == ["connectedmachine", "extension", "show"]:
    count = int(counter.read_text())
    reads = Path(os.environ["READS"])
    reads.write_text(str(int(reads.read_text()) + 1))
    print("Creating" if count == 1 and int(reads.read_text()) == 2 else "Succeeded")
elif args[:3] == ["stack", "group", "create"]:
    counter.write_text(str(int(counter.read_text()) + 1))
elif args[:3] == ["stack", "group", "show"]:
    print("/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/site")
elif args[:4] == ["deployment", "operation", "group", "list"]:
    print(json.dumps([{"properties": {
        "provisioningState": "Failed",
        "targetResource": {"resourceType": "Microsoft.HybridCompute/machines/extensions",
                           "resourceName": os.environ["RESOURCE"]},
        "statusMessage": {"error": {"code": os.environ["CODE"],
                                    "message": "private-operation-message-marker"}}
    }}]))
else:
    raise SystemExit(1)
""",
    )
    counter = tmp_path / "applies"
    counter.write_text("0", encoding="utf-8")
    reads = tmp_path / "reads"
    reads.write_text("0", encoding="utf-8")
    env.update(
        APPLIES=str(counter),
        READS=str(reads),
        CODE=code,
        RESOURCE=resource,
        EXPIRE=str(deadline).lower(),
        CONFLICTS=str(conflicts),
        RETRY_DELAYS=str(tmp_path / "retry-delays"),
        BASH_ENV=str(_wait_clock_hook(tmp_path)),
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        f"CP_RUN_ID={RUN}; TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; "
        "RG_SITE=rg-test; TIER_B_SITE_STACK=site; CP_DEADLINE=$((SECONDS + 1800)); "
        "cp_stack_up() { az stack group create; }; tier_b_site_wait_progress() { return 0; }; "
        'tier_b_site_stack_succeeded() { if [ "$(cat "$APPLIES")" -eq 1 ]; then '
        '[ "$EXPIRE" != true ] || CP_DEADLINE=$((SECONDS + 1)); fi; '
        '[ "$(cat "$APPLIES")" -gt "$CONFLICTS" ]; }; '
        'sleep() { echo "$1" >> "$RETRY_DELAYS"; SECONDS=$((SECONDS + $1)); }; '
        "status=0; tier_b_site_apply_stack abcdef0-1 . params || status=$?; "
        'printf "continuation=%s\\\\n" "$TIER_B_SITE_CONTINUATION"; exit "$status"'
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert (result.returncode == 0) == success, result.stdout + result.stderr
    assert int(counter.read_text()) == applies
    assert f"continuation={str(resumable).lower()}" in result.stdout
    assert ("SQL Server extension provisioning state: Creating" in result.stdout) == (applies >= 2)
    delays = Path(env["RETRY_DELAYS"])
    expected_delays = ["30", "60", "120"][: applies - 1]
    if applies >= 2:
        expected_delays[1:1] = ["5"] * 12
    assert (delays.read_text().splitlines() if delays.exists() else []) == expected_delays
    assert "private-operation-message-marker" not in result.stdout + result.stderr
    if applies > 1:
        assert f"Transient deployment failure ({code}), attempt 1." in result.stderr


def _make_platform_flux_pending(env: dict[str, str]) -> None:
    fake_az = Path(env["PATH"].split(os.pathsep)[0]) / "az"
    source = fake_az.read_text(encoding="utf-8")
    compliant = 'configurations = [{"name": "platform", "complianceState": "Compliant"}]'
    pending = """configurations = (
        [{
            "name": "platform",
            "complianceState": "Noncompliant",
            "statuses": [{
                "complianceState": "Noncompliant",
                "kind": "Kustomization",
                "namespace": "flux-system",
                "name": "platform",
                "statusConditions": [{
                    "type": "Ready",
                    "status": "False",
                    "reason": "ReconciliationFailed",
                    "message": "test reconciliation message",
                }],
            }],
        }]
        if os.environ.get("SITE_FAIL") == "platform-flux"
        else [{"name": "platform", "complianceState": "Compliant"}]
    )"""
    assert source.count(compliant) == 1
    fake_az.write_text(source.replace(compliant, pending), encoding="utf-8")
    fake_az.chmod(0o755)
    env["SITE_FAIL"] = "platform-flux"


@pytest.mark.parametrize(("failures", "expected_status"), [(2, 0), (4, 1)])
def test_site_stack_submission_and_async_conflicts_share_retry_budget(
    tmp_path: Path, failures: int, expected_status: int
) -> None:
    trace = tmp_path / "retry-trace"
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_DEADLINE=6000; RG_SITE=rg-test; TIER_B_SITE_STACK=site
submissions=0
tier_b_site_wait_sql_extension() { echo extension-wait >> "$1_TRACE"; }
cp_stack_up() {
  [ "$CP_STACK_EXTERNAL_RETRY" = true ] || return 91
  [ "${CP_AZ_RETRY_NO_REPLAY:-false}" = false ] || return 92
  submissions=$((submissions + 1))
  echo "apply $submissions" >> "$1_TRACE"
  (( submissions != 1 )) || return 75
}
tier_b_site_wait_progress() { return 0; }
tier_b_site_stack_succeeded() { (( submissions > $1_FAILURES )); }
tier_b_site_has_transient_failures() { return 0; }
sleep() { echo "delay $1" >> "$1_TRACE"; SECONDS=$((SECONDS + $1)); }
tier_b_site_apply_stack abcdef0-1 . params
""".replace("$1_TRACE", str(trace)).replace("$1_FAILURES", str(failures))
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    applies = failures + 1 if failures < 4 else 4
    assert trace.read_text().splitlines() == [
        value
        for attempt in range(1, applies + 1)
        for value in (
            ["extension-wait", f"apply {attempt}", f"delay {30 * 2 ** (attempt - 1)}"]
            if attempt < applies
            else ["extension-wait", f"apply {attempt}"]
        )
    ]


@pytest.mark.parametrize("kind", ["submission", "async"])
@pytest.mark.parametrize(("stop_attempt", "remaining"), [(1, 15), (2, 45), (3, 90)])
def test_site_retry_delay_exceeding_maximum_run_time_marks_resumable(
    tmp_path: Path, kind: str, stop_attempt: int, remaining: int
) -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_DEADLINE=10000; RG_SITE=rg-test; TIER_B_SITE_STACK=site
submissions=0
sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_wait_sql_extension() { return 0; }
cp_stack_up() {
  submissions=$((submissions + 1))
  if [ "$2" = submission ]; then
    if (( submissions == $3 )); then CP_DEADLINE=$((SECONDS + $4)); fi
    return 75
  fi
}
tier_b_site_wait_progress() { TIER_B_SITE_PROGRESS_OBSERVED=true; return 0; }
tier_b_site_stack_succeeded() { return 1; }
tier_b_site_has_transient_failures() {
  if (( submissions == $3 )); then CP_DEADLINE=$((SECONDS + $4)); fi
  return 0
}
tier_b_site_apply_stack abcdef0-1 . params
test "$TIER_B_SITE_CONTINUATION" = true
printf 'submissions=%s applied=%s\\n' "$submissions" "$TIER_B_SITE_STACK_APPLIED"
"""
    # Function positional parameters shadow the script arguments.
    command = (
        command.replace('"$2" = submission', f'"{kind}" = submission')
        .replace("$3", str(stop_attempt))
        .replace("$4", str(remaining))
    )
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Continue with" not in result.stdout
    assert f"submissions={stop_attempt} applied={str(kind == 'async').lower()}" in result.stdout


def test_site_retry_delay_error_is_not_treated_as_deadline() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
CP_RUN_ID=r1a2b3c; CP_DEADLINE=$((SECONDS + 1000)); RG_SITE=rg-test
tier_b_site_wait_sql_extension() { return 0; }
cp_stack_up() { return 75; }
cp_az_retry_delay() { return 1; }
tier_b_site_apply_stack abcdef0-1 . params
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert "Continue with" not in result.stdout


@pytest.mark.parametrize("extra_code", ["", "InvalidTemplate", "InvalidTemplate500"])
def test_site_transient_classifier_requires_every_failure_to_be_transient(
    extra_code: str,
) -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
TIER_B_SITE_SQL_VM_NAME=sql-tb1a2b3c; TIER_B_SITE_STACK=site; RG_SITE=rg-test
az() {
  echo /subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/site
}
cp_failed_operations() {
  printf 'Microsoft.KubernetesConfiguration/extensions\\tflux\\tConflict\\tConflict\\n'
  printf '%s\\t%s\\t%s\\t%s\\n' \\
    Microsoft.KubernetesConfiguration/fluxConfigurations platform Conflict OperationInProgress
  if [ -n "$1_EXTRA" ]; then
    status=BadRequest
    code="$1_EXTRA"
    if [ "$code" = InvalidTemplate500 ]; then status=500; code=InvalidTemplate; fi
    printf '%s\\t%s\\t%s\\t%s\\n' \\
      Microsoft.KubernetesConfiguration/fluxConfigurations platform "$status" "$code"
  fi
}
tier_b_site_has_transient_failures
""".replace("$1_EXTRA", extra_code)
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == (1 if extra_code else 0)


@pytest.mark.parametrize(
    ("inner_code", "expected_status"), [("Conflict", 0), ("InvalidTemplate", 1)]
)
def test_site_transient_classifier_reads_deployment_failure_inner_code(
    inner_code: str, expected_status: int
) -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
TIER_B_SITE_STACK=site; RG_SITE=rg-test
az() {
  if [[ "$*" == *"stack group show"* ]]; then
    echo /subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/site
  else
    cat <<'JSON'
[{"properties":{
  "provisioningState":"Failed",
  "targetResource":{"resourceType":"Microsoft.KubernetesConfiguration/extensions","resourceName":"flux"},
  "statusCode":"BadRequest",
  "statusMessage":{"error":{"code":"ResourceDeploymentFailure","details":[{"code":"INNER"}]}}
}}]
JSON
  fi
}
tier_b_site_has_transient_failures
"""
    result = subprocess.run(
        ["bash", "-c", command.replace("INNER", inner_code)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr


@pytest.mark.parametrize(
    ("extra_code", "expected_applies"),
    [("", 2), ("InvalidTemplate", 1), ("QuotaExceeded", 1), ("InternalServerError", 2)],
)
def test_site_apply_retries_flux_conflicts_once(extra_code: str, expected_applies: int) -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
CP_RUN_ID=r1a2b3c; CP_DEADLINE=10000; RG_SITE=rg-test; TIER_B_SITE_STACK=site
submissions=0
sleep() { :; }
tier_b_site_wait_sql_extension() { return 0; }
cp_stack_up() { submissions=$((submissions + 1)); return 0; }
tier_b_site_wait_progress() { TIER_B_SITE_PROGRESS_OBSERVED=true; return 0; }
tier_b_site_stack_succeeded() { (( submissions > 1 )); }
az() {
  echo /subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/site
}
cp_failed_operations() {
  printf 'Microsoft.KubernetesConfiguration/extensions\\tflux\\tConflict\\tConflict\\n'
  printf '%s\\t%s\\t%s\\t%s\\n' \\
    Microsoft.KubernetesConfiguration/fluxConfigurations platform Conflict OperationInProgress
  if [ -n "$1_EXTRA" ]; then
    printf '%s\\t%s\\t%s\\t%s\\n' \\
      Microsoft.KubernetesConfiguration/fluxConfigurations platform BadRequest "$1_EXTRA"
  fi
}
status=0
tier_b_site_apply_stack abcdef0-1 . params || status=$?
printf 'submissions=%s status=%s\\n' "$submissions" "$status"
""".replace("$1_EXTRA", extra_code)
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert f"submissions={expected_applies}" in result.stdout + result.stderr
    expected_status = 1 if extra_code in {"InvalidTemplate", "QuotaExceeded"} else 0
    assert f"status={expected_status}" in result.stdout
    if expected_status:
        assert result.stdout.count("Tier B site stack deployment did not succeed.") == 1
        assert "Transient deployment failure" not in result.stderr
    else:
        assert "Transient deployment failure (Conflict, OperationInProgress" in result.stderr


@pytest.mark.parametrize(
    ("source", "snapshot", "summary"),
    [
        ("tier_b_site_stack_progress", "deploying\\n[]", "stack state deploying, 0 operations"),
        (
            "tier_b_site_flux_progress",
            '[["platform","Succeeded","Noncompliant",[]]]',
            "Flux configurations compliant 0/1",
        ),
    ],
)
def test_site_stall_failure_report_retains_last_progress_and_time(
    tmp_path: Path, source: str, snapshot: str, summary: str
) -> None:
    env = _failure_report_environment(tmp_path)
    marker = tmp_path / "continuation"
    command = f"""
unset SECONDS; SECONDS=0
CP_DEADLINE=6000; CP_STALL_SECONDS=1200; CP_WAIT_INTERVAL=300
sleep() {{ SECONDS=$((SECONDS + $1)); }}
ready() {{ return 1; }}
{source}() {{ printf '%b\\n' '{snapshot}'; }}
tier_b_site_wait_progress "test wait" ready {source} all || :
SECONDS=$((SECONDS + 30))
tier_b_site_report_failure
"""
    result = _run_failure_report(env, command)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Wait failure:\nWait: test wait\nStop reason: stalled\n" in result.stdout
    assert f"Last observed progress: {summary}" in result.stdout
    assert "Last progress: 1230s ago; wait elapsed: 1200s." in result.stdout
    assert not marker.exists()


def test_platform_flux_deadline_reports_diagnostics_before_resumable_result(
    tmp_path: Path,
) -> None:
    env = _full_site_environment(tmp_path)
    _make_platform_flux_pending(env)
    env["BASH_ENV"] = str(_wait_clock_hook(tmp_path))
    env["CP_WAIT_INTERVAL"] = "999999"
    env["CP_STALL_SECONDS"] = "9000"
    env["CP_MAX_MINUTES"] = "110"
    result = subprocess.run(
        [
            "bash",
            str(ROOT / "deploy.sh"),
            "--subscription",
            "sub",
            "--location",
            "westeurope",
            "--resource-group",
            "rg-test",
            "--log-dir",
            str(tmp_path / "logs"),
            "--max-minutes",
            "110",
            "tier-b-site-up",
            RUN,
            "abcdef0-1",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 75, result.stderr + result.stdout
    headers = (
        "| Flux configuration | Object not compliant | Compliance | Condition |",
        "| Pod not ready | Phase | Reason | Message |",
        "| Flux object not ready | Ready | Message |",
        "| Warning event (UTC) | Object | Reason | Count | Message |",
    )
    continuation = (
        f"RESULT command=tier-b-site-up status=incomplete exit=75 "
        f'resume="tier-b-site-up {RUN} abcdef0-1"'
    )
    assert continuation in result.stdout
    for header in headers:
        assert header in result.stdout
        assert result.stdout.index(header) < result.stdout.index(continuation)
    assert "Kustomization flux-system/platform" in result.stdout


def test_failed_platform_flux_wait_reports_diagnostics_once_in_failure_report(
    tmp_path: Path,
) -> None:
    env = _full_site_environment(tmp_path)
    _make_platform_flux_pending(env)
    env["BASH_ENV"] = str(_wait_clock_hook(tmp_path))
    env["CP_WAIT_INTERVAL"] = "999999"
    env["ADVANCE_COMMAND_DEADLINE"] = "true"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Failed step: wait for platform Flux compliance" in result.stdout
    object_header = "| Flux configuration | Object not compliant | Compliance | Condition |"
    assert result.stdout.count(object_header) == 1
    assert result.stdout.count("| Pod not ready | Phase | Reason | Message |") == 1
    assert result.stdout.count("| Flux object not ready | Ready | Message |") == 1
    assert result.stdout.count("| Warning event (UTC) | Object | Reason | Count | Message |") == 1
    assert result.stdout.count("Kustomization flux-system/platform") == 1


@pytest.mark.parametrize(
    ("mode", "expected_stop", "resumable", "elapsed"),
    [
        ("stall", "stalled", False, 1200),
        ("progress", "stalled", False, 1800),
        ("deadline-progress", "deadline", True, 900),
        ("deadline-static", "deadline", True, 900),
        ("both", "stalled", False, 1200),
    ],
)
def test_site_progress_wait_returns_resumable_exit_at_deadline(
    tmp_path: Path, mode: str, expected_stop: str, resumable: bool, elapsed: int
) -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
cp_command_start tier-b-site-up "tier-b-site-up r1a2b3c abcdef0-1"
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_WAIT_INTERVAL=300; CP_STALL_SECONDS=1200
CP_DEADLINE=$((SECONDS + $1))
mode="$2"; n=0
sleep() { SECONDS=$((SECONDS + $1)); }
ready() { n=$((n + 1)); return 1; }
snapshot() {
  if [ "$n" = 3 ] && [[ "$mode" = *progress* ]]; then echo changed
  elif [ "$n" -gt 3 ] && [[ "$mode" = *progress* ]]; then echo changed
  else echo initial; fi
}
if tier_b_site_wait_progress test ready snapshot; then exit 90; fi
echo "stop=$TIER_B_SITE_WAIT_STOP elapsed=$SECONDS"
if [ "$TIER_B_SITE_WAIT_STOP" = deadline ]; then tier_b_site_continue "$CP_RUN_ID" abcdef0-1; fi
if [ "$TIER_B_SITE_CONTINUATION" = true ]; then exit 75; fi
"""
    deadline = 900 if mode.startswith("deadline") else (1201 if mode == "both" else 6000)
    result = subprocess.run(
        ["bash", "-c", command, "bash", str(deadline), mode],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (75 if resumable else 0), result.stderr + result.stdout
    assert f"stop={expected_stop} elapsed={elapsed}" in result.stdout
    result_lines = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    if resumable:
        assert result_lines == [
            "RESULT command=tier-b-site-up status=incomplete exit=75 "
            'resume="tier-b-site-up r1a2b3c abcdef0-1"'
        ]
    else:
        assert result_lines == ["RESULT command=tier-b-site-up status=ok exit=0"]
    if expected_stop == "deadline":
        assert resumable
    else:
        assert "last progress 1200s ago" in result.stdout


def test_site_continuation_state_is_set_by_helper() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_WAIT_INTERVAL=1; CP_STALL_SECONDS=30
CP_DEADLINE=$((SECONDS + 100))
sleep() { SECONDS=$((SECONDS + $1)); }
n=0
ready() { n=$((n + 1)); (( n >= 3 )); }
snapshot() { echo "$n"; }
tier_b_site_wait_progress first ready snapshot
CP_DEADLINE=$((SECONDS + 2))
ready() { return 1; }
snapshot() { echo static; }
tier_b_site_wait_progress second ready snapshot || :
tier_b_site_continue "$CP_RUN_ID" abcdef0-1
printf 'continuation=%s\\n' "$TIER_B_SITE_CONTINUATION"
"""
    result = subprocess.run(
        ["bash", "-c", command, "bash"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "continuation=true" in result.stdout


def test_site_flux_terminal_state_fails_without_continuation() -> None:
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
CP_DEADLINE=$((SECONDS + 300)); CP_STALL_SECONDS=1
ready() { return 1; }
tier_b_site_flux_progress() { echo '[["platform","Failed","Noncompliant",[]]]'; }
tier_b_site_wait_progress Flux ready tier_b_site_flux_progress all
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    assert "Flux failed:" in result.stdout
    assert "stalled" not in result.stdout
    assert "Continue with" not in result.stdout


def test_site_image_stall_uses_increasing_high_water_marks(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
print("notice on stderr", file=sys.stderr)
if "--query" in sys.argv:
    print("Accepted")
else:
    path = Path(os.environ["READS"])
    count = int(path.read_text())
    path.write_text(str(count + 1))
    values = [(42, 500), (43, 500), (42, 510), (43, 500), (43, 510)]
    percent, size = values[min(count, len(values) - 1)]
    print(json.dumps({"properties": {"provisioningState": "Accepted", "status": {
        "progressPercentage": percent, "downloadStatus": {"downloadSizeInMB": size}
    }}}))
""",
    )
    reads = tmp_path / "reads"
    reads.write_text("0")
    env["READS"] = str(reads)
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
unset SECONDS; SECONDS=0
CP_WAIT_INTERVAL=300; CP_STALL_SECONDS=1; CP_IMAGE_PROGRESS_INTERVAL=99999
CP_DEADLINE=$((SECONDS + 6000))
sleep() { SECONDS=$((SECONDS + $1)); }
tier_b_site_wait_image image
"""
    result = subprocess.run(
        ["bash", "-c", command],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert re.search(
        r"progress 43 percent, downloaded 510 MB; last progress 180[0-2]s ago "
        r"\(240[0-2]s elapsed\)",
        result.stdout,
    )
    assert "notice on stderr" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("mode", "stop", "resumable", "elapsed"),
    [
        ("success", "", False, 1800),
        ("final", "stalled", False, 600),
        ("limit", "deadline", True, 900),
        ("timestamp", "deadline", True, 900),
        ("start-time", "deadline", True, 900),
        ("short-duration", "deadline", True, 900),
        ("recent-long-duration", "deadline", True, 900),
        ("continuation-duration", "deadline", True, 900),
        ("bad-duration", "deadline", True, 900),
        ("deadline", "deadline", True, 900),
        ("terminal", "terminal", False, 0),
    ],
)
@pytest.mark.parametrize("wait", ["resume", "apply"])
def test_site_stack_active_operations(
    tmp_path: Path, mode: str, stop: str, resumable: bool, elapsed: int, wait: str
) -> None:
    """Active stack operations remain progress regardless of age, without message output."""
    resource_id = (
        "/subscriptions/private-subscription/resourceGroups/private-group/"
        "providers/Microsoft.Resources/deployments/nested"
    )
    operations = [
        {
            "operationId": "private-operation-id",
            "properties": {
                "provisioningState": "Failed" if mode == "terminal" else "Succeeded",
                "targetResource": {
                    "id": resource_id,
                    "resourceType": "Microsoft.Resources/deployments",
                    "resourceName": "nested",
                },
                "duration": "PT30S",
                "statusCode": "BadRequest",
                "statusMessage": {"error": {"message": "PRIVATE MESSAGE MUST NOT APPEAR"}},
            },
        }
    ]
    durations = {
        "recent-long-duration": "PT1H2M3.4567S",
        "continuation-duration": "P1DT2H",
        "bad-duration": "not-an-ISO-duration",
        "short-duration": "PT45S",
    }
    timestamps = {
        "timestamp": "1970-01-01T02:33:19.0000000+00:00",
        "recent-long-duration": "1970-01-01T05:33:10.0000000+00:00",
        "continuation-duration": "1970-01-01T05:33:19.0000000+00:00",
        "bad-duration": "1970-01-01T05:33:19.0000000+00:00",
        "short-duration": "1970-01-01T05:33:19.0000000+00:00",
    }
    start_times = {"start-time": "1970-01-01T01:33:20.0000000+00:00"}
    active_operations = [
        {
            "operationId": f"private-operation-{index}",
            "properties": {
                "provisioningState": (
                    "Failed" if mode == "terminal" else "Succeeded" if mode == "final" else state
                ),
                "startTime": start_times.get(mode, ""),
                "timestamp": timestamps.get(mode, ""),
                "duration": durations.get(mode, "PT30S"),
                "statusCode": "BadRequest" if mode == "terminal" else "Accepted",
                "statusMessage": {"error": {"message": "PRIVATE MESSAGE MUST NOT APPEAR"}},
                "targetResource": {
                    "id": f"/subscriptions/private-subscription/resources/private-{index}",
                    "resourceType": "Microsoft.KubernetesConfiguration/extensions",
                    "resourceName": "parent/"
                    + {
                        1: "eyJ" + "x" * 20,
                        2: "10.20.30.40",
                        3: "x" * 60,
                    }.get(index, f"extension-{index}-12345678-1234-1234-1234-123456789abc"),
                },
            },
        }
        for index, state in enumerate(
            ["Running", "Accepted", "Creating", "Updating", "Installing", "NotStarted"]
        )
    ]
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
cp_command_start tier-b-site-up "tier-b-site-up r1a2b3c abcdef0-1"
unset SECONDS; SECONDS=0
CP_RUN_ID=r1a2b3c; CP_WAIT_INTERVAL=300; CP_STALL_SECONDS=600
CP_DEADLINE=6000; TIER_B_SITE_STACK=site; RG_SITE=rg-test
mode="$1"; wait="$2"
if [ "$mode" != success ] && [ "$mode" != final ] && [ "$mode" != terminal ]; then
  CP_DEADLINE=900
fi
date() { echo 20000; }
sleep() { SECONDS=$((SECONDS + $1)); }
cp_stack_up() { return 0; }
tier_b_site_wait_sql_extension() { return 0; }
tier_b_site_has_transient_failures() { return 1; }
az() {
  case "$*" in
    *provisioningState*)
      if [ "$mode" = success ] && (( SECONDS >= 1800 )); then echo Succeeded
      elif [ "$mode" = terminal ]; then echo Failed
      else echo Deploying; fi ;;
    *deploymentId*) echo DEPLOYMENT_ID ;;
    *"--name nested"*) printf '%s\\n' 'ACTIVE_OPERATIONS' ;;
    *"deployment operation group list"*) printf '%s\\n' 'OPERATIONS' ;;
    *) return 99 ;;
  esac
}
status=0
if [ "$wait" = resume ]; then tier_b_site_wait_stack abcdef0-1 || status=$?
else tier_b_site_apply_stack abcdef0-1 . params || status=$?; fi
printf 'stop=%s elapsed=%s status=%s\\n' "$TIER_B_SITE_WAIT_STOP" "$SECONDS" "$status"
if [ "$TIER_B_SITE_CONTINUATION" = true ]; then exit 75; fi
"""
    command = (
        command.replace("DEPLOYMENT_ID", resource_id.replace("nested", "site"))
        .replace("ACTIVE_OPERATIONS", json.dumps(active_operations))
        .replace("OPERATIONS", json.dumps(operations))
    )
    result = subprocess.run(
        ["bash", "-c", command, "bash", mode, wait],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (75 if resumable else 0), result.stdout + result.stderr
    status = (
        0 if mode == "success" or resumable else 4 if stop == "stalled" and wait == "resume" else 1
    )
    assert f"stop={stop} elapsed={elapsed} status={status}" in result.stdout
    result_lines = [line for line in result.stdout.splitlines() if line.startswith("RESULT ")]
    if resumable:
        assert result_lines == [
            "RESULT command=tier-b-site-up status=incomplete exit=75 "
            'resume="tier-b-site-up r1a2b3c abcdef0-1"'
        ]
    else:
        assert result_lines == ["RESULT command=tier-b-site-up status=ok exit=0"]
    if mode not in {"success", "final"}:
        assert "| Resource type | Name | Provisioning state | Duration | Status code |" in (
            result.stdout
        )
        assert "extension-0-<id>" in result.stdout
        assert ("BadRequest" if mode == "terminal" else "Accepted") in result.stdout
        assert all(mask in result.stdout for mask in ("<token>", "<ip>", "<data>"))
    if mode in {
        "success",
        "limit",
        "deadline",
    }:
        progress = [line for line in result.stdout.splitlines() if line.startswith("Waiting for")]
        assert progress
        assert "extension-0-<id> Running 300s" in progress[0]
        assert "extension-4-<id> Installing 300s" in progress[0]
        assert "extension-5" not in progress[0]
    for private in (
        "PRIVATE MESSAGE",
        "private-subscription",
        "private-group",
        "private-operation",
        "12345678-1234-1234-1234-123456789abc",
        "parent/",
        "eyJ" + "x" * 20,
        "10.20.30.40",
        "x" * 60,
    ):
        assert private not in result.stdout + result.stderr


def test_failed_stack_after_wait_reports_operation_details_and_stack_errors(tmp_path: Path) -> None:
    errors = {
        "error": {"code": "DeploymentFailed", "message": "PRIVATE STACK MESSAGE"},
        "failedResources": [
            {
                "id": "/subscriptions/sub/providers/Microsoft.Example/widgets/widget-a",
                "error": {"code": "ResourceFailed", "message": "PRIVATE RESOURCE MESSAGE"},
            }
        ],
    }
    env = _failure_report_environment(tmp_path, stack_state="Failed", stack_error=errors)
    env["REPORT_DEPLOYMENT_OPERATIONS"] = json.dumps(
        [
            {
                "properties": {
                    "provisioningState": "Failed",
                    "targetResource": {
                        "resourceType": "Microsoft.Example/widgets",
                        "resourceName": "widget-a",
                    },
                    "statusCode": "BadRequest",
                    "statusMessage": {
                        "error": {
                            "code": "OperationFailed",
                            "message": "PRIVATE OP MESSAGE 11111111-2222-4333-8444-555555555555",
                        }
                    },
                }
            }
        ]
    )
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
CP_RUN_ID=r1a2b3c; RG_SITE=rg-test; TIER_B_SITE_STACK=cp-tierb-site-r1a2b3c
TIER_B_SITE_STACK_DETAILS='{"rows":"Microsoft.Example/widgets\\twidget-a\\tFailed\\t30s\\tBadRequest"}'
tier_b_site_report_stack_operations
tier_b_site_report_failure
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "| Resource type | Name | Provisioning state | Duration | Status code |" in result.stdout
    assert "| Stack error code |" in result.stdout
    assert "| DeploymentFailed |" in result.stdout
    assert "| Failed resource | Code |" in result.stdout
    assert "| widgets/widget-a | ResourceFailed |" in result.stdout
    assert "| Resource type | Name | Status | Code |" in result.stdout
    assert "| BadRequest | OperationFailed |" in result.stdout
    assert "PRIVATE STACK MESSAGE" not in result.stdout
    assert "PRIVATE RESOURCE MESSAGE" not in result.stdout
    assert result.stdout.count("| Resource type | Name | Status | Code | Message |") == 1
    assert "PRIVATE OP MESSAGE <id>" in result.stdout
    assert "11111111-2222-4333-8444-555555555555" not in result.stdout


def test_site_progress_snapshots_ignore_order_messages_and_stderr(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
print("private warning", file=sys.stderr)
args = sys.argv[1:]
if args[:3] == ["stack", "group", "show"]:
    print("Deploying" if "provisioningState" in args else
          "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/deployments/site")
elif args[:4] == ["deployment", "operation", "group", "list"]:
    operations = [
        {"operationId": "a", "properties": {"provisioningState": "Running"}},
        {"operationId": "b", "properties": {"provisioningState": "Succeeded"}},
    ]
    if Path(os.environ["REVERSE"]).exists():
        operations.reverse()
    print(json.dumps(operations))
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    message = "another secret" if Path(os.environ["REVERSE"]).exists() else "secret"
    print(json.dumps([{"name": "platform", "complianceState": "Noncompliant", "statuses": [{
        "name": "platform", "statusConditions": [{"type": "Ready", "status": "False",
                                                    "message": message}]
    }]}]))
else:
    raise SystemExit(90)
""",
    )
    env["REVERSE"] = str(tmp_path / "reverse")
    command = """
source scripts/azure-ops.d/_tier_b_site.sh
TIER_B_SITE_STACK=site; TIER_B_SITE_CLUSTER=cluster; RG_SITE=rg-test
a="$(tier_b_site_stack_progress)"; x="$(tier_b_site_flux_progress all)"
touch "$REVERSE"
b="$(tier_b_site_stack_progress)"; y="$(tier_b_site_flux_progress all)"
[ -n "$a" ] && [ -n "$x" ] && [ "$a" = "$b" ] && [ "$x" = "$y" ]
"""
    result = subprocess.run(
        ["bash", "-c", command], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "private" not in result.stdout + result.stderr


def test_standalone_diagnostics_continues_when_proxy_cannot_start(tmp_path: Path) -> None:
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json
import sys

args = sys.argv[1:]
if args[:2] == ["extension", "show"]:
    name = args[args.index("--name") + 1]
    print({
        "aksarc": "1.5.117",
        "connectedk8s": "1.11.6",
        "k8s-configuration": "2.3.0",
        "k8s-extension": "1.9.5",
        "connectedmachine": "3.1.0",
    }[name])
elif args[:3] == ["stack", "group", "show"]:
    print("Succeeded")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print("[]")
elif args[:2] == ["connectedk8s", "show"]:
    print("Connected")
elif args[:2] == ["connectedk8s", "proxy"]:
    raise SystemExit(1)
else:
    raise SystemExit(90)
""",
    )
    env["TMPDIR"] = str(temporary)
    fake_ps = Path(env["PATH"].split(os.pathsep)[0]) / "ps"
    fake_ps.write_text("#!/usr/bin/env python3\nraise SystemExit(1)\n", encoding="utf-8")
    fake_ps.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-diagnostics.sh"), RUN],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    assert "The cluster state could not be read through the cluster-connect proxy." in result.stdout
