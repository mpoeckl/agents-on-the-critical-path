# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE_SCRIPT = ROOT / "scripts/tier-a/tier_a_e2e.sh"
AZURE_SCRIPT = ROOT / "scripts/azure-ops.d/tier-a-e2e.sh"
PARTNER_SCRIPT = ROOT / "scripts/azure-ops.d/_partner.sh"
ZONE_SCRIPT = ROOT / "scripts/azure-ops.d/cloud-zone-up.sh"
RUN = "t1a2b3c"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
HANDOFF = "ho-0123456789ABCDEFGHJKMNPQRS"
CORRELATION = "cor-0123456789ABCDEFGHJKMNPQRS"
MESSAGE = "msg-0123456789ABCDEFGHJKMNPQRS"


def _fake_node(tmp_path: Path, logs: str = "") -> tuple[dict[str, str], Path]:
    binary = tmp_path / "bin"
    binary.mkdir()
    calls = tmp_path / "calls.jsonl"
    fake_k3s = binary / "k3s"
    fake_k3s.write_text(
        """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
Path(os.environ["K3S_LOG"]).open("a").write(json.dumps(args) + "\\n")
Path(os.environ["HOME_LOG"]).write_text(os.environ["HOME"], encoding="utf-8")
if "get cronjob" in " ".join(args):
    print(json.dumps({
        "spec": {"jobTemplate": {"spec": {
            "template": {"spec": {"containers": [{
                "name": "e2e", "env": [
                    {"name":"SITE_TEST_RUN","value":""},
                    {"name":"TIER_A_E2E_MODE","value":"flow"},
                    {"name":"TIER_A_E2E_STARTED_AT","value":""},
                    {"name":"TIER_A_E2E_RECORD_ID","value":""}
                ]
            }]}}
        }}}
    }))
elif "get pods" in " ".join(args):
    if os.environ.get("K3S_NO_POD") != "true":
        print("e2e-pod")
elif "logs" in " ".join(args):
    if os.environ.get("K3S_LOGS_FAIL") == "true":
        print("container starting secret-canary", file=sys.stderr)
        raise SystemExit(1)
    print(os.environ.get("K3S_LOGS", ""))
elif "create -f -" in " ".join(args):
    print(sys.stdin.read(), file=Path(os.environ["K3S_JOB"]).open("w"))
elif "get job tier-a-e2e-" in " ".join(args) and "-close" in " ".join(args):
    if "-o" not in args and os.environ.get("K3S_JOB_EXISTS") == "true":
        raise SystemExit(0)
    if "-o" not in args:
        raise SystemExit(1)
    print(json.dumps({"status":{"conditions":[{"type":"Complete","status":"True"}]}}))
elif "get job" in " ".join(args):
    if os.environ.get("K3S_JOB_EXISTS") == "true":
        raise SystemExit(0)
    raise SystemExit(1)
"""
    )
    fake_k3s.chmod(0o755)
    kubectl = binary / "kubectl"
    kubectl.write_text('#!/usr/bin/env bash\nexec k3s kubectl "$@"\n', encoding="utf-8")
    kubectl.chmod(0o755)
    kubeconfig = tmp_path / "runner.kubeconfig"
    kubeconfig.write_text("test\n", encoding="utf-8")
    return (
        os.environ
        | {
            "PATH": f"{binary}:{os.environ['PATH']}",
            "K3S_LOG": str(calls),
            "K3S_JOB": str(tmp_path / "job.json"),
            "K3S_LOGS": logs,
            "HOME": str(tmp_path / "runner-home"),
            "HOME_LOG": str(tmp_path / "home-used"),
            "CP_KUBECONFIG": str(kubeconfig),
            "CP_WORK_DIR": str(tmp_path / "work"),
        },
        calls,
    )


def _run(environment: dict[str, str], *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(NODE_SCRIPT), *arguments],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )


