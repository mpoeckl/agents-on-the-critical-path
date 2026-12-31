"""Precondition tests for the Tier B end-to-end command."""

# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.infra.test_platform_layer import (
    hold_build_machine_lease,
    release_build_machine_lease,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/azure-ops.d/tier-b-e2e.sh"
RUN = "r1a2b3c"


def _function(name: str) -> str:
    source = SCRIPT.read_text(encoding="utf-8")
    return source.split(f"{name}() {{", 1)[1].split("\n}\n", 1)[0]


@pytest.fixture
def environment(tmp_path: Path) -> dict[str, str]:
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    (fakebin / "timeout").write_text(
        """#!/usr/bin/env bash
if [[ "$*" == *"tier-b-status.sh"* ]]; then
  if [[ "${FAIL_PRECONDITION:-}" == host ]]; then echo deploying; else echo deployed; fi
  exit 0
fi
exec /usr/bin/timeout "$@"
""",
        encoding="utf-8",
    )
    (fakebin / "timeout").chmod(0o755)
    (fakebin / "az").write_text(
        """#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
fail = os.environ.get("FAIL_PRECONDITION", "")
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default
def emit(value):
    print(value if isinstance(value, str) else json.dumps(value))

if args[:2] == ["account", "show"]:
    emit("subscription")
elif args[:2] == ["resource", "list"]:
    emit([])
elif args[:3] == ["role", "assignment", "list"]:
    emit([])
elif args[:3] == ["stack", "group", "show"]:
    name, query = option("--name"), option("--query")
    if query == "provisioningState":
        value = "Failed" if fail == name.removeprefix("cp-") else "Succeeded"
        if fail == "site" and name.startswith("cp-tierb-site-"): value = "Failed"
        if fail == "platform" and name == "cp-platform": value = "Failed"
        if fail == "cloud" and name == "cp-cloud": value = "Failed"
        emit(value)
    elif query == "parameters.configureCluster.value":
        emit("false" if fail == "unconfigured" else "true")
    elif query == "parameters.releasesSuspended.value":
        emit("true" if fail == "suspended" else "false")
    elif query == "tags.generation":
        emit("generation-1")
    elif query and query.startswith("outputs."):
        key = query.removeprefix("outputs.").removesuffix(".value")
        values = {
            "clusterConfigurationApplied": fail != "unconfigured",
            "platformVnetId": "/subscriptions/sub/resourceGroups/rg-test/vnet",
            "resolverInboundIp": "10.40.0.4",
            "keyVaultId": "/subscriptions/sub/resourceGroups/rg-test/vaults/test",
            "logAnalyticsWorkspaceId": "/subscriptions/sub/resourceGroups/rg-test/workspaces/logs",
            "keyVaultName": "test-vault",
            "privateEndpointPrefix": "10.40.0.0/24",
            "serviceBusHost": "bus.servicebus.windows.net",
            "queueIds": {"queue": "/subscriptions/sub/queues/test"},
            "registryLoginServer": "registry.azurecr.io",
            "registryDataHost": "registry.data.azurecr.io",
            "pullTokenName": "pull-token",
            "buildMachineName": "buildmachine",
            "buildIdentityPrincipalId": "11111111-2222-4333-8444-555555555555",
        }
        print(json.dumps(values[key]))
    else:
        emit({"tags": {"createdAt": "2026-12-01T00:00:00Z"}})
elif args[:3] == ["stack", "group", "list"]:
    if fail == "site-list-error": raise SystemExit(1)
    emit([{"name": "cp-site-r0a0b0c"}] if fail == "other-site" else [])
elif args[:2] == ["group", "show"]:
    emit({"cpAzureLocalProviderObjectId": "11111111-2222-4333-8444-555555555555",
          "cpKubernetesRuntimeObjectId": "66666666-7777-4888-8999-aaaaaaaaaaaa"})
elif args[:2] == ["connectedk8s", "show"]:
    emit("Connected")
elif args[:2] == ["vm", "get-instance-view"]:
    emit("PowerState/deallocated")
elif args[:3] == ["vm", "run-command", "show"]:
    print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
    raise SystemExit(1)
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    compliance = "NonCompliant" if fail == "flux" else "Compliant"
    emit([{"name": "platform", "complianceState": compliance}])
else:
    emit({})
""",
        encoding="utf-8",
    )
    (fakebin / "az").chmod(0o755)
    return os.environ | {
        "PATH": f"{fakebin}:{os.environ['PATH']}",
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "westeurope",
        "CP_BUILD_MACHINE_LEASE_DIR": str(tmp_path / "build-machine-leases"),
        "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
        "CP_WAIT_INTERVAL": "0",
    }


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("host", "must report deployed"),
        ("site", "site stack must have succeeded"),
        ("unconfigured", "must have its release configuration"),
        ("suspended", "releases must be resumed"),
        ("platform", "platform stack must have succeeded"),
        ("cloud", "cloud-zone stack must have succeeded"),
        ("flux", "Flux configuration must be Compliant"),
        ("other-site", "queues are shared"),
        ("site-list-error", "release configurations could not be checked"),
    ],
)
def test_refuses_unmet_preconditions(
    environment: dict[str, str],
    failure: str,
    message: str,
) -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=environment | {"FAIL_PRECONDITION": failure},
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert message in result.stdout
    assert result.stderr == ""


