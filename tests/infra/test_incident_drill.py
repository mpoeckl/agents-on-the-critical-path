# ruff: noqa: S603, S607

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "scripts/azure-ops.d/incident-drill.sh"
RUN = "r123abc"
CASE = "case-0123456789ABCDEFGHJKMNPQRS"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
HOLD = "lh-0123456789ABCDEFGHJKMNPQRS"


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
    return source.split("\nexec > >(cp_sanitise", 1)[0]


def _harness() -> str:
    return (
        _source()
        + r"""
test_log() { printf '%s\n' "$*" >>"$DRILL_TEST_LOG"; }
preconditions() { test_log preconditions; return 0; }
install_node_tools() { test_log install-node-tools; }
grant_partner_secret_access() { test_log grant-partner-access; }
partner_submission() {
  test_log partner-submission
  PARTNER_MAY_SUBMIT=true
  CLOSE_REQUIRED=true
}
remove_role_assignments() { test_log remove-role-assignments; ROLE_ASSIGNMENT_IDS=(); }
remove_site_configuration() {
  test_log remove-site-configuration
  SITE_CONFIGURATION_STARTED=false
}
run_node_script() {
  test_log "node-script $*"
  if [[ "$*" == "date -u +%Y-%m-%dT%H:%M:%SZ" ]]; then
    printf '2026-12-05T08:00:00Z\n'
  else
    printf '{"removed":true}\n'
  fi
}
run_node_tool() {
  test_log "node-tool $*"
  case "$1 ${2:-}" in
    "user_token_keys.sh create") printf '{"keys":"created","mounted":true,"ready":true}\n' ;;
    "sample_commit.sh login") printf '{"action":"login","job":"complete","result":null}\n' ;;
    "sample_commit.sh prepare")
      printf '{"action":"prepare","job":"complete","result":{"outcome":"prepared","code":null}}\n'
      ;;
    "tier_a_e2e.sh close")
      printf '{"run":"%s","step":"cleanup","outcome":"passed","closedCases":0}\n' "$3"
      ;;
    *) printf '{"outcome":"ok"}\n' ;;
  esac
}
bash() {
  if [[ "${1:-}" == *"/tier-a-test.sh" ]]; then
    test_log tier-a-check
    return "${DRILL_TEST_TIER_CHECK_STATUS:-0}"
  fi
  command bash "$@"
}
run_phase() {
  local phase="$1"
  test_log "phase-$phase"
  DRILL_JOBS_STARTED=true
  if [[ "${DRILL_TEST_SIGNAL_PHASE:-}" == "$phase" ]]; then
    kill -TERM "$$"
  fi
  if [[ "${DRILL_TEST_FAIL_PHASE:-}" == "$phase" && "$phase" != close ]]; then
    return 1
  fi
  case "$phase" in
    record)
      CLOSE_REQUIRED=true
      CASE_ID='case-0123456789ABCDEFGHJKMNPQRS'
      DECISION_ID='dec-0123456789ABCDEFGHJKMNPQRS'
      DRILL_RECORD_JSON='{"severity":"near-miss","owner":"use-case-owner","decisionType":"hello-decision","caseId":"case-0123456789ABCDEFGHJKMNPQRS","decisionId":"dec-0123456789ABCDEFGHJKMNPQRS","proposalVersion":1,"versions":{"decisionType":"hello-decision@1","workflow":"hello-workflow@1","ruleSets":["hello-rules@1"]}}'
      ;;
    contain)
      SWITCH_AGENTSTEP=true
      SWITCH_R3=true
      SWITCH_INTAKE=true
      SWITCH_SUSPENDED=false
      SWITCH_OFF_RECORD_ID=ar-switch-off
      ;;
    preserve)
      HOLD_ID='lh-0123456789ABCDEFGHJKMNPQRS'
      HOLD_SET_RECORD_ID=ar-hold-set
      RELEASE_COUNT=3
      RELEASE_RECORD_IDS_JSON='["ar-release-decision","ar-release-workflow","ar-release-rules"]'
      ;;
    reinstate)
      PHASE_GATE_PASSED=true
      SWITCH_ON_RECORD_ID=ar-switch-on
      ;;
    close)
      PHASE_DECISION_RESULT="${DRILL_TEST_CLOSE_DECISION:-rejected}"
      PHASE_HOLD_RESULT="${DRILL_TEST_CLOSE_HOLD:-released}"
      PHASE_SWITCH_RESULT="${DRILL_TEST_CLOSE_SWITCHES:-restored}"
      HOLD_RELEASED_RECORD_ID=ar-hold-released
      ;;
  esac
}
main "$@"
"""
    )