def test_node_runner_creates_job_with_run_settings_and_removes_it(tmp_path: Path) -> None:
    environment, calls = _fake_node(tmp_path)
    result = _run(
        environment,
        "start",
        RUN,
        "2026-12-04T11:00:00Z",
        "sample-record:R-17",
    )
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "home-used").read_text() == str(tmp_path / "runner-home")
    assert json.loads(result.stdout)["outcome"] == "started"
    job = json.loads(Path(environment["K3S_JOB"]).read_text())
    container = job["spec"]["template"]["spec"]["containers"][0]
    settings = {item["name"]: item["value"] for item in container["env"]}
    assert settings == {
        "SITE_TEST_RUN": RUN,
        "TIER_A_E2E_MODE": "flow",
        "TIER_A_E2E_STARTED_AT": "2026-12-04T11:00:00Z",
        "TIER_A_E2E_RECORD_ID": "sample-record:R-17",
    }

    removed = _run(environment, "remove", RUN)
    assert removed.returncode == 0
    assert json.loads(removed.stdout)["outcome"] == "removed"
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any("create" in command for command in commands)
    assert any("delete" in command for command in commands)


def test_node_runner_close_creates_filters_and_deletes_cleanup_job(tmp_path: Path) -> None:
    line = json.dumps({"run": RUN, "step": "cleanup", "outcome": "passed", "closedCases": 3})
    environment, calls = _fake_node(
        tmp_path,
        "\n".join(
            [
                line,
                json.dumps(
                    {
                        "run": RUN,
                        "step": "cleanup",
                        "outcome": "passed",
                        "closedCases": 3,
                        "response": "secret-canary",
                    }
                ),
                json.dumps(
                    {"run": "wrong", "step": "cleanup", "outcome": "passed", "closedCases": 9}
                ),
            ]
        ),
    )

    result = _run(environment, "close", RUN)

    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == json.loads(line)
    job = json.loads(Path(environment["K3S_JOB"]).read_text())
    assert job["metadata"]["name"] == f"tier-a-e2e-{RUN}-close"
    container = job["spec"]["template"]["spec"]["containers"][0]
    settings = {item["name"]: item["value"] for item in container["env"]}
    assert settings["SITE_TEST_RUN"] == RUN
    assert settings["TIER_A_E2E_MODE"] == "close-open-cases"
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any("get cronjob tier-a-e2e" in " ".join(command) for command in commands)
    assert any(
        command[:5] == ["kubectl", "-n", "tier-a-tests", "delete", "job"]
        and f"tier-a-e2e-{RUN}-close" in command
        for command in commands
    )
    assert "secret-canary" not in result.stdout


def test_node_runner_close_refuses_an_existing_cleanup_job(tmp_path: Path) -> None:
    environment, calls = _fake_node(tmp_path)
    environment["K3S_JOB_EXISTS"] = "true"

    result = _run(environment, "close", RUN)

    assert result.returncode == 1
    assert json.loads(result.stdout)["outcome"] == "exists"
    assert not calls.read_text().count("get cronjob")


@pytest.mark.parametrize("condition", ["missing-pod", "unreadable-log"])
def test_node_runner_status_returns_no_lines_while_container_is_starting(
    tmp_path: Path, condition: str
) -> None:
    environment, calls = _fake_node(tmp_path)
    if condition == "missing-pod":
        environment["K3S_NO_POD"] = "true"
    else:
        environment["K3S_LOGS_FAIL"] = "true"

    result = _run(environment, "status", RUN)

    assert result.returncode == 0
    assert result.stdout == ""
    assert result.stderr == ""
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any("get pods" in " ".join(command) for command in commands)
    assert any("logs" in command for command in commands) == (condition == "unreadable-log")


def test_node_runner_filters_status_logs_and_caps_content(tmp_path: Path) -> None:
    expected = {
        "run": RUN,
        "step": "handed-off",
        "outcome": "passed",
        "decisionId": DECISION,
        "handoffId": HANDOFF,
    }
    environment, calls = _fake_node(
        tmp_path,
        "\n".join(
            [
                json.dumps(expected),
                '{"run":"wrong","step":"ledger","outcome":"passed"}',
                json.dumps({"run": RUN, "step": "ledger", "outcome": "passed", "token": "secret"}),
                json.dumps({"run": RUN, "step": "ledger", "outcome": "passed", "code": "x" * 4096}),
                "not json",
            ]
        ),
    )
    result = _run(environment, "status", RUN)
    assert result.returncode == 0
    assert [json.loads(line) for line in result.stdout.splitlines()] == [expected]
    assert result.stderr == ""
    assert "secret" not in result.stdout
    commands = [json.loads(line) for line in calls.read_text().splitlines()]
    assert any(
        "logs" in command
        and "-c" in command
        and "e2e" in command
        and "--limit-bytes=4096" in command
        for command in commands
    )


