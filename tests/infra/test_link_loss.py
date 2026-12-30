# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import time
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
import shlex
import signal
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as output:
    output.write(json.dumps(args) + "\\n")

def option(name):
    return args[args.index(name) + 1] if name in args else ""

if args[:2] == ["resource", "list"]:
    print("[]")
    raise SystemExit(0)

if os.environ.get("AZ_RELEASE_TEST"):
    if args[:3] == ["stack", "group", "show"] and option("--query") == "outputs":
        print(json.dumps({
            "registryLoginServer": {"value": "example.azurecr.io"},
            "buildIdentityClientId": {"value": "00000000-0000-0000-0000-000000000001"},
            "buildMachineName": {"value": "build-vm"},
        }))
        raise SystemExit(0)
    if args[:2] == ["vm", "get-instance-view"]:
        print("PowerState/deallocated")
        raise SystemExit(0)
    if args[:2] == ["vm", "deallocate"] and os.environ.get("AZ_FAIL_DEALLOCATE"):
        raise SystemExit(1)
    if args[:2] == ["vm", "deallocate"] and os.environ.get("AZ_DEALLOCATE_FINISHED"):
        time.sleep(3)
        Path(os.environ["AZ_DEALLOCATE_FINISHED"]).touch()
    if args[:2] in (["vm", "start"], ["vm", "deallocate"]):
        raise SystemExit(0)
    if args[:3] == ["vm", "run-command", "create"]:
        if os.environ.get("AZ_RELEASE_FAIL"):
            raise SystemExit(1)
        Path(os.environ["RELEASE_STARTED"]).write_text(str(os.getpid()))
        Path(os.environ["AZ_RUN_COMMAND_STATE"]).write_text(json.dumps({
            "hash": option("--tags").split("=", 1)[1],
            "state": "Running",
            "output": "",
            "error": "",
            "script": option("--script"),
        }))
        raise SystemExit(0)

if os.environ.get("AZ_BLOCK_LIST") and (
    args[:3] == ["network", "private-endpoint", "list"] or
    args[:3] == ["stack", "group", "show"]
):
    Path(os.environ["AZ_BLOCK_LIST"]).write_text("started")
    while True:
        time.sleep(0.05)

if args[:3] == ["stack", "group", "show"]:
    name = option("--name")
    query = option("--query")
    outputs = json.loads(os.environ.get("AZ_SITE_OUTPUTS", "{}"))
    if query in outputs:
        print(json.dumps(outputs[query]))
        raise SystemExit(0)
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
    elif query == "parameters.profile.value":
        print(json.dumps(os.environ.get("AZ_PROFILE", "lean")))
    elif query == "outputs.agentNodeNames.value":
        print(os.environ.get("AZ_AGENT_NODES", "[]"))
    elif query == "outputs.serverAddress.value":
        print(json.dumps("10.44.0.5"))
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
    if os.environ.get("AZ_FAIL_RESTORE") == "true" and option("--access") == "Allow":
        raise SystemExit(1)
    Path(os.environ["AZ_RULE"]).write_text(json.dumps({
        "access": option("--access"),
        "destinationAddressPrefix": option("--destination-address-prefixes"),
        "destinationAddressPrefixes": [],
        "provisioningState": "Succeeded",
    }))
elif args[:4] == ["network", "nsg", "rule", "show"]:
    print(Path(os.environ["AZ_RULE"]).read_text())
elif args[:3] == ["role", "assignment", "delete"]:
    pass
elif args[:3] == ["role", "assignment", "create"]:
    print(json.dumps({"id": option("--scope") + "/providers/Microsoft.Authorization/"
                            "roleAssignments/" + option("--name")}))
elif args[:3] == ["role", "assignment", "list"]:
    print("[]")
elif args[:3] == ["stack", "group", "create"]:
    pass
elif args[:2] == ["account", "show"]:
    print("00000000-0000-0000-0000-000000000001")
elif args[:2] == ["vm", "list"]:
    print('["vm-cp-site-r123abc-0"]')
elif args[:3] == ["k8s-configuration", "flux", "list"]:
    print("[]")
elif args[:3] == ["vm", "run-command", "show"]:
    state_path = Path(os.environ["AZ_RUN_COMMAND_STATE"])
    if not state_path.exists():
        print("ERROR: (ResourceNotFound) run command does not exist", file=sys.stderr)
        raise SystemExit(1)
    command = json.loads(state_path.read_text())
    if os.environ.get("AZ_BLOCK_PROBE") and "link_loss.sh probe" in command["script"]:
        Path(os.environ["AZ_BLOCK_PROBE"]).write_text("started")
        while not Path(os.environ["AZ_RELEASE_PROBE"]).exists():
            time.sleep(0.05)
    print(json.dumps({
        "tags": {"cp-script-hash": command["hash"]},
        "properties": {"provisioningState": "Succeeded", "instanceView": {
            "executionState": command["state"], "exitCode": 0,
            "output": command["output"], "error": command["error"],
        }},
    }))
elif args[:3] == ["vm", "run-command", "create"]:
    if os.environ.get("AZ_RUN_FAIL") == "true":
        raise SystemExit(1)
    output = os.environ.get("AZ_RUN_OUTPUT", "not-json")
    script = option("--script")
    if os.environ.get("AZ_AUTO_NODE") == "true":
        words = shlex.split(script)
        tool_index = next((i for i, word in enumerate(words) if word.endswith(".sh")), None)
        if tool_index is None:
            output = '{"installed":true}'
        else:
            tool = words[tool_index].rsplit("/", 1)[-1]
            command = words[tool_index + 1:]
            action = command[0] if command else ""
            run = command[1] if len(command) > 1 else ""
            phase = command[2] if len(command) > 2 else ""
            response = {"action": action, "run": run}
            if tool == "link_loss.sh" and action == "start":
                response.update(outcome="started", phase=phase)
            elif tool == "tier_a_e2e.sh" and action == "close":
                response = {
                    "run": run,
                    "step": "cleanup",
                    "outcome": "passed",
                    "closedCases": 0,
                }
            elif tool == "link_loss.sh" and action == "status":
                line = {"run": run, "phase": phase, "step": "phase", "outcome": "passed"}
                lines = [line]
                if phase == "restore":
                    lines.insert(0, {"run": run, "phase": phase, "step": "intake",
                                     "outcome": "passed", "intake": True, "changed": True})
                    lines.insert(0, {"run": run, "phase": phase, "step": "decision",
                                     "outcome": "passed", "result": "none"})
                response.update(outcome="ok", phase=phase, state="succeeded", lines=lines)
            elif tool == "link_loss.sh" and action == "remove":
                response.update(outcome="failed" if os.environ.get("AZ_FAIL_REMOVE") else "removed")
            elif tool == "user_token_keys.sh":
                response = {"action": action, "result": "removed"}
            else:
                response = {"result": "removed"}
            output = json.dumps(response)
    Path(os.environ["AZ_RUN_COMMAND_STATE"]).write_text(json.dumps({
        "hash": option("--tags").split("=", 1)[1],
        "state": "Succeeded",
        "output": output,
        "error": "",
        "script": script,
    }))
elif args[:3] == ["vm", "run-command", "delete"]:
    Path(os.environ["AZ_RUN_COMMAND_STATE"]).unlink(missing_ok=True)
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
            "AZ_RUN_COMMAND_STATE": str(tmp_path / "run-command.json"),
            "AZ_RULE": str(tmp_path / "rule.json"),
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "swedencentral",
            "CP_VM_RUN_COMMAND_STALL_SECONDS": "3",
            "CP_WAIT_INTERVAL": "0",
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
        timeout=120,
    )


def _calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _precondition_read(call: list[str]) -> bool:
    return call[:3] == ["stack", "group", "show"] or (
        call[:4] == ["network", "nsg", "rule", "show"]
        and "--query" in call
        and call[call.index("--query") + 1 :][:1] == ["access"]
        and "--name" in call
        and call[call.index("--name") + 1 :][:1] == ["kill-switch"]
    )


def _source() -> str:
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
    source = source.rsplit("\nexec > >(", 1)[0]
    return source


def _function(
    environment: dict[str, str], commands: str, *, timeout: int = 120
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", _source() + "\n" + commands],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=timeout,
    )


@pytest.mark.parametrize("field", ["decisionId", "correlationId"])
@pytest.mark.parametrize("masked", [False, True])
def test_phase_wait_validates_generated_ids(field: str, masked: bool) -> None:
    phase = "resume" if field == "decisionId" else "received"
    prefix = "dec" if field == "decisionId" else "cor"
    identifier = "<redacted>" if masked else f"{prefix}-0123456789ABCDEFGHJKMNPQRS"
    step = "decision" if field == "decisionId" else "received"
    lines = [{"step": step, "outcome": "passed", field: identifier}]
    if phase == "resume":
        lines += [
            {"step": "proposal", "outcome": "passed"},
            {"step": "hold", "outcome": "passed", "count": 0},
        ]
    lines.append({"step": "phase", "outcome": "passed"})
    payload = {
        "action": "status",
        "run": "t123abc",
        "phase": phase,
        "outcome": "ok",
        "state": "succeeded",
        "lines": [line | {"run": "t123abc", "phase": phase} for line in lines],
        "noise": "11111111-2222-4333-8444-555555555555 10.1.2.3 " + "x" * 60,
    }
    result = _function(
        os.environ | {"PAYLOAD": json.dumps(payload)},
        f"""
RUN_ID=t123abc NODE_TIMEOUT=30 CURRENT_STEP=none
node_tool() {{ NODE_OUTPUT="$(printf '%s' "$PAYLOAD" | cp_mask_text)"; }}
phase_wait {phase} 30 || exit $?
printf '%s\\n' "${{DECISION_ID:-}}" "${{CORRELATION_ID:-}}"
""",
        timeout=15,
    )
    assert (result.returncode != 0) == masked
    if masked:
        assert f"Invalid {field}." in result.stderr
        assert "<redacted>" not in result.stderr
    else:
        assert identifier in result.stdout