def _run_harness(
    tmp_path: Path, *arguments: str, **settings: str
) -> subprocess.CompletedProcess[str]:
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "DRILL_TEST_LOG": str(tmp_path / "events.log"),
        "TMPDIR": str(tmp_path),
    }
    environment.update(settings)
    return subprocess.run(
        ["bash", "-c", _harness(), "incident-drill", *arguments],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        env=environment,
        timeout=30,
    )


def _events(tmp_path: Path) -> list[str]:
    path = tmp_path / "events.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_azure_command_prints_the_drill_record_and_step_table(tmp_path: Path) -> None:
    result = _run_harness(tmp_path, RUN)

    assert result.returncode == 0, result.stderr
    assert "Drill record:" in result.stdout
    assert '"severity": "near-miss"' in result.stdout
    assert '"owner": "use-case-owner"' in result.stdout
    assert '"decisionType": "hello-decision"' in result.stdout
    assert f'"caseId": "{CASE}"' in result.stdout
    assert f'"decisionId": "{DECISION}"' in result.stdout
    assert '"releaseRecordCount": 3' in result.stdout
    assert "ar-release-decision" in result.stdout
    assert "| open test cases closed | passed |" in result.stdout
    assert "| assess duties | tabletop |" in result.stdout
    assert "| correct | tabletop |" in result.stdout
    assert "| reinstate: agent step on | passed |" in result.stdout
    assert _events(tmp_path).index("phase-reinstate") < _events(tmp_path).index("phase-close")
    events = _events(tmp_path)
    close = next(
        index
        for index, event in enumerate(events)
        if event.startswith("node-tool tier_a_e2e.sh close")
    )
    assert close < events.index("partner-submission")


@pytest.mark.parametrize(
    ("failure", "decision", "expected"),
    [
        ("DRILL_TEST_FAIL_PHASE", "reinstate", "phase-close"),
        ("DRILL_TEST_SIGNAL_PHASE", "record", "phase-close"),
    ],
)
def test_failed_phase_or_signal_closes_before_all_cleanup(
    tmp_path: Path, failure: str, decision: str, expected: str
) -> None:
    result = _run_harness(tmp_path, RUN, **{failure: decision})
    events = _events(tmp_path)

    assert result.returncode != 0
    assert expected in events
    close_index = events.index("phase-close")
    cleanup_events = events[close_index + 1 :]
    assert any(event == "remove-role-assignments" for event in cleanup_events)
    assert any(event.startswith("node-tool incident_drill.sh remove") for event in cleanup_events)
    assert any(event.startswith("node-tool sample_commit.sh remove") for event in cleanup_events)
    assert any(event.startswith("node-tool user_token_keys.sh remove") for event in cleanup_events)
    assert "remove-site-configuration" in cleanup_events


@pytest.mark.parametrize(
    ("setting", "value", "row"),
    [
        ("DRILL_TEST_CLOSE_HOLD", "failed", "| legal hold | not released |"),
        ("DRILL_TEST_CLOSE_DECISION", "timed-out", "| open decision | not removed |"),
    ],
)
def test_close_failure_is_reported_and_fails_the_command(
    tmp_path: Path, setting: str, value: str, row: str
) -> None:
    result = _run_harness(tmp_path, RUN, **{setting: value})

    assert result.returncode != 0
    assert row in result.stdout