def test_node_runner_refuses_bad_arguments_before_kubectl(tmp_path: Path) -> None:
    environment, calls = _fake_node(tmp_path)
    result = _run(environment, "start", RUN, "not-a-time", "record")
    assert result.returncode == 2
    assert json.loads(result.stdout)["outcome"] == "arguments"
    assert not calls.exists()


def test_node_runner_filters_notification_identifiers(tmp_path: Path) -> None:
    valid = {
        "run": RUN,
        "step": "notification-sent",
        "outcome": "passed",
        "correlationId": CORRELATION,
        "messageId": MESSAGE,
    }
    bad = valid | {"correlationId": "cor-malformed"}
    environment, _ = _fake_node(tmp_path, "\n".join(map(json.dumps, [valid, bad])))
    result = _run(environment, "status", RUN)
    assert result.returncode == 0
    assert [json.loads(line) for line in result.stdout.splitlines()] == [valid]


@pytest.mark.parametrize("message_id", [MESSAGE, "<redacted>"])
def test_partner_submission_validates_message_id(message_id: str) -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    submission = source.split("partner_submission() {", 1)[1].split("\n}\n", 1)[0]
    script = f"""
source "{ROOT / "scripts/azure-ops.d/lib.sh"}"
KEY_VAULT_ID=vault RG_CLOUD=cloud RECORD_ID=record PARTITION=partner APPLICATION=app
CP_PARTNER_TOKEN_ISSUER=issuer CP_PARTNER_TOKEN_AUDIENCE=audience
begin_step() {{ CURRENT_STEP_STARTED=$SECONDS; }}
record_step() {{ :; }}
cp_stack_output() {{ echo '"gateway"'; }}
run_node_tool() {{ echo '{{"httpStatus":202,"status":"accepted","messageId":"{message_id}"}}'; }}
partner_submission() {{
{submission}
}}
partner_submission
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False, timeout=10
    )
    assert (result.returncode == 0) == (message_id == MESSAGE)
    if message_id != MESSAGE:
        assert "Invalid messageId." in result.stderr
        assert message_id not in result.stderr


@pytest.mark.parametrize(
    ("missing_line", "relay", "delivery", "expected_step", "bad_field"),
    [
        (False, 1, 1, "notification received in cloud|passed", ""),
        (False, 0, 1, "notification received in cloud|failed", ""),
        (False, 1, 0, "notification received in cloud|failed", ""),
        (True, 1, 1, "notification sent from site|failed", ""),
        (False, 1, 1, "proposal on site|failed", "decisionId"),
        (False, 1, 1, "notification sent from site|failed", "correlationId"),
        (False, 1, 1, "notification sent from site|failed", "messageId"),
        (False, 1, 1, "handed off|failed", "handoffId"),
    ],
)
def test_tier_a_flow_requires_cloud_notification(
    tmp_path: Path,
    missing_line: bool,
    relay: int,
    delivery: int,
    expected_step: str,
    bad_field: str,
) -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    flow = source.split("run_flow() {", 1)[1].split("\n}\n", 1)[0]
    lines = [
        {"step": "proposal", "outcome": "passed", "decisionId": DECISION},
        {
            "step": "notification-sent",
            "outcome": "passed",
            "correlationId": CORRELATION,
            "messageId": MESSAGE,
        },
        {"step": "approved", "outcome": "passed", "decisionId": DECISION},
        {"step": "handed-off", "outcome": "passed", "decisionId": DECISION, "handoffId": HANDOFF},
        {"step": "closed", "outcome": "passed"},
        {"step": "ledger", "outcome": "passed"},
    ]
    if missing_line:
        lines.pop(1)
    if bad_field:
        next(line for line in lines if bad_field in line)[bad_field] = "<redacted>"
    lines[0]["noise"] = "11111111-2222-4333-8444-555555555555 10.1.2.3 " + "x" * 60
    (tmp_path / "logs").write_text("\n".join(map(json.dumps, lines)))
    script = f"""