def _full_environment(
    environment: dict[str, str],
    tmp_path: Path,
    *,
    fail_submission: bool = False,
    fail_flow: bool = False,
    stall_flow: bool = False,
    fail_test_configuration: str = "",
    previous_test_run: str = "",
    build_running: bool = False,
    build_power_states: list[str] | None = None,
    submission_failures: int = 0,
    sleep_advance: int = 600,
) -> tuple[dict[str, str], Path]:
    fakebin = Path(environment["PATH"].split(":")[0])
    state_file = tmp_path / "e2e-state.json"
    state_file.write_text(
        '{"updates":[],"assignments":[],"build_running":'
        + json.dumps(build_running)
        + ',"build_power_states":'
        + json.dumps(build_power_states or [])
        + ',"previous_test_run":"'
        + previous_test_run
        + '","proxy_stopped":false,'
        '"e2e_created":false,"cleanup_created":false,"cleanup_logs":false,'
        '"test_run":"","submission_attempts":0,"events":[]}',
        encoding="utf-8",
    )
    (fakebin / "sleep").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (fakebin / "sleep").chmod(0o755)
    (fakebin / "python").write_text(
        """#!/usr/bin/env python3
import importlib.util
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

if len(sys.argv) > 1 and sys.argv[1].endswith("/ingress_load_balancer.py"):
    spec = importlib.util.spec_from_file_location("ingress", sys.argv[1])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    clock = [0.0]
    module.time = SimpleNamespace(monotonic=lambda: clock[0],
        sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    sys.exit(module.main(Path(sys.argv[2]), sys.argv[3]))
os.execv(sys.executable, [sys.executable, *sys.argv[1:]])
""",
        encoding="utf-8",
    )
    (fakebin / "python").chmod(0o755)
    bash_env = tmp_path / "bash-env"
    bash_env.write_text(
        "unset SECONDS; SECONDS=0\n"
        "sleep() {\n"
        '  if [[ "$0" == */user_token_keys.sh ]]; then\n'
        '    /bin/sleep "$@"\n'
        '  elif [[ "${STALL_FLOW:-0}" == 1 && " ${FUNCNAME[*]} " == *" run_flow "* ]]; then\n'
        "    CP_DEADLINE=$((SECONDS + 1500))\n"
        '  elif [[ "${STALL_FLOW:-0}" == 1 ]]; then\n'
        "    SECONDS=$((SECONDS + ${1:-0}))\n"
        "  else\n"
        f"    SECONDS=$((SECONDS + {sleep_advance}))\n"
        "  fi\n"
        "}\n",
        encoding="utf-8",
    )
    (fakebin / "kubectl").write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
if "get --raw=/readyz" in " ".join(args):
    ready = Path(os.environ["FAKE_PROXY_READY"])
    deadline = time.monotonic() + 60
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    raise SystemExit(0 if ready.exists() else 1)
state_file = Path(os.environ["FAKE_STATE"])
state = json.loads(state_file.read_text())
def save():
    state_file.write_text(json.dumps(state))
def emit(value):
    print(value if isinstance(value, str) else json.dumps(value))

if "get pods --all-namespaces" in " ".join(args) and os.environ.get(
    "FAIL_TEST_CONFIGURATION"
):
    state["events"].append("cluster-diagnostics")
    save()
    emit({"items":[{"metadata":{"namespace":"tier-a-tests","name":"release-pod"},
                    "status":{"phase":"Pending","reason":"PodNotReady",
                              "message":"ReleasePodNotReady"}}]})
    raise SystemExit(0)

if "get services" in " ".join(args):
    emit({"items": ([{"metadata":{"name":"istio-ingressgateway"},
                      "spec":{"type":"LoadBalancer",
                              "externalTrafficPolicy":"Local"}}]
                    if "istio-ingress" in args else [])})
elif "get service istio-ingressgateway" in " ".join(args):
    emit({"spec":{"ports":[{"name":"https","port":8443}],
                  "externalTrafficPolicy":"Local"},
          "status":{"loadBalancer":{"ingress":[
              {"ip":os.environ.get("INGRESS_ADDRESS", "10.10.0.20")}]}}})
elif "get endpointslices.discovery.k8s.io" in " ".join(args):
    emit({"items":[{"endpoints":[{"addresses":["10.10.0.101"],
                                 "conditions":{"ready":True}}]}]})
elif "get daemonsets" in " ".join(args) or "get deployments" in " ".join(args):
    speaker = "daemonsets" in args
    emit({"items":[{"metadata":{
        "name":"arcnetworking-metallb-" + ("speaker" if speaker else "controller"),
        "generation":1},"spec":{"replicas":1},"status":{"observedGeneration":1,
        "desiredNumberScheduled":1,"numberReady":1,"readyReplicas":1}}]})
elif "get pods" in " ".join(args) and "kube-system" in args:
    emit({"items":[]})
elif "get cronjob tier-a-e2e" in " ".join(args):
    emit({"spec":{"jobTemplate":{"spec":{"template":{"spec":{"containers":[
        {"name":"e2e","image":"test-image","env":[
            {"name":"SITE_TEST_RUN","value":""},
            {"name":"TIER_A_E2E_MODE","value":"flow"},
            {"name":"TIER_A_E2E_STARTED_AT","value":""},
            {"name":"TIER_A_E2E_RECORD_ID","value":""}
        ]}
    ]}}}}}})
elif "get cronjob sample-commit" in " ".join(args):
    emit({"spec":{"jobTemplate":{"spec":{"template":{"spec":{"containers":[
        {"name":"sample-commit","env":[
            {"name":"SAMPLE_COMMIT_RUN","value":""},
            {"name":"SAMPLE_COMMIT_DECISION_ID","value":""},
            {"name":"SAMPLE_COMMIT_HANDOFF_ID","value":""}
        ]}
    ]}}}}}})
elif "get jobs" in " ".join(args):
    emit({"items":[]})
elif "delete" in args and "job" in args:
    previous_jobs = [item for item in args if item.startswith("tier-a-e2e-t")]
    if previous_jobs:
        state["events"].append("removed:" + previous_jobs[0])
        save()
    for job in args:
        if job.startswith("tier-a-committer-provisioning-") or job.startswith("sample-commit-"):
            state["events"].append("removed-committer:" + job)
            save()
elif "delete secret tier-a-sample-committer" in " ".join(args):
    state["events"].append("removed-committer-secret:" + args[args.index("secret") + 1])
    save()
elif "get job tier-a-e2e-" in " ".join(args) and "-close" in " ".join(args):
    if not state["cleanup_created"]:
        raise SystemExit(1)
    emit({"status":{"conditions":[{"type":"Complete","status":"True"}]}})
elif "get job tier-a-e2e-" in " ".join(args) and not state["e2e_created"]:
    raise SystemExit(1)
