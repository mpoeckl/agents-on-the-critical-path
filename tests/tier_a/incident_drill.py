"""Run one content-free AI-quality incident drill phase under sections 14.6 and 15.7."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from evaluation_runner.gate import gate
from evaluation_runner.runner import read_report

from .e2e import (
    Clock,
    DecisionClient,
    E2EError,
    Sleep,
    TestUserToken,
    TokenMinter,
    UrlOpen,
    _open_without_redirects,
    _timestamp,
    _wait,
)
from .link_loss import _cases, _records
from .user_tokens import mint_user_token

PHASES = {"record", "contain", "preserve", "reinstate", "close"}
SWITCHES = ("agentStep", "r3", "intake", "suspended")
DECISION_ID = re.compile(r"^dec-[0-9A-HJKMNP-TV-Z]{26}$")
CASE_ID = re.compile(r"^case-[0-9A-HJKMNP-TV-Z]{26}$")
HOLD_ID = re.compile(r"^lh-[0-9A-HJKMNP-TV-Z]{26}$")
RUN_ID = re.compile(r"^t[0-9a-f]{6}$")
TERMINAL_STATES = {"Rejected", "Closed", "Expired", "Escalated"}
SAFE_ERRORS = {
    "arguments",
    "configuration",
    "trust-unavailable",
    "service-unavailable",
    "timestamp-invalid",
    "invalid-response",
    "case-response-invalid",
    "decision-state-invalid",
    "decision-version-invalid",
    "version-invalid",
    "no-case",
    "several-cases",
    "no-proposal",
    "agent-step-already-off",
    "switch-readback-failed",
    "switched-record-missing",
    "hold-response-invalid",
    "legal-hold-record-missing",
    "release-record-missing",
    "gate-failed",
    "gate-invalid",
    "hold-release-failed",
    "hold-release-record-missing",
    "switch-restore-failed",
    "decision-cleanup-failed",
    "close-failed",
    "etag-missing",
    "timeout",
}


def _id(value: object, pattern: re.Pattern[str], code: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise E2EError(code)
    return value


def _switches(document: Mapping[str, Any]) -> dict[str, bool]:
    values = document.get("switches")
    if not isinstance(values, dict) or any(type(values.get(key)) is not bool for key in SWITCHES):
        raise E2EError("invalid-response")
    return {key: values[key] for key in SWITCHES}


def _decision_type_version(document: Mapping[str, Any]) -> int:
    version = document.get("version")
    if type(version) is not int or version < 1:
        raise E2EError("invalid-response")
    return version


def _record_for(
    client: DecisionClient,
    token: TestUserToken,
    event: str,
    started: datetime,
    *,
    case_id: str | None = None,
    decision_id: str | None = None,
) -> list[dict[str, Any]]:
    filters: dict[str, str] = {}
    if case_id is not None:
        filters["caseId"] = case_id
    if decision_id is not None:
        filters["decisionId"] = decision_id
    return _records(client, token, event, started, inclusive=True, **filters)


def _switch_record(
    client: DecisionClient,
    auditor: TestUserToken,
    started: datetime,
    decision_type: str,
    decision_type_version: int,
    agent_step: bool,
) -> dict[str, Any]:
    reference = f"{decision_type}@{decision_type_version}"
    expected = f"switched:agent-step-{'on' if agent_step else 'off'}"
    matches = [
        record
        for record in _record_for(client, auditor, "config.switched", started)
        if record.get("outcome") == expected
        and isinstance(record.get("versions"), dict)
        and record["versions"].get("decisionType") == reference
    ]
    if not matches or not isinstance(matches[-1].get("recordId"), str):
        raise E2EError("switched-record-missing")
    return matches[-1]


def _case_decision(case: Mapping[str, Any]) -> tuple[str, str]:
    case_id = _id(case.get("caseId"), CASE_ID, "case-response-invalid")
    decisions = case.get("decisions")
    if not isinstance(decisions, list):
        raise E2EError("case-response-invalid")
    if not decisions:
        raise E2EError("proposal-pending")
    if len(decisions) != 1:
        raise E2EError("case-response-invalid")
    return case_id, _id(decisions[0], DECISION_ID, "case-response-invalid")


def _find_incident(
    client: DecisionClient,
    owner: TestUserToken,
    started_at: str,
    decision_type: str,
) -> tuple[dict[str, Any], str, str]:
    cases = _cases(client, owner, started_at, decision_type)
    if len(cases) > 1:
        raise E2EError("several-cases")
    if not cases:
        raise E2EError("no-case")
    case = cases[0]
    case_id, decision_id = _case_decision(case)
    decision, _ = client.request("GET", f"/decisions/{decision_id}", owner)
    state = decision.get("state")
    if state in TERMINAL_STATES:
        raise E2EError("no-proposal")
    if state != "AwaitingDecision":
        raise E2EError("proposal-pending")
    return case, case_id, decision_id


def _wait_for_incident(
    client: DecisionClient,
    owner: TestUserToken,
    started_at: str,
    decision_type: str,
    *,
    sleep: Sleep,
    clock: Clock,
) -> tuple[dict[str, Any], str, str]:
    def find() -> tuple[dict[str, Any], str, str]:
        try:
            return _find_incident(client, owner, started_at, decision_type)
        except E2EError as error:
            if error.code == "no-case":
                raise E2EError("not-found") from None
            raise

    try:
        return _wait(
            find,
            duration=1800,
            sleep=sleep,
            clock=clock,
            pending=("not-found", "proposal-pending"),
        )
    except E2EError as error:
        if error.code == "timeout":
            cases = _cases(client, owner, started_at, decision_type)
            raise E2EError("no-case" if not cases else "no-proposal") from None
        raise


def _proposal_versions(
    client: DecisionClient, auditor: TestUserToken, decision_id: str
) -> tuple[int, dict[str, Any]]:
    decision, _ = client.request("GET", f"/decisions/{decision_id}", auditor)
    version_number = decision.get("currentVersion")
    if type(version_number) is not int or version_number < 1:
        raise E2EError("version-invalid")
    version, _ = client.request(
        "GET", f"/decisions/{decision_id}/versions/{version_number}", auditor
    )
    versions = version.get("versions")
    if (
        version.get("version") != version_number
        or not isinstance(versions, dict)
        or not isinstance(versions.get("decisionType"), str)
        or not isinstance(versions.get("workflow"), str)
        or not isinstance(versions.get("ruleSets"), list)
        or any(not isinstance(item, str) for item in versions["ruleSets"])
    ):
        raise E2EError("version-invalid")
    selected = {
        key: versions[key]
        for key in ("decisionType", "workflow", "ruleSets", "agent", "prompt", "model")
        if key in versions
    }
    return version_number, selected


def _release_records(
    client: DecisionClient, auditor: TestUserToken, versions: Mapping[str, Any]
) -> list[str]:
    required: list[tuple[str, str]] = [
        ("decisionType", str(versions["decisionType"])),
        ("workflow", str(versions["workflow"])),
    ]
    required.extend(("ruleSets", item) for item in versions["ruleSets"])
    records = _record_for(client, auditor, "config.released", datetime.min.replace(tzinfo=UTC))
    record_ids: list[str] = []
    for key, reference in required:
        matching = next(
            (
                record
                for record in records
                if isinstance(record.get("versions"), dict)
                and (
                    reference in record["versions"].get(key, [])
                    if key == "ruleSets" and isinstance(record["versions"].get(key), list)
                    else record["versions"].get(key) == reference
                )
                and isinstance(record.get("recordId"), str)
            ),
            None,
        )
        if matching is None:
            raise E2EError("release-record-missing")
        record_ids.append(matching["recordId"])
    return sorted(set(record_ids))


def _legal_hold_record(
    client: DecisionClient,
    records_manager: TestUserToken,
    started: datetime,
    event: str,
    case_id: str,
    hold_id: str,
) -> dict[str, Any]:
    matches = [
        record
        for record in _record_for(client, records_manager, event, started, case_id=case_id)
        if record.get("subjectRef") == hold_id
    ]
    if not matches:
        raise E2EError("legal-hold-record-missing")
    return matches[-1]


def _reject(client: DecisionClient, approver: TestUserToken, decision_id: str) -> str:
    decision, headers = client.request("GET", f"/decisions/{decision_id}", approver)
    if decision.get("state") in TERMINAL_STATES:
        return "terminal"
    if decision.get("state") != "AwaitingDecision":
        return "pending"
    etag = headers.get("ETag") or headers.get("etag")
    if not isinstance(etag, str) or not etag:
        raise E2EError("etag-missing")
    version_number = decision.get("currentVersion")
    if type(version_number) is not int or version_number < 1:
        raise E2EError("decision-version-invalid")
    version, _ = client.request(
        "GET", f"/decisions/{decision_id}/versions/{version_number}", approver
    )
    content_hash = version.get("contentHash")
    if version.get("version") != version_number or not isinstance(content_hash, str):
        raise E2EError("decision-version-invalid")
    client.request(
        "POST",
        f"/decisions/{decision_id}/rejections",
        approver,
        body={
            "version": version_number,
            "contentHash": content_hash,
            "outcome": "rejected",
            "reason": "Tier A incident drill cleanup",
        },
        headers={"If-Match": etag, "Idempotency-Key": f"tier-a-incident-drill-{uuid4().hex}"},
    )
    return "rejected"


def _close_decision(
    client: DecisionClient,
    approver: TestUserToken,
    started_at: str,
    decision_type: str,
    decision_id: str,
    *,
    sleep: Sleep,
    clock: Clock,
) -> str:
    deadline = clock() + 600

    def resolve() -> str:
        nonlocal decision_id
        if not decision_id:
            cases = _cases(client, approver, started_at, decision_type)
            if len(cases) > 1:
                raise E2EError("several-cases")
            if not cases:
                return "none"
            decisions = cases[0].get("decisions")
            if not isinstance(decisions, list):
                raise E2EError("case-response-invalid")
            if not decisions:
                return "none"
            decision_id = _id(decisions[0], DECISION_ID, "case-response-invalid")
        outcome = _reject(client, approver, decision_id)
        if outcome == "pending":
            raise E2EError("not-found")
        return outcome

    remaining = max(0, deadline - clock())
    try:
        return _wait(
            resolve,
            duration=remaining,
            sleep=sleep,
            clock=clock,
            pending=("not-found",),
        )
    except E2EError as error:
        if error.code == "timeout":
            return "timed-out"
        raise


def run(
    phase: str,
    environment: Mapping[str, str] | None = None,
    *,
    opener: UrlOpen | None = None,
    sleep: Sleep = time.sleep,
    clock: Clock = time.monotonic,
    token_minter: TokenMinter = mint_user_token,
) -> int:
    """Run a single incident lifecycle step, keeping output content-free, sections 14.6 and 15.7."""
    values = os.environ if environment is None else environment
    run_id = values.get("SITE_TEST_RUN", "")
    phase_name = phase if phase in PHASES else "invalid"
    step = phase_name

    def emit(step_name: str, *, code: str | None = None, **fields: Any) -> None:
        result = {
            "run": run_id if RUN_ID.fullmatch(run_id) else "",
            "phase": phase_name,
            "step": step_name,
            "outcome": "failed" if code else "passed",
            **fields,
        }
        if code:
            result["code"] = code if code in SAFE_ERRORS else "invalid-response"
        print(json.dumps(result, separators=(",", ":"), sort_keys=True), flush=True)

    try:
        if not RUN_ID.fullmatch(run_id) or phase not in PHASES:
            raise E2EError("arguments")
        decision_type = values.get("INCIDENT_DRILL_DECISION_TYPE", "hello-decision")
        if decision_type != "hello-decision":
            raise E2EError("arguments")
        started_at = values.get("INCIDENT_DRILL_STARTED_AT", "")
        started = _timestamp(started_at)
        case_id = values.get("INCIDENT_DRILL_CASE_ID", "")
        decision_id = values.get("INCIDENT_DRILL_DECISION_ID", "")
        hold_id = values.get("INCIDENT_DRILL_HOLD_ID", "")
        if case_id:
            _id(case_id, CASE_ID, "arguments")
        if decision_id:
            _id(decision_id, DECISION_ID, "arguments")
        if hold_id:
            _id(hold_id, HOLD_ID, "arguments")
        previous: dict[str, bool] = {}
        for key in SWITCHES:
            value = values.get("INCIDENT_DRILL_SWITCH_" + key.upper(), "")
            if value:
                if value not in {"true", "false"}:
                    raise E2EError("arguments")
                previous[key] = value == "true"
        if phase in {"preserve", "reinstate"} and (
            not case_id or not decision_id or len(previous) != len(SWITCHES)
        ):
            raise E2EError("arguments")
        if phase == "close" and len(previous) not in {0, len(SWITCHES)}:
            raise E2EError("arguments")
        unit = values.get("INCIDENT_DRILL_UNIT", "sample")
        clearance = values.get("INCIDENT_DRILL_CLEARANCE", "DC2")
        if not unit or clearance not in {"DC1", "DC2", "DC3", "DC4"}:
            raise E2EError("arguments")
        client = DecisionClient(
            values.get("DECISION_SERVICE_URL", ""),
            values.get("TIER_A_CA_FILE", ""),
            opener or _open_without_redirects,
        )
        key_dir = Path(
            values.get("TIER_A_USER_TOKEN_KEY_DIR", "/var/run/secrets/tier-a-user-token-signing")
        )

        def token(role: str) -> TestUserToken:
            return TestUserToken(
                key_dir, role=role, unit=unit, clearance=clearance, clock=clock, minter=token_minter
            )

        owner, auditor, records_manager, approver = (
            token("UseCaseOwner"),
            token("Auditor"),
            token("RecordsManager"),
            token("HelloApprover"),
        )

        if phase == "record":
            step = "record"
            _case, case_id, decision_id = _wait_for_incident(
                client,
                owner,
                started_at,
                decision_type,
                sleep=sleep,
                clock=clock,
            )
            version, versions = _proposal_versions(client, auditor, decision_id)
            emit(
                "record",
                severity="near-miss",
                owner="use-case-owner",
                decisionType=versions["decisionType"],
                caseId=case_id,
                decisionId=decision_id,
                proposalVersion=version,
                versions=versions,
            )
        elif phase == "contain":
            step = "contain"
            current, _ = client.request("GET", f"/decision-types/{decision_type}", owner)
            decision_type_version = _decision_type_version(current)
            original = _switches(current)
            if not original["agentStep"]:
                raise E2EError("agent-step-already-off")
            emit("switch-values", **original)
            requested = {**original, "agentStep": False}
            client.request(
                "PUT", f"/decision-types/{decision_type}/switches", owner, body=requested
            )
            observed, _ = client.request("GET", f"/decision-types/{decision_type}", owner)
            after = _switches(observed)
            if after != requested:
                raise E2EError("switch-readback-failed")
            record = _switch_record(
                client, auditor, started, decision_type, decision_type_version, False
            )
            emit("contain", **original, recordId=record["recordId"])
        elif phase == "preserve":
            step = "preserve"
            response, _ = client.request(
                "POST",
                "/log/legal-holds",
                records_manager,
                body={"caseId": case_id},
                headers={"Idempotency-Key": f"tier-a-incident-drill-{run_id}"},
            )
            hold_id = _id(response.get("holdId"), HOLD_ID, "hold-response-invalid")
            emit("hold", holdId=hold_id, caseId=case_id, result="set")
            hold_record = _legal_hold_record(
                client, records_manager, started, "legal-hold.set", case_id, hold_id
            )
            _version, versions = _proposal_versions(client, auditor, decision_id)
            record_ids = _release_records(client, auditor, versions)
            emit(
                "preserve",
                holdId=hold_id,
                caseId=case_id,
                legalHoldRecord=True,
                legalHoldRecordId=hold_record["recordId"],
                releaseRecordIds=record_ids,
                releaseRecordCount=len(record_ids),
            )
        elif phase == "reinstate":
            step = "gate"
            report_path = Path(
                values.get(
                    "INCIDENT_DRILL_REPORT",
                    "/app/samples/hello-world/evaluation/hello-v1.hello-explorer.report.json",
                )
            )
            baseline_path = Path(
                values.get(
                    "INCIDENT_DRILL_BASELINE",
                    "/app/samples/hello-world/evaluation/hello-v1.rules-only.report.json",
                )
            )
            report = read_report(report_path)
            baseline = read_report(baseline_path)
            result = gate(report, baseline=baseline)
            measure_summary = {
                measure.name: {
                    "runs": report.measure_values[measure.name].runs,
                    "heldOutRuns": report.measure_values[measure.name].held_out_runs,
                    "reported": report.measure_values[measure.name].value is not None,
                }
                for measure in report.measures
            }
            emit(
                "gate",
                code=None if result.passed else "gate-failed",
                passed=result.passed,
                measures=measure_summary,
            )
            if not result.passed:
                emit("phase", code="gate-failed")
                return 1
            step = "reinstate"
            current, _ = client.request("GET", f"/decision-types/{decision_type}", owner)
            decision_type_version = _decision_type_version(current)
            current_switches = _switches(current)
            if current_switches["agentStep"]:
                raise E2EError("switch-readback-failed")
            if any(
                current_switches[key] != previous[key] for key in SWITCHES if key != "agentStep"
            ):
                raise E2EError("switch-readback-failed")
            requested = previous.copy()
            client.request(
                "PUT", f"/decision-types/{decision_type}/switches", owner, body=requested
            )
            observed, _ = client.request("GET", f"/decision-types/{decision_type}", owner)
            if _switches(observed) != requested:
                raise E2EError("switch-readback-failed")
            record = _switch_record(
                client, auditor, started, decision_type, decision_type_version, True
            )
            emit("reinstate", agentStep=requested["agentStep"], recordId=record["recordId"])
        else:
            step = "close"
            failed = False
            if hold_id:
                try:
                    client.request("DELETE", f"/log/legal-holds/{hold_id}", records_manager)
                    if not case_id:
                        raise E2EError("legal-hold-record-missing")
                    record = _legal_hold_record(
                        client, records_manager, started, "legal-hold.released", case_id, hold_id
                    )
                    emit("hold", result="released", recordId=record["recordId"])
                except E2EError:
                    failed = True
                    emit("hold", code="hold-release-failed", result="failed")
            else:
                emit("hold", result="none")
            if previous:
                try:
                    current, _ = client.request("GET", f"/decision-types/{decision_type}", owner)
                    current_switches = _switches(current)
                    if current_switches != previous:
                        client.request(
                            "PUT",
                            f"/decision-types/{decision_type}/switches",
                            owner,
                            body=previous,
                        )
                        observed, _ = client.request(
                            "GET", f"/decision-types/{decision_type}", owner
                        )
                        if _switches(observed) != previous:
                            raise E2EError("switch-restore-failed")
                        emit("switches", result="restored")
                    else:
                        emit("switches", result="unchanged")
                except E2EError:
                    failed = True
                    emit("switches", code="switch-restore-failed", result="failed")
            else:
                emit("switches", result="unchanged")
            try:
                decision_result = _close_decision(
                    client,
                    approver,
                    started_at,
                    decision_type,
                    decision_id,
                    sleep=sleep,
                    clock=clock,
                )
                emit(
                    "decision",
                    code="timeout" if decision_result == "timed-out" else None,
                    result=decision_result,
                )
                failed = failed or decision_result == "timed-out"
            except E2EError:
                failed = True
                emit("decision", code="decision-cleanup-failed", result="failed")
            if failed:
                raise E2EError("close-failed")
        emit("phase")
        return 0
    except E2EError as error:
        code = error.code if error.code in SAFE_ERRORS else "invalid-response"
    except (OSError, ValueError, TypeError, OverflowError):
        code = "gate-invalid" if step == "gate" else "invalid-response"
    emit(step, code=code)
    emit("phase", code=code)
    return 1


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the selected incident drill phase without printing protected content, section 15.7."""
    supplied = list(sys.argv[1:] if arguments is None else arguments)
    if len(supplied) != 1:
        print(
            json.dumps(
                {"phase": "invalid", "step": "phase", "outcome": "failed", "code": "arguments"},
                separators=(",", ":"),
                sort_keys=True,
            )
        )
        return 2
    return run(supplied[0])


if __name__ == "__main__":
    raise SystemExit(main())