source "{ROOT / "scripts/azure-ops.d/lib.sh"}"
source "{PARTNER_SCRIPT}"
TEMP_DIR="{tmp_path}"
RG_PLATFORM=platform
RUN_ID={RUN}
FLOW_STARTED_AT=2026-01-01T00:00:00Z
RECORD_ID=sample
cp_remaining() {{ echo 0; }}
cp_sleep() {{ SECONDS=$((SECONDS + 300)); }}
cp_stack_output() {{ printf '"11111111-2222-4333-8444-555555555555"'; }}
az() {{ printf '{{"tables":[{{"rows":[[{relay},{delivery}]]}}]}}'; }}
begin_step() {{ CURRENT_STEP="$1"; CURRENT_STEP_STARTED=$SECONDS; }}
record_step() {{ printf '%s|%s\\n' "$1" "$2"; CURRENT_STEP=""; }}
site_node_result_ok() {{ return 0; }}
run_node_tool() {{
  case "$1 $2" in
    "tier_a_e2e.sh status") cp_mask_text < "$TEMP_DIR/logs" ;;
    "ledger_verification.sh "*) printf '{{"job":"complete","result":{{"passed":true}}}}' ;;
    *) printf '{{}}' ;;
  esac
}}
run_flow() {{
{flow}
}}
run_flow || {{ [ -z "$CURRENT_STEP" ] || record_step "$CURRENT_STEP" failed 0; exit 1; }}
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30
    )
    assert (result.returncode == 0) == (
        not missing_line and relay == delivery == 1 and not bad_field
    ), result.stderr
    assert expected_step in result.stdout
    if bad_field:
        assert f"Invalid {bad_field}." in result.stderr
        assert "<redacted>" not in result.stderr
    if not missing_line and (not relay or not delivery):
        assert (
            f"cloud-receipt-missing relay={'seen' if relay else 'missing'} "
            f"delivery={'seen' if delivery else 'missing'}"
        ) in result.stderr


@pytest.mark.parametrize(
    ("mode", "expected", "calls", "success"),
    [
        ("terminal", "relay=missing delivery=missing query=AuthorizationFailed", 1, False),
        ("path", "relay=missing delivery=missing query=PathNotFoundError", 1, False),
        ("argument", "relay=missing delivery=missing query=BadArgumentError", 1, False),
        ("transient", "relay=missing delivery=missing query=ServiceUnavailable", 3, False),
        ("unknown", "relay=missing delivery=missing query=Unknown", 3, False),
        ("progress", "", 4, True),
    ],
)
def test_notification_workspace_errors_and_progress(
    tmp_path: Path, mode: str, expected: str, calls: int, success: bool
) -> None:
    script = f"""
source "{PARTNER_SCRIPT}"
TEMP_DIR="{tmp_path}"
RG_PLATFORM=platform
CP_NOTIFICATION_STALL_SECONDS=25
cp_remaining() {{ echo 0; }}
cp_sleep() {{ SECONDS=$((SECONDS + $1)); }}
cp_stack_output() {{ printf '"11111111-2222-4333-8444-555555555555"'; }}
az() {{
  local n
  n=$(cat "$TEMP_DIR/calls" 2>/dev/null || echo 0)
  n=$((n + 1))
  echo "$n" >"$TEMP_DIR/calls"
  case "{mode}" in
    terminal) echo 'ERROR: (AuthorizationFailed) private-canary' >&2; return 1 ;;
    path)
      echo '{{"error":{{"code":"PathNotFoundError","message":"private-canary"}}}}' >&2
      return 1 ;;
    argument) echo 'ERROR: (BadArgumentError) private-canary' >&2; return 1 ;;
    transient) echo 'ERROR: (ServiceUnavailable) private-canary' >&2; return 1 ;;
    unknown) echo 'ERROR: (privatecanary) private-canary' >&2; return 1 ;;
    progress)
      if (( n < 3 )); then echo '{{"tables":[{{"rows":[[0,0]]}}]}}'
      elif (( n == 3 )); then echo '{{"tables":[{{"rows":[[1,0]]}}]}}'
      else echo '{{"tables":[{{"rows":[[1,1]]}}]}}'; fi ;;
  esac
}}
cp_notification_received "{CORRELATION}" "{MESSAGE}"
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30
    )
    assert (result.returncode == 0) == success
    assert expected in result.stderr
    assert "private" not in result.stderr + result.stdout
    assert int((tmp_path / "calls").read_text()) == calls
    assert not list(tmp_path.glob("notification-*"))


def test_azure_runner_rejects_bad_arguments_before_azure_calls(tmp_path: Path) -> None:
    environment = os.environ | {"PATH": os.environ["PATH"]}
    result = subprocess.run(
        ["bash", str(AZURE_SCRIPT), "bad"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 1
    assert "Invalid site run ID" in result.stdout


def test_azure_runner_requires_a_successful_site_stack(tmp_path: Path) -> None:
    binary = tmp_path / "bin"
    binary.mkdir()
    calls = tmp_path / "az.log"
    az = binary / "az"
    az.write_text(
        """#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