def test_node_script_stops_at_restore_budget(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, _ = fake_az
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
NODE_TIMEOUT=1
FLOW_DEADLINE=0
cp_vm_run_command() { sleep 10; }
node_script 'echo restore'
""",
        timeout=15,
    )
    assert result.returncode == 124


@pytest.mark.parametrize("state", ["failed", "succeeded"])
@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("no-delivery", "no-delivery"),
        ("unrecognised", "unknown"),
        ("no-delivery private-marker", "unknown"),
    ],
)
def test_phase_failure_reports_only_known_last_code(state: str, code: str, expected: str) -> None:
    result = _function(
        os.environ | {"STATE": state, "CODE": code},
        """
RUN_ID=t123abc
node_tool() {
  NODE_OUTPUT="$(jq -cn --arg state "$STATE" --arg code "$CODE" \
    '{action:"status",run:"t123abc",phase:"delivery",outcome:"ok",state:$state,
      lines:[{outcome:"failed",code:"timeout"},
             {outcome:"failed",code:$code,detail:"private-marker"}]}')"
}
phase_wait delivery 90
""",
    )
    assert result.returncode == 1
    assert result.stdout == f"delivery failed: {expected}\n"
    assert "private-marker" not in result.stderr


@pytest.mark.parametrize("wait", ["probe", "phase"])
def test_wait_keeps_later_node_tool_limits(wait: str) -> None:
    result = _function(
        os.environ | {"WAIT": wait},
        """
RUN_ID=t123abc
probe() {
  echo "probe:$NODE_TIMEOUT"
  PROBE_OUTPUT='{"ports":{"5671":"open"}}'
}
node_tool() {
  echo "$1:$2:$NODE_TIMEOUT" >&2
  NODE_OUTPUT='{"action":"status","run":"t123abc","phase":"idle","outcome":"ok",
    "state":"succeeded","lines":[{"run":"t123abc","phase":"idle",
    "step":"phase","outcome":"passed"}]}'
}
if [ "$WAIT" = probe ]; then wait_probe open 180; else phase_wait idle 90; fi
node_tool user_token_keys.sh create
node_tool sample_commit.sh login
node_tool sample_commit.sh prepare
""",
    )
    assert result.returncode == 0, result.stderr
    if wait == "probe":
        assert "probe:60" in result.stdout
    else:
        assert "link_loss.sh:status:90" in result.stderr
    for tool, action in (
        ("user_token_keys.sh", "create"),
        ("sample_commit.sh", "login"),
        ("sample_commit.sh", "prepare"),
    ):
        assert f"{tool}:{action}:1200" in result.stderr


def test_ended_process_reads_are_quiet() -> None:
    result = _function(
        os.environ,
        """
ps() { if [ "$4" = 1 ]; then echo 999999999; fi; }
DESCENDANTS=()
LEAVES=()
capture_descendants 1
capture_leaves 999999999
kill_recorded TERM 999999999:1
""",
    )
    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("command", "limit", "status", "output"),
    [
        ("sleep 2; printf 'first\\nsecond\\n'", 120, 0, "first\nsecond"),
        ("sleep 2; exit 3", 120, 3, ""),
        ("sleep 30", 2, 124, ""),
        ("head -c 131073 /dev/zero | tr '\\0' x", 120, 124, ""),
        ("printf 'first\\n\\n'", 120, 0, "first\n"),
    ],
)
def test_bounded_call_preserves_output_and_cleans_up(
    tmp_path: Path, command: str, limit: int, status: int, output: str
) -> None:
    environment = {**os.environ, "TMPDIR": str(tmp_path)}
    result = _function(
        environment,
        f"""
status=0
bounded_call {limit} bash -c {shlex.quote(command)} || status=$?
printf '%s\\n%s' "$status" "$CALL_OUTPUT"
""",
    )
    assert result.returncode == 0
    assert result.stdout == f"{status}\n{output}"
    assert "Bad file descriptor" not in result.stderr
    assert list(tmp_path.iterdir()) == []


def test_bounded_call_timeout_stops_process_group(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    pid_file = tmp_path / "pid"
    environment = {**os.environ, "TMPDIR": str(output_dir)}
    command = f"sleep 300 & echo $$ > {shlex.quote(str(pid_file))}; wait"
    result = _function(
        environment | {"PID_FILE": str(pid_file)},
        f"""
sleep() {{
  while [ ! -s "$PID_FILE" ]; do command sleep 0.02; done
  SECONDS=$((SECONDS + 120))
}}
bounded_call 120 bash -c {shlex.quote(command)}
""",
    )
    assert result.returncode == 124
    group = int(pid_file.read_text(encoding="utf-8"))
    with pytest.raises(ProcessLookupError):
        os.killpg(group, 0)
    assert list(output_dir.iterdir()) == []


def test_bounded_call_exit_trap_removes_private_file(tmp_path: Path) -> None:
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    ready = tmp_path / "ready"
    environment = {**os.environ, "TMPDIR": str(output_dir), "READY": str(ready)}
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
sleep() { : >"$READY"; command sleep "$@"; }
trap 'stop_call' EXIT
bounded_call 300 bash -c 'exec sleep 300'
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists()
        files = list(output_dir.iterdir())
        assert len(files) == 2
        assert all(file.stat().st_mode & 0o777 == 0o600 for file in files)
        process.terminate()
        process.wait(timeout=60)
        assert list(output_dir.iterdir()) == []
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        ("ERROR: (ResourceNotFound) private-marker", "ResourceNotFound"),
        ("ERROR: (AnotherOperationInProgress) private-marker", "AnotherOperationInProgress"),
        ('{"code":"AuthorizationFailed","message":"private-marker"}', "AuthorizationFailed"),
        ("HTTP status: 403 private-marker", "403"),
        ("ERROR: Forbidden private-marker", "403"),
        ('{"code":"secret-token-123","message":"private-marker"}', "CLI-7"),
        ("private-marker", "CLI-7"),
    ],
)
def test_bounded_call_captures_only_error_code(tmp_path: Path, error: str, code: str) -> None:
    environment = {**os.environ, "TMPDIR": str(tmp_path)}
    command = f"printf '%s\\n' {shlex.quote(error)} >&2; exit 7"
    result = _function(
        environment,
        f"""
status=0
bounded_call 120 bash -c {shlex.quote(command)} || status=$?
printf '%s %s\\n' "$status" "$CALL_ERROR"
""",
    )
    assert result.returncode == 0
    assert result.stdout == f"7 {code}\n"
    assert "private-marker" not in result.stdout + result.stderr
    assert "secret-token-123" not in result.stdout + result.stderr
    assert list(tmp_path.iterdir()) == []


def test_partner_vault_preflight_preserves_probe_status() -> None:
    result = _function(
        os.environ,
        """
partner_vault_probe() { CALL_ERROR=CLI-124; return 124; }
status=0
partner_vault_preflight || status=$?
printf '%s %s\\n' "$status" "$CALL_ERROR"
""",
    )
    assert result.returncode == 0
    assert result.stdout == "124 CLI-124\n"


@pytest.mark.parametrize(
    ("scenario", "label", "status", "code"),
    [
        ("site", "site stack", 7, " code ServiceUnavailable"),
        ("endpoint-call", "endpoint list", 7, " code AuthorizationFailed"),
        ("endpoint", "endpoint search", 1, ""),
        ("partner", "partner settings", 1, ""),
        ("images", "cloud image comparison", 1, ""),
    ],
)
def test_main_reports_failure_checkpoint(
    tmp_path: Path, scenario: str, label: str, status: int, code: str
) -> None:
    result = _function(
        os.environ | {"SCENARIO": scenario, "TMPDIR": str(tmp_path)},
        """
cp_init() { RG_SITE=site; RG_CLOUD=cloud; RG_PLATFORM=platform; CP_NAME_PREFIX=cp; }
cp_deadline() { CP_DEADLINE=$((SECONDS + 7200)); }
cp_run_id_ok() { return 0; }
cp_stack_state() {
  if [ "$SCENARIO" = site ]; then
    echo 'ERROR: (ServiceUnavailable) private-marker' >&2
    return 7
  fi
  echo succeeded
}
cp_stack_output() {
  case "$3" in
    clusterConfigurationApplied) echo true ;;
    agentNodeNames) echo '[]' ;;
    siteContract) echo '{"exchangeNamespace":"bus.example"}' ;;
  esac
}
load_settings() { CP_PRIVATE_ENDPOINT_PREFIX=10.40.3.0/24; CP_SERVICE_BUS_HOST=bus.example; }
site_read_release() { echo '{}'; }
cp_generation() { echo g123abc; }
read_cleanup_parameters() { echo '{}'; }
site_required_output() {
  case "$3" in
    serviceBusNamespaceId) echo /namespace ;;
    serviceBusHost) echo bus.example ;;
    privateEndpointPrefix) echo 10.40.3.0/24 ;;
    bootstrapIdentityName) echo identity ;;
    keyVaultId) echo /vault ;;
    partnerGatewayHost) echo gateway.example ;;
  esac
}
cp_partner_directory() {
  [ "$SCENARIO" != partner ] || return 1
  CP_PARTNER_PARTITIONS=(sample)
  CP_PARTNER_APPLICATIONS=(00000000-0000-0000-0000-000000000001)
}
node_script() { NODE_OUTPUT=abcdef0-1; }
cp_release_images() { echo '{"workflow-host":"expected"}'; }
az() {
  case "$1 $2 $3" in
    'stack group show') echo '"lean"' ;;
    'network private-endpoint list')
      if [ "$SCENARIO" = endpoint-call ]; then
        echo 'ERROR: (AuthorizationFailed) private-marker' >&2
        return 7
      fi
      if [ "$SCENARIO" = endpoint ]; then echo '[]'
      else echo '[{"privateLinkServiceConnections":[{"privateLinkServiceId":"/namespace"}],
        "networkInterfaces":[{"id":"/nic"}]}]'; fi ;;
    'network nic show') echo '{"ipConfigurations":[{"privateIPAddress":"10.40.3.4"}]}' ;;
    'identity show --resource-group') echo 00000000-0000-0000-0000-000000000001 ;;
    'containerapp show --name') echo revision ;;
    'containerapp revision show')
      echo '{"properties":{"template":{"containers":[
        {"name":"workflow-host","image":"wrong"}]}}}' ;;
    *) return 1 ;;
  esac
}
main r123abc
""",
    )
    assert result.returncode == 1
    assert f"Step failed: Tier A checks at {label} (status {status}){code}" in result.stdout
    assert "private-marker" not in result.stdout + result.stderr
    assert result.stdout.index("Step failed:") < result.stdout.index("Cleanup")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("profile", "nodes", "label"),
    [
        ("lean", [], "cleanup parameters"),
        ("gpu", [], "site profile"),
        ("fidelity", [], "site profile"),
        ("lean", ["agent-0"], "agent nodes"),
    ],
)
def test_site_shape_checks_before_changes(
    fake_az: tuple[dict[str, str], Path], profile: str, nodes: list[str], label: str
) -> None:
    environment, log = fake_az
    result = _function(
        environment | {"AZ_PROFILE": profile, "AZ_AGENT_NODES": json.dumps(nodes)},
        """
