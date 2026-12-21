"""Run the Tier A hello-world flow under sections 12.5 and 15.7."""

from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit
from uuid import uuid4

from .user_tokens import mint_user_token, new_subject

UrlOpen = Callable[..., Any]
Sleep = Callable[[float], None]
Clock = Callable[[], float]
TokenMinter = Callable[..., str]
DECISION_ID = re.compile(r"^dec-[0-9A-HJKMNP-TV-Z]{26}$")
HANDOFF_ID = re.compile(r"^ho-[0-9A-HJKMNP-TV-Z]{26}$")
CASE_ID = re.compile(r"^case-[0-9A-HJKMNP-TV-Z]{26}$")
MAX_CLEANUP_CASE_PAGES = 20


class E2EError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


class TestUserToken:
    def __init__(
        self,
        key_dir: Path,
        *,
        role: str,
        unit: str,
        clearance: str,
        clock: Clock,
        minter: TokenMinter,
    ) -> None:
        self.key_dir = key_dir
        self.role = role
        self.unit = unit
        self.clearance = clearance
        self.clock = clock
        self.minter = minter
        self.subject = new_subject()
        self.issued_at: float | None = None
        self.value = ""

    def current(self) -> str:
        now = self.clock()
        if self.issued_at is None or now - self.issued_at >= 240:
            self.value = self.minter(
                self.key_dir,
                subject=self.subject,
                roles=[self.role],
                unit=self.unit,
                clearance=self.clearance,
            )
            self.issued_at = now
        return self.value


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        _request: urllib.request.Request,
        _response: Any,
        _code: int,
        _message: str,
        _headers: Any,
        _new_url: str,
    ) -> None:
        return None


def _open_without_redirects(
    request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext
) -> Any:
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=context),
    )
    return opener.open(request, timeout=timeout)


def _timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise E2EError("timestamp-invalid")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise E2EError("timestamp-invalid") from None
    if result.tzinfo is None or result.utcoffset() is None:
        raise E2EError("timestamp-invalid")
    return result.astimezone(UTC)


class DecisionClient:
    def __init__(
        self,
        base_url: str,
        ca_file: str,
        opener: UrlOpen,
        timeout: float = 10,
    ) -> None:
        parsed = urlsplit(base_url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not ca_file
        ):
            raise E2EError("configuration")
        try:
            self.context = ssl.create_default_context(cafile=ca_file)
        except (OSError, ssl.SSLError):
            raise E2EError("trust-unavailable") from None
        self.base_url = base_url.rstrip("/")
        self.opener = opener
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        token: TestUserToken,
        *,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[dict[str, Any], Mapping[str, str]]:
        request_headers = {
            "Authorization": "Bearer " + token.current(),
            "Accept": "application/json",
        }
        request_headers.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(  # noqa: S310
            self.base_url + path,
            data=data,
            headers=request_headers,
            method=method,
        )
        try:
            with self.opener(request, timeout=self.timeout, context=self.context) as response:
                status = int(response.status)
                raw = response.read()
                response_headers = response.headers
        except urllib.error.HTTPError as error:
            status = error.code
            raw = error.read()
            response_headers = error.headers
            error.close()
        except (OSError, ValueError, urllib.error.URLError):
            raise E2EError("service-unavailable") from None
        try:
            document = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            document = {}
        if not isinstance(document, dict):
            document = {}
        if not 200 <= status < 300:
            code = document.get("code")
            problem = document.get("type")
            if not isinstance(code, str) and isinstance(problem, str):
                code = problem.rpartition(":")[2]
            raise E2EError(code if isinstance(code, str) else f"http-{status}")
        return document, response_headers


def _emit(
    run_id: str,
    step: str,
    *,
    code: str | None = None,
    **identifiers: str | int,
) -> None:
    result: dict[str, str | int] = {
        "run": run_id,
        "step": step,
        "outcome": "failed" if code else "passed",
    }
    if code:
        result["code"] = code
    result.update(identifiers)
    # The command reads these lines while the job runs and commits after the hand-off line.
    print(json.dumps(result, separators=(",", ":"), sort_keys=True), flush=True)


