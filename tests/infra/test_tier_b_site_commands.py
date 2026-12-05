"""Tests for the Azure Local site lifecycle commands."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RUN = "r1a2b3c"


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
    }


def _full_site_environment(tmp_path: Path, *, fail: str = "") -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    state_file = tmp_path / "site-state.json"
    state_file.write_text(
        json.dumps(
            {
                "site_state": "absent",
                "configured": False,
                "image": False,
                "disk": False,
                "token": False,
                "key_vault_values": [],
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
            print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
            raise SystemExit(3)
        status = state["site_state"]
    else:
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
    if query == "provisioningState":
        output(status)
    elif query == "tags.generation":
        output("generation-1")
    elif query == "parameters.configureCluster.value":
        output(str(state["configured"]).lower())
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
    else:
        output({})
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
                output("Succeeded")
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
elif args[:2] == ["vm", "run-command"] and args[2:3] == ["invoke"]:
    if os.environ.get("SITE_FAIL") == "release":
        output({"value": []})
    else:
        release = {
            "platformRepository": "registry.azurecr.io/platform",
            "releaseRepository": "registry.azurecr.io/releases",
            "platformArtefact": {},
            "releaseArtefact": {},
            "platformPublicKey": "release-key",
            "releasePublicKey": "platform-key",
        }
        message = "[stdout]\\n" + json.dumps(release) + "\\n\\n[stderr]\\n"
        output({"value": [{"code": "ProvisioningState/succeeded", "message": message}]})
elif args[:3] == ["stack", "group", "create"]:
    parameter_arg = option("--parameters")
    parameter_file = Path(parameter_arg.removeprefix("@"))
    parameters = json.loads(parameter_file.read_text())
    state["site_state"] = "Succeeded"
    state["configured"] = parameters["parameters"]["configureCluster"]["value"]
    save()
elif args[:2] == ["resource", "list"]:
    output([])
elif args[:2] == ["rest", "--method"]:
    url = option("--url")
    body_file = Path(option("--body").removeprefix("@"))
    body = json.loads(body_file.read_text())
    if "/secrets/" in url:
        state["key_vault_values"].append(body["properties"]["value"])
        Path(os.environ["SECRET_VALUES"]).write_text(json.dumps(state["key_vault_values"]))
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
    output([{"kubernetesVersion": "1.33.5"}])
elif args[:2] == ["k8s-extension", "extension-types"]:
    output([{"version": "1.0.0"}])
elif args[:3] == ["connectedmachine", "extension", "image"]:
    output([{"version": "1.1.3518.465"}])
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
    output([{"name": "platform", "complianceState": "Compliant"}])
elif args[:2] == ["aksarc", "show"]:
    output("Succeeded")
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
import sys
if os.environ.get("SITE_FAIL") == "bicep":
    raise SystemExit(7)
parameters = {
    "parameters": {
        "configureCluster": {"value": os.environ["CP_CONFIGURE_CLUSTER"] == "true"}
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
        print(base64.b64encode(secret.get("tls.crt", b"").encode()).decode())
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
    sys.stdin.read()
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
import sys
from pathlib import Path

args = sys.argv[1:]
with Path(__import__("os").environ["OPENSSL_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
target = Path(args[args.index("-out") + 1])
if args[0] == "ecparam":
    target.write_text("FAKE_OPERATOR_CA_PRIVATE_KEY")
elif args[0] == "req":
    target.write_text("FAKE_OPERATOR_CA_CERT")
elif args[0] == "genpkey":
    target.write_text("FAKE_SIGNING_PRIVATE_KEY")
elif args[0] == "pkey":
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
        "AZ_LOG": str(tmp_path / "az.jsonl"),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "SITE_STATE": str(state_file),
        "SECRET_VALUES": str(tmp_path / "secret-values.json"),
        "KUBE_STATE": str(kube_state),
        "KUBE_VALUES": str(tmp_path / "kube-values.json"),
        "KUBECTL_LOG": str(tmp_path / "kubectl.jsonl"),
        "OPENSSL_LOG": str(tmp_path / "openssl.jsonl"),
        "SSH_LOG": str(tmp_path / "ssh-keygen.jsonl"),
        "TMPDIR": str(temporary),
        "SITE_FAIL": fail,
        "CP_WAIT_INTERVAL": "1",
    }


def _site_down_environment(tmp_path: Path, resources: list[dict[str, object]]) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    az = fakebin / "az"
    az.write_text(
        """#!/usr/bin/env python3
import json, sys
args = sys.argv[1:]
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
        print("ERROR: (DeploymentStackNotFound) not found", file=sys.stderr)
        raise SystemExit(3)
