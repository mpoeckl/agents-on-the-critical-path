"""Tests for the content-free Tier A flow runner under section 15.7."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.tier_a import e2e

DECISION_ID = "dec-0123456789ABCDEFGHJKMNPQRS"
HANDOFF_ID = "ho-0123456789ABCDEFGHJKMNPQRS"
CASE_ID = "case-0123456789ABCDEFGHJKMNPQRS"
CORRELATION_ID = "cor-0123456789ABCDEFGHJKMNPQRS"
MESSAGE_ID = "msg-0123456789ABCDEFGHJKMNPQRS"
RUN_ID = "t1a2b3c"
MARKER = "proposal-value-must-not-be-printed"


class FakeResponse:
    headers = {"ETag": '"1:hash:1"'}

    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.status = status
        self.payload = json.dumps(payload).encode()

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self) -> bytes:
        return self.payload


class FakeService:
    def __init__(
        self,
        *,
        case_count: int = 1,
        stale: bool = False,
        reject: bool = False,
        handoff: bool = True,
        outcome: str = "committed-as-approved",
        verification: str = "passed",
        case_after: float = 0,
        decision_after: float = 0,
        awaiting_after: float = 0,
        closing_delay: float = 0,
        stale_reads: int = 0,
    ) -> None:
        self.case_count = case_count
        self.stale = stale
        self.reject = reject
        self.handoff = handoff
        self.outcome = outcome
        self.verification = verification
        self.case_after = case_after
        self.decision_after = decision_after
        self.awaiting_after = awaiting_after
        self.closing_delay = closing_delay
        self.stale_reads = stale_reads
        self.stale_sent = False
        self.approved = False
        self.handoff_seen = False
        self.close_at: float | None = None
        self.approval_body: dict[str, Any] | None = None
        self.tokens: list[str] = []
        self.requests: list[tuple[str, str, float]] = []
        self.clock: FakeClock | None = None
        self.issued_tokens: dict[str, tuple[float, str, str]] = {}
        self.sent_correlations = [CORRELATION_ID]

    def __call__(self, request: Any, **_kwargs: Any) -> FakeResponse:
        authorization = request.get_header("Authorization") or ""
        token = authorization.removeprefix("Bearer ")
        self.tokens.append(authorization)
        path = urlsplit(request.full_url).path
        method = request.get_method()
        now = self.clock.now() if self.clock else 0
        self.requests.append((path, token, now))
        if method == "GET" and path.endswith("/cases"):
            if now < self.case_after:
                return FakeResponse(200, {"items": []})
            cases = [
                {
                    "caseId": f"{CASE_ID}-{index}",
                    "decisionType": "hello-decision@1",
                    "decisions": ([DECISION_ID] if now >= self.decision_after else []),
                }
                for index in range(self.case_count)
            ]
            return FakeResponse(200, {"items": cases})
        if method == "GET" and path.endswith(f"/decisions/{DECISION_ID}"):
            if not self.approved:
                state = "AwaitingDecision" if now >= self.awaiting_after else "Proposed"
            elif not self.handoff:
                state = "Approved"
            elif not self.handoff_seen or self.close_at is None or now < self.close_at:
                state = "HandedOff"
            else:
                state = "Closed"
            return FakeResponse(
                200,
                {
                    "decisionId": DECISION_ID,
                    "decisionType": "hello-decision@1",
                    "state": state,
                    "currentVersion": 1,
                },
            )
        if method == "GET" and path.endswith(f"/decisions/{DECISION_ID}/versions/1"):
            return FakeResponse(
                200,
                {
                    "version": 1,
                    "contentHash": "sha256:" + "a" * 64,
                    "label": {"dataClass": "DC2", "restrictions": []},
                    "options": [
                        {
                            "optionId": "OPT-1",
                            "rank": 1,
                            "feasible": True,
                            "values": [{"name": "plannedEffort", "value": MARKER}],
                            "ruleResults": [{"result": "warning", "reason": "ack-warning"}],
                        }
                    ],
                },
            )
        if method == "POST" and path.endswith("/approvals"):
            self.approval_body = json.loads(request.data)
            if self.stale and not self.stale_sent:
                self.stale_sent = True
                return FakeResponse(409, {"code": "state-conflict"})
            if self.reject:
                return FakeResponse(422, {"code": "approval-refused"})
            self.approved = True
            self.close_at = None
            return FakeResponse(200, {"decisionId": DECISION_ID})
        if method == "GET" and path.endswith("/handoff"):
            if not self.handoff:
                return FakeResponse(404, {"code": "not-found"})
            if not self.handoff_seen:
                self.handoff_seen = True
                self.close_at = now + self.closing_delay
            return FakeResponse(
                200,
                {
                    "decisionId": DECISION_ID,
                    "handoffId": HANDOFF_ID,
                    "change": [{"object": "sample-record:R-17", "field": "plannedEffort"}],
                },
            )
        if method == "GET" and path.endswith("/reconciliation"):
            return FakeResponse(200, {"outcome": self.outcome})
        if method == "GET" and path.endswith("/log/records"):
            query = parse_qs(urlsplit(request.full_url).query)
            event = query.get("eventType", [""])[0]
            if event == "decision.queued":
                items = [{"decisionId": DECISION_ID, "correlationId": CORRELATION_ID}]
            else:
                items = [
                    {
                        "correlationId": correlation,
                        "messageId": MESSAGE_ID,
                        "recordId": f"ar-{index}123456789ABCDEFGHJKMNPQRS",
                    }
                    for index, correlation in enumerate(self.sent_correlations)
                ]
            for item in items:
                item["recordedAt"] = "2026-01-01T00:00:01Z"
            return FakeResponse(200, {"items": items})
        if method == "GET" and path.endswith("/log/verifications/latest"):
            passed = self.verification == "passed"
            verified_at = (
                "2099-01-01T00:00:00Z" if self.verification == "passed" else "2000-01-01T00:00:00Z"
            )
            if self.verification == "failed":
                verified_at = "2099-01-01T00:00:00Z"
            if self.stale_reads > 0:
                self.stale_reads -= 1
                verified_at = "2000-01-01T00:00:00Z"
            return FakeResponse(200, {"passed": passed, "verifiedAt": verified_at})
        pytest.fail(f"Unexpected request: {method} {path}")


class CleanupService:
    def __init__(
        self,
        pages: list[list[dict[str, Any]]],
        *,
        closure_codes: dict[str, str] | None = None,
    ) -> None:
        self.pages = pages
        self.closure_codes = closure_codes or {}
        self.requests: list[tuple[str, str, str, dict[str, Any] | None, str]] = []
        self.tokens: list[str] = []
        self.clock: FakeClock | None = None

    def __call__(self, request: Any, **_kwargs: Any) -> FakeResponse:
        path = urlsplit(request.full_url).path
        method = request.get_method()
        token = (request.get_header("Authorization") or "").removeprefix("Bearer ")
        self.tokens.append(token)
        body = json.loads(request.data) if request.data else None
        self.requests.append(
            (method, path, request.full_url, body, request.get_header("Idempotency-key") or "")
        )
        if method == "GET" and path.endswith("/cases"):
            query = urlsplit(request.full_url).query
            cursor = int(query.split("cursor=", 1)[1]) if "cursor=" in query else 0
            payload: dict[str, Any] = {"items": self.pages[cursor]}
            if cursor + 1 < len(self.pages):
                payload["next"] = (
                    f"/api/v1/cases?decisionType=hello-decision%401&limit=50&cursor={cursor + 1}"
                )
            return FakeResponse(200, payload)
        if method == "POST" and "/closures" in path:
            case_id = path.rsplit("/", 2)[-2]
            code = self.closure_codes.get(case_id)
            if code:
                status = 412 if code == "state-conflict" else 403
                return FakeResponse(status, {"code": code, "detail": MARKER})
            return FakeResponse(200, {"caseId": case_id, "state": "Closed"})
        pytest.fail(f"Unexpected request: {method} {path}")


def _environment(tmp_path: Path) -> dict[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_dir = tmp_path / "keys"
    key_dir.mkdir()
    (key_dir / "private.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    (key_dir / "kid").write_text("site-key")
    ca = tmp_path / "ca.crt"
    ca.write_text("test-ca")
    return {
        "SITE_TEST_RUN": RUN_ID,
        "TIER_A_E2E_STARTED_AT": "2026-01-01T00:00:00Z",
        "TIER_A_E2E_RECORD_ID": "sample-record:R-17",
        "TIER_A_E2E_UNIT": "sample",
        "TIER_A_E2E_CLEARANCE": "DC2",
        "TIER_A_USER_TOKEN_KEY_DIR": str(key_dir),
        "DECISION_SERVICE_URL": "https://decision-service.test/api/v1",
        "TIER_A_CA_FILE": str(ca),
    }


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def now(self) -> float:
        return self.value

    def sleep(self, duration: float) -> None:
        self.value += duration


def _run(
    tmp_path: Path,
    fake: FakeService,
    capsys: pytest.CaptureFixture[str],
) -> tuple[list[dict[str, str | None]], int, str]:
    clock = FakeClock()
    fake.clock = clock

    def mint_token(
        _key_dir: Path, *, subject: str, roles: list[str], unit: str, clearance: str
    ) -> str:
        token = f"token-{len(fake.issued_tokens) + 1}"
        fake.issued_tokens[token] = (clock.now(), subject, roles[0])
        return token

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(e2e.ssl, "create_default_context", lambda **_kwargs: object())
        results, failed = e2e.run(
            _environment(tmp_path),
            opener=fake,
            sleep=clock.sleep,
            clock=clock.now,
            token_minter=mint_token,
        )
    return results, failed, capsys.readouterr().out


def _run_cleanup(
    tmp_path: Path,
    fake: CleanupService,
    capsys: pytest.CaptureFixture[str],
) -> tuple[list[dict[str, Any]], int, str]:
    clock = FakeClock()
    fake.clock = clock
    environment = _environment(tmp_path) | {"TIER_A_E2E_MODE": "close-open-cases"}
    issued: list[tuple[str, str, str]] = []

    def mint_token(
        _key_dir: Path, *, subject: str, roles: list[str], unit: str, clearance: str
    ) -> str:
        issued.append((roles[0], unit, clearance))
        return f"token-{len(issued)}"

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(e2e.ssl, "create_default_context", lambda **_kwargs: object())
        results, failed = e2e.run(
            environment,
            opener=fake,
            sleep=clock.sleep,
            clock=clock.now,
            token_minter=mint_token,
        )
    return results, failed, capsys.readouterr().out


def test_happy_path_approves_and_prints_only_content_free_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService()
    results, failed, output = _run(tmp_path, fake, capsys)

    assert failed == 0
    assert [item["step"] for item in results] == [
        "proposal",
        "notification-sent",
        "approved",
        "handed-off",
        "closed",
        "ledger",
    ]
    assert fake.approval_body is not None
    assert fake.approval_body["selectedOption"] == "OPT-1"
    assert fake.approval_body["acknowledgements"] == ["ack-warning"]
    assert MARKER not in output
    assert "sha256:" not in output
    assert all(json.loads(line) for line in output.splitlines())
    assert all(token not in output for token in fake.tokens)
    assert {role for _issued, _subject, role in fake.issued_tokens.values()} == {
        "HelloApprover",
        "Auditor",
    }
    assert (
        len(
            {
                subject
                for _issued, subject, role in fake.issued_tokens.values()
                if role == "HelloApprover"
            }
        )
        == 1
    )
    assert all(now - fake.issued_tokens[token][0] <= 240 for _path, token, now in fake.requests)
    assert all(
        fake.issued_tokens[token][2] == ("Auditor" if "/log/" in path else "HelloApprover")
        for path, token, _now in fake.requests
    )


@pytest.mark.parametrize(
    ("correlations", "code"),
    [
        ([], "notification-not-sent"),
        ([CORRELATION_ID, CORRELATION_ID], "duplicate-delivery"),
        (["cor-1123456789ABCDEFGHJKMNPQRS"], "notification-not-sent"),
    ],
)
def test_notification_send_failures(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    correlations: list[str],
    code: str,
) -> None:
    fake = FakeService()
    fake.sent_correlations = correlations
    results, failed, output = _run(tmp_path, fake, capsys)
    assert failed == 1
    assert results[-1]["step"] == "notification-sent"
    assert results[-1]["code"] == code
    assert code in output


def test_stale_if_match_is_re_read_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    fake = FakeService(stale=True)
    results, failed, _ = _run(tmp_path, fake, capsys)

    assert failed == 0
    assert fake.stale_sent
    assert results[-1]["step"] == "ledger"


def test_approver_uses_configured_scope_defaults(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService()
    environment = _environment(tmp_path)
    environment.pop("TIER_A_E2E_UNIT")
    environment.pop("TIER_A_E2E_CLEARANCE")
    clock = FakeClock()
    fake.clock = clock
    tokens: list[tuple[str, str, str]] = []

    def mint_token(
        _key_dir: Path, *, subject: str, roles: list[str], unit: str, clearance: str
    ) -> str:
        tokens.append((roles[0], unit, clearance))
        return f"token-{len(tokens)}"

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(e2e.ssl, "create_default_context", lambda **_kwargs: object())
        results, failed = e2e.run(
            environment,
            opener=fake,
            sleep=clock.sleep,
            clock=clock.now,
            token_minter=mint_token,
        )
    assert failed == 0
    assert results[-1]["step"] == "ledger"
    assert fake.approval_body is not None
    assert ("HelloApprover", "sample", "DC2") in tokens
    assert ("Auditor", "sample", "DC1") in tokens


def test_waits_for_case_and_closing_with_fresh_tokens(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService(case_after=1200, decision_after=1200, closing_delay=600)
    results, failed, _ = _run(tmp_path, fake, capsys)

    assert failed == 0
    assert results[-1]["step"] == "ledger"
    assert max(now - fake.issued_tokens[token][0] for _, token, now in fake.requests) <= 240


def test_waits_while_case_has_no_decision_or_is_proposed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService(decision_after=20, awaiting_after=40)
    results, failed, _ = _run(tmp_path, fake, capsys)

    assert failed == 0
    assert results[0]["step"] == "proposal"
    assert any(not item[2] for item in fake.requests if item[0].endswith("/cases"))
    assert fake.clock is not None and fake.clock.now() >= 40


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        (FakeService(case_count=0), "no-case"),
        (FakeService(case_count=2), "multiple-cases"),
        (FakeService(reject=True), "approval-rejected"),
        (FakeService(handoff=False), "timeout"),
        (FakeService(outcome="conflict"), "reconciliation-outcome"),
        (FakeService(verification="failed"), "verification-failed"),
        (FakeService(verification="stale"), "verification-stale"),
    ],
)
def test_flow_failures_have_content_free_codes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fake: FakeService,
    expected: str,
) -> None:
    results, failed, output = _run(tmp_path, fake, capsys)

    assert failed == 1
    assert results[-1]["code"] == expected
    assert expected in output


def test_ledger_read_waits_for_the_verification_after_the_closure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeService(stale_reads=2)

    results, failed, _ = _run(tmp_path, fake, capsys)

    assert failed == 0
    assert results[-1]["step"] == "ledger"
    assert results[-1]["outcome"] == "passed"
    reads = [item for item in fake.requests if item[0].endswith("/log/verifications/latest")]
    assert len(reads) == 3


def test_cleanup_closes_open_cases_across_pages_with_owner_scope(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    closed_case = "case-1123456789ABCDEFGHJKMNPQRS"
    other_open_case = "case-2123456789ABCDEFGHJKMNPQRS"
    fake = CleanupService(
        [
            [
                {"caseId": CASE_ID, "decisionType": "hello-decision@1", "state": "Escalated"},
                {"caseId": closed_case, "decisionType": "hello-decision@1", "state": "Closed"},
            ],
            [{"caseId": other_open_case, "decisionType": "hello-decision@1", "state": "Open"}],
        ],
        closure_codes={other_open_case: "state-conflict"},
    )

    results, failed, output = _run_cleanup(tmp_path, fake, capsys)

    closures = [request for request in fake.requests if request[0] == "POST"]
    assert failed == 0
    assert results == [{"step": "cleanup", "outcome": "passed", "code": None, "closedCases": 2}]
    assert len([request for request in fake.requests if request[0] == "GET"]) == 2
    assert [request[1].rsplit("/", 2)[-2] for request in closures] == [
        CASE_ID,
        other_open_case,
    ]
    assert all(
        request[3] == {"reason": "Closed before a new Tier A test run"} for request in closures
    )
    keys = [request[4] for request in closures]
    assert all(key.startswith("tier-a-e2e-") for key in keys)
    assert len(set(keys)) == 2
    assert {token for token in fake.tokens} == {"token-1"}
    assert MARKER not in output
    assert "HelloOwner" not in output
    assert json.loads(output)["closedCases"] == 2


def test_cleanup_refusal_reports_only_its_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = CleanupService(
        [[{"caseId": CASE_ID, "decisionType": "hello-decision@1", "state": "Escalated"}]],
        closure_codes={CASE_ID: "forbidden"},
    )

    results, failed, output = _run_cleanup(tmp_path, fake, capsys)

    assert failed == 1
    assert results == [
        {"step": "cleanup", "outcome": "failed", "code": "forbidden", "closedCases": 0}
    ]
    assert json.loads(output) == {
        "run": RUN_ID,
        "step": "cleanup",
        "outcome": "failed",
        "code": "forbidden",
        "closedCases": 0,
    }
    assert MARKER not in output


def test_result_lines_are_flushed_when_written(monkeypatch: pytest.MonkeyPatch) -> None:
    class Stream:
        def __init__(self) -> None:
            self.text = ""
            self.flushed = ""

        def write(self, value: str) -> int:
            self.text += value
            return len(value)

        def flush(self) -> None:
            self.flushed = self.text

    stream = Stream()
    monkeypatch.setattr(sys, "stdout", stream)

    e2e._emit(RUN_ID, "handed-off", decisionId=DECISION_ID, handoffId=HANDOFF_ID)

    assert stream.text
    assert stream.flushed == stream.text
    assert json.loads(stream.text)["step"] == "handed-off"