def _wait(
    action: Callable[[], Any],
    *,
    duration: int,
    sleep: Sleep,
    clock: Clock,
    pending: tuple[str, ...] = ("not-found",),
) -> Any:
    deadline = clock() + duration
    while True:
        try:
            return action()
        except E2EError as error:
            if error.code not in pending:
                raise
        remaining = deadline - clock()
        if remaining <= 0:
            raise E2EError("timeout") from None
        sleep(min(10, remaining))


def _case(
    client: DecisionClient,
    token: TestUserToken,
    *,
    started_at: str,
    sleep: Sleep,
    clock: Clock,
) -> tuple[dict[str, Any], str]:
    def find_case() -> tuple[dict[str, Any], str]:
        query = urlencode({"from": started_at, "decisionType": "hello-decision@1"})
        response, _ = client.request("GET", f"/cases?{query}", token)
        cases = response.get("items")
        if not isinstance(cases, list):
            raise E2EError("case-response-invalid")
        if len(cases) != 1:
            raise E2EError("no-case" if not cases else "multiple-cases")
        item = cases[0]
        if not isinstance(item, dict) or item.get("decisionType") != "hello-decision@1":
            raise E2EError("case-response-invalid")
        decisions = item.get("decisions")
        if not isinstance(decisions, list):
            raise E2EError("case-response-invalid")
        if len(decisions) > 1:
            raise E2EError("decision-count")
        if not decisions:
            raise E2EError("proposal-pending")
        decision_id = decisions[0]
        if not isinstance(decision_id, str) or not DECISION_ID.fullmatch(decision_id):
            raise E2EError("case-response-invalid")
        decision, _ = client.request("GET", f"/decisions/{decision_id}", token)
        state = decision.get("state")
        if state != "AwaitingDecision":
            if state in {"Rejected", "Closed", "Expired", "Escalated"}:
                raise E2EError("terminal-state")
            raise E2EError("proposal-pending")
        return item, decision_id

    try:
        return _wait(
            find_case,
            duration=1800,
            sleep=sleep,
            clock=clock,
            pending=("no-case", "proposal-pending", "not-found"),
        )
    except E2EError as error:
        if error.code == "timeout":
            raise E2EError("no-case") from None
        raise


def _close_open_cases(client: DecisionClient, token: TestUserToken) -> int:
    """Close open cases as handled outside under sections 5.6 and 10.3."""
    base_path = urlsplit(client.base_url).path.rstrip("/")
    page_path = "/cases?" + urlencode({"decisionType": "hello-decision@1"})
    closed = 0
    for page_number in range(MAX_CLEANUP_CASE_PAGES):
        response, _ = client.request("GET", page_path, token)
        items = response.get("items")
        if not isinstance(items, list):
            raise E2EError("case-response-invalid")
        for item in items:
            if (
                not isinstance(item, dict)
                or item.get("decisionType") != "hello-decision@1"
                or not isinstance(item.get("state"), str)
                or not isinstance(item.get("caseId"), str)
                or not CASE_ID.fullmatch(item["caseId"])
            ):
                raise E2EError("case-response-invalid")
            if item["state"] == "Closed":
                continue
            try:
                client.request(
                    "POST",
                    f"/cases/{quote(item['caseId'], safe='')}/closures",
                    token,
                    body={"reason": "Closed before a new Tier A test run"},
                    headers={"Idempotency-Key": f"tier-a-e2e-{uuid4().hex}"},
                )
            except E2EError as error:
                if error.code != "state-conflict":
                    raise
            closed += 1

        next_link = response.get("next")
        if next_link is None:
            return closed
        if not isinstance(next_link, str):
            raise E2EError("case-response-invalid")
        parsed = urlsplit(next_link)
        if (
            parsed.scheme
            or parsed.netloc
            or parsed.fragment
            or parsed.path != f"{base_path}/cases"
            or not parsed.query
        ):
            raise E2EError("case-response-invalid")
        if page_number + 1 == MAX_CLEANUP_CASE_PAGES:
            raise E2EError("case-response-invalid")
        page_path = f"/cases?{parsed.query}"
    raise E2EError("case-response-invalid")


