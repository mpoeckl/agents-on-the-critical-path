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
import sys
import time
from pathlib import Path

args = sys.argv[1:]
with Path(os.environ["AZ_LOG"]).open("a", encoding="utf-8") as output:
    output.write(json.dumps(args) + "\\n")

def option(name):
    return args[args.index(name) + 1] if name in args else ""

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
    if args[:2] in (["vm", "start"], ["vm", "deallocate"]):
        raise SystemExit(0)
    if args[:3] == ["vm", "run-command", "invoke"]:
        Path(os.environ["RELEASE_STARTED"]).write_text("started")
        while True:
            time.sleep(0.05)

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
    print(json.dumps({"id": "/role/test"}))
elif args[:3] == ["role", "assignment", "list"]:
    print("[]")
elif args[:3] == ["stack", "group", "create"]:
    pass
elif args[:3] == ["vm", "run-command", "invoke"]:
    if os.environ.get("AZ_RUN_FAIL") == "true":
        raise SystemExit(1)
    output = os.environ.get("AZ_RUN_OUTPUT", "not-json")
    if os.environ.get("AZ_AUTO_NODE") == "true":
        script = option("--scripts")
        if os.environ.get("AZ_BLOCK_PROBE") and "link_loss.sh probe" in script:
            Path(os.environ["AZ_BLOCK_PROBE"]).write_text("started")
            while not Path(os.environ["AZ_RELEASE_PROBE"]).exists():
                time.sleep(0.05)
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
    print(json.dumps({"value": [{
        "code": "ProvisioningState/succeeded",
        "message": "[stdout]\\n" + output + "\\n[stderr]\\n",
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
    source = source.rsplit('\nmain "$@"', 1)[0]
    return source


def _function(environment: dict[str, str], commands: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", _source() + "\n" + commands],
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
if partner_submit; then exit 9; fi
printf 'received=%s\\n' "$RECEIVED"
""",
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "received=may\n"
    calls = [call for call in _calls(log) if call[:3] == ["vm", "run-command", "invoke"]]
    assert len(calls) == 1
    assert "partner_message.sh" in calls[0][calls[0].index("--scripts") + 1]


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
        (i, call[call.index("--scripts") + 1])
        for i, call in enumerate(calls)
        if call[:3] == ["vm", "run-command", "invoke"]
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
        call[:3] == ["vm", "run-command", "invoke"]
        and "link_loss.sh start" in call[call.index("--scripts") + 1]
        and "restore" in call[call.index("--scripts") + 1]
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
        deadline = time.monotonic() + 5
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists(), "fake Azure probe did not start"
        process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if any(call[:4] == ["network", "nsg", "rule", "update"] for call in _calls(log)):
                break
            time.sleep(0.02)
        else:
            pytest.fail("cleanup did not start while the Azure call was blocked")
    finally:
        release.touch()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    assert process.returncode == 143
    calls = _calls(log)
    assert any(
        call[:3] == ["vm", "run-command", "invoke"]
        and "link_loss.sh start" in call[call.index("--scripts") + 1]
        and "restore" in call[call.index("--scripts") + 1]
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
    node_calls = [call for call in calls if call[3:6] == ["az", "vm", "run-command"]]
    assert rule_calls and all(0 < int(call[2]) <= 300 for call in rule_calls)
    assert role_calls and all(0 < int(call[2]) <= 120 for call in role_calls)
    assert node_calls
    scripts = [(call, call[call.index("--scripts") + 1]) for call in node_calls]
    restore = [
        script for _, script in scripts if "link_loss.sh start" in script and "restore" in script
    ]
    assert len(restore) == 1
    words = shlex.split(restore[0])
    index = next(i for i, word in enumerate(words) if word.endswith("link_loss.sh"))
    assert 0 < int(words[index + 14]) <= 480
    removals = [call for call, script in scripts if " remove" in script]
    assert removals and all(0 < int(call[2]) <= 180 for call in removals)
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
        call[call.index("--scripts") + 1]
        for call in _calls(log)
        if call[:3] == ["vm", "run-command", "invoke"]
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
CP_DEADLINE=$((SECONDS + 1200))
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
    user_token_keys.sh) NODE_OUTPUT='{"keys":"removed","restarted":true,"ready":true}' ;;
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
restore_configuration() { echo "stack:$1"; SECONDS=$((SECONDS + $1)); }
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
      NODE_OUTPUT='{"keys":"removed","restarted":true,"ready":true}'
      case "$FAILURE" in
        keys-missing) NODE_OUTPUT='{}' ;;
        keys-result) NODE_OUTPUT='{"keys":"present","restarted":true,"ready":true}' ;;
        keys-restarted) NODE_OUTPUT='{"keys":"removed","restarted":false,"ready":true}' ;;
        keys-ready) NODE_OUTPUT='{"keys":"removed","restarted":true,"ready":false}' ;;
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
        ("configuration", "site configuration", "not restored"),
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
    assert result.stderr.count("assignment list") >= 2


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
def test_configuration_restoration_requires_readback(failure: str) -> None:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "FAILURE": failure,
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
    *'stack group create'*) [[ "$FAILURE" != create ]] ;;
    *'stack group show'*)
      if [[ "$FAILURE" == state ]]; then echo Updating; else echo Succeeded; fi ;;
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
    if failure not in {"create", "state"}:
        assert "k8s-configuration flux list" in result.stderr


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
CP_DEADLINE=$((SECONDS + 60))
FLOW_DEADLINE=$((SECONDS + 50))
trap cleanup EXIT
trap 'exit 143' TERM
bounded_call 40 {command}
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 5
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=5)
        assert process.returncode == 143
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)


def test_flow_deadline_interrupts_non_node_azure(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    environment["AZ_BLOCK_LIST"] = str(tmp_path / "call-started")
    started = time.monotonic()
    result = _function(
        environment,
        """
cp_init
CP_DEADLINE=$((SECONDS + 20))
FLOW_DEADLINE=$((SECONDS + 2))
bounded_call 40 az network private-endpoint list
""",
    )
    assert result.returncode != 0
    assert time.monotonic() - started < 6


def test_interrupted_release_helper_runs_its_cleanup(
    fake_az: tuple[dict[str, str], Path], tmp_path: Path
) -> None:
    environment, _ = fake_az
    started = tmp_path / "release-started"
    environment.update(RELEASE_STARTED=str(started), AZ_RELEASE_TEST="true")
    process = subprocess.Popen(
        [
            "bash",
            "-c",
            _source()
            + """
cp_init
CP_DEADLINE=$((SECONDS + 300))
FLOW_DEADLINE=$((SECONDS + 50))
trap cleanup EXIT
trap 'exit 143' TERM
CALL_RELEASE=true
bounded_call 40 cp_release_images abcdef0-1
""",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=environment,
        cwd=ROOT,
    )
    try:
        deadline = time.monotonic() + 5
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert started.exists()
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pytest.fail(f"release cleanup timed out: {_calls(fake_az[1])}")
        assert process.returncode == 143
        assert any(call[:2] == ["vm", "deallocate"] for call in _calls(fake_az[1]))
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