elif "get job ledger-verification-" in " ".join(args) and "jsonpath" in " ".join(args):
    print("Complete")
elif "get job" in " ".join(args):
    emit({"status":{"succeeded":1}})
elif "get pods" in " ".join(args):
    if "-l" in args:
        state["cleanup_logs"] = "-close" in args[args.index("-l") + 1]
        save()
    emit("e2e-pod" if "tier-a-e2e-" in " ".join(args) else "fake-pod")
elif "logs job/ingress-probe-" in " ".join(args):
    print(os.environ.get("INGRESS_POD_RESULT", "no refused"))
elif "logs" in " ".join(args) and "-c e2e" in " ".join(args):
    run = state["test_run"]
    if state["cleanup_logs"]:
        print(json.dumps({"run":run,"step":"cleanup","outcome":"passed","closedCases":0}))
    elif state.get("status_reads", 0) < int(os.environ.get("EMPTY_STATUS_READS", "0")):
        state["status_reads"] = state.get("status_reads", 0) + 1
        save()
        if state["status_reads"] == 1:
            print("container still starting", file=sys.stderr)
            raise SystemExit(1)
    elif os.environ.get("FAIL_FLOW") == "1":
        print(json.dumps({"run":run,"step":"proposal","outcome":"failed","code":"failed"}))
    elif os.environ.get("STALL_FLOW") == "1":
        events = [
            {"run":run,"step":"proposal","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"notification-sent","outcome":"passed",
             "correlationId":"cor-0123456789ABCDEFGHJKMNPQRS",
             "messageId":"msg-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"approved","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"handed-off","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS",
             "handoffId":"ho-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"closed","outcome":"passed"},
            {"run":run,"step":"summary","outcome":"passed","passed":1,"failed":0},
        ]
        for event in events: print(json.dumps(event))
    else:
        events = [
            {"run":run,"step":"proposal","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
            *([] if os.environ.get("MISSING_NOTIFICATION") == "1" else [
             {"run":run,"step":"notification-sent","outcome":"passed",
              "correlationId":"cor-0123456789ABCDEFGHJKMNPQRS",
              "messageId":"msg-0123456789ABCDEFGHJKMNPQRS"}]),
            {"run":run,"step":"approved","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"handed-off","outcome":"passed",
             "decisionId":"dec-0123456789ABCDEFGHJKMNPQRS",
             "handoffId":"ho-0123456789ABCDEFGHJKMNPQRS"},
            {"run":run,"step":"closed","outcome":"passed"},
            {"run":run,"step":"ledger","outcome":"passed"},
            {"run":run,"step":"summary","outcome":"passed","passed":1,"failed":0},
        ]
        for event in events: print(json.dumps(event))
elif "logs" in " ".join(args) and "job/tier-a-tests-" in " ".join(args):
    job = next(arg for arg in args if arg.startswith("job/tier-a-tests-"))
    run = job.removeprefix("job/tier-a-tests-")
    print(json.dumps({"run":run,
                      "check":"startup","outcome":"passed","code":None,
                      "message":"secret-canary"}))
    print(json.dumps({"run":run,
                      "summary":"tier-a-tests","passed":1,"failed":0}))
elif "logs" in " ".join(args) and "ledger-verification" in " ".join(args):
    emit({"verification":"ledger","passed":True,"records":1,"chains":1,
          "digests":1,"failureCodes":[]})
elif "logs" in " ".join(args):
    emit({"run":"t000000","step":"sample-commit","outcome":"prepared","code":None})
elif "create job" in " ".join(args) and "--from=cronjob" in " ".join(args):
    if "--dry-run=client" in " ".join(args):
        emit({"metadata":{"name":"ledger-verification-t000000"},"spec":{}})
elif "create -f" in " ".join(args):
    content = sys.stdin.read()
    if "tier-a-e2e-" in content:
        job = json.loads(content)
        if job["metadata"]["name"].endswith("-close"):
            state["cleanup_created"] = True
        else:
            state["e2e_created"] = True
        state["test_run"] = job["metadata"]["labels"]["critical-path/test-run"]
        save()
elif "create secret generic" in " ".join(args):
    if "tier-a-user-token-keys" in args:
        jwks_arg = next(arg for arg in args if arg.startswith("--from-file=jwks.json="))
        jwks = json.loads(Path(jwks_arg.split("=", 2)[2]).read_text())
        Path(os.environ["FAKE_MOUNTED_KEY"]).write_text(jwks["keys"][0]["kid"])
    print("apiVersion: v1")
elif "exec deploy/decision-service" in " ".join(args):
    key_file = Path(os.environ["FAKE_MOUNTED_KEY"])
    stale_once = key_file.with_suffix(".stale")
    if os.environ.get("MOUNT_STALE_ONCE") == "1" and not stale_once.exists():
        stale_once.touch()
        emit("stale")
    else:
        emit(key_file.read_text() if key_file.exists() else "absent")
elif "delete secret tier-a-user-token-keys" in " ".join(args):
    Path(os.environ["FAKE_MOUNTED_KEY"]).unlink(missing_ok=True)
elif "label --local" in " ".join(args):
    sys.stdout.write(sys.stdin.read())
elif "apply -f -" in " ".join(args):
    sys.stdin.read()
""",
        encoding="utf-8",
    )
    (fakebin / "kubectl").chmod(0o755)
    (fakebin / "k3s").write_text(
        """#!/usr/bin/env bash
[[ "$1" == kubectl ]] || exit 2
shift
exec "$FAKE_KUBECTL" "$@"
""",
        encoding="utf-8",
    )
    (fakebin / "k3s").chmod(0o755)
    kubeconfig = tmp_path / "proxy.kubeconfig"
    az_path = fakebin / "az"
    az_path.write_text(
        """#!/usr/bin/env python3
import json
import os
import signal
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a") as log:
    log.write(json.dumps(args) + "\\n")
state_file = Path(os.environ["FAKE_STATE"])
state = json.loads(state_file.read_text())
def save():
    state_file.write_text(json.dumps(state))
def option(name, default=""):
    return args[args.index(name) + 1] if name in args else default
def emit(value):
    print(value if isinstance(value, str) else json.dumps(value))

if args[:2] == ["account", "show"]:
    emit("subscription")
elif args[:2] == ["rest", "--method"] and "/secrets/tierb-r1a2b3c-sql?" in option("--url"):
    method, url = option("--method"), option("--url")
    if method == "get":
        emit({"properties": {
            "secretUriWithVersion":
                "https://test.vault.azure.net/secrets/tierb-r1a2b3c-sql/"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        }})
    elif method == "patch":
        state["secret_expiry_updates"] = state.get("secret_expiry_updates", 0) + 1
        save()
    else:
        raise SystemExit(90)
elif args[:3] == ["role", "assignment", "list"]:
    emit(json.loads(os.environ.get("STALE_ROLE_ASSIGNMENTS", "[]")))
elif args[:3] == ["stack", "group", "show"]:
    query = option("--query")
    if query == "provisioningState": emit("Succeeded")
    elif query == "deploymentId":
        emit("/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/"
             "deployments/site-" + str(len(state["updates"])))
    elif query == "tags.generation": emit("generation-1")
    elif query == "parameters.configureCluster.value": emit("true")
    elif query == "parameters.releasesSuspended.value": emit("false")
    elif query == "parameters":
        variables = (
            {"tier-a-tests": {"SITE_TEST_RUN": state["previous_test_run"]}}
            if state["previous_test_run"] else {}
        )
        emit({"extraNamespaceVariables":{"value":variables},
              "sqlAdminPassword":{"value":None},
              "releasesSuspended":{"value":False}})
    elif query and query.startswith("outputs."):
        key = query.removeprefix("outputs.").removesuffix(".value")
        values = {
            "clusterConfigurationApplied":True,
            "platformVnetId":"/subscriptions/sub/resourceGroups/rg-test/vnet",
            "resolverInboundIp":"10.40.0.4",
            "keyVaultId":"/subscriptions/sub/resourceGroups/rg-test/vaults/test",
            "logAnalyticsWorkspaceId":"/subscriptions/sub/resourceGroups/rg-test/workspaces/logs",
            "logAnalyticsCustomerId":"11111111-2222-4333-8444-555555555555",
            "keyVaultName":"test-vault","privateEndpointPrefix":"10.40.0.0/24",
            "serviceBusHost":"bus.servicebus.windows.net","queueIds":{"queue":"/subscriptions/sub/queues/test"},
            "registryLoginServer":"registry.azurecr.io","registryDataHost":"registry.data.azurecr.io",
            "pullTokenName":"pull-token","buildMachineName":"buildmachine",
            "buildIdentityPrincipalId":"11111111-2222-4333-8444-555555555555",
            "partnerGatewayHost":"partner.example.org",
            "azureLocalInstanceLocation":"eastus"
        }
        print(json.dumps(values[key]))
    else:
        emit({
            "tags":{"createdAt":"2026-12-01T00:00:00Z"},
            "provisioningState":"Succeeded",
            "deploymentId": (
                "/subscriptions/sub/resourceGroups/rg-test/providers/Microsoft.Resources/"
                "deployments/site-" + str(len(state["updates"]))
            ),
            "resources":[],
        })
elif args[:4] == ["deployment", "operation", "group", "list"]:
    emit([])
elif args[:1] == ["rest"] and "api.loganalytics.io" in option("--url"):
    relay = 0 if os.environ.get("MISSING_CLOUD_RECEIPT") == "1" else 1
    emit({"tables":[{"rows":[[relay,1]]}]})
elif args[:3] == ["stack", "group", "list"]:
    emit([])
elif args[:3] == ["stack", "group", "create"]:
    filename = option("--parameters").removeprefix("@")
    parameters = json.loads(Path(filename).read_text())["parameters"]
    if not parameters["extraNamespaceVariables"]["value"]:
        state["reconcile_started"] = True
        state["events"].append("release-removal")
    test_variables = parameters["extraNamespaceVariables"]["value"].get("tier-a-tests", {})
    if test_variables:
        state["previous_test_run"] = test_variables.get("SITE_TEST_RUN", "")
    state["updates"].append({
        "variables":parameters["extraNamespaceVariables"]["value"],
        "password":parameters["sqlAdminPassword"]
    })
    save()
elif args[:2] == ["group", "show"]:
    emit({"cpAzureLocalProviderObjectId":"11111111-2222-4333-8444-555555555555",
          "cpKubernetesRuntimeObjectId":"66666666-7777-4888-8999-aaaaaaaaaaaa"})
elif args[:2] == ["connectedk8s", "show"]:
    emit("Connected")
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    if state.get("reconcile_started") and os.environ.get("RECONCILE_FLUX_STATE"):
        emit([{"name":"test","complianceState":os.environ["RECONCILE_FLUX_STATE"]}])
    elif state.get("configuration_terminal_checked"):
        state["events"].append("flux-diagnostics")
        save()
        compliance = os.environ["FAIL_TEST_CONFIGURATION"]
        emit([{"name":"release-tier-a-tests","complianceState":compliance,"statuses":[
            {"kind":"Kustomization","namespace":"tier-a-tests","name":"release",
             "complianceState":compliance,"statusConditions":[
                 {"type":"Ready","status":"False","reason":"KustomizeBuildFailed",
                  "message":"ReleaseBuildFailed"}
             ]}
        ]}])
    else:
        emit([{"name":"platform","complianceState":"Compliant"},
              {"name":"release-tier-a-tests","complianceState":"Compliant"}])
elif args[:3] == ["k8s-configuration", "flux", "show"]:
    config_state = os.environ.get("FAIL_TEST_CONFIGURATION", "")
    if config_state:
        state["configuration_terminal_checked"] = True
        save()
        emit({"complianceState":config_state,"statuses":[{"statusConditions":[
            {"type":"Ready","reason":"VerificationFailed","message":"secret-canary"}
        ]}]})
    else:
        emit({"complianceState":"Compliant"})
elif args[:2] == ["connectedk8s", "proxy"]:
    Path(option("--file")).write_text("apiVersion: v1\\n", encoding="utf-8")
    state["proxy_started"] = True
    save()
    def stop(signum, frame):
        Path(os.environ["FAKE_PROXY_READY"]).unlink(missing_ok=True)
        state.update(json.loads(state_file.read_text()))
        state["proxy_stopped"] = True
        save()
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    Path(os.environ["FAKE_PROXY_READY"]).touch()
    while True: time.sleep(1)
elif args[:2] == ["vm", "get-instance-view"]:
    states = state.get("build_power_states", [])
    power = states.pop(0) if states else (
        "PowerState/running" if state["build_running"] else "PowerState/deallocated"
    )
    save()
    emit(power)
elif args[:2] == ["vm", "start"]:
    state["build_running"] = True
    save()
elif args[:2] == ["vm", "deallocate"]:
    state["build_running"] = False
    save()
elif args[:3] == ["role", "assignment", "create"]:
    state["assignments"].append(option("--scope"))
    save()
    emit({"id":"/roleAssignments/temporary"})
elif args[:3] == ["role", "assignment", "delete"]:
    state["assignments"].clear()
    save()
elif args[:3] == ["vm", "run-command", "show"]:
    command = state.get("managed_run_command")
    if command is None:
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    emit({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": command["state"], "exitCode": command["exit_code"],
            "output": command["output"], "error": "",
        }},
    })
