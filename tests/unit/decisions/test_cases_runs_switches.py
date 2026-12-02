"""Focused tests of cases, run registration and switches."""

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs, switches
from critical_path.security.labels import DataClass
from critical_path.security.run_tokens import LocalRunTokenKeys, verify
from critical_path.security.scope import AccessScope


class Cursor:
    def __init__(self, rows: list[Any], trigger: tuple[str, str] | None = None) -> None:
        self.rows = iter(rows)
        self.trigger = trigger
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    def execute(self, sql: str, *parameters: Any) -> "Cursor":
        self.calls.append((sql, parameters))
        return self

    def fetchone(self) -> Any:
        if "FROM ops.case_trigger" in self.calls[-1][0]:
            return self.trigger
        return next(self.rows)

    def fetchall(self) -> Any:
        return next(self.rows)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 1, 1, tzinfo=UTC))


@pytest.fixture
def decision_type() -> dict[str, Any]:
    return {
        "id": "hello-decision",
        "version": 1,
        "approverMapping": {
            "attributes": ["unit", "clearance"],
            "clearance": "DC2",
            "restrictions": ["restricted"],
        },
        "switches": {"agentStep": True, "r3": True, "intake": True, "suspended": False},
    }


def test_case_settlement_waits_for_pending_work(clock: ManualClock, monkeypatch: Any) -> None:
    record = Mock()
    monkeypatch.setattr(cases.events, "record", record)
    case_id = new_id(IdPrefix.CASE)
    cursor = Cursor([("Open", "hello-decision@1", new_id(IdPrefix.CORRELATION)), (1,)])
    assert not cases.settle(
        cursor,
        AuditWriter(clock),
        clock,
        case_id,
        "Escalated",
        "no-supported-option",
        {"type": "workload", "ref": "decision-service"},
    )
    assert len(cursor.calls) == 2
    assert "ops.run r" in cursor.calls[1][0]
    assert "ops.run_outcome" in cursor.calls[1][0]
    assert "ops.proposal_version" in cursor.calls[1][0]
    record.assert_not_called()


def test_case_open_records_requesters_and_event(clock: ManualClock, monkeypatch: Any) -> None:
    record = Mock()
    monkeypatch.setattr(cases.events, "record", record)
    cursor = Cursor([])
    case_id = cases.open_case(
        cursor,
        AuditWriter(clock),
        clock,
        "hello-decision@1",
        "unit-a",
        new_id(IdPrefix.CORRELATION),
        [("person-1", "opener"), ("person-2", "trigger")],
        {"type": "workload", "ref": "workflow-host"},
    )
    assert len(cursor.calls) == 3
    assert cursor.calls[1][1] == (case_id, "person-1", "opener")
    assert cursor.calls[2][1] == (case_id, "person-2", "trigger")
    assert record.call_args.args[2].event_type == "case.opened"
    assert record.call_args.kwargs["unit"] == "workflow-host"


@pytest.mark.parametrize("actor_type", ["workload"])
def test_evaluation_runner_opens_case_as_its_own_unit(
    clock: ManualClock, monkeypatch: Any, actor_type: str
) -> None:
    record = Mock()
    monkeypatch.setattr(cases.events, "record", record)
    actor = {"type": actor_type, "ref": "evaluation-runner"}
    cases.open_case(
        Cursor([]),
        AuditWriter(clock),
        clock,
        "hello-decision@1",
        "unit-a",
        new_id(IdPrefix.CORRELATION),
        (),
        actor,
    )
    assert record.call_args.args[2].actor == actor
    assert record.call_args.kwargs["unit"] == "evaluation-runner"


@pytest.mark.parametrize(
    "actor",
    [
        {"type": "person", "ref": "evaluation-runner"},
        {"type": "system", "ref": "decision-service"},
        {"type": "system", "ref": "evaluation-runner"},
        {"type": "workload", "ref": "other"},
        {"type": "system"},
        {"type": "system", "ref": "evaluation-runner", "extra": "value"},
    ],
)
def test_case_open_refuses_other_actors(clock: ManualClock, actor: dict[str, str]) -> None:
    cursor = Cursor([])
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        cases.open_case(
            cursor,
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-a",
            new_id(IdPrefix.CORRELATION),
            (),
            actor,
        )
    assert not cursor.calls