def test_wrong_arguments_are_rejected_without_cloud_or_node_calls(tmp_path: Path) -> None:
    result = _run_harness(tmp_path, "bad")

    assert result.returncode != 0
    assert "Usage: ./deploy.sh incident-drill" in result.stdout
    assert _events(tmp_path) == []


def test_phase_job_calls_include_the_run_and_phase_arguments(tmp_path: Path) -> None:
    source = (
        _source()
        + r"""
RUN_ID=t123abc
STARTED_AT=2026-12-05T08:00:00Z
run_node_tool() {
  printf '%s\n' "$*" >>"$DRILL_TEST_LOG"
  if [[ "$2" == start ]]; then
    printf '{"action":"start","run":"t123abc","phase":"record","outcome":"started"}\n'
  else
    printf '{"action":"status","run":"t123abc","phase":"record","state":"failed","lines":[]}\n'
  fi
}
phase_start record
phase_wait record 1 || true
"""
    )
    environment = os.environ | {"DRILL_TEST_LOG": str(tmp_path / "events.log")}
    result = subprocess.run(
        ["bash", "-c", source],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        env=environment,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert _events(tmp_path)[0].startswith(
        "incident_drill.sh start t123abc record 2026-12-05T08:00:00Z hello-decision"
    )
    assert _events(tmp_path)[1] == "incident_drill.sh status t123abc record"


@pytest.mark.parametrize("bad_field", ["", "caseId", "decisionId", "holdId"])
def test_phase_identifiers_and_masked_evidence(bad_field: str) -> None:
    record = {
        "step": "record",
        "outcome": "passed",
        "caseId": CASE,
        "decisionId": DECISION,
        "versions": {"workflow": "v" * 60},
        "noise": "11111111-2222-4333-8444-555555555555 10.1.2.3 " + "x" * 60,
    }
    hold = {"step": "hold", "outcome": "passed", "caseId": CASE, "holdId": HOLD, "result": "set"}
    if bad_field in record:
        record[bad_field] = "<redacted>"
    if bad_field == "holdId":
        hold[bad_field] = "<redacted>"
    script = (
        _source()
        + """
record="$(cp_mask_text <<<"$TEST_RECORD")"
hold="$(cp_mask_text <<<"$TEST_HOLD")"
phase_line record "$record"
phase_line preserve "$hold"
printf '%s\\n' "$DRILL_RECORD_JSON"
"""
    )
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ | {"TEST_RECORD": json.dumps(record), "TEST_HOLD": json.dumps(hold)},
        timeout=30,
    )
    assert (result.returncode == 0) == (not bad_field)
    if bad_field:
        assert f"Invalid {bad_field}." in result.stderr
        assert "<redacted>" not in result.stderr
    else:
        assert json.loads(result.stdout)["versions"]["workflow"] == "<redacted>"


@pytest.mark.parametrize("message_id", ["msg-0123456789ABCDEFGHJKMNPQRS", "<redacted>"])
def test_partner_submission_validates_message_id(message_id: str) -> None:
    script = (
        _source()
        + """
KEY_VAULT_ID=vault PARTNER_GATEWAY=gateway PARTITION=partition APPLICATION=application
CP_PARTNER_TOKEN_ISSUER=issuer CP_PARTNER_TOKEN_AUDIENCE=audience
run_node_tool() { printf '%s\\n' "$TEST_RESPONSE" | cp_mask_text; }
partner_submission
"""
    )
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        check=False,
        text=True,
        env=os.environ
        | {
            "TEST_RESPONSE": json.dumps(
                {"httpStatus": 202, "status": "ok", "messageId": message_id}
            )
        },
        timeout=30,
    )
    assert (result.returncode == 0) == (message_id != "<redacted>")
    if message_id == "<redacted>":
        assert "Invalid messageId." in result.stderr
        assert message_id not in result.stderr