elif args[:3] == ["vm", "run-command", "create"]:
    state["submission_attempts"] += 1
    save()
    failures = int(os.environ.get("SUBMISSION_FAILURES", "0"))
    status = 500 if os.environ.get("FAIL_SUBMISSION") == "1" or (
        state["submission_attempts"] <= failures
    ) else 202
    body = json.dumps({"httpStatus":status,"messageId":"m1","status":"accepted"})
    state["managed_run_command"] = {
        "hash": option("--tags").split("=", 1)[1],
        "state": "Succeeded",
        "exit_code": 0,
        "output": body if option("--command-id") != "RunPowerShellScript" else "",
    }
    save()
elif args[:3] == ["vm", "run-command", "delete"]:
    state.pop("managed_run_command", None)
    save()
elif args[:2] == ["resource", "list"]:
    emit([])
elif args[:1] == ["rest"]:
    method = option("--method")
    url = option("--url")
    if method == "delete" and "/runCommands/" in url:
        name = url.split("/runCommands/", 1)[1].split("?", 1)[0]
        if os.environ.get("STALE_RUN_COMMAND_DELETE_FAILURE") == name.removesuffix("-r1a2b3c"):
            print("private response marker", file=sys.stderr)
            raise SystemExit(1)
        if (
            os.environ.get("STALE_RUN_COMMAND_NOT_FOUND") == "1"
            and name == "sql-config-r1a2b3c"
        ):
            print("ERROR: (ResourceNotFound) not found", file=sys.stderr)
            raise SystemExit(1)
    elif "extensions/arcnetworking" in url:
        emit({"properties":{"provisioningState":"Succeeded"}})
    elif "loadBalancers/site" in url:
        emit({"name":"site","properties":{"provisioningState":"Succeeded",
             "advertiseMode":"ARP","addresses":["10.10.0.20-10.10.0.29"]}})
    elif method == "put" and "ingress-probe-" in url:
        body = json.loads(Path(option("--body").removeprefix("@")).read_text())
        state["ingress_diagnose"] = any(
            p["name"] == "Diagnose" and p["value"] == "true"
            for p in body["properties"]["parameters"]
        )
        if not state["ingress_diagnose"]:
            state["ingress_attempts"] = state.get("ingress_attempts", 0) + 1
        save()
    elif method == "get":
        fail = os.environ.get("INGRESS_RUN_FAILURE") == "1"
        output = os.environ.get("INGRESS_VM_RESULT", "yes tls-ok")
        if state.get("ingress_attempts", 0) <= int(os.environ.get("INGRESS_VM_TIMEOUTS", "0")):
            output = "timeout timeout"
        if state.get("ingress_diagnose"):
            output = json.dumps({"ipv4":"10.10.0.15","prefix":"24",
                "routeSource":"10.10.0.15","routePrefix":"10.10.0.0/24",
                "nextHop":"0.0.0.0","neighbour":"Incomplete","unexpected":"secret-canary"})
        emit({"properties":{"instanceView":{
            "executionState":"Failed" if fail else "Succeeded",
            "exitCode":1 if fail else 0,
            "output":output + "\\nsecret-canary" if fail else output}}})