load_settings() { :; }
site_read_release() { echo '{}'; }
cp_generation() { echo g123abc; }
read_cleanup_parameters() { return 1; }
main r123abc
""",
    )
    assert result.returncode == 1
    assert f"Tier A checks at {label} (status 1)" in result.stdout
    calls = _calls(log)
    assert all(_precondition_read(call) for call in calls)
    assert not any("outputs.serverAddress.value" in call for call in calls)
    assert any("outputs.agentNodeNames.value" in call for call in calls) == (profile == "lean")


def test_cleanup_parameters_use_platform_telemetry(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, _ = fake_az
    outputs = {
        "platformVnetId": "/platform-vnet",
        "resolverInboundIp": "10.40.2.4",
        "keyVaultId": "/vault",
        "keyVaultName": "test-vault",
        "logAnalyticsWorkspaceId": "/workspace",
        "telemetryDataCollectionEndpointId": "/data-collection-endpoint",
        "telemetryDataCollectionRuleId": "/data-collection-rule",
        "telemetryLogsEndpoint": "https://logs.example",
        "telemetryTracesEndpoint": "https://traces.example",
        "telemetryMetricsEndpoint": "https://metrics.example",
        "registryDataHost": "example.swedencentral.data.azurecr.io",
        "queueIds": {"sample": "/queue"},
        "registryId": "/registry",
        "registryLoginServer": "example.azurecr.io",
        "pullTokenName": "site-pull",
        "cloudVnetId": "/cloud-vnet",
    }
    result = _function(
        environment
        | {
            "AZ_SITE_OUTPUTS": json.dumps(
                {f"outputs.{key}.value": value for key, value in outputs.items()}
            ),
            "PATH": f"{environment['PATH']}:{ROOT / '.tools/bin'}",
            "CP_EXTRA_NAMESPACE_VARIABLES": '{"test":{"marker":"remove"}}',
        },
        """
cp_init
CP_RUN_ID=r123abc
SITE_RELEASE_JSON='{"version":"abcdef0-1"}'
CP_OIDC_ISSUER_URL=https://issuer.example
read_cleanup_parameters
""",
    )
    assert result.returncode == 0, result.stderr
    parameters = json.loads(result.stdout)["parameters"]
    for name in (
        "telemetryDataCollectionRuleId",
        "telemetryLogsEndpoint",
        "telemetryTracesEndpoint",
        "telemetryMetricsEndpoint",
    ):
        assert parameters[name]["value"] == outputs[name]
    assert (
        parameters["dataCollectionEndpointId"]["value"]
        == outputs["telemetryDataCollectionEndpointId"]
    )
    assert parameters["configureCluster"]["value"] is True
    assert parameters["extraNamespaceVariables"]["value"] == {}
    assert parameters["release"]["value"] == {"version": "abcdef0-1"}
    assert parameters["oidcIssuerUrl"]["value"] == "https://issuer.example"
    assert result.stdout == json.dumps(json.loads(result.stdout), separators=(",", ":")) + "\n"
    assert "Existing node machines" in result.stderr
    assert sorted(
        path.name for path in Path(environment["TMPDIR"]).iterdir() if path.name != ".bicep"
    ) == [
        "az.jsonl",
        "bin",
    ]


@pytest.mark.parametrize("failure", ["prepare", "build", "json", "signal"])
def test_cleanup_parameter_files_removed_on_failure(tmp_path: Path, failure: str) -> None:
    result = _function(
        os.environ | {"TMPDIR": str(tmp_path), "FAILURE": failure},
        """
CP_RUN_ID=r123abc
SITE_RELEASE_JSON='{}'
site_prepare() {
  SITE_CUSTOM_DATA="$(mktemp)"
  echo custom-data >"$SITE_CUSTOM_DATA"
  echo preparation >&2
  [[ "$FAILURE" != prepare ]]
}
site_build_parameters() {
  [[ "$(stat -c %a "$4")" == 600 ]] || return 1
  echo invalid >"$4"
  echo building
  if [[ "$FAILURE" == signal ]]; then kill -TERM "$BASHPID"; fi
  [[ "$FAILURE" != build ]]
}
read_cleanup_parameters
""",
    )
    assert result.returncode != 0
    assert result.stdout == ""
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("phase", ["prepare", "build"])
def test_bounded_cleanup_parameters_remove_worker_files(tmp_path: Path, phase: str) -> None:
    result = _function(
        os.environ | {"TMPDIR": str(tmp_path), "PHASE": phase},
        """
CP_RUN_ID=r123abc
SITE_RELEASE_JSON='{}'
CLEANUP_PARAMETER_DIR="$(mktemp -d)"
site_prepare() {
  SITE_CUSTOM_DATA="$(mktemp)"
  echo custom-data >"$SITE_CUSTOM_DATA"
  if [[ "$PHASE" == prepare ]]; then
    bash -c 'trap "" TERM; sleep 30'
  fi
}
site_build_parameters() {
  echo '{}' >"$4"
  bash -c 'trap "" TERM; sleep 30'
}
trap cleanup EXIT
bounded_call 2 read_cleanup_parameters
""",
    )
    assert result.returncode == 124
    assert list(tmp_path.iterdir()) == []


def test_bounded_sleeps_leave_a_margin() -> None:
    source = COMMAND.read_text(encoding="utf-8")
    assert re.search(r'bounded_call "\$\(\([a-z_]+ \+ 1\)\)" sleep', source) is None
    result = _function(
        os.environ,
        """
bounded_call() { echo "$*"; }
bounded_sleep 10
""",
    )
    assert result.stdout.strip() == "15 sleep 10"


def test_bounded_sleep_started_late_in_a_second_completes(tmp_path: Path) -> None:
    # SECONDS counts whole wall-clock seconds; a sleep that starts late in a second must not
    # reach the limit of its bounded call.
    result = _function(
        os.environ | {"TMPDIR": str(tmp_path)},
        """
for attempt in 1 2 3; do
  while (( 10#$(date +%N) < 950000000 )); do :; done
  bounded_sleep 1 || exit "$?"
done
""",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_default_release_artefact_overrides_are_valid_json() -> None:
    checked = 0
    for path in sorted((ROOT / "scripts/azure-ops.d").glob("*.sh")):
        for line in path.read_text(encoding="utf-8").splitlines():
            assignment = line.strip()
            if not assignment.startswith("CP_RELEASE_ARTEFACT_OVERRIDES="):
                continue
            value = assignment.removeprefix("CP_RELEASE_ARTEFACT_OVERRIDES=")
            # Only literal values and defaults of the variable itself are checked here.
            if "$" in value and not value.startswith('"${CP_RELEASE_ARTEFACT_OVERRIDES:-'):
                continue
            result = subprocess.run(
                [
                    "bash",
                    "-c",
                    "unset CP_RELEASE_ARTEFACT_OVERRIDES; "
                    + assignment
                    + '; printf "%s" "$CP_RELEASE_ARTEFACT_OVERRIDES"',
                ],
                capture_output=True,
                check=False,
                text=True,
                timeout=30,
            )
            assert result.returncode == 0, (path.name, assignment)
            assert isinstance(json.loads(result.stdout), dict), (path.name, assignment)
            checked += 1
    assert checked >= 3


@pytest.mark.parametrize("arguments", [(), ("bad",), (RUN, "extra")])
def test_invalid_arguments_never_call_azure(
    fake_az: tuple[dict[str, str], Path], arguments: tuple[str, ...]
) -> None:
    environment, log = fake_az
    result = _run(environment, *arguments)
    assert result.returncode != 0
    assert _calls(log) == []


def test_entry_masks_output_and_preserves_signal_exit(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    started = tmp_path / "entry-started"
    identifier = "12345678-1234-1234-1234-123456789abc"
    bash_env = tmp_path / "entry-hook.sh"
    bash_env.write_text(
        """trap 'if [[ "$BASH_COMMAND" == "main "* ]]; then
  printf "%s\\n" "$ENTRY_DIAGNOSTIC" >&2
fi' DEBUG
""",
        encoding="utf-8",
    )
    environment.update(
        AZ_BLOCK_LIST=str(started),
        BASH_ENV=str(bash_env),
        ENTRY_DIAGNOSTIC=f"diagnostic {identifier} {RUN}",
    )
    process = subprocess.Popen(
        ["bash", str(COMMAND), RUN],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists(), "fake Azure call did not start"
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=30)
    output = stdout + stderr
    assert process.returncode == 143
    assert "diagnostic <id> <run>" in output
    assert identifier not in output
    assert RUN not in output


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
    assert all(_precondition_read(call) for call in calls)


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


@pytest.mark.parametrize(
    ("access", "destination", "expected"),
    [
        ("Allow", {"destinationAddressPrefix": "10.40.3.4/32"}, False),
        ("Allow", {"destinationAddressPrefix": "10.40.3.0/24"}, True),
        ("Allow", {"destinationAddressPrefixes": ["10.40.3.0/24"]}, True),
        ("Deny", {"destinationAddressPrefix": "10.40.3.4/32"}, False),
    ],
)
def test_link_loss_preflight_detects_interrupted_rule(
    access: str, destination: dict[str, object], expected: bool
) -> None:
    rule = {
        "access": access,
        "direction": "Outbound",
        "priority": 100,
        "provisioningState": "Succeeded",
        **destination,
    }
    script = """
cp_init() { RG_SITE=site; RG_CLOUD=cloud; RG_PLATFORM=platform; CP_NAME_PREFIX=cp; }
cp_deadline() { CP_DEADLINE=$((SECONDS + 7200)); }
az() { printf '%s\\n' "$FAKE_ACCESS"; }
bounded_call() {
  case "$2" in
    cp_stack_state) CALL_OUTPUT=succeeded ;;
    cp_stack_output)
      case "$5" in
        clusterConfigurationApplied) CALL_OUTPUT=true ;;
        agentNodeNames) CALL_OUTPUT='[]' ;;
        siteContract) CALL_OUTPUT='{"exchangeNamespace":"bus.example"}' ;;
      esac ;;
    site_read_release) CALL_OUTPUT='{}' ;;
    cp_generation) CALL_OUTPUT=g123abc ;;
    read_cleanup_parameters) CALL_OUTPUT='{}' ;;
    az)
      if [[ "$*" == *parameters.profile.value* ]]; then CALL_OUTPUT='"lean"'
      else CALL_OUTPUT="$FAKE_RULE"; fi ;;
  esac
}
load_settings() { CP_PRIVATE_ENDPOINT_PREFIX=10.40.3.0/24; CP_SERVICE_BUS_HOST=bus.example; }
find_endpoint() { SERVICE_BUS_IP=10.40.3.4; }
partner_preflight() { :; }
check_cloud_images() { :; }
cleanup() { :; }
wait_probe() { echo PRECHECK_OK; return 42; }
rule_set() { echo UNEXPECTED_RULE_UPDATE; return 1; }
exec > >(cp_sanitise | sed -u -E 's/r[0-9a-f]{6}/<run>/g') 2>&1
main r123abc
"""
    result = _function(os.environ | {"FAKE_ACCESS": access, "FAKE_RULE": json.dumps(rule)}, script)
    output = result.stdout + result.stderr
    assert result.returncode == (42 if expected else 1)
    assert ("PRECHECK_OK" in output) == expected
    assert "UNEXPECTED_RULE_UPDATE" not in output
    if not expected:
        assert "./deploy.sh site-up <run>" in output
        assert "10.40.3.4" not in output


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
    calls = [call for call in _calls(log) if call[:3] == ["vm", "run-command", "create"]]
    assert len(calls) == 1


@pytest.mark.parametrize("response", ["not-json", "{}", '{"httpStatus":202}'])
def test_unknown_partner_submission_is_not_repeated(
    fake_az: tuple[dict[str, str], Path], response: str
) -> None:
    environment, log = fake_az
    environment["AZ_RUN_OUTPUT"] = response
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
PARTNER_PRINCIPAL=00000000-0000-0000-0000-000000000001
KEY_VAULT_ID=/vault/test
PARTNER_GATEWAY=gateway.example.test
PARTITION=sample
APPLICATION=00000000-0000-0000-0000-000000000002
RECORD_ID=sample-record:R-17
partner_vault_probe() { NODE_OUTPUT='{"status":"ready"}'; }
if partner_submit; then exit 9; fi
printf 'received=%s\\n' "$RECEIVED"
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "received=may\n"
    calls = [call for call in _calls(log) if call[:3] == ["vm", "run-command", "create"]]
    assert len(calls) == 1
    assert "partner_message.sh" in calls[0][calls[0].index("--script") + 1]


@pytest.mark.parametrize(
    ("probes", "submission", "expected_probes", "expected_submissions", "received", "success"),
    [
        ([{"status": "rbac-forbidden"}, {"status": "ready"}], "accepted", 2, 1, "may", True),
        ([{"status": "rbac-forbidden"}], "accepted", 8, 0, "none", False),
        ([{"status": "unavailable"}], "accepted", 1, 0, "none", False),
        ([{"status": "rbac-forbidden", "extra": 1}], "accepted", 1, 0, "none", False),
        ([{}], "accepted", 1, 0, "none", False),
        ([{"status": "ready"}], "timeout", 1, 1, "may", False),
        ([{"status": "ready"}], "unknown", 1, 1, "may", False),
        ([{"status": "ready"}], "zero", 1, 1, "may", False),
        ([{"status": "ready"}], "error", 1, 1, "may", False),
        ([{"status": "ready"}], "malformed-202", 1, 1, "may", False),
        ([{"status": "ready"}], "masked-id", 1, 1, "may", False),
    ],
)
def test_partner_preflight_before_single_submission(
    fake_az: tuple[dict[str, str], Path],
    probes: list[dict[str, object]],
    submission: str,
    expected_probes: int,
    expected_submissions: int,
    received: str,
    success: bool,
) -> None:
    environment, _ = fake_az
    environment.update(PROBE_RESPONSES=json.dumps(probes), SUBMISSION=submission)
    result = _function(
        environment,
        """