def test_record_trigger_names_only_the_inbox_entry() -> None:
    cursor = Cursor([])
    cases.record_trigger(cursor, "case-id", source="urn:test:source", message_id="message-id")
    assert len(cursor.calls) == 1
    sql, parameters = cursor.calls[0]
    assert "INSERT INTO ops.case_trigger" in sql
    assert "data_class" not in sql and "restrictions" not in sql
    assert parameters == ("case-id", "urn:test:source", "message-id")


@pytest.mark.parametrize(
    ("native_error", "code"),
    [(51020, "refused:unknown-trigger"), (51021, "refused:case-has-runs")],
)
def test_record_trigger_translates_expected_database_refusals(native_error: int, code: str) -> None:
    class DatabaseError(Exception):
        pass

    error = DatabaseError("database detail")
    error.native_error = native_error  # type: ignore[attr-defined]
    cursor = Mock()
    cursor.execute.side_effect = error
    with pytest.raises(ContentFreeError) as result:
        cases.record_trigger(cursor, "case-id", source="source", message_id="message-id")
    assert result.value.code == code
    assert "database detail" not in str(result.value)


def test_record_trigger_propagates_other_database_errors() -> None:
    error = RuntimeError("other database error")
    cursor = Mock()
    cursor.execute.side_effect = error
    with pytest.raises(RuntimeError) as result:
        cases.record_trigger(cursor, "case-id", source="source", message_id="message-id")
    assert result.value is error


def test_case_escalation_is_audited_and_person_is_pseudonymised(
    clock: ManualClock, monkeypatch: Any
) -> None:
    record = Mock()
    monkeypatch.setattr(cases.events, "record", record)
    monkeypatch.setattr(cases.actors, "reference_for", lambda cursor, person: "per-reference")
    case_id = new_id(IdPrefix.CASE)
    cursor = Cursor([("Open", "hello-decision@1", new_id(IdPrefix.CORRELATION)), (0,)])
    assert cases.settle(
        cursor,
        AuditWriter(clock),
        clock,
        case_id,
        "Escalated",
        "no-supported-option",
        {"type": "person", "ref": "directory-id"},
    )
    draft = record.call_args.args[2]
    assert draft.event_type == "case.escalated"
    assert draft.actor == {"type": "person", "ref": "per-reference"}
    assert cursor.calls[2][1][:2] == ("Escalated", None)


def test_switch_change_cancels_and_records(
    clock: ManualClock, decision_type: dict[str, Any], monkeypatch: Any
) -> None:
    record = Mock()
    cancel = Mock()
    monkeypatch.setattr(switches.events, "record", record)
    cursor = Cursor([None])
    value = switches.Switches(True, False, True, False)
    assert (
        switches.set(
            cursor,
            AuditWriter(clock),
            clock,
            decision_type,
            value,
            cancel,
            {"type": "workload", "ref": "decision-service"},
            new_id(IdPrefix.CORRELATION),
        )
        == value
    )
    cancel.cancel_decision_type.assert_called_once_with(
        cursor, "hello-decision", reason="r3-switched-off"
    )
    record.assert_called_once()
    assert record.call_args.args[2].versions == {"decisionType": "hello-decision@1"}
    assert record.call_args.args[2].outcome == "switched:r3-off"
    assert "UPDLOCK, HOLDLOCK" in cursor.calls[0][0]