@pytest.mark.parametrize(
    "failure",
    [
        "site-state",
        "site-configuration",
        "cloud-stack",
        "platform-stack",
        "site-settings",
        "release-configuration",
        "partner-gateway",
        "key-vault",
        "service-bus",
        "site-contract",
        "bootstrap-principal",
        "partner-path",
        "cloud-images",
    ],
)
def test_each_precondition_refuses_before_mutation(tmp_path: Path, failure: str) -> None:
    source = (
        _source()
        + r"""
SITE_STACK=cp-site-r123abc
RG_SITE=rg-test
RG_CLOUD=rg-test
RG_PLATFORM=rg-test
FAIL_AT="${DRILL_TEST_FAIL_AT:-}"
events="$DRILL_TEST_LOG"
read_event() { printf 'read:%s\n' "$1" >>"$events"; }
cp_stack_state() {
  read_event "stack:$1"
  case "$FAIL_AT:$1" in
    site-state:cp-site-r123abc|cloud-stack:cp-cloud|platform-stack:cp-platform)
      printf 'failed\n'
      ;;
    *) printf 'succeeded\n' ;;
  esac
}
cp_stack_output() {
  read_event "output:$3"
  case "$3" in
    clusterConfigurationApplied)
      [ "$FAIL_AT" != site-configuration ] || { printf 'false\n'; return; }
      printf 'true\n'
      ;;
    siteContract)
      [ "$FAIL_AT" != site-contract ] || { printf '{"exchangeNamespace":"wrong"}\n'; return; }
      printf '{"exchangeNamespace":"example.servicebus.windows.net"}\n'
      ;;
    bootstrapIdentityName) printf '"id-cp-bootstrap"\n' ;;
    *) printf '"value"\n' ;;
  esac
}
site_load_stack_settings() {
  read_event site-settings
  [ "$FAIL_AT" != site-settings ]
}
site_read_release() {
  read_event release-configuration
  [ "$FAIL_AT" != release-configuration ] || return 1
  printf '{}\n'
}
site_required_output() {
  read_event "required:$3"
  case "$FAIL_AT:$3" in
    partner-gateway:partnerGatewayHost|key-vault:keyVaultId|service-bus:serviceBusHost)
      return 1
      ;;
  esac
  case "$3" in
    serviceBusHost) printf 'example.servicebus.windows.net\n' ;;
    *) printf 'value\n' ;;
  esac
}
cp_partner_directory() {
  read_event partner-path
  [ "$FAIL_AT" != partner-path ] || return 1
  CP_PARTNER_PARTITIONS=(sample)
  CP_PARTNER_APPLICATIONS=(00000000-0000-0000-0000-000000000002)
}
az() {
  read_event "az:$1 $2"
  [ "$FAIL_AT" != bootstrap-principal ] || { printf 'invalid\n'; return; }
  printf '00000000-0000-0000-0000-000000000001\n'
}
check_cloud_images() {
  read_event cloud-images
  [ "$FAIL_AT" != cloud-images ]
}
if preconditions; then exit 0; else exit 1; fi
"""
    )
    environment = os.environ | {
        "AZURE_RESOURCE_GROUP": "rg-test",
        "AZURE_LOCATION": "swedencentral",
        "DRILL_TEST_FAIL_AT": failure,
        "DRILL_TEST_LOG": str(tmp_path / "events.log"),
    }
    result = subprocess.run(
        ["bash", "-c", source],
        capture_output=True,
        check=False,
        text=True,
        cwd=ROOT,
        env=environment,
        timeout=30,
    )
    events = _events(tmp_path)

    assert result.returncode != 0, failure
    assert not any(event.startswith("mutate:") for event in events)


def test_command_output_does_not_expose_sensitive_or_message_content(tmp_path: Path) -> None:
    result = _run_harness(tmp_path, RUN)

    assert result.returncode == 0, result.stderr
    for secret in (
        "sensitive-token-value",
        "sample-message-body",
        "test-password-value",
        "authorization: bearer",
        '"token":',
        '"body":',
        '"key":',
        '"password":',
        "Kubernetes message",
    ):
        assert secret.lower() not in result.stdout.lower()
