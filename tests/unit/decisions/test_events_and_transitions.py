"""Focused tests for transition data and stream operations under sections 5.2 and 10.5."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.records import AuditRecord
from critical_path.decisions import events, transitions

CASE = "case-" + "0" * 25 + "1"
DECISION = "dec-" + "0" * 25 + "1"
CORRELATION = "cor-" + "0" * 25 + "1"
NOW = datetime(2026, 12, 1, tzinfo=UTC)
S = transitions.DecisionState


def test_transition_table_is_exact_and_final_states_are_closed() -> None:
    allowed = {
        S.PROPOSED: {S.AWAITING_DECISION, S.ESCALATED, S.EXPIRED, S.CLOSED},
        S.AWAITING_DECISION: {S.APPROVED, S.REJECTED, S.CLOSED, S.EXPIRED, S.PROPOSED},
        S.APPROVED: {S.HANDED_OFF, S.PROPOSED, S.EXPIRED, S.CLOSED},
        S.HANDED_OFF: {
            S.COMMITTED_AS_APPROVED,
            S.COMMITTED_WITH_DEVIATION,
            S.CONFLICT,
            S.OUTCOME_UNKNOWN,
            S.PROPOSED,
            S.CLOSED,
        },
        S.COMMITTED_AS_APPROVED: {S.CLOSED},
        S.COMMITTED_WITH_DEVIATION: {S.CLOSED, S.PROPOSED},
        S.CONFLICT: {S.CLOSED},
        S.OUTCOME_UNKNOWN: {S.HANDED_OFF, S.EXPIRED, S.CLOSED},
        S.CLOSED: set(),
        S.REJECTED: set(),
        S.EXPIRED: set(),
        S.ESCALATED: set(),
    }
    for source in S:
        for target in S:
            assert transitions.can_transition(source, target) == (target in allowed[source])
            if target not in allowed[source]:
                with pytest.raises(ContentFreeError, match="state-conflict"):
                    transitions.require_transition(source, target)
    assert not transitions.can_transition("unknown", S.CLOSED)


class Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.row: tuple[object, ...] | None = None
        self.rows: list[tuple[object, ...]] = []

    def execute(self, query: str, *parameters: object) -> "Cursor":
        self.calls.append((query, parameters))
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows


class Writer:
    def append(self, cursor: Cursor, draft: AuditRecord) -> AuditRecord:
        return replace(
            draft, record_id="ar-" + "0" * 25 + "1", recorded_at="2026-12-01T00:00:00.000Z"
        )


def draft(event_type: str) -> AuditRecord:
    return AuditRecord(
        chain_id=DECISION,
        event_type=event_type,
        zone="local",
        correlation_id=CORRELATION,
        actor={"type": "workload", "ref": "decision-service"},
        versions={},
        evidence=(),
        outcome="queued",
        case_id=CASE,
        decision_id=DECISION,
        to_state="AwaitingDecision",
    )


def test_record_filters_and_inserts_only_safe_fields() -> None:
    cursor = Cursor()
    writer = Writer()
    events.record(
        cursor, writer, draft("decision.queued"), unit="decision-service", state_sequence=2
    )
    assert len(cursor.calls) == 1
    sql, args = cursor.calls[0]
    assert "ops.decision_event" in sql
    assert args[1:3] == ("decision.queued", "urn:decision-service")
    assert args[-2:] == ("AwaitingDecision", 2)
    events.record(cursor, writer, draft("run.started"), unit="decision-service")
    assert len(cursor.calls) == 1
    with pytest.raises(ContentFreeError, match="invalid-arguments"):
        events.record(cursor, writer, draft("decision.queued"), unit="decision-service")


def test_read_after_checks_watermark_and_returns_cloudevents() -> None:
    cursor = Cursor()
    cursor.row = (4,)
    with pytest.raises(ContentFreeError, match="cursor-expired"):
        events.read_after(cursor, 3, 10)
    cursor.rows = [
        (
            5,
            "event-5",
            "decision.queued",
            "urn:decision-service",
            NOW,
            CASE,
            DECISION,
            None,
            None,
            None,
            1,
            "AwaitingDecision",
            7,
        )
    ]
    result = events.read_after(cursor, 4, 10)
    assert result[0].position == 5
    assert result[0].event["data"] == {
        "caseId": CASE,
        "decisionId": DECISION,
        "version": 1,
        "state": "AwaitingDecision",
        "stateSequence": 7,
    }
    assert result[0].event["time"] == "2026-12-01T00:00:00.000Z"
    with pytest.raises(ContentFreeError, match="invalid-arguments"):
        events.read_after(cursor, 0, 0)


class PurgeCursor(Cursor):
    def __init__(self) -> None:
        super().__init__()
        self.closes = 0
        self.watermark = 0
        self.entries = [
            (1, NOW),
            (2, NOW - timedelta(days=2)),
            (3, NOW - timedelta(days=1)),
            (None, NOW - timedelta(days=2)),
        ]

    def execute(self, query: str, *parameters: object) -> "PurgeCursor":
        super().execute(query, *parameters)
        if "sp_getapplock" in query:
            self.row = (0,)
        elif "SELECT last_position, purge_watermark" in query:
            self.row = (3, self.watermark)
        elif query.startswith("DELETE"):
            cutoff = datetime.fromisoformat(str(parameters[0]).replace("Z", "+00:00"))
            removed = [
                (position,)
                for position, time in self.entries
                if position is not None and time < cutoff
            ]
            self.entries = [
                (position, time)
                for position, time in self.entries
                if position is None or time >= cutoff
            ]
            self.rows = removed
        elif query.startswith("UPDATE ops.stream_state"):
            self.watermark = int(str(parameters[0]))
        return self

    def close(self) -> None:
        self.closes += 1


class PurgeConnection:
    def __init__(self) -> None:
        self.value = PurgeCursor()
        self.commits = 0

    def cursor(self) -> PurgeCursor:
        return self.value

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        raise AssertionError("Unexpected rollback")


def test_purge_deletes_interleaved_old_events_and_expires_cursors() -> None:
    connection = PurgeConnection()
    assert events.purge(connection, NOW - timedelta(days=1)) == 1
    assert connection.value.entries == [
        (1, NOW),
        (3, NOW - timedelta(days=1)),
        (None, NOW - timedelta(days=2)),
    ]
    assert connection.value.watermark == 2
    assert connection.commits == 1
    assert connection.value.closes == 1
    assert events.purge(connection, NOW - timedelta(days=1)) == 0
    assert connection.value.watermark == 2
    assert connection.value.closes == 2


class CommandCursor(Cursor):
    def execute(self, query: str, *parameters: object) -> "CommandCursor":
        super().execute(query, *parameters)
        if "SELECT correlation_id, state FROM" in query:
            self.row = (CORRELATION, "Open")
        elif "SELECT case_id, state" in query:
            self.row = (CASE, "Proposed", 3, None, NOW + timedelta(hours=1))
        return self


class Cancellations:
    def __init__(self) -> None:
        self.decisions: list[tuple[str, str, str | None]] = []
        self.versions: list[tuple[str, int, str]] = []

    def cancel_decision(
        self, cursor: Cursor, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        self.decisions.append((decision_id, reason, except_option))

    def cancel_version(
        self, cursor: Cursor, decision_id: str, version: int, *, reason: str
    ) -> None:
        self.versions.append((decision_id, version, reason))


def test_command_locks_case_before_decision_and_cancels_atomically() -> None:
    cursor = CommandCursor()
    cancellations = Cancellations()
    checked = []
    sequence = transitions.transition_command(
        cursor,
        Writer(),
        ManualClock(NOW),
        cancellations,
        case_id=CASE,
        decision_id=DECISION,
        target=S.ESCALATED,
        event_type="decision.escalated",
        outcome="escalated",
        expected_sequence=3,
        actor={"type": "workload", "ref": "decision-service"},
        guard=lambda _cursor, locked: checked.append(locked.state),
    )
    assert sequence == 4 and checked == [S.PROPOSED]
    assert cancellations.decisions == [(DECISION, "escalated", None)]
    queries = [query for query, _ in cursor.calls]
    assert next(i for i, query in enumerate(queries) if "ops.[case] WITH" in query) < next(
        i for i, query in enumerate(queries) if "ops.decision WITH" in query
    )
    assert any("INSERT INTO ops.decision_event" in query for query in queries)


def test_command_refuses_stale_sequence_before_mutation() -> None:
    cursor = CommandCursor()
    with pytest.raises(ContentFreeError, match="state-conflict"):
        transitions.transition_command(
            cursor,
            Writer(),
            ManualClock(NOW),
            Cancellations(),
            case_id=CASE,
            decision_id=DECISION,
            target=S.ESCALATED,
            event_type="decision.escalated",
            outcome="escalated",
            expected_sequence=2,
            actor={"type": "workload", "ref": "decision-service"},
            guard=lambda *_: None,
        )
    assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)


def test_command_rejects_deadline_and_guard_before_mutation() -> None:
    def reject(*_args: object) -> None:
        raise ContentFreeError("not-eligible")

    for now, guard, code in (
        (NOW + timedelta(hours=1), lambda *_: None, "expired"),
        (NOW, reject, "not-eligible"),
    ):
        cursor = CommandCursor()
        with pytest.raises(ContentFreeError, match=code):
            transitions.transition_command(
                cursor,
                Writer(),
                ManualClock(now),
                Cancellations(),
                case_id=CASE,
                decision_id=DECISION,
                target=S.ESCALATED,
                event_type="decision.escalated",
                outcome="escalated",
                actor={"type": "workload", "ref": "decision-service"},
                guard=guard,
            )
        assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)


class StateCursor(CommandCursor):
    def __init__(self, state: S, *, approval_expired: bool = False) -> None:
        super().__init__()
        self.state = state
        self.approval_expired = approval_expired

    def execute(self, query: str, *parameters: object) -> "StateCursor":
        super().execute(query, *parameters)
        if "SELECT case_id, state" in query:
            self.row = (CASE, self.state.value, 3, 1, NOW)
        elif "SELECT evidence_hash, status" in query:
            self.row = ("hash", "current")
        elif "SELECT TOP (1) approval_id" in query:
            self.row = ("approval",) if self.approval_expired else None
        return self


def command(
    cursor: StateCursor,
    cancellations: Cancellations,
    target: S,
    outcome: str,
    checked: list[S],
) -> int:
    return transitions.transition_command(
        cursor,
        Writer(),
        ManualClock(NOW),
        cancellations,
        case_id=CASE,
        decision_id=DECISION,
        target=target,
        event_type="decision.closed",
        outcome=outcome,
        actor={"type": "workload", "ref": "decision-service"},
        selected_option="option-1",
        guard=lambda _cursor, locked: checked.append(locked.state),
    )


@pytest.mark.parametrize("target", [S.HANDED_OFF, S.PROPOSED])
def test_approved_can_advance_after_decision_deadline(
    target: S, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        transitions.evidence, "get", lambda *_: SimpleNamespace(content={"versions": {}})
    )
    cursor = StateCursor(S.APPROVED)
    cancellations = Cancellations()
    checked: list[S] = []
    assert command(cursor, cancellations, target, "rechecked", checked) == 4
    assert checked == [S.APPROVED]
    assert any(query.startswith("UPDATE ops.decision") for query, _ in cursor.calls)
    if target == S.HANDED_OFF:
        assert any("valid_until <= ?" in query for query, _ in cursor.calls)
    else:
        assert cancellations.versions == [(DECISION, 1, "rechecked")]


def test_handoff_refuses_expired_approval_after_decision_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        transitions.evidence, "get", lambda *_: SimpleNamespace(content={"versions": {}})
    )
    cursor = StateCursor(S.APPROVED, approval_expired=True)
    checked: list[S] = []
    with pytest.raises(ContentFreeError, match="expired"):
        command(cursor, Cancellations(), S.HANDED_OFF, "rechecked", checked)
    assert not checked
    assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)


@pytest.mark.parametrize("state", [S.PROPOSED, S.AWAITING_DECISION])
def test_waiting_states_refuse_non_expiry_after_deadline(state: S) -> None:
    cursor = StateCursor(state)
    checked: list[S] = []
    target = S.ESCALATED if state == S.PROPOSED else S.REJECTED
    with pytest.raises(ContentFreeError, match="expired"):
        command(cursor, Cancellations(), target, "rejected", checked)
    assert not checked
    assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)


@pytest.mark.parametrize("state", [S.PROPOSED, S.APPROVED, S.HANDED_OFF])
@pytest.mark.parametrize("outcome", ["closed", "handled-outside"])
def test_conditional_closure_requires_handled_outside(
    state: S, outcome: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        transitions.evidence, "get", lambda *_: SimpleNamespace(content={"versions": {}})
    )
    cursor = StateCursor(state)
    cancellations = Cancellations()
    checked: list[S] = []
    if outcome == "handled-outside":
        assert command(cursor, cancellations, S.CLOSED, outcome, checked) == 4
        assert checked == [state]
        assert cancellations.decisions == [(DECISION, outcome, None)]
    else:
        with pytest.raises(ContentFreeError, match="state-conflict"):
            command(cursor, cancellations, S.CLOSED, outcome, checked)
        assert not checked
        assert not cancellations.decisions
        assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)


def test_awaiting_decision_can_close_without_handled_outside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        transitions.evidence, "get", lambda *_: SimpleNamespace(content={"versions": {}})
    )
    cursor = StateCursor(S.AWAITING_DECISION)
    checked: list[S] = []
    result = transitions.transition_command(
        cursor,
        Writer(),
        ManualClock(NOW - timedelta(seconds=1)),
        Cancellations(),
        case_id=CASE,
        decision_id=DECISION,
        target=S.CLOSED,
        event_type="decision.closed",
        outcome="closed",
        actor={"type": "workload", "ref": "decision-service"},
        guard=lambda _cursor, locked: checked.append(locked.state),
    )
    assert result == 4 and checked == [S.AWAITING_DECISION]
