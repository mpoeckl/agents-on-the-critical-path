"""Focused tests for transition data and stream operations under sections 5.2 and 10.5."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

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
        actor={"type": "system", "ref": "decision-service"},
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
    assert events.purge(connection, NOW - timedelta(days=1)) == 0
    assert connection.value.watermark == 2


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

    def cancel_decision(
        self, cursor: Cursor, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        self.decisions.append((decision_id, reason, except_option))

    def cancel_version(
        self, cursor: Cursor, decision_id: str, version: int, *, reason: str
    ) -> None:
        raise AssertionError("Unexpected cancellation")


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
        actor={"type": "system", "ref": "decision-service"},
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
            actor={"type": "system", "ref": "decision-service"},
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
                actor={"type": "system", "ref": "decision-service"},
                guard=guard,
            )
        assert all(not query.startswith("UPDATE") for query, _ in cursor.calls)