cp_init
PARTNER_PRINCIPAL=00000000-0000-0000-0000-000000000001
KEY_VAULT_ID=/vault/kv-test
PARTNER_GATEWAY=gateway.example.test
PARTITION=sample
APPLICATION=00000000-0000-0000-0000-000000000002
RECORD_ID=sample-record:R-17
PROBE_COUNT=0
SUBMIT_COUNT=0
bounded_call() {
  shift
  if [ "$1" = sleep ]; then return 0; fi
  CALL_OUTPUT="$("$@")"
}
partner_vault_probe() {
  NODE_OUTPUT="$(jq -c --argjson idx "$PROBE_COUNT" '.[$idx] // .[-1]' <<<"$PROBE_RESPONSES")"
  PROBE_COUNT=$((PROBE_COUNT + 1))
}
node_tool() {
  SUBMIT_COUNT=$((SUBMIT_COUNT + 1))
  case "$SUBMISSION" in
    accepted) NODE_OUTPUT='{"httpStatus":202,"status":"received",
      "messageId":"msg-0123456789ABCDEFGHJKMNPQRS"}' ;;
    timeout) return 1 ;;
    unknown) NODE_OUTPUT=not-json ;;
    zero) NODE_OUTPUT='{"httpStatus":0,"messageId":null,"status":"not-submitted"}' ;;
    error) NODE_OUTPUT='{"httpStatus":503,"messageId":null,"status":"not-submitted"}' ;;
    malformed-202) NODE_OUTPUT='{"httpStatus":202}' ;;
    masked-id) NODE_OUTPUT='{"httpStatus":202,"messageId":"<redacted>","status":"received"}' ;;
  esac
}
remove_roles() { return 0; }
outcome=failed
if partner_submit; then outcome=passed; fi
printf '%s %s %s %s\\n' "$PROBE_COUNT" "$SUBMIT_COUNT" "$RECEIVED" "$outcome"
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        f"{expected_probes} {expected_submissions} {received} {'passed' if success else 'failed'}\n"
    )
    if submission == "masked-id":
        assert "Invalid messageId." in result.stderr
        assert "<redacted>" not in result.stderr


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ("ready", "ready"),
        ("rbac", "rbac-forbidden"),
        ("other403", "unavailable"),
        ("bad403", "unavailable"),
        ("failure", "unavailable"),
        ("identity403", "unavailable"),
    ],
)
def test_vault_probe_is_content_free(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, response: str, expected: str
) -> None:
    environment, _ = fake_az
    (tmp_path / "sitecustomize.py").write_text(
        """
import http.client
import json
import os
from pathlib import Path

class Response:
    def __init__(self, status, body):
        self.status = status
        self.body = body
    def read(self, limit):
        return self.body[:limit]

class Connection:
    def __init__(self, host, timeout):
        self.host = host
    def request(self, method, path, headers):
        self.path = path
        if self.host != "169.254.169.254":
            assert headers["Authorization"] == "Bearer " + "private-token"
            with Path(os.environ["PROBE_LOG"]).open("a") as log:
                log.write(path + "\\n")
    def getresponse(self):
        mode = os.environ["PROBE_RESPONSE"]
        if self.host == "169.254.169.254":
            return Response(403 if mode == "identity403" else 200,
                            b'{"access_token":"private-token"}')
        if mode == "failure":
            raise OSError("private-error")
        if mode == "rbac":
            return Response(403, json.dumps({"error": {
                "code": "Forbidden",
                "message": "private-diagnostic",
                "innererror": {"code": "ForbiddenByRbac"},
            }}).encode())
        if mode == "other403":
            return Response(403, b'{"error":{"code":"Forbidden",'
                                 b'"innererror":{"code":"ForbiddenByFirewall"}}}')
        if mode == "bad403":
            return Response(403, b'private-malformed-error')
        return Response(200, b'{"value":"private-secret"}')
    def close(self):
        pass

http.client.HTTPConnection = Connection
http.client.HTTPSConnection = Connection
""",
        encoding="utf-8",
    )
    log = tmp_path / "probe.log"
    environment.update(PYTHONPATH=str(tmp_path), PROBE_RESPONSE=response, PROBE_LOG=str(log))
    result = _function(
        environment,
        """
KEY_VAULT_ID=/vault/kv-test
PARTITION=sample
node_script() { NODE_OUTPUT="$(bash -c "$1")"; }
partner_vault_probe
printf '%s\\n' "$NODE_OUTPUT"
""",
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"status": expected}
    assert "private-" not in result.stdout + result.stderr
    if response == "ready":
        assert log.read_text(encoding="utf-8").splitlines() == [
            "/secrets/partner-test-issuer?api-version=7.4",
            "/secrets/partner-test-client-sample?api-version=7.4",
            "/secrets/partner-gateway-tls?api-version=7.4",
        ]


@pytest.mark.parametrize("dns", ["mismatch", "unresolved"])
def test_probe_rejects_wrong_or_missing_dns(fake_az: tuple[dict[str, str], Path], dns: str) -> None:
    environment, _ = fake_az
    environment["AZ_RUN_OUTPUT"] = json.dumps(
        {
            "action": "probe",
            "run": "t123abc",
            "outcome": "ok",
            "dns": dns,
            "ports": {"5671": "open"},
            "time": "2026-12-04T00:00:00Z",
        }
    )
    result = _function(
        environment,
        "cp_init; CP_RUN_ID=r123abc; RUN_ID=t123abc; "
        "CP_SERVICE_BUS_HOST=example.servicebus.windows.net; SERVICE_BUS_IP=10.40.3.4; probe",
    )
    assert result.returncode != 0