else:
    emit({})
""",
        encoding="utf-8",
    )
    az_path.chmod(0o755)
    kubeconfig.write_text("test\n", encoding="utf-8")
    return (
        environment
        | {
            "CP_KUBECONFIG": str(kubeconfig),
            "CP_WORK_DIR": str(tmp_path / "work"),
            "FAKE_STATE": str(state_file),
            "FAKE_PROXY_READY": str(tmp_path / "proxy-ready"),
            "FAKE_MOUNTED_KEY": str(tmp_path / "mounted-key"),
            "CP_KEY_WAIT_SECONDS": "180",
            "CP_KEY_POLL_SECONDS": "0.1",
            "AZ_LOG": str(tmp_path / "az.log"),
            "FAKE_KUBECTL": str(fakebin / "kubectl"),
            "CP_KUBECTL": "k3s kubectl",
            "BASH_FUNC_kubectl%%": '() { "$FAKE_KUBECTL" "$@"; }',
            "FAIL_SUBMISSION": "1" if fail_submission else "0",
            "FAIL_FLOW": "1" if fail_flow else "0",
            "STALL_FLOW": "1" if stall_flow else "0",
            "FAIL_TEST_CONFIGURATION": fail_test_configuration,
            "SUBMISSION_FAILURES": str(submission_failures),
            "BASH_ENV": str(bash_env),
            "STALE_ROLE_ASSIGNMENTS": "[]",
        },
        state_file,
    )


@pytest.mark.parametrize("failure", ["submission", "flow"])
def test_cleanup_after_submission_or_flow_failure(
    environment: dict[str, str], tmp_path: Path, failure: str
) -> None:
    configured, state_file = _full_environment(
        environment,
        tmp_path,
        fail_submission=failure == "submission",
        fail_flow=failure == "flow",
    )
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    expected_step = "partner message submitted" if failure == "submission" else "proposal on site"
    assert f"| {expected_step} | failed |" in result.stdout
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["updates"][0]["variables"]["tier-a-tests"]["SITE_TEST_RUN"].startswith("t")
    assert state["updates"][-1]["variables"] == {}
    assert state["updates"][-1]["password"]["reference"]["secretName"] == f"tierb-{RUN}-sql"
    assert state["assignments"] == []
    assert state["build_running"] is False
    assert state["proxy_started"] is True
    assert state["proxy_stopped"] is True
    assert not Path(configured["FAKE_MOUNTED_KEY"]).exists()
    assert "secret" not in result.stdout.lower()
    assert "PRIVATE KEY" not in result.stdout
    assert "sample-report" not in result.stdout


def test_tier_b_e2e_refuses_a_busy_build_machine_lease_before_machine_use(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, _ = _full_environment(environment, tmp_path)
    holder = hold_build_machine_lease(configured, "buildmachine")
    try:
        result = subprocess.run(
            ["bash", str(SCRIPT), RUN],
            capture_output=True,
            check=False,
            text=True,
            env=configured,
            cwd=ROOT,
            timeout=180,
        )
    finally:
        release_build_machine_lease(holder)

    assert result.returncode == 75, result.stdout + result.stderr
    assert "already leased by another local command" in result.stdout + result.stderr
    calls = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    assert not any(
        call[:2] in (["stack", "group"]) and len(call) > 2 and call[2] in {"create", "delete"}
        for call in calls
    )
    assert not any(call[:3] == ["vm", "deallocate"] for call in calls)
    assert not any(call[:3] == ["vm", "run-command", "create"] for call in calls)


@pytest.mark.parametrize(
    ("setting", "step"),
    [
        ("MISSING_NOTIFICATION", "notification sent from site"),
        ("MISSING_CLOUD_RECEIPT", "notification received in cloud"),
    ],
)
def test_flow_requires_cloud_notification(
    environment: dict[str, str], tmp_path: Path, setting: str, step: str
) -> None:
    configured, _ = _full_environment(environment, tmp_path)
    configured[setting] = "1"
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert f"| {step} | failed |" in result.stdout
    if setting == "MISSING_CLOUD_RECEIPT":
        assert "cloud-receipt-missing" in result.stdout + result.stderr


def test_success_prints_content_free_step_table(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, state_file = _full_environment(environment, tmp_path)
    configured["MOUNT_STALE_ONCE"] = "1"
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout
    assert "| Tier A check | Outcome | Code |" in result.stdout
    assert "| startup | passed | - |" in result.stdout
    assert "| summary | passed 1 | failed 0 |" in result.stdout
    assert "secret-canary" not in result.stdout
    assert result.stdout.index("| summary | passed 1 | failed 0 |") < result.stdout.index(
        "| test keys | passed |"
    )
    for step in (
        "test release",
        "ingress-load-balancer-address",
        "test keys",
        "committer login",
        "sample record prepared",
        "open test cases closed",
        "partner message submitted",
        "proposal on site",
        "notification sent from site",
        "notification received in cloud",
        "approved",
        "handed off",
        "committed",
        "closed and reconciled",
        "ledger verification run",
        "latest verification read",
    ):
        assert step in result.stdout
    assert result.stdout.count("passed") >= 12
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["updates"][-1]["variables"] == {}
    assert state["assignments"] == []
    assert state["build_running"] is False
    assert state["proxy_stopped"] is True
    assert not Path(configured["FAKE_MOUNTED_KEY"]).exists()
    assert Path(configured["FAKE_MOUNTED_KEY"]).with_suffix(".stale").exists()
    commands = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    assert "istio-ingress/istio-ingressgateway\t10.10.0.20\tyes\tyes\tyes\ttls-ok" in result.stdout
    assert (
        "istio-ingress/istio-ingressgateway (pod network, informational; "
        "externalTrafficPolicy=Local)\t10.10.0.20\tyes\tyes\tno\trefused" in result.stdout
    )
    assert any(
        "delete" in command and "ingress-probe-" in " ".join(command) for command in commands
    )
    assert (
        sum("exec" in command and "deploy/decision-service" in command for command in commands) >= 2
    )
    assert any("tier-a-user-token-keys" in command and "delete" in command for command in commands)
    assert "PRIVATE KEY" not in result.stdout
    assert "sample-report" not in result.stdout


def test_e2e_reconciles_previous_test_run_before_flux_gate(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, state_file = _full_environment(
        environment, tmp_path, previous_test_run="t123abc", build_running=True
    )
    configured["STALE_ROLE_ASSIGNMENTS"] = json.dumps(
        [
            {
                "id": "/roleAssignments/owned",
                "name": "owned",
                "scope": (
                    "/subscriptions/sub/resourceGroups/rg-test/vaults/test/"
                    "secrets/partner-test-issuer"
                ),
                "principalId": "11111111-2222-4333-8444-555555555555",
                "description": "Tier B e2e run r1a2b3c",
            },
            {
                "id": "/roleAssignments/unlabelled",
                "name": "unlabelled",
                "scope": (
                    "/subscriptions/sub/resourceGroups/rg-test/vaults/test/"
                    "secrets/partner-test-issuer"
                ),
                "principalId": "11111111-2222-4333-8444-555555555555",
            },
            {
                "id": "/roleAssignments/elsewhere",
                "name": "elsewhere",
                "scope": "/subscriptions/sub/resourceGroups/rg-test/vaults/test",
                "principalId": "11111111-2222-4333-8444-555555555555",
            },
        ]
    )
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["updates"][0]["variables"] == {}
    assert state["updates"][1]["variables"]["tier-a-tests"]["SITE_TEST_RUN"] == state["test_run"]
    assert state["secret_expiry_updates"] == len(state["updates"])
    assert state["previous_test_run"] == state["test_run"]
    assert "Unlabelled Key Vault role assignment unlabelled: review manually." in result.stdout
    assert "elsewhere: review manually." not in result.stdout
    assert "removed:tier-a-e2e-t123abc" in state["events"]
    calls = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    role_reads = [
        call for call in calls if call[:3] == ["role", "assignment", "list"] and "--scope" in call
    ]
    assert len(role_reads) == 3
    assert all(
        "--all" not in call
        and call[call.index("--assignee-object-id") + 1] == "11111111-2222-4333-8444-555555555555"
        and call[call.index("--fill-principal-name") + 1] == "false"
        for call in role_reads
    )
    creates = [i for i, call in enumerate(calls) if call[:3] == ["stack", "group", "create"]]
    flux = [i for i, call in enumerate(calls) if call[:3] == ["k8s-configuration", "flux", "list"]]
    removed_previous_jobs = next(
        i
        for i, call in enumerate(calls)
        if "delete" in call and "tier-a-e2e-t123abc" in " ".join(call)
    )
    assert creates[0] < flux[0] < removed_previous_jobs < creates[1]
    assert any(
        call[:3] == ["rest", "--method", "delete"]
        and "ingress-probe-r1a2b3c" in call[call.index("--url") + 1]
        for call in calls
    )
    assert any(
        call[:3] == ["rest", "--method", "delete"]
        and "sql-config-r1a2b3c" in call[call.index("--url") + 1]
        for call in calls
    )
    assert {
        "removed-committer:tier-a-committer-provisioning-t123abc",
        "removed-committer:sample-commit-t123abc-prepare",
        "removed-committer:sample-commit-t123abc-commit",
        "removed-committer-secret:tier-a-sample-committer",
    }.issubset(state["events"])
    assert any(
        call[:3] == ["role", "assignment", "delete"]
        and any(value.endswith("/owned") for value in call)
        for call in calls
    )
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)


@pytest.mark.parametrize(
    "power_states",
    [
        ["PowerState/deallocating", "PowerState/deallocated"],
        ["PowerState/stopped"],
    ],
)
def test_e2e_reconciles_build_machine_transitional_power_states(
    environment: dict[str, str], tmp_path: Path, power_states: list[str]
) -> None:
    configured, state_file = _full_environment(
        environment, tmp_path, build_power_states=power_states
    )
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["build_running"] is False
    calls = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    assert any(call[:2] == ["vm", "deallocate"] for call in calls)


@pytest.mark.parametrize(
    ("stop", "expected_status"),
    [("stalled", 4), ("deadline", 75)],
)
def test_e2e_reconciliation_preserves_flux_wait_status(
    environment: dict[str, str], tmp_path: Path, stop: str, expected_status: int
) -> None:
    configured, _ = _full_environment(environment, tmp_path, previous_test_run="t123abc")
    configured["RECONCILE_FLUX_STATE"] = "NonCompliant"
    configured["CP_WAIT_INTERVAL"] = "1"
    if stop == "stalled":
        configured["CP_STALL_SECONDS"] = "1"
        command = ["bash", str(SCRIPT), RUN]
    else:
        import time

        configured["AZURE_SUBSCRIPTION_ID"] = "subscription"
        configured["CP_LOG_DIR"] = str(tmp_path / "command-log")
        configured["CP_MAX_END_EPOCH"] = str(int(time.time()) + 8)
        command = [str(ROOT / "deploy.sh"), "--max-minutes", "1", "tier-b-e2e", RUN]
    result = subprocess.run(
        command,
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=60,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    if stop == "deadline":
        assert f'RESULT command=tier-b-e2e status=incomplete exit=75 resume="tier-b-e2e {RUN}"' in (
            result.stdout + result.stderr
        )


@pytest.mark.parametrize(
    ("mode", "expected_status", "expected_text"),
    [
        ("not-found", 0, ""),
        ("sql-config", 1, "Could not remove stale run command sql-config-r1a2b3c."),
    ],
)
def test_e2e_reconciles_stale_run_command_removal(
    environment: dict[str, str],
    tmp_path: Path,
    mode: str,
    expected_status: int,
    expected_text: str,
) -> None:
    configured, _ = _full_environment(environment, tmp_path)
    if mode == "not-found":
        configured["STALE_RUN_COMMAND_NOT_FOUND"] = "1"
    else:
        configured["STALE_RUN_COMMAND_DELETE_FAILURE"] = mode
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == expected_status, result.stdout + result.stderr
    assert expected_text in result.stdout
    assert "private response marker" not in result.stdout + result.stderr


def test_ingress_failure_is_reported_before_flow(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, state_file = _full_environment(environment, tmp_path)
    configured["INGRESS_ADDRESS"] = "10.10.0.30"
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert "| ingress-load-balancer-address | failed |" in result.stdout
    assert "out-of-range" in result.stdout
    assert "partner message submitted" not in result.stdout
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["updates"][-1]["variables"] == {}


@pytest.mark.parametrize(
    ("variable", "value", "expected"),
    [
        ("INGRESS_VM_RESULT", "timeout timeout", "\ttimeout\ttimeout"),
        ("INGRESS_RUN_FAILURE", "1", "Ingress run command: state=Failed code=1"),
    ],
)
def test_ingress_probe_failure_cleans_run_command(
    environment: dict[str, str], tmp_path: Path, variable: str, value: str, expected: str
) -> None:
    configured, _ = _full_environment(environment, tmp_path)
    configured[variable] = value
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert expected in result.stdout + result.stderr
    assert "secret-canary" not in result.stdout + result.stderr
    assert "partner message submitted" not in result.stdout
    commands = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    assert any(
        "delete" in command and "ingress-probe-" in " ".join(command) for command in commands
    )
    if variable == "INGRESS_VM_RESULT":
        assert result.stdout.count("Ingress operator probe:") == 15
        assert "SQL VM neighbour=Incomplete" in result.stdout
        assert result.stdout.index("Ingress load balancer diagnosis:") < result.stdout.index(
            "| ingress-load-balancer-address | failed |"
        )


def test_ingress_retries_before_flow(environment: dict[str, str], tmp_path: Path) -> None:
    configured, state_file = _full_environment(environment, tmp_path)
    configured["INGRESS_VM_TIMEOUTS"] = "2"
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("Ingress operator probe:") == 3
    assert "attempt=3 elapsed=40s code=tls-ok" in result.stdout
    assert "| ingress-load-balancer-address | passed |" in result.stdout
    assert json.loads(state_file.read_text())["ingress_attempts"] == 3


def test_flow_retries_empty_status_until_proposal(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, state_file = _full_environment(environment, tmp_path, sleep_advance=20)
    configured["EMPTY_STATUS_READS"] = "2"
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )

    assert result.returncode == 0, (result.stdout, result.stderr)
    assert result.stdout.count("| proposal on site | passed |") == 1
    assert "| latest verification read | passed |" in result.stdout
    assert "container still starting" not in result.stdout + result.stderr
    assert json.loads(state_file.read_text(encoding="utf-8"))["status_reads"] == 2
    commands = [json.loads(line) for line in Path(configured["AZ_LOG"]).read_text().splitlines()]
    status_logs = [command for command in commands if "logs" in command and "-c" in command]
    assert len(status_logs) >= 4  # Cleanup plus the two empty reads and the successful read.


@pytest.mark.parametrize(
    ("state", "expected"), [("NonCompliant", "noncompliant"), ("Failed", "failed")]
)
def test_terminal_test_release_state_reports_only_state_and_reason(
    environment: dict[str, str], tmp_path: Path, state: str, expected: str
) -> None:
    configured, state_file = _full_environment(environment, tmp_path, fail_test_configuration=state)
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert f"Tier B test configuration: {expected} (reason: VerificationFailed)" in result.stdout
    assert "secret-canary" not in result.stdout
    assert (
        "| tier-a-tests/release-pod | Pending | PodNotReady | ReleasePodNotReady |" in result.stdout
    )
    assert "KustomizeBuildFailed" in result.stdout
    current = json.loads(state_file.read_text(encoding="utf-8"))
    assert current["events"].index("flux-diagnostics") < current["events"].index(
        "cluster-diagnostics"
    )
    assert current["events"].index("cluster-diagnostics") < current["events"].index(
        "release-removal"
    )
    assert current["updates"][-1]["variables"] == {}
    assert "complianceState" not in result.stdout


def test_ready_condition_reason_prefers_non_ready_condition() -> None:
    function = _function("tier_b_test_configuration_terminal")
    script = f"""
