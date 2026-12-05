"""Test the Tier A link-loss phases under sections 12.6 and 15.7."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.tier_a import link_loss
from tests.tier_a.test_e2e import FakeClock, FakeResponse

CASE = "case-0123456789ABCDEFGHJKMNPQRS"
DECISION = "dec-0123456789ABCDEFGHJKMNPQRS"
MESSAGE = "msg-0123456789ABCDEFGHJKMNPQRS"
CORRELATION = "cor-0123456789ABCDEFGHJKMNPQRS"
OTHER_CORRELATION = "cor-1123456789ABCDEFGHJKMNPQRS"
OTHER_DECISION = "dec-1123456789ABCDEFGHJKMNPQRS"
START = datetime(2026, 1, 1, tzinfo=UTC)
MARKER = "sensitive-content-token"


class Service:
    def __init__(self) -> None:
        self.switches = {"agentStep": True, "r3": False, "intake": True, "suspended": False}
        self.cases = [
            {
                "caseId": CASE,
                "decisionType": "hello-decision@1",
                "correlationId": CORRELATION,
                "state": "Open",
                "decisions": [DECISION],
            }
        ]
        self.state = "AwaitingDecision"
        self.received = [self.record("exchange.received", 1)]
        self.queued = [self.record("decision.queued", 10)]
        self.sent: list[dict[str, Any]] = []
        self.rejections: list[tuple[dict[str, Any], dict[str, str]]] = []
        self.requests: list[tuple[str, str, dict[str, list[str]]]] = []
        self.roles: list[str] = []
        self.error: str | None = None
        self.page_size = 1

    @staticmethod
    def record(event: str, seconds: int) -> dict[str, Any]:
        return {
            "eventType": event,
            "recordedAt": (START + timedelta(seconds=seconds)).isoformat(),
            "decisionId": DECISION,
            "correlationId": CORRELATION,
            "messageId": MESSAGE,
            "content": MARKER,
        }

    def __call__(self, request: Any, **_kwargs: Any) -> FakeResponse:
        parsed = urlsplit(request.full_url)
        path, method = parsed.path, request.get_method()
        query = parse_qs(parsed.query)
        role = (request.get_header("Authorization") or "").removeprefix("Bearer ")
        self.requests.append((method, path, query))
        self.roles.append(role)
        if self.error:
            return FakeResponse(500, {"code": self.error})
        if path.endswith("/decision-types/hello-decision"):
            assert role == "SecurityOperations"
            return FakeResponse(200, {"switches": self.switches.copy()})
        if path.endswith("/decision-types/hello-decision/switches"):
            assert role == "SecurityOperations"
            self.switches = json.loads(request.data)
            return FakeResponse(200, {})
        if path.endswith("/cases"):
            assert role == "HelloApprover"
            cases = self.cases
            if "state" in query:
                cases = [case for case in cases if case.get("state") == query["state"][0]]
            return self.page(cases, query)
        if path.endswith("/log/records"):
            assert role == "Auditor"
            event = query["eventType"][0]
            records = {
                "exchange.received": self.received,
                "decision.queued": self.queued,
                "exchange.sent": self.sent,
            }[event]
            if "correlationId" in query:
                records = [r for r in records if r["correlationId"] == query["correlationId"][0]]
            if "decisionId" in query:
                records = [r for r in records if r["decisionId"] == query["decisionId"][0]]
            return self.page(records, query)
        if path.endswith(f"/decisions/{DECISION}"):
            assert role == "HelloApprover"
            return FakeResponse(200, {"state": self.state, "currentVersion": 1})
        if path.endswith("/versions/1"):
            return FakeResponse(200, {"version": 1, "contentHash": "sha256:" + "a" * 64})
        if path.endswith("/rejections"):
            self.rejections.append((json.loads(request.data), dict(request.header_items())))
            return FakeResponse(200, {})
        raise AssertionError((method, path))

    def page(self, records: list[dict[str, Any]], query: dict[str, list[str]]) -> FakeResponse:
        start = int(query.get("cursor", ["0"])[0])
        payload: dict[str, Any] = {"items": records[start : start + self.page_size]}
        if start + self.page_size < len(records):
            payload["next"] = f"/api/v1/ignored?cursor={start + self.page_size}"
        return FakeResponse(200, payload)


def execute(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    service: Service,
    phase: str,
    **settings: str,
) -> tuple[int, list[dict[str, Any]]]:
    clock = FakeClock()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())
    env = {
        "SITE_TEST_RUN": "t123abc",
        "LINK_LOSS_STARTED_AT": START.isoformat(),
        "LINK_LOSS_CLOSED_AT": (START + timedelta(seconds=5)).isoformat(),
        "LINK_LOSS_ENDED_AT": (START + timedelta(seconds=310)).isoformat(),
        "LINK_LOSS_RECEIVED": "may",
        "LINK_LOSS_RESTORE_SECONDS": "30",
        "LINK_LOSS_RESTORE_BUDGET": "3600",
        "LINK_LOSS_DECISION_ID": DECISION if phase == "delivery" else "",
        "LINK_LOSS_CORRELATION_ID": CORRELATION if phase == "resume" else "",
        "LINK_LOSS_HOLD_SECONDS": "300",
        "DECISION_SERVICE_URL": "https://decision.test/api/v1",
        "TIER_A_CA_FILE": "test-ca",
        **settings,
    }

    def mint(_key: Path, *, subject: str, roles: list[str], unit: str, clearance: str) -> str:
        assert subject and unit and clearance
        return roles[0]

    result = link_loss.run(
        phase,
        env,
        opener=service,
        sleep=clock.sleep,
        clock=clock.now,
        now=lambda: START + timedelta(seconds=clock.now() + 10),
        token_minter=mint,
    )
    output = capsys.readouterr().out
    assert MARKER not in output
    return result, [json.loads(line) for line in output.splitlines()]


def test_pause_and_already_off(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    result, lines = execute(monkeypatch, capsys, service, "pause")
    assert result == 0 and lines[0]["intake"] is True
    assert service.switches == {"agentStep": True, "r3": False, "intake": False, "suspended": False}
    result, lines = execute(monkeypatch, capsys, service, "pause")
    assert result == 1 and lines[-1]["code"] == "intake-already-off"


def test_received_cases_and_timeout(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    service.cases = []
    service.received.insert(0, service.record("exchange.received", -1))
    result, lines = execute(monkeypatch, capsys, service, "received")
    assert result == 0 and lines[0]["messageId"] == MESSAGE and lines[0]["count"] == 1
    assert lines[0]["correlationId"] == CORRELATION
    service.received = []
    result, lines = execute(monkeypatch, capsys, service, "received")
    assert result == 1 and lines[-1]["code"] == "no-received"
    service.cases = [{"decisionType": "hello-decision@1"}]
    result, lines = execute(monkeypatch, capsys, service, "received")
    assert result == 1 and lines[-1]["code"] == "case-opened-while-paused"


def test_idle_checks_all_open_cases_and_receipts_since_start(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.received = []
    result, lines = execute(monkeypatch, capsys, service, "idle")
    assert result == 1 and lines[-1]["code"] == "site-not-idle"
    query = next(q for _, path, q in service.requests if path.endswith("/cases"))
    assert query == {"decisionType": ["hello-decision@1"], "state": ["Open"]}
    service.cases[0]["state"] = "Closed"
    result, _ = execute(monkeypatch, capsys, service, "idle")
    assert result == 0
    service.received = [service.record("exchange.received", 0)]
    result, lines = execute(monkeypatch, capsys, service, "idle")
    assert result == 1 and lines[-1]["code"] == "site-not-idle"


@pytest.mark.parametrize("phase", ["received", "resume", "restore"])
def test_multiple_receipts_fail_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, phase: str
) -> None:
    service = Service()
    if phase == "received":
        service.cases = []
    service.received.append(service.record("exchange.received", 2))
    result, lines = execute(monkeypatch, capsys, service, phase)
    assert result == 1
    assert lines[-1]["code"] == ("ambiguous" if phase == "restore" else "unexpected-traffic")
    if phase == "restore":
        assert lines[-2]["result"] == "ambiguous"
    assert not service.rejections


@pytest.mark.parametrize("phase", ["resume", "restore"])
def test_only_correlated_case_is_selected(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, phase: str
) -> None:
    service = Service()
    other = {**service.cases[0], "correlationId": OTHER_CORRELATION, "decisions": [OTHER_DECISION]}
    service.cases.insert(0, other)
    result, _ = execute(monkeypatch, capsys, service, phase)
    assert result == 0
    if phase == "restore":
        assert len(service.rejections) == 1
    assert not any(OTHER_DECISION in path for _, path, _ in service.requests)


def test_restore_never_trusts_foreign_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    result, lines = execute(
        monkeypatch, capsys, service, "restore", LINK_LOSS_DECISION_ID=OTHER_DECISION
    )
    assert result == 1 and lines[-1]["code"] == "correlation-mismatch"
    assert not service.rejections


@pytest.mark.parametrize("phase", ["resume", "restore"])
def test_known_correlation_must_match_receipt(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, phase: str
) -> None:
    service = Service()
    result, lines = execute(
        monkeypatch, capsys, service, phase, LINK_LOSS_CORRELATION_ID=OTHER_CORRELATION
    )
    assert result == 1 and lines[-1]["code"] == "correlation-mismatch"
    assert not service.rejections


def test_unknown_receipt_poll_until_cutoff_and_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.received = []
    result, lines = execute(
        monkeypatch,
        capsys,
        service,
        "restore",
        LINK_LOSS_RESTORE_BUDGET="20",
    )
    assert result == 1 and lines[-2]["result"] == "timed-out"
    polls = [q for _, path, q in service.requests if path.endswith("/log/records")]
    assert len(polls) == 2 and not service.rejections


def test_unknown_receipt_detects_later_duplicate_before_reject(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedTraffic(Service):
        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            if urlsplit(request.full_url).path.endswith("/cases"):
                self.received.append(self.record("exchange.received", 2))
            return super().__call__(request, **kwargs)

    service = DelayedTraffic()
    result, lines = execute(monkeypatch, capsys, service, "restore")
    assert result == 1 and lines[-2]["result"] == "ambiguous"
    assert not service.rejections


def test_unknown_receipt_arrives_late_and_case_follows(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedReceipt(Service):
        def __init__(self) -> None:
            super().__init__()
            self.received = []
            self.polls = 0

        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            query = parse_qs(urlsplit(request.full_url).query)
            if query.get("eventType") == ["exchange.received"]:
                self.polls += 1
                if self.polls == 2:
                    self.received = [self.record("exchange.received", 1)]
            return super().__call__(request, **kwargs)

    service = DelayedReceipt()
    result, lines = execute(monkeypatch, capsys, service, "restore")
    assert result == 0 and lines[-2]["result"] == "rejected"
    assert service.polls >= 3 and len(service.rejections) == 1


def test_restore_duplicate_matching_cases_fail_closed(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.cases.append(service.cases[0].copy())
    result, lines = execute(monkeypatch, capsys, service, "restore")
    assert result == 1 and lines[-1]["code"] == "multiple-cases"
    assert not service.rejections


def test_resume_detects_new_traffic_while_holding(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedTraffic(Service):
        def __init__(self) -> None:
            super().__init__()
            self.injected = False

        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            query = parse_qs(urlsplit(request.full_url).query)
            if query.get("eventType") == ["exchange.sent"] and not self.injected:
                self.received.append(self.record("exchange.received", 2))
                self.injected = True
            return super().__call__(request, **kwargs)

    service = DelayedTraffic()
    result, lines = execute(monkeypatch, capsys, service, "resume")
    assert result == 1 and lines[-1]["code"] == "unexpected-traffic"


def test_resume_hold_and_fault(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    service.switches["intake"] = False
    result, lines = execute(monkeypatch, capsys, service, "resume")
    assert result == 0 and service.switches["intake"]
    assert lines[1]["decisionId"] == DECISION and lines[2]["logRole"] == "Auditor"
    assert lines[3]["seconds"] == 300 and lines[3]["count"] == 0
    service.sent = [service.record("exchange.sent", 8)]
    result, lines = execute(monkeypatch, capsys, service, "resume")
    assert result == 1 and lines[-2]["code"] == "delivered-during-fault"
    assert lines[-2]["count"] == 1


@pytest.mark.parametrize(
    ("cases", "state", "error"),
    [
        ([], "AwaitingDecision", "no-case"),
        (
            [
                {
                    "caseId": CASE,
                    "decisionType": "hello-decision@1",
                    "correlationId": CORRELATION,
                    "decisions": [DECISION],
                }
            ]
            * 2,
            "AwaitingDecision",
            "multiple-cases",
        ),
        (
            [
                {
                    "caseId": CASE,
                    "decisionType": "hello-decision@1",
                    "correlationId": CORRELATION,
                    "decisions": [DECISION],
                }
            ],
            "Escalated",
            "terminal-state",
        ),
    ],
)
def test_resume_failures(
    monkeypatch: pytest.MonkeyPatch,
    capsys: Any,
    cases: list[dict[str, Any]],
    state: str,
    error: str,
) -> None:
    service = Service()
    service.cases, service.state = cases, state
    result, lines = execute(monkeypatch, capsys, service, "resume")
    assert result == 1 and lines[-1]["code"] == error


def test_delivery_and_duplicates(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == 1 and lines[-1]["code"] == "no-delivery"
    service.sent = [service.record("exchange.sent", 320)]
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == 0 and lines[0]["messageId"] == MESSAGE and lines[0]["seconds"] == 310
    service.sent.append(service.record("exchange.sent", 321))
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == 1 and lines[-1]["code"] == "duplicate-delivery"


def test_delivery_verifies_known_correlation_and_traffic(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.sent = [service.record("exchange.sent", 320)]
    result, lines = execute(
        monkeypatch, capsys, service, "delivery", LINK_LOSS_CORRELATION_ID=OTHER_CORRELATION
    )
    assert result == 1 and lines[-1]["code"] == "correlation-mismatch"
    service.received.append(service.record("exchange.received", 2))
    result, lines = execute(
        monkeypatch, capsys, service, "delivery", LINK_LOSS_CORRELATION_ID=CORRELATION
    )
    assert result == 1 and lines[-1]["code"] == "unexpected-traffic"


@pytest.mark.parametrize(
    ("sent_at", "expected"),
    [
        (4, "passed"),
        (5, "delivered-during-fault"),
        (309, "delivered-during-fault"),
        (310, "passed"),
    ],
)
def test_delivery_fault_interval_edges(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, sent_at: int, expected: str
) -> None:
    service = Service()
    early = service.record("exchange.sent", sent_at)
    early["messageId"] = "msg-1123456789ABCDEFGHJKMNPQRS"
    early["correlationId"] = "cor-1123456789ABCDEFGHJKMNPQRS"
    service.sent = [early, service.record("exchange.sent", 320)]
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == (0 if expected == "passed" else 1)
    assert lines[-1].get("code", "passed") == expected


def test_delivery_requires_notification_after_fault(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.sent = [service.record("exchange.sent", 4)]
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == 1 and lines[-1]["code"] == "no-delivery"


def test_delivery_accepts_notification_at_fault_end(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.sent = [service.record("exchange.sent", 310)]
    result, lines = execute(monkeypatch, capsys, service, "delivery")
    assert result == 0 and lines[0]["messageId"] == MESSAGE


def test_delivery_checks_fault_again_after_confirmation(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedRecord(Service):
        def __init__(self) -> None:
            super().__init__()
            self.sent = [self.record("exchange.sent", 320)]
            self.sent_queries = 0

        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            if parse_qs(urlsplit(request.full_url).query).get("eventType") == ["exchange.sent"]:
                self.sent_queries += 1
                if self.sent_queries == 2:
                    self.sent.append(self.record("exchange.sent", 5))
            return super().__call__(request, **kwargs)

    result, lines = execute(monkeypatch, capsys, DelayedRecord(), "delivery")
    assert result == 1 and lines[-1]["code"] == "delivered-during-fault"


@pytest.mark.parametrize("intake", [True, False])
@pytest.mark.parametrize(
    "decision_state", ["AwaitingDecision", "Closed", "Rejected", "Expired", "Escalated"]
)
def test_restore(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, intake: bool, decision_state: str
) -> None:
    service = Service()
    service.switches["intake"] = intake
    service.state = decision_state
    result, lines = execute(
        monkeypatch,
        capsys,
        service,
        "restore",
        LINK_LOSS_DECISION_ID=DECISION,
    )
    assert result == 0 and service.switches["intake"]
    assert lines[0]["changed"] is not intake
    assert lines[1]["result"] == (
        "rejected" if decision_state == "AwaitingDecision" else "terminal"
    )
    assert len(service.rejections) == int(decision_state == "AwaitingDecision")
    if service.rejections:
        body, headers = service.rejections[0]
        assert body["outcome"] == "rejected" and body["version"] == 1
        assert headers["If-match"] and headers["Idempotency-key"]


def test_restore_discovers_delayed_case_and_decision(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedDecision(Service):
        def __init__(self) -> None:
            super().__init__()
            self.polls = 0

        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            if urlsplit(request.full_url).path.endswith("/cases"):
                self.polls += 1
                if self.polls == 1:
                    self.cases = []
                elif self.polls == 2:
                    self.cases = [
                        {
                            "caseId": CASE,
                            "decisionType": "hello-decision@1",
                            "correlationId": CORRELATION,
                            "decisions": [],
                        }
                    ]
                else:
                    self.cases[0]["decisions"] = [DECISION]
            return super().__call__(request, **kwargs)

    service = DelayedDecision()
    result, lines = execute(monkeypatch, capsys, service, "restore")
    assert result == 0 and lines[1]["result"] == "rejected"
    assert service.polls == 3 and len(service.rejections) == 1


def test_restore_discovers_terminal_decision(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    service.state = "Escalated"
    result, lines = execute(monkeypatch, capsys, service, "restore")
    assert result == 0 and lines[1]["result"] == "terminal" and not service.rejections


def test_restore_waits_for_existing_decision_to_become_awaiting(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    class DelayedState(Service):
        def __init__(self) -> None:
            super().__init__()
            self.polls = 0

        def __call__(self, request: Any, **kwargs: Any) -> FakeResponse:
            if urlsplit(request.full_url).path.endswith(f"/decisions/{DECISION}"):
                self.polls += 1
                self.state = "Proposed" if self.polls == 1 else "AwaitingDecision"
            return super().__call__(request, **kwargs)

    service = DelayedState()
    result, lines = execute(monkeypatch, capsys, service, "restore", LINK_LOSS_DECISION_ID=DECISION)
    assert result == 0 and lines[1]["result"] == "rejected" and service.polls == 2


def test_restore_none_only_when_no_message_received(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.cases = []
    result, lines = execute(monkeypatch, capsys, service, "restore", LINK_LOSS_RECEIVED="none")
    assert result == 0 and lines[1]["result"] == "none"
    result, lines = execute(monkeypatch, capsys, service, "restore", LINK_LOSS_RECEIVED="may")
    assert result == 1 and lines[-2]["result"] == "timed-out" and lines[-1]["code"] == "timeout"


def test_restore_budget_bounds_wait(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    service.cases = []
    result, lines = execute(
        monkeypatch,
        capsys,
        service,
        "restore",
        LINK_LOSS_RESTORE_SECONDS="7200",
        LINK_LOSS_RESTORE_BUDGET="5",
    )
    assert result == 1 and lines[-2]["result"] == "timed-out"
    assert len([path for _, path, _ in service.requests if path.endswith("/cases")]) == 1


def test_restore_no_submission_ignores_expired_cutoff(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.switches["intake"] = False
    result, lines = execute(
        monkeypatch,
        capsys,
        service,
        "restore",
        LINK_LOSS_RECEIVED="none",
        LINK_LOSS_RESTORE_BUDGET="0",
    )
    assert result == 0 and service.switches["intake"]
    assert lines[-2]["result"] == "none" and lines[-1]["outcome"] == "passed"
    assert not any(path.endswith("/cases") for _, path, _ in service.requests)


def test_restore_known_decision_still_observes_expired_cutoff(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    result, lines = execute(
        monkeypatch,
        capsys,
        service,
        "restore",
        LINK_LOSS_RECEIVED="none",
        LINK_LOSS_DECISION_ID=DECISION,
        LINK_LOSS_RESTORE_BUDGET="0",
    )
    assert result == 1 and lines[-2]["result"] == "timed-out"
    assert not any(path.endswith(f"/decisions/{DECISION}") for _, path, _ in service.requests)


def test_restore_cutoff_accounts_for_intake_request(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    clock = FakeClock()
    service = Service()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def delayed_open(request: Any, **kwargs: Any) -> FakeResponse:
        if urlsplit(request.full_url).path.endswith("/decision-types/hello-decision"):
            clock.sleep(20)
        return service(request, **kwargs)

    result = link_loss.run(
        "restore",
        {
            "SITE_TEST_RUN": "t123abc",
            "LINK_LOSS_STARTED_AT": START.isoformat(),
            "LINK_LOSS_RECEIVED": "may",
            "LINK_LOSS_RESTORE_SECONDS": "7200",
            "LINK_LOSS_RESTORE_BUDGET": "15",
            "DECISION_SERVICE_URL": "https://decision.test/api/v1",
            "TIER_A_CA_FILE": "test-ca",
        },
        opener=delayed_open,
        sleep=clock.sleep,
        clock=clock.now,
        now=lambda: START + timedelta(seconds=clock.now()),
        token_minter=lambda _key, **kwargs: kwargs["roles"][0],
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert result == 1 and lines[-2]["result"] == "timed-out"
    assert not any(path.endswith("/cases") for _, path, _ in service.requests)


@pytest.mark.parametrize("delayed_path", ["/cases", f"/decisions/{DECISION}", "/versions/1"])
def test_restore_does_not_start_requests_after_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, delayed_path: str
) -> None:
    clock = FakeClock()
    service = Service()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def delayed_open(request: Any, **kwargs: Any) -> FakeResponse:
        response = service(request, **kwargs)
        if urlsplit(request.full_url).path.endswith(delayed_path):
            clock.sleep(15)
        return response

    result = link_loss.run(
        "restore",
        {
            "SITE_TEST_RUN": "t123abc",
            "LINK_LOSS_STARTED_AT": START.isoformat(),
            "LINK_LOSS_RECEIVED": "may",
            "LINK_LOSS_RESTORE_SECONDS": "30",
            "LINK_LOSS_RESTORE_BUDGET": "15",
            "DECISION_SERVICE_URL": "https://decision.test/api/v1",
            "TIER_A_CA_FILE": "test-ca",
        },
        opener=delayed_open,
        sleep=clock.sleep,
        clock=clock.now,
        token_minter=lambda _key, **kwargs: kwargs["roles"][0],
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert result == 1 and lines[-2]["result"] == "timed-out"
    assert service.requests[-1][1].endswith(delayed_path)
    assert not service.rejections


def test_restore_does_not_fetch_next_page_after_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    clock = FakeClock()
    service = Service()
    service.received.append(service.record("exchange.received", 2))
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def delayed_open(request: Any, **kwargs: Any) -> FakeResponse:
        response = service(request, **kwargs)
        if urlsplit(request.full_url).path.endswith("/log/records"):
            clock.sleep(15)
        return response

    result = link_loss.run(
        "restore",
        {
            "SITE_TEST_RUN": "t123abc",
            "LINK_LOSS_STARTED_AT": START.isoformat(),
            "LINK_LOSS_RECEIVED": "may",
            "LINK_LOSS_RESTORE_SECONDS": "30",
            "LINK_LOSS_RESTORE_BUDGET": "15",
            "DECISION_SERVICE_URL": "https://decision.test/api/v1",
            "TIER_A_CA_FILE": "test-ca",
        },
        opener=delayed_open,
        sleep=clock.sleep,
        clock=clock.now,
        token_minter=lambda _key, **kwargs: kwargs["roles"][0],
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert result == 1 and lines[-2]["result"] == "timed-out"
    assert len([path for _, path, _ in service.requests if path.endswith("/log/records")]) == 1
    assert not service.rejections


@pytest.mark.parametrize("seconds", ["", "-1", "7201", "secret-content"])
def test_restore_rejects_invalid_wait(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, seconds: str
) -> None:
    result, lines = execute(
        monkeypatch, capsys, Service(), "restore", LINK_LOSS_RESTORE_SECONDS=seconds
    )
    assert result == 1 and lines[-1]["code"] == "arguments"
    if seconds:
        assert seconds not in json.dumps(lines)


@pytest.mark.parametrize("budget", ["", "-1", "7201", "secret-content", "1.5"])
def test_restore_rejects_invalid_budget(
    monkeypatch: pytest.MonkeyPatch, capsys: Any, budget: str
) -> None:
    result, lines = execute(
        monkeypatch, capsys, Service(), "restore", LINK_LOSS_RESTORE_BUDGET=budget
    )
    assert result == 1 and lines[-1]["code"] == "arguments"
    if budget:
        assert budget not in json.dumps(lines)


def test_restore_cli_passes_relative_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(phase: str, environment: Any = None) -> int:
        captured.update(phase=phase, environment=environment)
        return 0

    monkeypatch.setattr(link_loss, "run", fake_run)
    monkeypatch.setenv("LINK_LOSS_RESTORE_BUDGET", "999")
    assert link_loss.main(["restore", "--budget", "15"]) == 0
    assert captured["phase"] == "restore"
    assert captured["environment"]["LINK_LOSS_RESTORE_BUDGET"] == "15"


@pytest.mark.parametrize(
    "args", [["restore", "--budget"], ["restore", "--until", "secret"], ["pause", "--budget", "5"]]
)
def test_cli_rejects_invalid_options(args: list[str], capsys: Any) -> None:
    assert link_loss.main(args) == 1
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[-1]["code"] == "arguments"
    assert "secret" not in json.dumps(lines)


def test_error_content_not_printed(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    service.error = MARKER
    result, lines = execute(monkeypatch, capsys, service, "pause")
    assert result == 1 and lines[-1]["code"] == "service-error"


def test_decision_is_printed_before_missing_queue(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    service.queued = []
    result, lines = execute(monkeypatch, capsys, service, "resume")
    assert result == 1 and lines[1]["step"] == "decision"
    assert lines[1]["decisionId"] == DECISION and lines[-1]["code"] == "timeout"


def test_hold_polls_and_renews_auditor(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()
    clock = FakeClock()
    minted: list[tuple[str, str, float]] = []
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def mint(_key: Path, *, subject: str, roles: list[str], unit: str, clearance: str) -> str:
        minted.append((roles[0], subject, clock.now()))
        return roles[0]

    env = {
        "SITE_TEST_RUN": "t123abc",
        "LINK_LOSS_STARTED_AT": START.isoformat(),
        "LINK_LOSS_CLOSED_AT": (START + timedelta(seconds=5)).isoformat(),
        "LINK_LOSS_CORRELATION_ID": CORRELATION,
        "DECISION_SERVICE_URL": "https://decision.test/api/v1",
        "TIER_A_CA_FILE": "test-ca",
    }
    assert (
        link_loss.run(
            "resume",
            env,
            opener=service,
            sleep=clock.sleep,
            clock=clock.now,
            now=lambda: START + timedelta(seconds=10 + clock.now()),
            token_minter=mint,
        )
        == 0
    )
    auditor = [(subject, issued) for role, subject, issued in minted if role == "Auditor"]
    assert len(auditor) == 2 and auditor[0][0] == auditor[1][0] and auditor[1][1] == 240
    assert len({subject for _, subject, _ in minted}) == 3
    polls = [
        q
        for _, path, q in service.requests
        if path.endswith("/log/records") and q.get("eventType") == ["exchange.sent"]
    ]
    assert len(polls) == 11
    assert MARKER not in capsys.readouterr().out


def test_cursor_loop_and_unsafe_input(monkeypatch: pytest.MonkeyPatch, capsys: Any) -> None:
    service = Service()

    def bad_page(_records: Any, _query: Any) -> FakeResponse:
        return FakeResponse(200, {"items": [], "next": "/log/records?cursor=repeated"})

    service.page = bad_page  # type: ignore[method-assign]
    service.cases = []
    result, lines = execute(monkeypatch, capsys, service, "received")
    assert result == 1 and lines[-1]["code"] == "pagination-invalid"
    result, lines = execute(monkeypatch, capsys, service, "pause", SITE_TEST_RUN=MARKER)
    assert result == 1 and lines[-1]["run"] == "" and lines[-1]["code"] == "arguments"


def test_token_and_response_content_never_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def open_with_private_token(request: Any, **kwargs: Any) -> FakeResponse:
        assert request.get_header("Authorization") == "Bearer " + MARKER
        request.add_header("Authorization", "Bearer " + "SecurityOperations")
        return service(request, **kwargs)

    assert (
        link_loss.run(
            "pause",
            {
                "SITE_TEST_RUN": "t123abc",
                "DECISION_SERVICE_URL": "https://decision.test/api/v1",
                "TIER_A_CA_FILE": "test-ca",
            },
            opener=open_with_private_token,
            token_minter=lambda *_args, **_kwargs: MARKER,
        )
        == 0
    )
    assert MARKER not in capsys.readouterr().out


def test_sent_appearing_during_hold_is_detected(
    monkeypatch: pytest.MonkeyPatch, capsys: Any
) -> None:
    service = Service()
    clock = FakeClock()
    monkeypatch.setattr("ssl.create_default_context", lambda **_kwargs: object())

    def sleep(duration: float) -> None:
        clock.sleep(duration)
        if clock.now() >= 60 and not service.sent:
            service.sent.append(service.record("exchange.sent", 65))

    assert (
        link_loss.run(
            "resume",
            {
                "SITE_TEST_RUN": "t123abc",
                "LINK_LOSS_STARTED_AT": START.isoformat(),
                "LINK_LOSS_CLOSED_AT": (START + timedelta(seconds=5)).isoformat(),
                "LINK_LOSS_CORRELATION_ID": CORRELATION,
                "DECISION_SERVICE_URL": "https://decision.test/api/v1",
                "TIER_A_CA_FILE": "test-ca",
            },
            opener=service,
            sleep=sleep,
            clock=clock.now,
            now=lambda: START + timedelta(seconds=10 + clock.now()),
            token_minter=lambda _key, **kwargs: kwargs["roles"][0],
        )
        == 1
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert clock.now() == 60 and lines[-2]["code"] == "delivered-during-fault"