@pytest.mark.parametrize("restore_failure", [False, True])
def test_cleanup_restores_rule_first_and_continues_after_failure(
    fake_az: tuple[dict[str, str], Path], restore_failure: bool
) -> None:
    environment, log = fake_az
    environment["AZ_AUTO_NODE"] = "true"
    if restore_failure:
        environment["AZ_FAIL_RESTORE"] = "true"
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
CP_GENERATION=g123abc
CP_CREATED_AT=2026-12-04T00:00:00Z
SITE_STACK=cp-site-r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
NSG=test
RULE_ORIGINAL=10.40.3.0/24
STARTED_AT=2026-12-04T00:00:00Z
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
KEYS_STARTED=true
CONFIGURATION_STARTED=true
CLEANUP_PARAMETERS='{}'
ROLE_ASSIGNMENT_IDS=(role-one)
trap cleanup EXIT
exit 1
""",
        timeout=90,
    )
    assert result.returncode != 0
    calls = _calls(log)
    restore_rule = next(
        i
        for i, call in enumerate(calls)
        if call[:4] == ["network", "nsg", "rule", "update"]
        and call[call.index("--access") + 1] == "Allow"
    )
    node_calls = [
        (i, call[call.index("--script") + 1])
        for i, call in enumerate(calls)
        if call[:3] == ["vm", "run-command", "create"]
    ]
    assert node_calls and restore_rule < node_calls[0][0]
    assert any("link_loss.sh start" in script and "restore" in script for _, script in node_calls)
    assert any("link_loss.sh remove" in script for _, script in node_calls)
    assert any("user_token_keys.sh remove" in script for _, script in node_calls)
    assert any(call[:3] == ["role", "assignment", "delete"] for call in calls)
    assert any(call[:3] == ["stack", "group", "create"] for call in calls)


def test_signal_restores_rule_and_intake(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, log = fake_az
    environment["AZ_AUTO_NODE"] = "true"
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
NSG=test
RULE_ORIGINAL=10.40.3.0/24
STARTED_AT=2026-12-04T00:00:00Z
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
trap cleanup EXIT
trap 'exit 143' TERM
kill -TERM "$$"
exit 0
""",
    )
    assert result.returncode == 143
    calls = _calls(log)
    assert any(
        call[:4] == ["network", "nsg", "rule", "update"]
        and call[call.index("--access") + 1] == "Allow"
        for call in calls
    )
    assert any(
        call[:3] == ["vm", "run-command", "create"]
        and "link_loss.sh start" in call[call.index("--script") + 1]
        and "restore" in call[call.index("--script") + 1]
        for call in calls
    )


def test_external_signal_interrupts_blocked_run_command_and_starts_cleanup(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, log = fake_az
    started = tmp_path / "probe-started"
    release = tmp_path / "release-probe"
    environment.update(
        AZ_AUTO_NODE="true", AZ_BLOCK_PROBE=str(started), AZ_RELEASE_PROBE=str(release)
    )
    commands = """
cp_init
CP_RUN_ID=r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
NSG=test
RULE_ORIGINAL=10.40.3.0/24
STARTED_AT=2026-12-04T00:00:00Z
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
trap cleanup EXIT
trap 'exit 143' TERM
node_tool link_loss.sh probe "$RUN_ID" example.servicebus.windows.net 10.40.3.4
"""
    process = subprocess.Popen(
        ["bash", "-c", _source() + "\n" + commands],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists(), "fake Azure probe did not start"
        process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if any(call[:4] == ["network", "nsg", "rule", "update"] for call in _calls(log)):
                break
            time.sleep(0.02)
        else:
            pytest.fail("cleanup did not start while the Azure call was blocked")
    finally:
        release.touch()
        try:
            process.wait(timeout=60)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)
    assert process.returncode == 143
    calls = _calls(log)
    assert any(
        call[:3] == ["vm", "run-command", "create"]
        and "link_loss.sh start" in call[call.index("--script") + 1]
        and "restore" in call[call.index("--script") + 1]
        for call in calls
    )


def test_cleanup_uses_bounded_relative_restore_budget(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    environment["AZ_AUTO_NODE"] = "true"
    environment["TIMEOUT_LOG"] = str(tmp_path / "timeouts.jsonl")
    timeout = Path(environment["PATH"].split(":")[0]) / "timeout"
    timeout.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
with open(os.environ["TIMEOUT_LOG"], "a", encoding="utf-8") as output:
    output.write(json.dumps(sys.argv[1:]) + "\\n")
os.execv("/usr/bin/timeout", ["timeout", *sys.argv[1:]])
""",
        encoding="utf-8",
    )
    timeout.chmod(0o755)
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
NSG=test
RULE_ORIGINAL=10.40.3.0/24
STARTED_AT=2026-12-04T00:00:00Z
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
COMMITTER_STARTED=true
KEYS_STARTED=true
ROLE_ASSIGNMENT_IDS=(role-one)
trap cleanup EXIT
exit 1
""",
    )
    assert result.returncode != 0
    calls = [json.loads(line) for line in Path(environment["TIMEOUT_LOG"]).read_text().splitlines()]
    assert all(call[:2] == ["-k", "1"] for call in calls)
    rule_calls = [call for call in calls if call[3:7] == ["az", "network", "nsg", "rule"]]
    role_calls = [call for call in calls if call[3:6] == ["az", "role", "assignment"]]
    node_calls = [call for call in calls if call[3:7] == ["az", "vm", "run-command", "create"]]
    assert rule_calls and all(0 < int(call[2]) <= 300 for call in rule_calls)
    assert role_calls and all(0 < int(call[2]) <= 150 for call in role_calls)
    assert node_calls
    scripts = [(call, call[call.index("--script") + 1]) for call in node_calls]
    restore = [
        script for _, script in scripts if "link_loss.sh start" in script and "restore" in script
    ]
    assert len(restore) == 1
    words = shlex.split(restore[0])
    index = next(i for i, word in enumerate(words) if word.endswith("link_loss.sh"))
    assert 0 < int(words[index + 14]) <= 480
    removals = [call for call, script in scripts if " remove" in script]
    assert removals and all(0 < int(call[2]) <= 1200 for call in removals)
    for tool in ("link_loss.sh", "sample_commit.sh", "user_token_keys.sh"):
        limits = [int(call[2]) for call, script in scripts if f"{tool} remove" in script]
        assert limits and all(limit >= 300 for limit in limits)
    assert all("date -u" not in script for _, script in scripts)


def test_cleanup_clips_restore_and_attempts_it_after_remove_failure(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, log = fake_az
    environment.update(AZ_AUTO_NODE="true", AZ_FAIL_REMOVE="true")
    result = _function(
        environment,
        """
cp_init
CP_DEADLINE=$((SECONDS + 200))
CP_RUN_ID=r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
STARTED_AT=2026-12-04T00:00:00Z
PAUSE_STARTED=true
TOOLS_STARTED=true
trap cleanup EXIT
exit 0
""",
    )
    assert result.returncode != 0
    assert "restoration remains unconfirmed" in result.stderr
    scripts = [
        call[call.index("--script") + 1]
        for call in _calls(log)
        if call[:3] == ["vm", "run-command", "create"]
    ]
    restore = [script for script in scripts if "link_loss.sh start" in script]
    assert len(restore) == 1
    words = shlex.split(restore[0])
    index = next(i for i, word in enumerate(words) if word.endswith("link_loss.sh"))
    assert 0 < int(words[index + 14]) <= 94


def test_cleanup_reserves_attempts_after_full_step_budgets(
    fake_az: tuple[dict[str, str], Path],
) -> None:
    environment, _ = fake_az
    result = _function(
        environment,
        """
cp_init
CP_DEADLINE=$((SECONDS + 1800))
RUN_ID=t123abc
REMOTE_DIR=/node
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
COMMITTER_STARTED=true
KEYS_STARTED=true
CONFIGURATION_STARTED=true
CLEANUP_PARAMETERS='{}'
ROLE_ASSIGNMENT_IDS=(role-one)
rule_set() { echo "rule:$3"; SECONDS=$((SECONDS + $3)); }
node_tool() {
  echo "$1:$NODE_TIMEOUT" >&2
  SECONDS=$((SECONDS + NODE_TIMEOUT))
  case "$1" in
    link_loss.sh) NODE_OUTPUT='{"action":"remove","run":"t123abc","outcome":"removed"}' ;;
    sample_commit.sh) NODE_OUTPUT='{"action":"remove","job":"removed"}' ;;
    user_token_keys.sh) NODE_OUTPUT='{"keys":"removed","mounted":true,"ready":true}' ;;
  esac
}
phase_start() { echo "restore:$2"; SECONDS=$((SECONDS + NODE_TIMEOUT)); }
phase_wait() { SECONDS=$((SECONDS + $2)); }
remove_roles() { echo "roles:$1"; SECONDS=$((SECONDS + $1)); }
node_script() {
  echo "directory:$NODE_TIMEOUT" >&2
  SECONDS=$((SECONDS + NODE_TIMEOUT))
  NODE_OUTPUT='{"removed":true}'
}
restore_configuration() { echo "stack:$1" >&2; SECONDS=$((SECONDS + $1)); }
CP_GENERATION=g123abc
CP_RUN_ID=r123abc
CP_CREATED_AT=2026-12-04T00:00:00Z
SITE_STACK=cp-site-r123abc
trap cleanup EXIT
exit 0
""",
    )
    assert result.returncode == 0, result.stderr
    lines = (result.stdout + result.stderr).splitlines()
    for step in (
        "rule:",
        "restore:",
        "roles:",
        "sample_commit.sh:",
        "user_token_keys.sh:",
        "directory:",
        "stack:",
    ):
        assert any(line.startswith(step) and int(line.split(":")[1]) > 0 for line in lines)
    assert sum(line.startswith("link_loss.sh:") for line in lines) == 2
    assert "stack:900" in lines


_CLEANUP_CONFIRMATION_SCRIPT = """
cp_init
CP_RUN_ID=r123abc
CP_GENERATION=g123abc
CP_CREATED_AT=2026-12-04T00:00:00Z
SITE_STACK=cp-site-r123abc
RUN_ID=t123abc
REMOTE_DIR=/node
NSG=test
RULE_ORIGINAL=10.40.3.0/24
STARTED_AT=2026-12-04T00:00:00Z
FAULT_STARTED=true
PAUSE_STARTED=true
TOOLS_STARTED=true
COMMITTER_STARTED=true
KEYS_STARTED=true
CONFIGURATION_STARTED=true
CLEANUP_PARAMETERS='{}'
ROLE_ASSIGNMENT_IDS=(role-one)
LINK_REMOVE_COUNT=0
rule_set() { echo 'attempt:rule' >&2; [[ "$FAILURE" != rule ]]; }
node_tool() {
  echo "attempt:$1:$2" >&2
  case "$1:$2" in
    link_loss.sh:remove)
      LINK_REMOVE_COUNT=$((LINK_REMOVE_COUNT + 1))
      NODE_OUTPUT='{"action":"remove","run":"t123abc","outcome":"removed"}'
      case "$FAILURE" in
        link-missing) NODE_OUTPUT='{}' ;;
        link-final-missing) if (( LINK_REMOVE_COUNT == 2 )); then NODE_OUTPUT='{}'; fi ;;
        link-action) NODE_OUTPUT='{"action":"status","run":"t123abc","outcome":"removed"}' ;;
        link-run) NODE_OUTPUT='{"action":"remove","run":"other","outcome":"removed"}' ;;
        link-outcome) NODE_OUTPUT='{"action":"remove","run":"t123abc","outcome":"failed"}' ;;
      esac ;;
    link_loss.sh:start)
      NODE_OUTPUT='{"action":"start","run":"t123abc","phase":"restore","outcome":"started"}' ;;
    link_loss.sh:status)
      NODE_OUTPUT="$RESTORE_RESPONSE" ;;
    sample_commit.sh:remove)
      NODE_OUTPUT='{"action":"remove","job":"removed"}'
      case "$FAILURE" in
        commit-missing) NODE_OUTPUT='{}' ;;
        commit-action) NODE_OUTPUT='{"action":"start","job":"removed"}' ;;
        commit-job) NODE_OUTPUT='{"action":"remove","job":"running"}' ;;
      esac ;;
    user_token_keys.sh:remove)
      NODE_OUTPUT='{"keys":"removed","mounted":true,"ready":true}'
      case "$FAILURE" in
        keys-missing) NODE_OUTPUT='{}' ;;
        keys-result) NODE_OUTPUT='{"keys":"present","mounted":true,"ready":true}' ;;
        keys-restarted) NODE_OUTPUT='{"keys":"removed","restarted":false,"ready":true}' ;;
        keys-ready) NODE_OUTPUT='{"keys":"removed","mounted":true,"ready":false}' ;;
      esac ;;
  esac
}
remove_roles() { echo 'attempt:roles' >&2; [[ "$FAILURE" != roles ]]; }
node_script() {
  echo 'attempt:directory' >&2
  NODE_OUTPUT='{"removed":true}'
  case "$FAILURE" in
    directory-missing) NODE_OUTPUT='{}' ;;
    directory-wrong) NODE_OUTPUT='{"removed":false}' ;;
  esac
}
restore_configuration() { echo 'attempt:configuration' >&2; [[ "$FAILURE" != configuration ]]; }
trap cleanup EXIT
exit 0
"""

_RESTORE_LINES = [
    {
        "run": "t123abc",
        "phase": "restore",
        "step": "intake",
        "outcome": "passed",
        "intake": True,
        "changed": True,
    },
    {
        "run": "t123abc",
        "phase": "restore",
        "step": "decision",
        "outcome": "passed",
        "result": "none",
    },
    {"run": "t123abc", "phase": "restore", "step": "phase", "outcome": "passed"},
]


def _restore_response(lines: list[dict[str, object]]) -> str:
    return json.dumps(
        {
            "action": "status",
            "run": "t123abc",
            "phase": "restore",
            "outcome": "ok",
            "state": "succeeded",
            "lines": lines,
        }
    )


def _assert_cleanup_row(output: str, step: str, outcome: str) -> None:
    assert any(
        re.fullmatch(
            rf"\s*(?:\|\s*)?{re.escape(step)}\s+(?:\|\s*)?"
            rf"{re.escape(outcome)}\s*(?:\|)?\s*",
            line,
            re.IGNORECASE,
        )
        for line in output.splitlines()
    ), output


def test_cleanup_accepts_confirmed_results() -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "FAILURE": "none",
        "RESTORE_RESPONSE": _restore_response(_RESTORE_LINES),
    }
    result = _function(environment, _CLEANUP_CONFIRMATION_SCRIPT)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "response",
    [
        "{}",
        '{"access":"Deny","destinationAddressPrefix":"10.40.3.0/24",'
        '"destinationAddressPrefixes":[],"provisioningState":"Succeeded"}',
        '{"access":"Allow","destinationAddressPrefix":"10.40.3.1/32",'
        '"destinationAddressPrefixes":[],"provisioningState":"Succeeded"}',
        '{"access":"Allow","destinationAddressPrefix":"10.40.3.0/24",'
        '"destinationAddressPrefixes":[],"provisioningState":"Updating"}',
    ],
)
def test_rule_restoration_rejects_unconfirmed_readback(response: str) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "RULE_RESPONSE": response,
    }
    result = _function(
        environment,
        """
cp_init
NSG=test
exec 3>&2
timeout() {
  shift 3
  echo "attempt:$*" >&3
  if [[ "$*" == *'nsg rule show'* ]]; then printf '%s\\n' "$RULE_RESPONSE"; fi
}
sleep() { :; }
if rule_set Allow 10.40.3.0/24 30; then exit 9; fi
""",
    )
    assert result.returncode == 0, result.stderr
    assert "nsg rule update" in result.stderr
    assert "nsg rule show" in result.stderr