set -euo pipefail
TIER_B_SITE_CLUSTER=cluster
RG_SITE=rg-test
az() {{
  cat <<'JSON'
{{"complianceState":"NonCompliant","statusConditions":[
  {{"type":"Ready","status":"True","reason":"SteadyState"}},
  {{"type":"Ready","status":"False","reason":"VerificationFailed"}}
]}}
JSON
}}
tier_b_test_configuration_terminal() {{
{function}
}}
tier_b_test_configuration_terminal
printf '%s %s\\n' "$TIER_TEST_CONFIGURATION_STATE" "$TIER_TEST_CONFIGURATION_REASON"
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "noncompliant VerificationFailed\n"


def test_test_result_reporting_wait_is_bounded(tmp_path: Path) -> None:
    function = _function("report_test_results")
    calls = tmp_path / "result-calls"
    sleeps = tmp_path / "result-sleeps"
    script = f"""
set -euo pipefail
TEMP_DIR=ignored
RUN_ID={RUN}
tier_b_site_renew_proxy() {{ return 0; }}
cp_remaining() {{ printf '1200\\n'; }}
cp_sleep() {{ printf x >>"$SLEEPS"; }}
tier_b_site_test_result_rows() {{
  printf x >>"$CALLS"
  return 1
}}
report_test_results() {{
{function}
}}
report_test_results
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CALLS": str(calls), "SLEEPS": str(sleeps)},
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == (
        "The Tier A check results could not be read from the job or the platform workspace."
    )
    assert len(calls.read_text(encoding="utf-8")) == 11
    assert len(sleeps.read_text(encoding="utf-8")) == 10


def test_test_result_reporting_stops_at_release_removal_reserve(tmp_path: Path) -> None:
    function = _function("report_test_results")
    calls = tmp_path / "budget-calls"
    sleeps = tmp_path / "budget-sleeps"
    script = f"""
