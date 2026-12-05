"""Verify link loss on the Tier A site under sections 12.6 and 15.7."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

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
from .user_tokens import mint_user_token

ID = re.compile(r"^(?:case|dec|msg|cor)-[0-9A-HJKMNP-TV-Z]{26}$")
PHASES = {"pause", "idle", "received", "resume", "delivery", "restore"}
SWITCHES = ("agentStep", "r3", "intake", "suspended")
SAFE_ERRORS = {
    "arguments",
    "configuration",
    "trust-unavailable",
    "service-unavailable",
    "timestamp-invalid",
    "invalid-response",
    "intake-already-off",
    "site-not-idle",
    "unexpected-traffic",
    "ambiguous",
    "correlation-mismatch",
    "case-opened-while-paused",
    "no-received",
    "no-case",
    "multiple-cases",
    "decision-count",
    "terminal-state",
    "delivered-during-fault",
    "no-delivery",
    "duplicate-delivery",
    "queue-record-invalid",
    "queue-before-fault",
    "record-invalid",
    "pagination-invalid",
    "case-response-invalid",
    "etag-missing",
    "version-invalid",
    "timeout",
}


def _id(value: object, prefix: str) -> str:
    if not isinstance(value, str) or not ID.fullmatch(value) or not value.startswith(prefix + "-"):
        raise E2EError("invalid-response")
    return value


def _pages(
    client: DecisionClient, token: TestUserToken, path: str, filters: Mapping[str, str]
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        query = dict(filters)
        if cursor is not None:
            query["cursor"] = cursor
        response, _ = client.request("GET", f"{path}?{urlencode(query)}", token)
        page = response.get("items")
        if not isinstance(page, list) or any(not isinstance(item, dict) for item in page):
            raise E2EError("invalid-response")
        items.extend(page)
        link = response.get("next")
        if link is None:
            return items
        if not isinstance(link, str):
            raise E2EError("pagination-invalid")
        parsed = urlsplit(link)
        cursors = parse_qs(parsed.query).get("cursor", [])
        if len(cursors) != 1 or not cursors[0] or cursors[0] in seen:
            raise E2EError("pagination-invalid")
        cursor = cursors[0]
        seen.add(cursor)


def _records(
    client: DecisionClient,
    auditor: TestUserToken,
    event: str,
    since: datetime,
    *,
    inclusive: bool = False,
    **filters: str,
) -> list[dict[str, Any]]:
    records = _pages(client, auditor, "/log/records", {"eventType": event, **filters})
    result = []
    for record in records:
        recorded_at = _timestamp(record.get("recordedAt"))
        if recorded_at > since or (inclusive and recorded_at == since):
            result.append(record)
    return result


def _cases(
    client: DecisionClient,
    token: TestUserToken,
    started: str,
    decision_type: str,
    *,
    open_only: bool = False,
) -> list[dict[str, Any]]:
    filters = {"decisionType": decision_type + "@1"}
    filters.update({"state": "Open"} if open_only else {"from": started})
    cases = _pages(client, token, "/cases", filters)
    if any(item.get("decisionType") != decision_type + "@1" for item in cases):
        raise E2EError("case-response-invalid")
    if open_only and any(item.get("state") != "Open" for item in cases):
        raise E2EError("case-response-invalid")
    return cases


def _receipt(
    client: DecisionClient, auditor: TestUserToken, started: datetime, *, ambiguous: bool = False
) -> dict[str, Any] | None:
    records = _records(client, auditor, "exchange.received", started, inclusive=True)
    if len(records) > 1:
        raise E2EError("ambiguous" if ambiguous else "unexpected-traffic")
    if not records:
        return None
    _id(records[0].get("messageId"), "msg")
    _id(records[0].get("correlationId"), "cor")
    return records[0]


def _matching_case(
    client: DecisionClient, token: TestUserToken, started: str, decision_type: str, correlation: str
) -> dict[str, Any] | None:
    cases = _cases(client, token, started, decision_type)
    for case in cases:
        _id(case.get("correlationId"), "cor")
    matches = [case for case in cases if case["correlationId"] == correlation]
    if len(matches) > 1:
        raise E2EError("multiple-cases")
    return matches[0] if matches else None


def _case_decision(case: dict[str, Any], expected: str = "") -> tuple[str, str]:
    case_id = _id(case.get("caseId"), "case")
    decisions = case.get("decisions")
    if not isinstance(decisions, list):
        raise E2EError("case-response-invalid")
    if len(decisions) > 1:
        raise E2EError("decision-count")
    if not decisions:
        raise E2EError("proposal-pending")
    candidate = _id(decisions[0], "dec")
    if expected and expected != candidate:
        raise E2EError("correlation-mismatch")
    return case_id, candidate


def _switch(
    client: DecisionClient, token: TestUserToken, decision_type: str, intake: bool, *, pause: bool
) -> dict[str, bool]:
    path = f"/decision-types/{decision_type}"
    document, _ = client.request("GET", path, token)
    switches = document.get("switches")
    if not isinstance(switches, dict) or any(
        type(switches.get(key)) is not bool for key in SWITCHES
    ):
        raise E2EError("invalid-response")
    previous = {key: switches[key] for key in SWITCHES}
    if pause and not previous["intake"]:
        raise E2EError("intake-already-off")
    if previous["intake"] != intake:
        client.request("PUT", path + "/switches", token, body={**previous, "intake": intake})
    return previous


def _queue(
    client: DecisionClient, auditor: TestUserToken, decision_id: str, started: datetime
) -> dict[str, Any]:
    records = _records(client, auditor, "decision.queued", started, decisionId=decision_id)
    if not records:
        raise E2EError("not-found")
    if len(records) != 1 or records[0].get("decisionId") != decision_id:
        raise E2EError("queue-record-invalid")
    _id(records[0].get("correlationId"), "cor")
    return records[0]


def _reject(client: DecisionClient, approver: TestUserToken, decision_id: str) -> str:
    decision, headers = client.request("GET", f"/decisions/{decision_id}", approver)
    if decision.get("state") != "AwaitingDecision":
        if decision.get("state") in {"Rejected", "Closed", "Expired", "Escalated"}:
            return "terminal"
        if decision.get("state") not in {
            "Proposed",
            "Approved",
            "HandedOff",
            "CommittedAsApproved",
            "CommittedWithDeviation",
            "Conflict",
            "OutcomeUnknown",
        }:
            raise E2EError("invalid-response")
        raise E2EError("proposal-pending")
    etag = headers.get("ETag") or headers.get("etag")
    if not isinstance(etag, str) or not etag:
        raise E2EError("etag-missing")
    version_number = decision.get("currentVersion")
    if type(version_number) is not int or version_number < 1:
        raise E2EError("version-invalid")
    version, _ = client.request(
        "GET", f"/decisions/{decision_id}/versions/{version_number}", approver
    )
    content_hash = version.get("contentHash")
    if version.get("version") != version_number or not isinstance(content_hash, str):
        raise E2EError("version-invalid")
    client.request(
        "POST",
        f"/decisions/{decision_id}/rejections",
        approver,
        body={
            "version": version_number,
            "contentHash": content_hash,
            "outcome": "rejected",
            "reason": "Tier A link loss test cleanup",
        },
        headers={"If-Match": etag, "Idempotency-Key": f"tier-a-link-loss-{uuid4().hex}"},
    )
    return "rejected"


def run(
    phase: str,
    environment: Mapping[str, str] | None = None,
    *,
    opener: UrlOpen | None = None,
    sleep: Sleep = time.sleep,
    clock: Clock = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    token_minter: TokenMinter = mint_user_token,
) -> int:
    """Run one content-free link-loss phase under sections 12.6 and 15.7."""
    phase_started = clock() if phase == "restore" else 0.0
    values = os.environ if environment is None else environment
    raw_run = values.get("SITE_TEST_RUN", "")
    run_id = raw_run if re.fullmatch(r"t[0-9a-f]{6}", raw_run) else ""
    phase_name = phase if phase in PHASES else "invalid"
    step = phase_name

    def emit(step_name: str, *, code: str | None = None, **fields: Any) -> None:
        result = {
            "run": run_id,
            "phase": phase_name,
            "step": step_name,
            "outcome": "failed" if code else "passed",
            **fields,
        }
        if code:
            result["code"] = code
        print(json.dumps(result, separators=(",", ":"), sort_keys=True), flush=True)

    try:
        if not run_id or phase not in PHASES:
            raise E2EError("arguments")
        decision_type = values.get("LINK_LOSS_DECISION_TYPE", "hello-decision")
        if decision_type != "hello-decision":
            raise E2EError("arguments")
        started_text = values.get("LINK_LOSS_STARTED_AT", "")
        started = (
            _timestamp(started_text)
            if phase in {"idle", "received", "resume", "delivery", "restore"}
            else None
        )
        closed = (
            _timestamp(values.get("LINK_LOSS_CLOSED_AT", ""))
            if phase in {"resume", "delivery"}
            else None
        )
        ended = _timestamp(values.get("LINK_LOSS_ENDED_AT", "")) if phase == "delivery" else None
        if phase == "delivery":
            assert started is not None and closed is not None and ended is not None
            if not started <= closed < ended:
                raise E2EError("arguments")
        received = values.get("LINK_LOSS_RECEIVED", "")
        restore_seconds = 0
        restore_until = 0.0
        if phase == "restore":
            if received not in {"none", "may"}:
                raise E2EError("arguments")
            raw_seconds = values.get("LINK_LOSS_RESTORE_SECONDS", "")
            if not re.fullmatch(r"[0-9]{1,4}", raw_seconds) or int(raw_seconds) > 7200:
                raise E2EError("arguments")
            restore_seconds = int(raw_seconds)
            raw_budget = values.get("LINK_LOSS_RESTORE_BUDGET", "")
            if not re.fullmatch(r"[0-9]{1,4}", raw_budget) or int(raw_budget) > 7200:
                raise E2EError("arguments")
            restore_until = phase_started + int(raw_budget)
        hold = int(values.get("LINK_LOSS_HOLD_SECONDS", "300"))
        if hold < 0:
            raise E2EError("arguments")
        unit = values.get("LINK_LOSS_UNIT", "sample")
        clearance = values.get("LINK_LOSS_CLEARANCE", "DC2")
        if not unit or clearance not in {"DC1", "DC2", "DC3", "DC4"}:
            raise E2EError("arguments")
        decision_id = values.get("LINK_LOSS_DECISION_ID", "")
        if phase == "delivery" or decision_id:
            _id(decision_id, "dec")
        correlation = values.get("LINK_LOSS_CORRELATION_ID", "")
        if phase == "resume" or correlation:
            _id(correlation, "cor")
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

        operator, approver, auditor = (
            token("SecurityOperations"),
            token("HelloApprover"),
            token("Auditor"),
        )
        if phase == "pause":
            previous = _switch(client, operator, decision_type, False, pause=True)
            emit("pause", **previous)
        elif phase == "idle":
            assert started is not None
            if _cases(client, approver, started_text, decision_type, open_only=True) or _records(
                client, auditor, "exchange.received", started, inclusive=True
            ):
                raise E2EError("site-not-idle")
            emit("idle")
        elif phase == "restore":
            assert started is not None
            previous = _switch(client, operator, decision_type, True, pause=False)
            emit("intake", changed=not previous["intake"], intake=True)
            step = "decision"
            if received == "none" and not decision_id and not correlation:
                emit("decision", result="none")
                emit("phase")
                return 0
            unknown_receipt = not correlation
            restore_opener = client.opener

            def open_before_cutoff(request: Any, **kwargs: Any) -> Any:
                if clock() >= restore_until:
                    raise E2EError("timeout")
                return restore_opener(request, **kwargs)

            client.opener = open_before_cutoff

            def restore_decision() -> str:
                nonlocal correlation
                receipt = _receipt(client, auditor, started, ambiguous=unknown_receipt)
                if receipt:
                    found_correlation = _id(receipt.get("correlationId"), "cor")
                    if correlation and correlation != found_correlation:
                        raise E2EError("correlation-mismatch")
                    correlation = found_correlation
                elif not correlation and clock() >= restore_until:
                    return "none"
                if clock() >= restore_until:
                    raise E2EError("timeout")
                if not receipt or not correlation:
                    raise E2EError("proposal-pending")
                case = _matching_case(client, approver, started_text, decision_type, correlation)
                if case is None:
                    raise E2EError("proposal-pending")
                _, candidate = _case_decision(case, decision_id)
                receipt = _receipt(client, auditor, started, ambiguous=unknown_receipt)
                if not receipt or receipt["correlationId"] != correlation:
                    raise E2EError("correlation-mismatch")
                return _reject(client, approver, candidate)

            try:
                remaining = restore_until - clock()
                outcome = _wait(
                    restore_decision,
                    duration=max(0, min(restore_seconds, math.ceil(remaining))),
                    sleep=sleep,
                    clock=clock,
                    pending=("proposal-pending", "not-found"),
                )
            except E2EError as error:
                if error.code == "ambiguous":
                    emit("decision", code="ambiguous", result="ambiguous")
                    emit("phase", code="ambiguous")
                    return 1
                if error.code == "timeout":
                    emit("decision", code="timeout", result="timed-out")
                    emit("phase", code="timeout")
                    return 1
                raise
            emit("decision", result=outcome)
        elif phase == "received":
            assert started is not None

            def find_received() -> dict[str, Any]:
                if _cases(client, approver, started_text, decision_type):
                    raise E2EError("case-opened-while-paused")
                found = _receipt(client, auditor, started)
                if found is None:
                    raise E2EError("not-found")
                if _cases(client, approver, started_text, decision_type):
                    raise E2EError("case-opened-while-paused")
                found = _receipt(client, auditor, started)
                if found is None:
                    raise E2EError("not-found")
                return found

            try:
                received = _wait(find_received, duration=900, sleep=sleep, clock=clock)
            except E2EError as error:
                if error.code == "timeout":
                    raise E2EError("no-received") from None
                raise
            emit(
                "received",
                count=1,
                messageId=received["messageId"],
                correlationId=received["correlationId"],
            )
        elif phase == "resume":
            assert started is not None and closed is not None
            _switch(client, operator, decision_type, True, pause=False)
            emit("intake", intake=True)
            step = "proposal"
            announced: set[str] = set()

            def find_proposal() -> tuple[str, str]:
                receipt = _receipt(client, auditor, started)
                if receipt is None:
                    raise E2EError("not-found")
                if receipt["correlationId"] != correlation:
                    raise E2EError("correlation-mismatch")
                case = _matching_case(client, approver, started_text, decision_type, correlation)
                if case is None:
                    raise E2EError("no-case")
                case_id, candidate = _case_decision(case)
                if candidate not in announced:
                    emit("decision", caseId=case_id, decisionId=candidate)
                    announced.add(candidate)
                decision, _ = client.request("GET", f"/decisions/{candidate}", approver)
                state = decision.get("state")
                if state != "AwaitingDecision":
                    if state in {"Rejected", "Closed", "Expired", "Escalated"}:
                        raise E2EError("terminal-state")
                    raise E2EError("proposal-pending")
                return case_id, candidate

            deadline = clock() + 1800
            try:
                case_id, decision_id = _wait(
                    find_proposal,
                    duration=1800,
                    sleep=sleep,
                    clock=clock,
                    pending=("no-case", "proposal-pending", "not-found"),
                )
            except E2EError as error:
                if error.code == "timeout":
                    raise E2EError("no-case") from None
                raise

            def find_queue() -> dict[str, Any]:
                receipt = _receipt(client, auditor, started)
                if receipt is None or receipt["correlationId"] != correlation:
                    raise E2EError("correlation-mismatch")
                return _queue(client, auditor, decision_id, started)

            queued = _wait(
                find_queue,
                duration=max(0, int(deadline - clock())),
                sleep=sleep,
                clock=clock,
            )
            queued_at = _timestamp(queued.get("recordedAt"))
            if queued["correlationId"] != correlation:
                raise E2EError("correlation-mismatch")
            emit(
                "proposal",
                caseId=case_id,
                decisionId=decision_id,
                queuedAt=queued_at.isoformat(),
                logRole="Auditor",
            )
            step = "hold"
            if queued_at < closed:
                raise E2EError("queue-before-fault")
            target = queued_at + timedelta(seconds=hold)
            while True:
                receipt = _receipt(client, auditor, started)
                if receipt is None or receipt["correlationId"] != correlation:
                    raise E2EError("correlation-mismatch")
                sent = _records(client, auditor, "exchange.sent", closed, inclusive=True)
                if sent:
                    emit(step, code="delivered-during-fault", count=len(sent))
                    emit("phase", code="delivered-during-fault")
                    return 1
                remaining = (target - now()).total_seconds()
                if remaining <= 0:
                    break
                sleep(min(30, remaining))
            emit("hold", seconds=max(0, int((now() - queued_at).total_seconds())), count=0)
        elif phase == "delivery":
            assert started is not None and closed is not None and ended is not None

            def find_delivery() -> tuple[dict[str, Any], dict[str, Any]]:
                receipt = _receipt(client, auditor, started)
                if correlation and (receipt is None or receipt["correlationId"] != correlation):
                    raise E2EError("correlation-mismatch")
                sent = _records(client, auditor, "exchange.sent", closed, inclusive=True)
                if any(_timestamp(record.get("recordedAt")) < ended for record in sent):
                    raise E2EError("delivered-during-fault")
                queued = _queue(client, auditor, decision_id, started)
                queued_correlation = _id(queued.get("correlationId"), "cor")
                if correlation and queued_correlation != correlation:
                    raise E2EError("correlation-mismatch")
                found = [
                    record
                    for record in sent
                    if record.get("correlationId") == queued_correlation
                    and _timestamp(record.get("recordedAt")) >= ended
                ]
                if not found:
                    raise E2EError("not-found")
                return queued, found[0]

            try:
                queued, sent_record = _wait(find_delivery, duration=900, sleep=sleep, clock=clock)
            except E2EError as error:
                if error.code == "timeout":
                    raise E2EError("no-delivery") from None
                raise
            sleep(60)
            receipt = _receipt(client, auditor, started)
            if correlation and (receipt is None or receipt["correlationId"] != correlation):
                raise E2EError("correlation-mismatch")
            sent = _records(client, auditor, "exchange.sent", started)
            fault_sent = _records(client, auditor, "exchange.sent", closed, inclusive=True)
            if any(_timestamp(record.get("recordedAt")) < ended for record in fault_sent):
                raise E2EError("delivered-during-fault")
            ids = [_id(record.get("messageId"), "msg") for record in sent]
            duplicates = sum(count - 1 for count in Counter(ids).values() if count > 1)
            if duplicates:
                emit("delivery", code="duplicate-delivery", count=len(ids), duplicates=duplicates)
                emit("phase", code="duplicate-delivery")
                return 1
            seconds = (
                _timestamp(sent_record.get("recordedAt")) - _timestamp(queued.get("recordedAt"))
            ).total_seconds()
            if seconds < 0:
                raise E2EError("record-invalid")
            emit(
                "delivery",
                messageId=_id(sent_record.get("messageId"), "msg"),
                seconds=int(seconds),
                count=len(ids),
                duplicates=0,
            )
        emit("phase")
        return 0
    except E2EError as error:
        code = error.code if error.code in SAFE_ERRORS else "service-error"
    except (OSError, ValueError, TypeError, OverflowError):
        code = "invalid-response"
    emit(step, code=code)
    emit("phase", code=code)
    return 1


def main(arguments: Sequence[str] | None = None) -> int:
    """Run the selected phase without printing content, sections 12.6 and 15.7."""
    args = list(sys.argv[1:] if arguments is None else arguments)
    if len(args) == 3 and args[:2] == ["restore", "--budget"]:
        return run("restore", {**os.environ, "LINK_LOSS_RESTORE_BUDGET": args[2]})
    return run(args[0] if len(args) == 1 else "")


if __name__ == "__main__":
    raise SystemExit(main())