elif args[:2] == ["resource", "list"]:
    print(json.dumps(json.loads(__import__("os").environ["SITE_RESOURCES"])))
elif args[:2] == ["disk", "show"]:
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
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "SITE_RESOURCES": json.dumps(resources),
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
        or call[:2] == ["rest", "--method"]
        or call[:2] == ["disk", "create"]
        or call[:3] == ["acr", "token", "create"]
        or call[:2] in (["vm", "start"], ["vm", "deallocate"])
        for call in calls
    )
    assert not list(Path(env["TMPDIR"]).iterdir())


def test_tier_b_site_up_creates_configured_site_and_reuses_it_without_leaking_secrets(
    tmp_path: Path,
) -> None:
    env = _full_site_environment(tmp_path)
    command = ["bash", str(ROOT / "scripts/azure-ops.d/tier-b-site-up.sh"), RUN, "abcdef0-1"]
    first = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert first.returncode == 0, first.stderr + first.stdout
    assert "Flux platform: Compliant" in first.stdout
    state = json.loads(Path(env["SITE_STATE"]).read_text())
    assert state["site_state"] == "Succeeded"
    assert state["configured"] is True
    assert len(state["key_vault_values"]) == 1
    assert not list(Path(env["TMPDIR"]).iterdir())

    calls_before = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    secret_writes = [
        call
        for call in calls_before
        if call[:3] == ["rest", "--method", "put"]
        and "/secrets/tierb-r1a2b3c-sql?" in call[call.index("--url") + 1]
    ]
    assert len(secret_writes) == 1
    assert any(
        call[:2] == ["resource", "show"]
        and call[call.index("--resource-type") + 1] == "Microsoft.ExtendedLocation/customLocations"
        for call in calls_before
    )
    assert not any(call[:2] == ["customlocation", "show"] for call in calls_before)
    second = subprocess.run(command, env=env, capture_output=True, text=True, check=False)
    assert second.returncode == 0, second.stderr + second.stdout
    assert "Tier B site stack: cp-tierb-site-r1a2b3c" in second.stdout
    assert "Flux platform: Compliant" in second.stdout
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
    assert "FAKE_REGISTRY_TOKEN_PASSWORD" not in logs
    assert "FAKE_SQL_IMAGE_SAS" not in logs
    assert "FAKE_OPERATOR_CA_PRIVATE_KEY" not in logs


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
        "1.0.0",
        "1.1.3518.465",
    ]


def test_pinned_extension_versions_use_documented_cli_commands(tmp_path: Path) -> None:
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["aksarc", "get-versions"]:
    print('[{"kubernetesVersion":"1.33.5"}]')
elif args[:4] == ["k8s-extension", "extension-types", "list-versions-by-location", "--location"]:
    print('[{"version":"1.0.0"}]')
elif args[:4] == ["connectedmachine", "extension", "image", "list"]:
    print('[{"version":"1.1.3518.465"}]')
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; "
        "tier_b_site_check_versions westeurope "
        "/subscriptions/sub/customLocations/jumpstart"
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
    env = _environment(
        tmp_path,
        """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["AZ_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args[:2] == ["aksarc", "get-versions"]:
    print('[{"kubernetesVersion":"1.33.4"},{"kubernetesVersion":"1.33.3"}]')
else:
    raise SystemExit(90)
""",
    )
    command = (
        "source scripts/azure-ops.d/_tier_b_site.sh; "
        "RG_SITE=rg-test; "
        "tier_b_site_check_versions westeurope "
        "/subscriptions/sub/customLocations/jumpstart"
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
    assert "1.33.4" in result.stdout
    assert "1.33.3" in result.stdout
    calls = [json.loads(line) for line in Path(env["AZ_LOG"]).read_text().splitlines()]
    assert len(calls) == 1
    assert all(call[0] not in {"rest", "stack", "disk"} for call in calls)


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


def test_running_stack_wait_near_deadline_prints_continuation(tmp_path: Path) -> None:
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
    assert f"Continue with /azure tier-b-site-up {RUN} abcdef0-1" in result.stdout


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
    env = _site_down_environment(tmp_path, [resource])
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
    print("https://storage.invalid/disk.vhdx?sig=private-test-sas")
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
        print('{"properties":{"provisioningState":"Creating"}}')
    else:
        state_file = Path(os.environ["IMAGE_STATE"])
        count = int(state_file.read_text()) + 1 if state_file.exists() else 1
        state_file.write_text(str(count))
        print("Succeeded" if count >= 2 else "Creating")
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
