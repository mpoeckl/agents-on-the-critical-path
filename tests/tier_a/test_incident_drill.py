"""Test the Tier A incident drill phases under sections 14.6 and 15.7."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.tier_a import incident_drill
from tests.tier_a.test_e2e import FakeClock, FakeResponse

CASE = "case-0123456789ABCDEFGHJKMNPQRS"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
HOLD = "lh-0123456789ABCDEFGHJKMNPQRS"
START = datetime(2026, 1, 1, tzinfo=UTC)
MARKER = "sensitive-proposal-body-token"
VERSIONS = {
    "decisionType": "hello-decision@1",
    "workflow": "hello-request@1",
    "ruleSets": ["hello-limits@1.2.0"],
    "agent": "hello-explorer@1",
    "prompt": "hello-explorer-v1",
    "model": "reasoning:example-model@2026-01",
}


def audit_record(event: str, record_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "recordId": record_id,
        "eventType": event,
        "recordedAt": (START + timedelta(seconds=1)).isoformat(),
        **fields,
    }


class Service:
    def __init__(self) -> None:
        self.switches = {"agentStep": True, "r3": False, "intake": True, "suspended": False}
        self.decision_type_version = 1
        self.cases = [
            {
                "caseId": CASE,
                "decisionType": "hello-decision@1",
                "decisions": [DECISION],
            }
        ]
        self.state = "AwaitingDecision"
        self.records = [
            audit_record(
                "config.released",
                "ar-decision",
                versions={"decisionType": "hello-decision@1"},
            ),
            audit_record(
                "config.released", "ar-workflow", versions={"workflow": "hello-request@1"}
            ),
            audit_record(
                "config.released", "ar-rules", versions={"ruleSets": ["hello-limits@1.2.0"]}
            ),
        ]
        for record in self.records:
            record["recordedAt"] = (START - timedelta(days=1)).isoformat()
        self.requests: list[tuple[str, str, dict[str, list[str]], str, dict[str, Any] | None]] = []
        self.page_size = 100
        self.omit_switch_record = False
        self.omit_hold_record = False
        self.omit_release_record = False
        self.return_stale_switches = False
        self.stale_reads = 0
        self.hold_id = HOLD

    def __call__(self, request: Any, **_kwargs: Any) -> FakeResponse:
        parsed = urlsplit(request.full_url)
        path, method = parsed.path, request.get_method()
        query = parse_qs(parsed.query)
        role = (request.get_header("Authorization") or "").removeprefix("Bearer ")
        body = json.loads(request.data) if request.data else None
        self.requests.append((method, path, query, role, body))
        if path.endswith("/cases"):
            assert role in {"UseCaseOwner", "HelloApprover"}
            cases = self.cases
            if "decisionType" in query:
                cases = [
                    case for case in cases if case.get("decisionType") == query["decisionType"][0]
                ]
            return self.page(cases, query)
        if path.endswith("/decision-types/hello-decision/switches"):
            assert role == "UseCaseOwner"
            assert method == "PUT"
            old = self.switches.copy()
            self.switches = body
            if not self.omit_switch_record:
                for key, value in body.items():
                    if old[key] != value:
                        self.records.append(
                            audit_record(
                                "config.switched",
                                f"ar-switched-{len(self.records)}",
                                outcome=f"switched:{key.replace('Step', '-step').lower()}-"
                                f"{'on' if value else 'off'}",
                                versions={
                                    "decisionType": f"hello-decision@{self.decision_type_version}"
                                },
                            )
                        )
            return FakeResponse(200, {"switches": self.switches})
        if path.endswith("/decision-types/hello-decision"):
            assert role == "UseCaseOwner"
            switches = self.switches.copy()
            self.stale_reads += 1
            if self.return_stale_switches and self.stale_reads == 2:
                switches["agentStep"] = not switches["agentStep"]
            return FakeResponse(200, {"switches": switches, "version": self.decision_type_version})
        if path.endswith("/log/legal-holds"):
            assert role == "RecordsManager"
            assert method == "POST"
            assert body == {"caseId": CASE}
            assert request.get_header("Idempotency-key")
            if not self.omit_hold_record:
                self.records.append(
                    audit_record(
                        "legal-hold.set",
                        "ar-hold-set",
                        caseId=CASE,
                        subjectRef=self.hold_id,
                    )
                )
            return FakeResponse(201, {"holdId": self.hold_id, "caseId": CASE})
        if path.endswith(f"/log/legal-holds/{HOLD}"):
            assert role == "RecordsManager"
            assert method == "DELETE"
            if not self.omit_release_record:
                self.records.append(
                    audit_record(
                        "legal-hold.released",
                        "ar-hold-released",
                        caseId=CASE,
                        subjectRef=HOLD,
                    )
                )
            return FakeResponse(204, {})
        if path.endswith("/log/records"):
            event = query.get("eventType", [""])[0]
            assert role == "Auditor" or (
                role == "RecordsManager" and event in {"legal-hold.set", "legal-hold.released"}
            )
            records = [record for record in self.records if record["eventType"] == event]
            if "caseId" in query:
                records = [
                    record for record in records if record.get("caseId") == query["caseId"][0]
                ]
            return self.page(records, query)
        if path.endswith(f"/decisions/{DECISION}"):
            assert role in {"UseCaseOwner", "Auditor", "HelloApprover"}
            return FakeResponse(200, {"state": self.state, "currentVersion": 1})
        if path.endswith(f"/decisions/{DECISION}/versions/1"):
            assert role in {"Auditor", "HelloApprover"}
            return FakeResponse(
                200,
                {
                    "version": 1,
                    "contentHash": "sha256:" + "a" * 64,
                    "versions": VERSIONS,
                    "inputSnapshot": MARKER,
                    "options": [{"value": MARKER}],
                },
            )
        if path.endswith(f"/decisions/{DECISION}/rejections"):
            assert role == "HelloApprover"
            assert body["reason"] == "Tier A incident drill cleanup"
            self.state = "Rejected"
            return FakeResponse(200, {})
        raise AssertionError((method, path, role))

    def page(self, records: list[dict[str, Any]], query: dict[str, list[str]]) -> FakeResponse:
        offset = int(query.get("cursor", ["0"])[0])
        payload: dict[str, Any] = {"items": records[offset : offset + self.page_size]}
        if offset + self.page_size < len(records):
            payload["next"] = f"/api/v1/ignored?cursor={offset + self.page_size}"
        return FakeResponse(200, payload)


def _environment(phase: str, **settings: str) -> dict[str, str]:
    values = {
        "SITE_TEST_RUN": "t123abc",
        "INCIDENT_DRILL_STARTED_AT": START.isoformat(),
        "INCIDENT_DRILL_DECISION_TYPE": "hello-decision",
        "DECISION_SERVICE_URL": "https://decision.test/api/v1",
        "TIER_A_CA_FILE": "test-ca",
        **settings,
    }
    if phase in {"preserve", "reinstate", "close"}:
        values.setdefault("INCIDENT_DRILL_CASE_ID", CASE)
        values.setdefault("INCIDENT_DRILL_DECISION_ID", DECISION)
        for key, value in {
            "agentStep": "true",
            "r3": "false",
            "intake": "true",
            "suspended": "false",
        }.items():
            values.setdefault("INCIDENT_DRILL_SWITCH_" + key.upper(), value)
    if phase == "reinstate":
        root = Path(__file__).resolve().parents[2]
        values["INCIDENT_DRILL_REPORT"] = str(
            root / "samples/hello-world/evaluation/hello-v1.hello-explorer.report.json"
        )
        values["INCIDENT_DRILL_BASELINE"] = str(
            root / "samples/hello-world/evaluation/hello-v1.rules-only.report.json"
        )
    return values


def execute(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    service: Service,
    phase: str,
    **settings: str,
) -> tuple[int, list[dict[str, Any]], str]:
    clock = FakeClock()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def mint(_key: Path, *, subject: str, roles: list[str], unit: str, clearance: str) -> str:
        assert subject and unit and clearance
        return roles[0]

    result = incident_drill.run(
        phase,
        _environment(phase, **settings),
        opener=service,
        sleep=clock.sleep,
        clock=clock.now,
        token_minter=mint,
    )
    output = capsys.readouterr().out
    assert MARKER not in output
    assert "Bearer " not in output
    lines = [json.loads(line) for line in output.splitlines()]
    return result, lines, output


def test_record_emits_near_miss_metadata_and_versions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    result, lines, output = execute(monkeypatch, capsys, service, "record")
    record = lines[0]
    assert result == 0 and lines[-1]["step"] == "phase"
    assert {
        key: record[key]
        for key in ("severity", "owner", "caseId", "decisionId", "proposalVersion", "versions")
    } == {
        "severity": "near-miss",
        "owner": "use-case-owner",
        "caseId": CASE,
        "decisionId": DECISION,
        "proposalVersion": 1,
        "versions": VERSIONS,
    }
    assert MARKER not in output
    assert {role for _, _, _, role, _ in service.requests} == {"UseCaseOwner", "Auditor"}


@pytest.mark.parametrize(
    ("cases", "state", "expected"),
    [
        ([], "AwaitingDecision", "no-case"),
        (
            [
                {"caseId": CASE, "decisionType": "hello-decision@1", "decisions": [DECISION]},
                {
                    "caseId": "case-1123456789ABCDEFGHJKMNPQRS",
                    "decisionType": "hello-decision@1",
                    "decisions": [DECISION],
                },
            ],
            "AwaitingDecision",
            "several-cases",
        ),
        (
            [{"caseId": CASE, "decisionType": "hello-decision@1", "decisions": [DECISION]}],
            "Escalated",
            "no-proposal",
        ),
        (
            [{"caseId": CASE, "decisionType": "hello-decision@1", "decisions": [DECISION]}],
            "Rejected",
            "no-proposal",
        ),
    ],
)
def test_record_refuses_missing_ambiguous_or_terminal_cases(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cases: list[dict[str, Any]],
    state: str,
    expected: str,
) -> None:
    service = Service()
    service.cases = cases
    service.state = state
    result, lines, _ = execute(monkeypatch, capsys, service, "record")
    assert result == 1 and lines[-1]["code"] == expected


def test_contain_turns_off_agent_step_and_requires_readback_and_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    result, lines, _ = execute(monkeypatch, capsys, service, "contain")
    assert result == 0 and lines[0]["step"] == "switch-values"
    assert lines[1]["recordId"]
    assert service.switches == {
        "agentStep": False,
        "r3": False,
        "intake": True,
        "suspended": False,
    }
    service.switches["agentStep"] = False
    result, lines, _ = execute(monkeypatch, capsys, service, "contain")
    assert result == 1 and lines[-1]["code"] == "agent-step-already-off"
    service = Service()
    service.return_stale_switches = True
    result, lines, _ = execute(monkeypatch, capsys, service, "contain")
    assert result == 1 and lines[-1]["code"] == "switch-readback-failed"
    service = Service()
    service.omit_switch_record = True
    result, lines, _ = execute(monkeypatch, capsys, service, "contain")
    assert result == 1 and lines[-1]["code"] == "switched-record-missing"


@pytest.mark.parametrize("phase", ["contain", "reinstate"])
def test_switch_record_uses_current_decision_type_version(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    service = Service()
    service.decision_type_version = 2
    if phase == "reinstate":
        service.switches["agentStep"] = False

    result, lines, _ = execute(monkeypatch, capsys, service, phase)

    assert result == 0
    phase_record = next(line for line in lines if line.get("step") == phase)
    assert phase_record["recordId"]
    switched = [record for record in service.records if record["eventType"] == "config.switched"]
    assert switched[-1]["versions"]["decisionType"] == "hello-decision@2"


def test_preserve_sets_hold_and_checks_releases(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    result, lines, _ = execute(monkeypatch, capsys, service, "preserve")
    assert result == 0 and lines[0]["step"] == "hold" and lines[0]["holdId"] == HOLD
    assert lines[1]["releaseRecordCount"] == 3
    assert lines[1]["legalHoldRecord"] is True
    assert lines[1]["legalHoldRecordId"] == "ar-hold-set"
    assert {role for _, _, _, role, _ in service.requests} == {
        "RecordsManager",
        "Auditor",
    }
    service = Service()
    service.omit_hold_record = True
    result, lines, _ = execute(monkeypatch, capsys, service, "preserve")
    assert result == 1 and lines[-1]["code"] == "legal-hold-record-missing"
    service = Service()
    service.omit_release_record = True
    service.records = service.records[:2]
    result, lines, _ = execute(monkeypatch, capsys, service, "preserve")
    assert result == 1 and lines[-1]["code"] == "release-record-missing"


def test_reinstate_runs_gate_before_switching_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    service.switches["agentStep"] = False
    result, lines, _ = execute(monkeypatch, capsys, service, "reinstate")
    assert result == 0
    assert lines[0]["step"] == "gate" and lines[0]["passed"] is True
    assert lines[0]["measures"]["outcome-correctness"]["runs"] > 0
    assert lines[1]["step"] == "reinstate" and lines[1]["recordId"]
    assert service.switches["agentStep"] is True
    assert next(i for i, request in enumerate(service.requests) if request[0] == "PUT") > 0
    service = Service()
    service.switches["agentStep"] = False
    monkeypatch.setattr(
        incident_drill,
        "gate",
        lambda *_args, **_kwargs: type("Gate", (), {"passed": False})(),
    )
    result, lines, _ = execute(monkeypatch, capsys, service, "reinstate")
    assert result == 1 and lines[0]["passed"] is False
    assert lines[-1]["code"] == "gate-failed"
    assert service.switches["agentStep"] is False
    assert not any(method == "PUT" for method, *_ in service.requests)


@pytest.mark.parametrize(
    ("hold", "state", "case_decisions", "expected_hold", "expected_switch", "expected_decision"),
    [
        (True, "AwaitingDecision", [DECISION], "released", "restored", "rejected"),
        (False, "AwaitingDecision", [DECISION], "none", "unchanged", "rejected"),
        (False, "Rejected", [DECISION], "none", "unchanged", "terminal"),
        (False, "AwaitingDecision", [], "none", "unchanged", "none"),
    ],
)
def test_close_releases_restores_and_rejects(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    hold: bool,
    state: str,
    case_decisions: list[str],
    expected_hold: str,
    expected_switch: str,
    expected_decision: str,
) -> None:
    service = Service()
    service.state = state
    service.cases[0]["decisions"] = case_decisions
    service.switches["agentStep"] = expected_switch != "restored"
    settings = {
        "INCIDENT_DRILL_HOLD_ID": HOLD if hold else "",
        "INCIDENT_DRILL_SWITCH_AGENTSTEP": "true",
    }
    if expected_decision == "none":
        settings["INCIDENT_DRILL_DECISION_ID"] = ""
    result, lines, _ = execute(monkeypatch, capsys, service, "close", **settings)
    steps = {line["step"]: line for line in lines}
    assert result == 0
    assert steps["hold"]["result"] == expected_hold
    assert steps["switches"]["result"] == expected_switch
    assert steps["decision"]["result"] == expected_decision


def test_close_reports_failed_hold_release_and_decision_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    service.omit_release_record = True
    service.state = "AwaitingDecision"
    monkeypatch.setattr(
        incident_drill,
        "_close_decision",
        lambda *_args, **_kwargs: "timed-out",
    )
    result, lines, _ = execute(monkeypatch, capsys, service, "close", INCIDENT_DRILL_HOLD_ID=HOLD)
    assert result == 1
    assert any(line.get("result") == "failed" for line in lines)
    assert lines[-1]["code"] == "close-failed"


def test_each_phase_uses_scoped_roles_and_no_protected_output(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    service = Service()
    _, _, output = execute(monkeypatch, capsys, service, "contain")
    assert all(role != "SecurityOperations" for _, _, _, role, _ in service.requests)
    assert "token" not in output.lower()
    assert MARKER not in output