@pytest.mark.parametrize(
    ("failure", "step", "outcome"),
    [
        ("rule", "kill switch", "not restored"),
        ("link-missing", "link-loss jobs", "not removed"),
        ("link-final-missing", "link-loss jobs", "not removed"),
        ("link-action", "link-loss jobs", "not removed"),
        ("link-run", "link-loss jobs", "not removed"),
        ("link-outcome", "link-loss jobs", "not removed"),
        ("roles", "role assignments", "not removed"),
        ("commit-missing", "sample committer", "not removed"),
        ("commit-action", "sample committer", "not removed"),
        ("commit-job", "sample committer", "not removed"),
        ("keys-missing", "user token keys", "not removed"),
        ("keys-result", "user token keys", "not removed"),
        ("keys-restarted", "user token keys", "not removed"),
        ("keys-ready", "user token keys", "not removed"),
        ("directory-missing", "node tools", "not removed"),
        ("directory-wrong", "node tools", "not removed"),
        ("configuration", "site configuration", "not restored (stack unknown)"),
    ],
)
def test_cleanup_reports_unconfirmed_steps_and_continues(
    failure: str, step: str, outcome: str
) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "FAILURE": failure,
        "RESTORE_RESPONSE": _restore_response(_RESTORE_LINES),
    }
    result = _function(environment, _CLEANUP_CONFIRMATION_SCRIPT)
    assert result.returncode != 0
    _assert_cleanup_row(result.stdout + result.stderr, step, outcome)
    for attempt in (
        "rule",
        "link_loss.sh:remove",
        "link_loss.sh:start",
        "link_loss.sh:status",
        "roles",
        "sample_commit.sh:remove",
        "user_token_keys.sh:remove",
        "directory",
        "configuration",
    ):
        assert f"attempt:{attempt}" in result.stderr


@pytest.mark.parametrize(
    "lines",
    [
        [],
        _RESTORE_LINES[1:],
        [_RESTORE_LINES[0], _RESTORE_LINES[2]],
        _RESTORE_LINES[:2],
        [{**_RESTORE_LINES[0], "intake": False}, *_RESTORE_LINES[1:]],
        [_RESTORE_LINES[0], {**_RESTORE_LINES[1], "result": "timed-out"}, _RESTORE_LINES[2]],
        [{**_RESTORE_LINES[0], "run": "other"}, *_RESTORE_LINES[1:]],
        [_RESTORE_LINES[0], {**_RESTORE_LINES[1], "phase": "resume"}, _RESTORE_LINES[2]],
        [*_RESTORE_LINES, _RESTORE_LINES[0]],
    ],
)
def test_cleanup_rejects_missing_or_wrong_restore_lines(
    lines: list[dict[str, object]],
) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "FAILURE": "restore",
        "RESTORE_RESPONSE": _restore_response(lines),
    }
    result = _function(environment, _CLEANUP_CONFIRMATION_SCRIPT)
    assert result.returncode != 0
    _assert_cleanup_row(result.stdout + result.stderr, "intake", "not restored")
    _assert_cleanup_row(result.stdout + result.stderr, "open decision", "not removed")
    for attempt in (
        "roles",
        "sample_commit.sh:remove",
        "user_token_keys.sh:remove",
        "directory",
        "configuration",
    ):
        assert f"attempt:{attempt}" in result.stderr


@pytest.mark.parametrize("readback", ["missing", "present", "invalid"])
def test_role_deletion_requires_empty_readback_and_continues(readback: str) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "READBACK": readback,
        "CP_ROLE_READBACK_PAUSE": "1",
    }
    result = _function(
        environment,
        """
cp_init
ROLE_ASSIGNMENT_IDS=(role-one role-two)
exec 3>&2
timeout() {
  shift 3
  echo "attempt:$*" >&3
  case "$*" in
    *'assignment list'*)
      case "$READBACK" in
        missing) return 1 ;;
        present) echo '[{"id":"role-one"}]' ;;
        invalid) echo 'not-json' ;;
      esac ;;
  esac
}
if remove_roles 120; then exit 9; fi
""",
    )
    assert result.returncode == 0, result.stderr
    assert "assignment delete" in result.stderr
    assert "role-one" in result.stderr and "role-two" in result.stderr
    # A deletion can take a moment to show, so a read-back that still lists the assignment or
    # fails is repeated up to three times; role-two is absent from the list in "present".
    assert result.stderr.count("assignment list") == (4 if readback == "present" else 6)