def _cleanup_open_cases(
    values: Mapping[str, str],
    run_id: str,
    *,
    opener: UrlOpen | None,
    clock: Clock,
    token_minter: TokenMinter,
) -> tuple[list[dict[str, Any]], int]:
    """Run the bounded case cleanup under sections 5.6, 10.3 and 12.5."""
    closed = 0
    try:
        if (
            len(run_id) != 7
            or not run_id.startswith("t")
            or any(character not in "0123456789abcdef" for character in run_id[1:])
        ):
            raise E2EError("arguments")
        client = DecisionClient(
            values.get("DECISION_SERVICE_URL", ""),
            values.get("TIER_A_CA_FILE", ""),
            _open_without_redirects if opener is None else opener,
        )
        key_dir = Path(
            values.get("TIER_A_USER_TOKEN_KEY_DIR", "/var/run/secrets/tier-a-user-token-signing")
        )
        unit = values.get("TIER_A_E2E_UNIT", "sample")
        clearance = values.get("TIER_A_E2E_CLEARANCE", "DC2")
        if not unit or clearance not in {"DC1", "DC2", "DC3", "DC4"}:
            raise E2EError("approver-scope-invalid")
        owner = TestUserToken(
            key_dir,
            role="HelloOwner",
            unit=unit,
            clearance=clearance,
            clock=clock,
            minter=token_minter,
        )
        closed = _close_open_cases(client, owner)
    except E2EError as error:
        code = error.code if re.fullmatch(r"[a-z0-9-]{1,64}", error.code) else "invalid-response"
        result = {"step": "cleanup", "outcome": "failed", "code": code, "closedCases": closed}
        _emit(run_id, "cleanup", code=code, closedCases=closed)
        return [result], 1
    except (OSError, ValueError, TypeError):
        result = {
            "step": "cleanup",
            "outcome": "failed",
            "code": "invalid-response",
            "closedCases": closed,
        }
        _emit(run_id, "cleanup", code="invalid-response", closedCases=closed)
        return [result], 1
    result = {"step": "cleanup", "outcome": "passed", "code": None, "closedCases": closed}
    _emit(run_id, "cleanup", closedCases=closed)
    return [result], 0


def _approval_details(
    client: DecisionClient,
    decision_id: str,
    token: TestUserToken,
) -> tuple[dict[str, Any], str, int]:
    decision, headers = client.request("GET", f"/decisions/{decision_id}", token)
    if decision.get("state") != "AwaitingDecision":
        raise E2EError("decision-state")
    etag = headers.get("ETag") or headers.get("etag")
    if not isinstance(etag, str) or not etag:
        raise E2EError("etag-missing")
    version_number = decision.get("currentVersion")
    if not isinstance(version_number, int) or version_number < 1:
        raise E2EError("version-invalid")
    version, _ = client.request("GET", f"/decisions/{decision_id}/versions/{version_number}", token)
    options = version.get("options")
    if not isinstance(options, list):
        raise E2EError("options-invalid")
    feasible = [
        option for option in options if isinstance(option, dict) and option.get("feasible") is True
    ]
    if any(type(option.get("rank")) is not int or option["rank"] < 1 for option in feasible):
        raise E2EError("options-invalid")
    feasible.sort(key=lambda option: option["rank"])
    if not feasible:
        raise E2EError("no-feasible-option")
    option = feasible[0]
    rules = option.get("ruleResults", [])
    if not isinstance(rules, list):
        raise E2EError("rule-results-invalid")
    acknowledgements = sorted(
        {
            rule["reason"]
            for rule in rules
            if isinstance(rule, dict)
            and rule.get("result") == "warning"
            and isinstance(rule.get("reason"), str)
        }
    )
    if version.get("version") != version_number or not isinstance(version.get("contentHash"), str):
        raise E2EError("version-invalid")
    request = {
        "version": version_number,
        "contentHash": version["contentHash"],
        "selectedOption": option.get("optionId"),
        "acknowledgements": acknowledgements,
        "reason": "Tier A hello-world test approval",
    }
    if not isinstance(request["selectedOption"], str) or not request["selectedOption"]:
        raise E2EError("option-invalid")
    return request, etag, version_number


def _approve(
    client: DecisionClient,
    decision_id: str,
    token: TestUserToken,
) -> None:
    for attempt in range(2):
        body, etag, _version = _approval_details(client, decision_id, token)
        try:
            client.request(
                "POST",
                f"/decisions/{decision_id}/approvals",
                token,
                body=body,
                headers={"If-Match": etag, "Idempotency-Key": f"tier-a-e2e-{uuid4().hex}"},
            )
            return
        except E2EError as error:
            if error.code != "state-conflict" or attempt:
                code = "approval-rejected" if error.code != "state-conflict" else error.code
                raise E2EError(code) from None
    raise E2EError("approval-rejected")