def test_run_uses_requested_scope_and_renewal_keeps_claims(
    clock: ManualClock, decision_type: dict[str, Any], monkeypatch: Any
) -> None:
    monkeypatch.setattr(runs.events, "record", Mock())
    case_id = new_id(IdPrefix.CASE)
    correlation_id = new_id(IdPrefix.CORRELATION)
    keys = LocalRunTokenKeys.generate("test", "test-key")
    scope = AccessScope(frozenset({"unit-a"}), DataClass.DC3, frozenset({"restricted"}))
    encoded = runs._encode_scope(scope)
    cursor = Cursor(
        [
            ("Open", "hello-decision@1", "unit-a", correlation_id),
            (None, "person-request", encoded, None),
            None,
        ]
    )
    run_id, token = runs.open_run(
        cursor,
        AuditWriter(clock),
        clock,
        keys,
        case_id,
        decision_type,
        "workflow@1",
        None,
        {"maxCalls": 3},
        {"type": "workload", "ref": "decision-service"},
        decision_types={("hello-decision", 1): decision_type},
        request_id="request",
    )
    claims = verify(token, keys, now=clock.now())
    assert claims.access_scope == scope
    assert claims.agent is None
    assert any("WITH (HOLDLOCK)" in sql and "ops.[switch]" in sql for sql, _ in cursor.calls)
    renewal = Cursor(
        [
            (case_id,),
            ("Open", "hello-decision@1", "unit-a", correlation_id),
            (case_id, "hello-decision@1", "workflow@1", None, encoded, 0),
        ]
    )
    assert verify(runs.renew_token(renewal, clock, keys, run_id), keys, now=clock.now()) == claims
    assert any("run_outcome WITH (HOLDLOCK)" in sql for sql, _ in renewal.calls)