Path(os.environ["AZ_LOG"]).open("a").write(" ".join(args) + "\\n")
if args[:3] == ["stack", "group", "show"]:
    print("Failed")
else:
    raise SystemExit(2)
""",
        encoding="utf-8",
    )
    az.chmod(0o755)
    environment = os.environ | {
        "AZ_LOG": str(calls),
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "PATH": f"{binary}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", str(AZURE_SCRIPT), "r123abc"],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        cwd=ROOT,
        timeout=30,
    )
    assert result.returncode == 1
    assert "site stack must have succeeded" in result.stdout
    assert calls.read_text(encoding="utf-8").count("stack group show") == 1


def test_azure_runner_scopes_partner_access_and_bounds_protocol_waits() -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    partner = PARTNER_SCRIPT.read_text(encoding="utf-8")
    zone = ZONE_SCRIPT.read_text(encoding="utf-8")
    assert 'partner-test-issuer "partner-test-client-${PARTITION}" partner-gateway-tls' in source
    assert '--scope "${key_vault_id}/secrets/${secret}"' in source
    assert 'PARTITION="${CP_PARTNER_PARTITIONS[0]}"' in source
    assert 'APPLICATION="${CP_PARTNER_APPLICATIONS[0]}"' in source
    assert "awk -v partition=" not in source
    assert "partner-017" not in source
    assert '"$CP_PARTNER_TOKEN_ISSUER" "$CP_PARTNER_TOKEN_AUDIENCE"' in source
    assert (
        partner.count(
            'CP_PARTNER_TOKEN_ISSUER="${CP_PARTNER_TOKEN_ISSUER:-https://test-issuer.example.org/partners}"'
        )
        == 1
    )
    assert (
        partner.count("CP_PARTNER_TOKEN_AUDIENCE='api://agents-on-the-critical-path/partner'") == 1
    )
    assert "CP_PARTNER_TOKEN_ISSUER" in zone
    assert "CP_PARTNER_TOKEN_AUDIENCE" in zone
    assert "test-issuer.example.org/partners" not in zone
    assert "api://agents-on-the-critical-path/partner" not in zone
    assert "SECONDS - proposal_started >= 1800" in source
    assert "SECONDS - handoff_started >= 300" in source
    assert "SECONDS - closure_started >= 1200" in source
    assert "SECONDS - ledger_started_at >= 900" in source
    assert "remove_role_assignments" in source
    assert "print_step_table" in source
    assert '"Duration (minutes)"' in source
    for step in (
        "Tier A checks",
        "test keys",
        "committer login",
        "sample record prepared",
        "open test cases closed",
        "partner message submitted",
        "proposal on site",
        "approved",
        "handed off",
        "committed",
        "closed and reconciled",
        "ledger verification run",
        "latest verification read",
    ):
        assert f'"{step}"' in source
    assert "2>&1 | cp_sanitise" in source


def test_role_assignment_removal_attempts_all_and_retains_failures(tmp_path: Path) -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    function = source.split("remove_role_assignments() {", 1)[1].split("\n}", 1)[0]
    script = f"""