def run(
    environment: Mapping[str, str] | None = None,
    *,
    opener: UrlOpen | None = None,
    sleep: Sleep = time.sleep,
    clock: Clock = time.monotonic,
    token_minter: TokenMinter = mint_user_token,
) -> tuple[list[dict[str, Any]], int]:
    """Run proposal, approval, hand-off, reconciliation and verification under section 15.7."""
    values = os.environ if environment is None else environment
    run_id = values.get("SITE_TEST_RUN", "")
    mode = values.get("TIER_A_E2E_MODE", "")
    if mode == "close-open-cases":
        return _cleanup_open_cases(
            values,
            run_id,
            opener=opener,
            clock=clock,
            token_minter=token_minter,
        )
    if mode not in {"", "flow"}:
        result = {"step": "cleanup", "outcome": "failed", "code": "arguments", "closedCases": 0}
        _emit(run_id, "cleanup", code="arguments", closedCases=0)
        return [result], 1
    started_at = values.get("TIER_A_E2E_STARTED_AT", "")
    record_id = values.get("TIER_A_E2E_RECORD_ID", "")
    results: list[dict[str, Any]] = []
    steps = ("proposal", "notification-sent", "approved", "handed-off", "closed", "ledger")

    def record(step: str, code: str | None = None, **identifiers: str) -> None:
        results.append(
            {
                "step": step,
                "outcome": "failed" if code else "passed",
                "code": code,
            }
        )
        _emit(run_id, step, code=code, **identifiers)

    if (
        len(run_id) != 7
        or not run_id.startswith("t")
        or any(character not in "0123456789abcdef" for character in run_id[1:])
        or not record_id
    ):
        record("proposal", "arguments")
        _emit(run_id, "summary", code="arguments")
        return results, 1
    try:
        _timestamp(started_at)
        client = DecisionClient(
            values.get("DECISION_SERVICE_URL", ""),
            values.get("TIER_A_CA_FILE", ""),
            _open_without_redirects if opener is None else opener,
        )
        key_dir = Path(
            values.get("TIER_A_USER_TOKEN_KEY_DIR", "/var/run/secrets/tier-a-user-token-signing")
        )
        # The prepared sample record is in `sample` at DC1 and the partner's candidate message
        # at DC2, so the proposal carries DC2 and its approver needs that clearance.
        unit = values.get("TIER_A_E2E_UNIT", "sample")
        clearance = values.get("TIER_A_E2E_CLEARANCE", "DC2")
        if not unit or clearance not in {"DC1", "DC2", "DC3", "DC4"}:
            raise E2EError("approver-scope-invalid")
        approver = TestUserToken(
            key_dir,
            role="HelloApprover",
            unit=unit,
            clearance=clearance,
            clock=clock,
            minter=token_minter,
        )
        auditor = TestUserToken(
            key_dir,
            role="Auditor",
            unit=unit,
            clearance="DC1",
            clock=clock,
            minter=token_minter,
        )
        case, decision_id = _case(client, approver, started_at=started_at, sleep=sleep, clock=clock)
        record("proposal", decisionId=decision_id)
        # Import here because the link-loss helpers use this module's client and wait function.
        from .link_loss import _id, _queue, _records

        started = _timestamp(started_at)

        def find_notification() -> tuple[str, str]:
            queued = _queue(client, auditor, decision_id, started)
            correlation = _id(queued.get("correlationId"), "cor")
            sent = _records(client, auditor, "exchange.sent", started, correlationId=correlation)
            sent = [item for item in sent if item.get("correlationId") == correlation]
            if not sent:
                raise E2EError("not-found")
            records: dict[str, str] = {}
            for item in sent:
                record_id = item.get("recordId")
                if not isinstance(record_id, str) or not re.fullmatch(
                    r"ar-[0-9A-HJKMNP-TV-Z]{26}", record_id
                ):
                    raise E2EError("invalid-response")
                message_id = _id(item.get("messageId"), "msg")
                if record_id in records and records[record_id] != message_id:
                    raise E2EError("invalid-response")
                records[record_id] = message_id
            if len(records) != 1:
                raise E2EError("duplicate-delivery")
            return correlation, next(iter(records.values()))

        try:
            correlation_id, message_id = _wait(
                find_notification, duration=300, sleep=sleep, clock=clock
            )
        except E2EError as error:
            if error.code == "timeout":
                raise E2EError("notification-not-sent") from None
            raise
        record("notification-sent", correlationId=correlation_id, messageId=message_id)
        initial, _ = client.request("GET", f"/decisions/{decision_id}", approver)
        version, _ = client.request(
            "GET",
            f"/decisions/{decision_id}/versions/{initial.get('currentVersion')}",
            approver,
        )
        label = version.get("label")
        data_class = label.get("dataClass") if isinstance(label, dict) else None
        clearance_rank = {"DC1": 1, "DC2": 2, "DC3": 3, "DC4": 4}
        if (
            data_class not in clearance_rank
            or clearance_rank[clearance] < clearance_rank[data_class]
        ):
            raise E2EError("approver-scope-insufficient")
        _approve(client, decision_id, approver)
        record("approved", decisionId=decision_id)

        def find_handoff() -> dict[str, Any]:
            decision, _ = client.request("GET", f"/decisions/{decision_id}", approver)
            if decision.get("state") != "HandedOff":
                raise E2EError("not-found")
            handoff, _ = client.request("GET", f"/decisions/{decision_id}/handoff", approver)
            handoff_id = handoff.get("handoffId")
            if not isinstance(handoff_id, str) or not HANDOFF_ID.fullmatch(handoff_id):
                raise E2EError("handoff-invalid")
            return handoff

        handoff = _wait(find_handoff, duration=300, sleep=sleep, clock=clock)
        handoff_id = str(handoff["handoffId"])
        changes = handoff.get("change")
        if not isinstance(changes, list) or not any(
            isinstance(change, dict) and change.get("object") == record_id for change in changes
        ):
            raise E2EError("handoff-record-mismatch")
        record("handed-off", decisionId=decision_id, handoffId=handoff_id)

        def find_closure() -> dict[str, Any]:
            decision, _ = client.request("GET", f"/decisions/{decision_id}", approver)
            if decision.get("state") != "Closed":
                raise E2EError("not-found")
            reconciliation, _ = client.request(
                "GET", f"/decisions/{decision_id}/reconciliation", approver
            )
            if reconciliation.get("outcome") != "committed-as-approved":
                raise E2EError("reconciliation-outcome")
            return reconciliation

        _wait(find_closure, duration=1200, sleep=sleep, clock=clock)
        closed_at = datetime.now(UTC)
        record("closed", decisionId=decision_id, handoffId=handoff_id)
        stale_read = False

        def verify_ledger() -> dict[str, Any]:
            nonlocal stale_read
            verification, _ = client.request("GET", "/log/verifications/latest", auditor)
            verified_at = _timestamp(verification.get("verifiedAt"))
            if verified_at <= closed_at:
                stale_read = True
                raise E2EError("verification-stale")
            if verification.get("passed") is not True:
                raise E2EError("verification-failed")
            return verification

        # The command runs the ledger verification only after it reads the closure line, so
        # the latest verification predates the closure until that verification has finished.
        try:
            _wait(
                verify_ledger,
                duration=900,
                sleep=sleep,
                clock=clock,
                pending=("not-found", "verification-stale"),
            )
        except E2EError as error:
            if error.code == "timeout" and stale_read:
                raise E2EError("verification-stale") from None
            raise
        record("ledger")
    except E2EError as error:
        if not results or results[-1]["outcome"] == "passed":
            step = steps[len(results)] if len(results) < len(steps) else "ledger"
            record(step, error.code)
    except (OSError, ValueError, TypeError):
        if not results or results[-1]["outcome"] == "passed":
            step = steps[len(results)] if len(results) < len(steps) else "ledger"
            record(step, "invalid-response")

    failed = sum(result["outcome"] == "failed" for result in results)
    _emit(
        run_id,
        "summary",
        passed=len(results) - failed,
        failed=failed,
    )
    return results, failed


def main() -> int:
    """Return a content-free process result under sections 12.5 and 15.7."""
    _results, failed = run()
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