def test_role_deletion_accepts_empty_readbacks() -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
    }
    result = _function(
        environment,
        """
cp_init
ROLE_ASSIGNMENT_IDS=(role-one role-two)
exec 3>&2
timeout() {
  shift 3
  echo "attempt:$*" >&3
  if [[ "$*" == *'assignment list'* ]]; then echo '[]'; fi
}
remove_roles 120
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("assignment delete") == 2
    assert result.stderr.count("assignment list") == 2
    # The CLI refuses --all together with --scope, and principal names would need Microsoft Graph.
    assert "--all" not in result.stderr
    assert result.stderr.count("--fill-principal-name false") == 2


def test_role_deletion_timeout_cannot_starve_later_roles() -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
    }
    result = _function(
        environment,
        """
cp_init
ROLE_ASSIGNMENT_IDS=(role-one role-two role-three)
exec 3>&2
timeout() {
  local budget="$3"
  shift 3
  echo "attempt:$*:budget=$budget" >&3
  if [[ "$*" == *'assignment delete'* ]]; then
    SECONDS=$((SECONDS + budget))
    return 124
  fi
  echo '[]'
}
if remove_roles 120; then exit 9; fi
""",
    )
    assert result.returncode == 0, result.stderr
    for role in ("role-one", "role-two", "role-three"):
        assert f"--ids {role}" in result.stderr


@pytest.mark.parametrize("failure", ["create", "state", "missing", "invalid", "present", "none"])
def test_configuration_restoration_requires_readback(tmp_path: Path, failure: str) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "FAILURE": failure,
        "TMPDIR": str(tmp_path),
        "PARAMETER_PATH": str(tmp_path / "parameter-path"),
    }
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
CP_GENERATION=g123abc
CP_CREATED_AT=2026-12-04T00:00:00Z
SITE_STACK=cp-site-r123abc
CLEANUP_PARAMETERS='{}'
exec 3>&2
timeout() {
  shift 3
  echo "attempt:$*" >&3
  case "$*" in
    *'stack group create'*)
      while [[ "$1" != --parameters ]]; do shift; done
      local parameters="${2#@}"
      [[ "$2" == @* && -f "$parameters" && "$(stat -c %a "$parameters")" == 600 ]] || return 1
      [[ "$(cat "$parameters")" == '{}' ]] || return 1
      printf '%s' "$parameters" >"$PARAMETER_PATH"
      [[ "$FAILURE" != create ]] ;;
    *'stack group show'*)
      if [[ "$FAILURE" == state ]]; then echo Failed; else echo Succeeded; fi ;;
    *'k8s-configuration flux list'*)
      case "$FAILURE" in
        missing) return 1 ;;
        invalid) echo invalid ;;
        present) echo '[{"name":"release-tier-a-tests"}]' ;;
        *) echo '[]' ;;
      esac ;;
  esac
}
restore_configuration 120
""",
    )
    assert (result.returncode == 0) == (failure == "none")
    assert "stack group create" in result.stderr
    assert not Path(Path(environment["PARAMETER_PATH"]).read_text()).exists()
    assert list(tmp_path.iterdir()) == [Path(environment["PARAMETER_PATH"])]
    if failure not in {"create", "state"}:
        assert "k8s-configuration flux list" in result.stderr


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        ("timeout-create", "restored"),
        ("conflict", "restored"),
        ("operation-in-progress", "restored"),
        ("failed", "not restored (stack failed)"),
        ("present", "not restored (test configuration present)"),
        ("timeout", "not restored (time limit)"),
        ("error", "not restored (stack AuthorizationFailed)"),
    ],
)
def test_cleanup_configuration_reports_stack_outcome(scenario: str, expected: str) -> None:
    result = _function(
        os.environ
        | {
            "AZURE_RESOURCE_GROUP": "rg-test",
            "AZURE_LOCATION": "swedencentral",
            "SCENARIO": scenario,
        },
        """
cp_init
CP_DEADLINE=$((SECONDS + 1800))
CP_GENERATION=g123abc
CP_RUN_ID=r123abc
CP_CREATED_AT=2026-12-04T00:00:00Z
SITE_STACK=cp-site-r123abc
CONFIGURATION_STARTED=true
CLEANUP_PARAMETERS='{}'
SHOWS=0
bounded_call() {
  local limit="$1"
  shift
  case "$*" in
    *'stack group create'*)
      echo "create:$limit" >&2
      case "$SCENARIO" in
        timeout-create) SECONDS=$((SECONDS + limit)); CALL_ERROR=CLI-124; return 124 ;;
        conflict) CALL_ERROR=Conflict; return 1 ;;
        operation-in-progress) CALL_ERROR=AnotherOperationInProgress; return 1 ;;
        error) CALL_ERROR=AuthorizationFailed; return 1 ;;
      esac ;;
    *'stack group show'*)
      SHOWS=$((SHOWS + 1))
      echo "show:$SHOWS" >&2
      case "$SCENARIO" in
        timeout-create|conflict|operation-in-progress)
          case "$SHOWS" in
            1) CALL_OUTPUT=Deploying ;;
            2) CALL_OUTPUT=UpdatingDenyAssignments ;;
            *) CALL_OUTPUT=Succeeded ;;
          esac ;;
        failed) CALL_OUTPUT=Failed ;;
        timeout) CALL_OUTPUT=Updating ;;
        *) CALL_OUTPUT=Succeeded ;;
      esac ;;
    *'k8s-configuration flux list'*)
      echo readback >&2
      if [ "$SCENARIO" = present ]; then CALL_OUTPUT='[{"name":"release-tier-a-tests"}]'
      else CALL_OUTPUT='[]'; fi ;;
  esac
}
sleep() { SECONDS=$((SECONDS + $1)); }
trap cleanup EXIT
exit 0
""",
    )
    assert (result.returncode == 0) == (expected == "restored")
    _assert_cleanup_row(result.stdout + result.stderr, "site configuration", expected)
    if scenario in {"timeout-create", "conflict", "operation-in-progress"}:
        assert "create:780" in result.stderr
        assert all(f"show:{count}" in result.stderr for count in (1, 2, 3))
        assert "readback" in result.stderr
    if scenario in {"failed", "timeout", "error"}:
        assert "readback" not in result.stderr


@pytest.mark.parametrize(
    "command",
    [
        "az network private-endpoint list",
        "bash -c 'az network private-endpoint list'",
        'cp_stack_output cp-platform "$RG_PLATFORM" example',
    ],
)
def test_flow_call_is_interruptible(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, command: str
) -> None:
    environment, _ = fake_az
    started = tmp_path / "call-started"
    environment["AZ_BLOCK_LIST"] = str(started)
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + f"""
cp_init
CP_DEADLINE=$((SECONDS + 600))
FLOW_DEADLINE=$((SECONDS + 500))
trap cleanup EXIT
trap 'exit 143' TERM
bounded_call 400 {command}
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=60)
        assert process.returncode == 143
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_flow_deadline_interrupts_non_node_azure(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    marker = tmp_path / "call-started"
    environment["AZ_BLOCK_LIST"] = str(marker)
    result = _function(
        environment,
        """
cp_init
CP_DEADLINE=$((SECONDS + 240))
FLOW_DEADLINE=$((SECONDS + 120))
sleep() {
  while [ ! -e "$AZ_BLOCK_LIST" ]; do command sleep 0.02; done
  SECONDS=$((SECONDS + 120))
}
bounded_call 200 az network private-endpoint list
""",
    )
    assert marker.exists()
    assert result.returncode == 124


@pytest.mark.parametrize("fail_deallocate", [False, True])
@pytest.mark.parametrize("ignore_term", [False, True])
def test_interrupted_release_helper_runs_its_cleanup(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path, fail_deallocate: bool, ignore_term: bool
) -> None:
    environment, _ = fake_az
    started = tmp_path / "release-started"
    environment.update(RELEASE_STARTED=str(started), AZ_RELEASE_TEST="true")
    if fail_deallocate:
        environment["AZ_FAIL_DEALLOCATE"] = "true"
    if ignore_term:
        environment["AZ_IGNORE_TERM"] = "true"
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
cp_init
CP_DEADLINE=$((SECONDS + 600))
FLOW_DEADLINE=$((SECONDS + 500))
trap cleanup EXIT
trap 'exit 143' TERM
CALL_RELEASE=true
bounded_call 400 cp_release_images abcdef0-1
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        interrupted_at = time.monotonic()
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pytest.fail(f"release cleanup timed out: {_calls(fake_az[1])}")
        assert time.monotonic() - interrupted_at < 15
        assert process.returncode == 143
        calls = _calls(fake_az[1])
        assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == 1
        assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1
        assert not Path(f"/proc/{int(started.read_text(encoding='utf-8'))}").exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_release_timeout_does_not_interrupt_following_node_call(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, log = fake_az
    environment.update(
        AZ_RELEASE_TEST="true",
        RELEASE_STARTED=str(tmp_path / "release-started"),
        CP_INTERRUPT_FILE=str(tmp_path / "command-interrupt"),
        AZ_RUN_OUTPUT='{"ok":true}',
    )
    result = _function(
        environment,
        """
cp_init
CP_RUN_ID=r123abc
CP_DEADLINE=$((SECONDS + 600))
FLOW_DEADLINE=$((SECONDS + 500))
CALL_RELEASE=true
status=0
bounded_call 2 cp_release_images abcdef0-1 || status=$?
[ "$status" -eq 124 ]
[ ! -e "$CP_INTERRUPT_FILE" ]
[ -z "$CALL_INTERRUPT_DIR" ]
unset AZ_RELEASE_TEST
rm -f -- "$AZ_RUN_COMMAND_STATE"
node_script 'echo cleanup' >/dev/null
test "$NODE_OUTPUT" = '{"ok":true}'
test ! -e "$CP_INTERRUPT_FILE"
""",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    calls = _calls(log)
    assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1
    assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == 2
    assert not (tmp_path / "command-interrupt").exists()


def test_interrupted_release_retry_pause_runs_cleanup(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, log = fake_az
    marker = tmp_path / "pause-started"
    sleep = Path(environment["PATH"].split(os.pathsep)[0]) / "sleep"
    sleep.write_text(
        '#!/usr/bin/env bash\nif [ "$1" = 5 ]; then : >"$RETRY_PAUSE_MARKER"; fi\n'
        'exec /bin/sleep "$@"\n',
        encoding="utf-8",
    )
    sleep.chmod(0o755)
    environment.update(
        AZ_RELEASE_TEST="true",
        AZ_RELEASE_FAIL="true",
        RETRY_PAUSE_MARKER=str(marker),
        CP_RELEASE_READ_ATTEMPTS="3",
        CP_RELEASE_READ_PAUSE="30",
    )
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
cp_init
CP_DEADLINE=$((SECONDS + 600))
FLOW_DEADLINE=$((SECONDS + 500))
trap cleanup EXIT
trap 'exit 143' TERM
CALL_RELEASE=true
bounded_call 400 cp_release_images abcdef0-1
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=60)
        assert process.returncode == 143
        calls = _calls(log)
        assert sum(call[:3] == ["vm", "run-command", "create"] for call in calls) == 1
        assert sum(call[:2] == ["vm", "deallocate"] for call in calls) == 1
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_interrupted_release_waits_for_deallocation(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    started = tmp_path / "release-started"
    finished = tmp_path / "deallocation-finished"
    environment.update(
        RELEASE_STARTED=str(started),
        AZ_RELEASE_TEST="true",
        AZ_DEALLOCATE_FINISHED=str(finished),
    )
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
cp_init
CP_DEADLINE=$((SECONDS + 600))
FLOW_DEADLINE=$((SECONDS + 500))
trap cleanup EXIT
trap 'exit 143' TERM
CALL_RELEASE=true
bounded_call 400 cp_release_images abcdef0-1
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 60
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=15)
        assert process.returncode == 143
        assert finished.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


_STEP_NAMES = [
    "Tier A checks",
    "test keys",
    "open test cases closed",
    "exchange reachable before",
    "intake paused",
    "partner message submitted",
    "message received on site",
    "kill switch on",
    "exchange blocked",
    "gateway connections closed",
    "proposal during the fault",
    "no delivery during the fault",
    "fault ended",
    "kill switch off",
    "exchange reachable after",
    "delivered once",
]


def _step_rows(output: str) -> list[list[str]]:
    return [
        [part.strip() for part in line.strip("|").split("|")]
        for line in output.splitlines()
        if line.startswith("| ") and line.split("|")[1].strip() in _STEP_NAMES
    ]


@pytest.mark.parametrize("scenario", ["success", "hold-failed"])
def test_step_table_tracks_flow_and_resume_failure(scenario: str) -> None:
    result = _function(
        os.environ | {"SCENARIO": scenario},
        """