def test_suspended_type_refuses_run(clock: ManualClock, decision_type: dict[str, Any]) -> None:
    cursor = Cursor(
        [
            ("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)),
            (1, 1, 1, 1),
        ]
    )
    with pytest.raises(ContentFreeError, match="refused:suspended"):
        runs.open_run(
            cursor,
            AuditWriter(clock),
            clock,
            LocalRunTokenKeys.generate("test", "key"),
            new_id(IdPrefix.CASE),
            decision_type,
            "workflow@1",
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types={("hello-decision", 1): decision_type},
        )
    assert not any("INSERT INTO ops.run " in sql for sql, _ in cursor.calls)


def test_event_run_scope_does_not_invent_mapping_attributes(
    clock: ManualClock, decision_type: dict[str, Any], monkeypatch: Any
) -> None:
    monkeypatch.setattr(runs.events, "record", Mock())
    decision_type["approverMapping"]["attributes"] = ["clearance"]
    cursor = Cursor([("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)), None])
    keys = LocalRunTokenKeys.generate("test", "key")
    _, token = runs.open_run(
        cursor,
        AuditWriter(clock),
        clock,
        keys,
        new_id(IdPrefix.CASE),
        decision_type,
        "workflow@1",
        None,
        {},
        {"type": "workload", "ref": "decision-service"},
        decision_types={("hello-decision", 1): decision_type},
    )
    assert verify(token, keys, now=clock.now()).access_scope == AccessScope(
        frozenset(), DataClass.DC2, frozenset({"restricted"})
    )
    insert = next(params for sql, params in cursor.calls if "INSERT INTO ops.run " in sql)
    assert runs._decode_scope(insert[6]) == verify(token, keys, now=clock.now()).access_scope


@pytest.mark.parametrize("trigger", [None, ("DC2", '["r-1"]')])
def test_run_records_only_the_case_trigger_label(
    clock: ManualClock,
    decision_type: dict[str, Any],
    monkeypatch: Any,
    trigger: tuple[str, str] | None,
) -> None:
    monkeypatch.setattr(runs.events, "record", Mock())
    case_id = new_id(IdPrefix.CASE)
    cursor = Cursor(
        [("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)), None],
        trigger=trigger,
    )
    run_id, _ = runs.open_run(
        cursor,
        AuditWriter(clock),
        clock,
        LocalRunTokenKeys.generate("test", "key"),
        case_id,
        decision_type,
        "workflow@1",
        None,
        {},
        {"type": "workload", "ref": "decision-service"},
        decision_types={("hello-decision", 1): decision_type},
    )
    trigger_reads = [
        (sql, params) for sql, params in cursor.calls if "FROM ops.case_trigger" in sql
    ]
    assert len(trigger_reads) == 1
    assert trigger_reads[0][1] == (case_id,)
    labels = [
        (sql, params) for sql, params in cursor.calls if "INSERT INTO ops.run_input_label" in sql
    ]
    if trigger is None:
        assert labels == []
    else:
        assert len(labels) == 1
        assert labels[0][1] == (run_id, *trigger)
        assert cursor.calls.index(labels[0]) > next(
            index for index, (sql, _) in enumerate(cursor.calls) if "INSERT INTO ops.run " in sql
        )


def test_run_uses_current_release_switches_not_old_release(
    clock: ManualClock, decision_type: dict[str, Any]
) -> None:
    current = deepcopy(decision_type)
    current["version"] = 2
    current["switches"]["suspended"] = True
    cursor = Cursor([("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)), None])
    with pytest.raises(ContentFreeError, match="refused:suspended"):
        runs.open_run(
            cursor,
            AuditWriter(clock),
            clock,
            LocalRunTokenKeys.generate("test", "key"),
            new_id(IdPrefix.CASE),
            decision_type,
            "workflow@1",
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types={("hello-decision", 1): decision_type, ("hello-decision", 2): current},
        )
    assert not any("INSERT INTO ops.run " in sql for sql, _ in cursor.calls)


def test_run_uses_released_scope_and_recorded_switch_override(
    clock: ManualClock, decision_type: dict[str, Any], monkeypatch: Any
) -> None:
    monkeypatch.setattr(runs.events, "record", Mock())
    forged = deepcopy(decision_type)
    forged["approverMapping"]["clearance"] = "DC4"
    forged["approverMapping"]["restrictions"] = ["forged"]
    current = deepcopy(decision_type)
    current["version"] = 2
    current["approverMapping"]["clearance"] = "DC3"
    current["approverMapping"]["restrictions"] = ["current"]
    current["switches"]["suspended"] = True
    cursor = Cursor(
        [("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)), (1, 1, 1, 0)]
    )
    keys = LocalRunTokenKeys.generate("test", "key")
    _, token = runs.open_run(
        cursor,
        AuditWriter(clock),
        clock,
        keys,
        new_id(IdPrefix.CASE),
        forged,
        "workflow@1",
        None,
        {},
        {"type": "workload", "ref": "decision-service"},
        decision_types={("hello-decision", 1): decision_type, ("hello-decision", 2): current},
    )
    claims = verify(token, keys, now=clock.now())
    assert claims.decision_type == "hello-decision@1"
    assert claims.access_scope == AccessScope(
        frozenset({"unit-a"}), DataClass.DC2, frozenset({"restricted"})
    )


def test_unreleased_run_configuration_is_refused(
    clock: ManualClock, decision_type: dict[str, Any]
) -> None:
    cursor = Cursor([])
    with pytest.raises(ContentFreeError, match="validation"):
        runs.open_run(
            cursor,
            AuditWriter(clock),
            clock,
            LocalRunTokenKeys.generate("test", "key"),
            new_id(IdPrefix.CASE),
            decision_type,
            "workflow@1",
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types={},
        )
    assert not cursor.calls


def test_renewal_refuses_a_finished_run(clock: ManualClock) -> None:
    case_id = new_id(IdPrefix.CASE)
    cursor = Cursor(
        [
            (case_id,),
            ("Open", "hello-decision@1", "unit-a", new_id(IdPrefix.CORRELATION)),
            (case_id, "hello-decision@1", "workflow@1", None, "{}", 1),
        ]
    )
    with pytest.raises(ContentFreeError, match="state-conflict"):
        runs.renew_token(
            cursor, clock, LocalRunTokenKeys.generate("test", "key"), new_id(IdPrefix.RUN)
        )