set -euo pipefail
TEMP_DIR=ignored
RUN_ID={RUN}
remaining=930
tier_b_site_renew_proxy() {{ return 0; }}
cp_remaining() {{ printf '%s\\n' "$remaining"; }}
cp_sleep() {{
  printf x >>"$SLEEPS"
  remaining=$((remaining - 30))
}}
tier_b_site_test_result_rows() {{
  printf x >>"$CALLS"
  return 1
}}
report_test_results() {{
{function}
}}
report_test_results
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CALLS": str(calls), "SLEEPS": str(sleeps)},
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert len(calls.read_text(encoding="utf-8")) == 2
    assert len(sleeps.read_text(encoding="utf-8")) == 1


def test_stalled_flow_stops_with_release_cleanup_reserve(
    environment: dict[str, str], tmp_path: Path
) -> None:
    configured, state_file = _full_environment(
        environment,
        tmp_path,
        stall_flow=True,
        submission_failures=1,
        sleep_advance=300,
    )
    result = subprocess.run(
        ["bash", str(SCRIPT), RUN],
        capture_output=True,
        check=False,
        text=True,
        env=configured,
        cwd=ROOT,
        timeout=180,
    )
    assert result.returncode != 0
    assert "The flow stopped to reserve time for test release removal." in result.stdout
    current = json.loads(state_file.read_text(encoding="utf-8"))
    assert current["updates"][-1]["variables"] == {}
    assert current["assignments"] == []
    assert current["build_running"] is False
    assert current["proxy_stopped"] is True