ROLE_ASSIGNMENT_IDS=(first failed third)
az() {{
  printf '%s\\n' "$5" >>"$CALLS"
  [ "$5" != failed ]
}}
remove_role_assignments() {{
{function}
}}
if remove_role_assignments; then exit 9; else status=$?; fi
printf 'status=%s retained=%s\\n' "$status" "${{ROLE_ASSIGNMENT_IDS[*]}}"
"""
    environment = os.environ | {"CALLS": str(tmp_path / "deletions")}
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=environment,
        timeout=30,
    )
    assert result.returncode == 0
    assert (tmp_path / "deletions").read_text().splitlines() == ["first", "failed", "third"]
    assert result.stdout == "status=1 retained=failed\n"
    assert "Failed to remove 1 temporary role assignment(s)." in result.stderr
    assert "failed" not in result.stderr.replace(
        "Failed to remove 1 temporary role assignment(s).", ""
    )


def test_release_marker_read_reports_only_fixed_codes(tmp_path: Path) -> None:
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    function = source.split("read_release_version() {", 1)[1].split("\n}\n", 1)[0]
    binary = tmp_path / "bin"
    binary.mkdir()
    fake_k3s = binary / "k3s"
    fake_k3s.write_text(
        """#!/usr/bin/env bash
case "$MODE" in
  ok) printf '93a7dbc-398' ;;
  missing) echo 'Error from server (NotFound): configmaps "release-marker" not found' >&2; exit 1 ;;
  refused) echo 'The connection to the server localhost:8080 was refused' >&2; exit 1 ;;
  empty) ;;
esac
""",
        encoding="utf-8",
    )
    fake_k3s.chmod(0o755)
    script = f"""
set -euo pipefail
source "{ROOT / "scripts/azure-ops.d/lib.sh"}"
run_node_script() {{ bash -c "$1"; }}
read_release_version() {{
{function}
}}
read_release_version
"""
    results = {}
    for mode in ("ok", "missing", "refused", "empty"):
        results[mode] = subprocess.run(
            ["bash", "-c", script],
            capture_output=True,
            check=False,
            text=True,
            env=os.environ | {"MODE": mode, "PATH": f"{binary}:{os.environ['PATH']}"},
            timeout=30,
        )
    assert results["ok"].returncode == 0
    assert results["ok"].stdout == "93a7dbc-398\n"
    assert results["missing"].returncode == 1
    assert "release marker on the site node failed (not-found)" in results["missing"].stderr
    assert results["refused"].returncode == 1
    assert "(connection-refused)" in results["refused"].stderr
    assert results["empty"].returncode == 1
    assert "(empty)" in results["empty"].stderr
    for result in results.values():
        assert "configmaps" not in result.stdout + result.stderr
        assert "localhost" not in result.stdout + result.stderr


def test_bootstrap_principal_is_read_from_the_identity_name(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    script = f"""
source '{ROOT / "scripts/azure-ops.d/_site.sh"}'
RG_SITE=rg-test
cp_stack_output() {{
  [ "$3" = bootstrapIdentityName ] || return 1
  printf '"id-cp-bootstrap"\\n'
}}
az() {{
  printf '%s\\n' "$*" >>"$CALLS"
  printf '00000000-0000-0000-0000-000000000001\\n'
}}
site_bootstrap_principal cp-site-r123abc
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"CALLS": str(calls)},
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "00000000-0000-0000-0000-000000000001\n"
    assert calls.read_text(encoding="utf-8").startswith(
        "identity show --resource-group rg-test --name id-cp-bootstrap "
    )
    for command in ("tier-a-e2e.sh", "incident-drill.sh"):
        source = (ROOT / "scripts/azure-ops.d" / command).read_text(encoding="utf-8")
        assert "bootstrapPrincipalId" not in source
        assert 'site_bootstrap_principal "$SITE_STACK"' in source


def test_configuration_removal_loads_the_site_settings_first() -> None:
    for command in ("tier-a-e2e.sh", "incident-drill.sh"):
        source = (ROOT / "scripts/azure-ops.d" / command).read_text(encoding="utf-8")
        body = source.split("remove_site_configuration() {", 1)[1].split("\n}\n", 1)[0]
        assert body.index('site_prepare "$CP_RUN_ID"') < body.index("site_build_parameters")