cp_init() { RG_SITE=site; RG_CLOUD=cloud; RG_PLATFORM=platform; CP_NAME_PREFIX=cp; }
cp_deadline() { CP_DEADLINE=$((SECONDS + 7200)); }
cp_run_id_ok() { return 0; }
bounded_call() {
  case "$2" in
    cp_stack_state) CALL_OUTPUT=succeeded ;;
    cp_stack_output)
      case "$5" in
        clusterConfigurationApplied) CALL_OUTPUT=true ;;
        agentNodeNames) CALL_OUTPUT='[]' ;;
        siteContract) CALL_OUTPUT='{"exchangeNamespace":"bus.example"}' ;;
      esac ;;
    site_read_release) CALL_OUTPUT='{}' ;;
    cp_generation) CALL_OUTPUT=g123abc ;;
    read_cleanup_parameters) CALL_OUTPUT='{}' ;;
    az)
      if [[ "$*" == *parameters.profile.value* ]]; then CALL_OUTPUT='"lean"'; return 0; fi
      CALL_OUTPUT='{"access":"Allow","direction":"Outbound","priority":100,
      "provisioningState":"Succeeded","destinationAddressPrefix":"10.40.3.0/24"}' ;;
  esac
}
load_settings() { CP_PRIVATE_ENDPOINT_PREFIX=10.40.3.0/24; CP_SERVICE_BUS_HOST=bus.example; }
find_endpoint() { SERVICE_BUS_IP=10.40.3.4; }
partner_preflight() { :; }
check_cloud_images() { :; }
install_tools() { :; }
partner_submit() { RECEIVED=may; }
rule_set() { :; }
wait_probe() { PROBE_OUTPUT='{"time":"2026-01-01T00:00:00Z"}'; }
probe() { PROBE_OUTPUT='{"ports":{"5671":"blocked"},"time":"2026-01-01T00:01:00Z"}'; }
restore_configuration() { :; }
node_script() { NODE_OUTPUT='{"removed":true}'; }
node_tool() {
  local tool="$1" action="$2" phase="${4:-}" lines state=succeeded
  case "$tool:$action" in
    tier_a_e2e.sh:close)
      NODE_OUTPUT="$(jq -cn --arg run "$RUN_ID" \
        '{run:$run,step:"cleanup",outcome:"passed",closedCases:0}')" ;;
    link_loss.sh:start)
      NODE_OUTPUT="$(jq -cn --arg run "$RUN_ID" --arg phase "$phase" \
        '{action:"start",run:$run,phase:$phase,outcome:"started"}')" ;;
    link_loss.sh:status)
      case "$phase" in
        received) lines='[{"step":"received","outcome":"passed",
          "correlationId":"cor-0123456789ABCDEFGHJKMNPQRS"}]' ;;
        resume)
          lines='[{"step":"decision","outcome":"passed","decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
            {"step":"proposal","outcome":"passed"},{"step":"hold","outcome":"passed","count":0}]'
          if [ "$SCENARIO" = hold-failed ]; then
            lines='[{"step":"decision","outcome":"passed","decisionId":"dec-0123456789ABCDEFGHJKMNPQRS"},
              {"step":"proposal","outcome":"passed"},{"step":"hold","outcome":"failed"}]'
            state=failed
          fi ;;
        restore) lines='[{"step":"intake","outcome":"passed","intake":true,"changed":true},
          {"step":"decision","outcome":"passed","result":"none"}]' ;;
        *) lines='[]' ;;
      esac
      NODE_OUTPUT="$(jq -cn --arg run "$RUN_ID" --arg phase "$phase" --arg state "$state" \
        --argjson lines "$lines" '{action:"status",run:$run,phase:$phase,outcome:"ok",state:$state,
        lines: (($lines + [{step:"phase",outcome:(if $state == "succeeded" then "passed"
          else "failed" end)}]) | map(. + {run:$run,phase:$phase}))}')" ;;
    link_loss.sh:close-connections)
      NODE_OUTPUT="$(jq -cn --arg run "$RUN_ID" '{action:"close-connections",run:$run,
        outcome:"closed",state:"running",before:0,after:1,closedAt:"2026-01-01T00:00:30Z"}')" ;;
    link_loss.sh:remove)
      NODE_OUTPUT="$(jq -cn --arg run "$RUN_ID" '{action:"remove",run:$run,outcome:"removed"}')" ;;
    sample_commit.sh:login) NODE_OUTPUT='{"action":"login","job":"complete"}' ;;
    sample_commit.sh:prepare) NODE_OUTPUT='{"action":"prepare","job":"complete",
      "result":{"outcome":"prepared"}}' ;;
    sample_commit.sh:remove) NODE_OUTPUT='{"action":"remove","job":"removed"}' ;;
    user_token_keys.sh:remove) NODE_OUTPUT='{"keys":"removed","mounted":true,"ready":true}' ;;
    *) NODE_OUTPUT='{}' ;;
  esac
}
main r123abc
""",
    )
    rows = _step_rows(result.stdout)
    assert [row[0] for row in rows] == _STEP_NAMES
    expected = ["passed"] * 16
    if scenario == "hold-failed":
        expected[11:] = ["failed"] + ["not run"] * 4
    assert [row[1] for row in rows] == expected
    assert all(
        duration == "-" if outcome == "not run" else re.fullmatch(r"\d+\.\d{2}m", duration)
        for _, outcome, duration in rows
    )
    assert result.returncode == (0 if scenario == "success" else 1)


def test_step_table_records_active_step_on_signal() -> None:
    result = _function(
        os.environ,
        """
trap cleanup EXIT
trap 'exit 143' TERM
begin_step "Tier A checks"
SECONDS=$((SECONDS + 60))
kill -TERM "$$"
""",
    )
    rows = _step_rows(result.stdout)
    assert result.returncode == 143
    assert [row[0] for row in rows] == _STEP_NAMES
    assert rows[0][:2] == ["Tier A checks", "failed"]
    assert re.fullmatch(r"\d+\.\d{2}m", rows[0][2])
    assert float(rows[0][2][:-1]) >= 1.0
    assert all(row[1:] == ["not run", "-"] for row in rows[1:])


def test_interrupted_release_reaps_detached_descendant(tmp_path: Path) -> None:
    marker = tmp_path / "child"
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
cp_release_images() {
  bash -c 'trap "" TERM; echo "$BASHPID" >"$MARKER"; while :; do sleep 1; done' >/dev/null &
  sleep 100
}
CP_DEADLINE=$((SECONDS + 122))
trap 'stop_call; exit 143' TERM
CALL_RELEASE=true
bounded_call 300 cp_release_images abcdef0-1
""",
        ],
        env=os.environ | {"MARKER": str(marker)},
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child = None
    try:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists()
        child = int(marker.read_text(encoding="utf-8"))
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=60)
        stat = Path(f"/proc/{child}/stat")
        assert not stat.exists() or stat.read_text(encoding="utf-8").split()[2] == "Z"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)
        if child is not None and Path(f"/proc/{child}").exists():
            os.kill(child, signal.SIGKILL)


def test_interrupted_nested_tier_a_removes_parameters(tmp_path: Path) -> None:
    marker = tmp_path / "started"
    fake_site = tmp_path / "site.sh"
    fake_site.write_text(
        """
cp_run_id_ok() { return 0; }
cp_init() { RG_SITE=rg-test; }
cp_deadline() { return 0; }
cp_enable_az_retries() { :; }
cp_remaining() { echo 125; }
cp_stack_settle() { cp_stack_state "$@"; }
cp_sanitise() { cat; }
cp_stack_state() { touch "$MARKER"; sleep 100 || return 1; }
""",
        encoding="utf-8",
    )
    tier = tmp_path / "tier.sh"
    tier.write_text(
        (ROOT / "scripts/azure-ops.d/tier-a-test.sh")
        .read_text(encoding="utf-8")
        .replace('source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"', f'source "{fake_site}"'),
        encoding="utf-8",
    )
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + f"""
CP_DEADLINE=$((SECONDS + 125))
trap 'stop_call; exit 143' TERM
CALL_TIER_A=true
bounded_call 300 bash "{tier}" r123abc
""",
        ],
        env=os.environ | {"MARKER": str(marker), "TMPDIR": str(tmp_path)},
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists()
        assert list(tmp_path.glob("tmp.*"))
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=60)
        assert not list(tmp_path.glob("tmp.*"))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)


def test_interrupted_tier_a_wait_does_not_retry(tmp_path: Path) -> None:
    marker = tmp_path / "wait-started"
    parameters = tmp_path / "parameters"
    tier_source = (ROOT / "scripts/azure-ops.d/tier-a-test.sh").read_text(encoding="utf-8")
    tier_source = tier_source.replace(
        'source "$(dirname "${BASH_SOURCE[0]}")/_site.sh"',
        f'source "{ROOT / "scripts/azure-ops.d/lib.sh"}"',
    )
    tier_source = (
        tier_source.split("\nmain() {", 1)[0]
        + """
waiting() {
  sleep 100 &
  printf '%s\\n' "$!" >>"$MARKER"
  wait "$!" || return 1
  return 1
}
main() {
  SITE_PARAMETERS="$PARAMETERS"
  : >"$SITE_PARAMETERS"
  trap tier_on_exit EXIT
  CP_WAIT_INTERVAL=1
  cp_wait test 60 waiting
}
main "$@" 2>&1 | cp_sanitise
"""
    )
    tier = tmp_path / "tier-wait.sh"
    tier.write_text(tier_source, encoding="utf-8")
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + f"""
CP_DEADLINE=$((SECONDS + 125))
trap cleanup EXIT
trap 'exit 143' TERM
CALL_TIER_A=true
bounded_call 300 bash "{tier}" r123abc
""",
        ],
        env=os.environ | {"MARKER": str(marker), "PARAMETERS": str(parameters)},
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert marker.exists()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=60)
        assert process.returncode == 143
        assert not parameters.exists()
        pids = [int(pid) for pid in marker.read_text(encoding="utf-8").splitlines()]
        assert len(pids) == 1
        assert all(not Path(f"/proc/{pid}").exists() for pid in pids)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=30)
