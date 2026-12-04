"""Tests for the content-free Tier A flow runner under section 15.7."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.tier_a import e2e

DECISION_ID = "dec-0123456789ABCDEFGHJKMNPQRS"
HANDOFF_ID = "ho-0123456789ABCDEFGHJKMNPQRS"
CASE_ID = "case-0123456789ABCDEFGHJKMNPQRS"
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
    ) -> None:
        self.case_count = case_count
        self.stale = stale
        self.reject = reject
        self.handoff = handoff
        self.outcome = outcome
        self.verification = verification
        self.stale_sent = False
        self.approved = False
        self.handoff_seen = False
        self.approval_body: dict[str, Any] | None = None
        self.tokens: list[str] = []

    def __call__(self, request: Any, **_kwargs: Any) -> FakeResponse:
        self.tokens.append(request.get_header("Authorization") or "")
        path = urlsplit(request.full_url).path
        method = request.get_method()
        if method == "GET" and path.endswith("/cases"):
            cases = [
                {
                    "caseId": f"{CASE_ID}-{index}",
                    "decisionType": "hello-decision@1",
                    "decisions": [DECISION_ID],
                }
                for index in range(self.case_count)
            ]
            return FakeResponse(200, {"items": cases})
        if method == "GET" and path.endswith(f"/decisions/{DECISION_ID}"):
            if not self.approved:
                state = "AwaitingDecision"
            elif not self.handoff_seen:
                state = "HandedOff" if self.handoff else "Approved"
                self.handoff_seen = True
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
            return FakeResponse(200, {"decisionId": DECISION_ID})
        if method == "GET" and path.endswith("/handoff"):
            if not self.handoff:
                return FakeResponse(404, {"code": "not-found"})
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
        if method == "GET" and path.endswith("/log/verifications/latest"):
            passed = self.verification == "passed"
            verified_at = (
                "2099-01-01T00:00:00Z" if self.verification == "passed" else "2000-01-01T00:00:00Z"
            )
            if self.verification == "failed":
                verified_at = "2099-01-01T00:00:00Z"
            return FakeResponse(200, {"passed": passed, "verifiedAt": verified_at})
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
    requester = tmp_path / "requester"
    requester.write_text("test-requester-token")
    ca = tmp_path / "ca.crt"
    ca.write_text("test-ca")
    return {
        "SITE_TEST_RUN": RUN_ID,
        "TIER_A_E2E_STARTED_AT": "2026-01-01T00:00:00Z",
        "TIER_A_E2E_RECORD_ID": "sample-record:R-17",
        "TIER_A_E2E_UNIT": "sample",
        "TIER_A_E2E_CLEARANCE": "DC2",
        "TIER_A_USER_TOKEN_KEY_DIR": str(key_dir),
        "TIER_A_REQUESTER_TOKEN_FILE": str(requester),
        "TIER_A_E2E_SCRATCH": str(tmp_path),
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
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(e2e.ssl, "create_default_context", lambda **_kwargs: object())
        results, failed = e2e.run(
            _environment(tmp_path),
            opener=fake,
            sleep=clock.sleep,
            clock=clock.now,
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
        "approved",
        "handed-off",
        "closed",
        "ledger",
    ]
    assert fake.approval_body is not None
    assert fake.approval_body["selectedOption"] == "OPT-1"
    assert fake.approval_body["acknowledgements"] == ["ack-warning"]
    assert "test-requester-token" not in output
    assert MARKER not in output
    assert "sha256:" not in output
    assert all(json.loads(line) for line in output.splitlines())
    assert not list(tmp_path.glob("tier-a-e2e-*"))
    assert all(token not in output for token in fake.tokens)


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
    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(e2e.ssl, "create_default_context", lambda **_kwargs: object())
        results, failed = e2e.run(environment, opener=fake, sleep=clock.sleep, clock=clock.now)
    assert failed == 0
    assert results[-1]["step"] == "ledger"
    assert fake.approval_body is not None
    assert all("unit-7" not in token for token in fake.tokens)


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