def test_failed_job_steps_print_only_the_step_and_code() -> None:
    library = ROOT / "scripts/azure-ops.d/lib.sh"
    script = f"""
source '{library}'
cp_failed_step_message '{{"run":"t1a2b3c","step":"proposal","outcome":"failed","code":"http-401"}}'
cp_failed_step_message '{{"run":"t1a2b3c","step":"handed-off","outcome":"failed"}}'
cp_failed_step_message '{{"step":"Secret canary","outcome":"failed","code":"Bearer secret-canary"}}'
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert result.stdout.splitlines() == [
        "The test job reported the step proposal as failed (http-401).",
        "The test job reported the step handed-off as failed (no code).",
        "The test job reported the step withheld as failed (withheld).",
    ]
    for command in ("tier-a-e2e.sh", "tier-b-e2e.sh"):
        source = (ROOT / "scripts/azure-ops.d" / command).read_text(encoding="utf-8")
        assert 'cp_failed_step_message "$line"' in source


def test_node_tool_results_decide_the_setup_steps() -> None:
    script = f"""
source '{ROOT / "scripts/azure-ops.d/_site.sh"}'
passed='{{"action":"prepare","job":"complete","result":{{"outcome":"prepared","code":null}}}}'
failed='{{"action":"prepare","job":"failed",'
failed+='"result":{{"outcome":"failed","code":"database-error"}}}}'
site_node_result_ok "$passed" '.action == "prepare" and .job == "complete"' && echo first-ok
site_node_result_ok "$failed" '.job == "complete"' || echo second-refused
site_node_result_ok 'not json secret-canary' '.job == "complete"' || echo third-refused
login='{{"action":"login","job":"failed","result":{{"outcome":"failed",'
login+='"code":"refused:principal-role","step":"role","error":"ProgrammingError","sql":"15151"}}}}'
site_node_result_ok "$login" '.job == "complete"' || echo fourth-refused
pod='{{"action":"prepare","job":"failed","result":null,'
pod+='"pod":"Pending trust-bundle:waiting:PodInitializing events:FailedMount"}}'
site_node_result_ok "$pod" '.job == "complete"' || echo fifth-refused
"""
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
    )
    assert "first-ok" in result.stdout
    assert "Node tool result: prepare, failed, failed, database-error" in result.stdout
    assert "second-refused" in result.stdout
    assert "Node tool result: unavailable" in result.stdout
    assert "third-refused" in result.stdout
    assert (
        "Node tool result: login, failed, failed, refused:principal-role, role, "
        "ProgrammingError, 15151" in result.stdout
    )
    assert "fourth-refused" in result.stdout
    assert (
        "Node tool result: prepare, failed, -, -, Pending trust-bundle:waiting:PodInitializing "
        "events:FailedMount" in result.stdout
    )
    assert "fifth-refused" in result.stdout
    assert "secret-canary" not in result.stdout
    source = AZURE_SCRIPT.read_text(encoding="utf-8")
    for action in ("create)", "login", "prepare", "start", "commit"):
        assert action in source
    assert source.count("site_node_result_ok") == 6


@pytest.mark.parametrize(
    ("name", "close_call", "partner_call"),
    [
        ("tier-a-e2e.sh", 'run_node_tool tier_a_e2e.sh close "$RUN_ID"', "if ! partner_submission"),
        ("tier-b-e2e.sh", 'run_tool tier_a_e2e.sh close "$RUN_ID"', "if ! submit_partner_message"),
        ("link-loss-check.sh", 'node_tool tier_a_e2e.sh close "$RUN_ID"', "partner_submit\n"),
        ("incident-drill.sh", 'run_node_tool tier_a_e2e.sh close "$RUN_ID"', "partner_submission;"),
    ],
)
def test_commands_close_open_cases_before_partner_submission(
    name: str, close_call: str, partner_call: str
) -> None:
    source = (ROOT / "scripts/azure-ops.d" / name).read_text(encoding="utf-8")
    main = source.index("main() {")
    close = source.index(close_call, main)
    partner = source.index(partner_call, main)

    assert close < partner
    assert "open test cases closed" in source
    if name in {"tier-a-e2e.sh", "incident-drill.sh"}:
        assert 'site_node_result_ok "$node_result"' in source
    else:
        assert '.step == "cleanup"' in source
