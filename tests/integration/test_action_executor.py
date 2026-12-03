"""Exercise the action protocol against SQL Server and the sample counterparty."""

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from action_executor.executor import ActionExecutor
from action_executor.sample_adapter import SqlSampleActionAdapter
from critical_path.actions import (
    ActionRecord,
    DecisionActionCancellations,
    State,
    cancel_for_run,
    request_action,
)
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, proposals, runs, supersession, switches
from critical_path.security.run_tokens import LocalRunTokenKeys
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from tests.integration.decision_test_support import agent_specifications, record_run_label

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = ROOT / "contracts"
ACTOR = {"type": "workload", "ref": "decision-service"}


@pytest.fixture(autouse=True)
def restore_r3_switch(request: pytest.FixtureRequest) -> None:
    """Keep the persistent R3 switch isolated between acceptance cases."""
    connections = request.getfixturevalue("sql_connections")
    connection = connections()
    existing = (
        connection.cursor()
        .execute(
            "SELECT agent_step, r3, intake, suspended, updated_at "
            "FROM ops.[switch] WHERE decision_type_id = N'hello-decision'"
        )
        .fetchone()
    )
    connection.cursor().execute(
        "DELETE FROM ops.[switch] WHERE decision_type_id = N'hello-decision'"
    )
    connection.commit()

    def restore() -> None:
        connection = connections()
        try:
            connection.cursor().execute(
                "DELETE FROM ops.[switch] WHERE decision_type_id = N'hello-decision'"
            )
            if existing is not None:
                connection.cursor().execute(
                    "INSERT INTO ops.[switch] "
                    "(agent_step, r3, intake, suspended, updated_at, decision_type_id) "
                    "VALUES (?, ?, ?, ?, ?, N'hello-decision')",
                    *existing,
                )
            connection.commit()
        finally:
            connection.close()

    request.addfinalizer(restore)


def _new_request(
    workflow_connections: Callable[[], mssql_python.Connection],
    decision_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    clock: ManualClock | None = None,
    case_id: str | None = None,
    option_id: str | None = None,
    parameters: dict[str, object] | None = None,
    expires_at: datetime | None = None,
) -> tuple[str, str, ActionRecord, ManualClock]:
    clock = clock or ManualClock(datetime.now(UTC))
    decision_type = decision_types[("hello-decision", 1)]
    if case_id is None:
        connection = workflow_connections()
        case_id = cases.open_case(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-7",
            new_id("cor"),
            [("opener-1", "opener")],
            {"type": "workload", "ref": "workflow-host"},
        )
        connection.commit()
    run_connection = decision_connections()
    run_id, _ = runs.open_run(
        run_connection.cursor(),
        AuditWriter(clock),
        clock,
        LocalRunTokenKeys.generate("test", "test-key"),
        case_id,
        decision_type,
        "hello-request@1",
        "hello-explorer@1",
        {},
        ACTOR,
        decision_types=decision_types,
    )
    run_connection.commit()
    action_connection = workflow_connections()
    action = request_action(
        action_connection.cursor(),
        AuditWriter(clock),
        run_id=run_id,
        option_id=option_id or f"option-{uuid4().hex}",
        action_type="sample-hold",
        parameters=parameters or {"quantity": 1},
        expires_at=expires_at or clock.now() + timedelta(minutes=30),
        clock=clock,
        correlation_id=new_id("cor"),
    )
    action_connection.commit()
    return case_id, run_id, action, clock


def _executor(
    connection_factory: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    clock: ManualClock,
) -> tuple[ActionExecutor, SqlSampleActionAdapter]:
    adapter = SqlSampleActionAdapter(connection_factory, clock)
    return ActionExecutor(connection_factory, adapter, decision_types, clock=clock), adapter


def _state(connection_factory: Callable[[], mssql_python.Connection], action_id: str) -> str:
    connection = connection_factory()
    try:
        row = (
            connection.cursor()
            .execute("SELECT state FROM ops.action WHERE action_id = ?", action_id)
            .fetchone()
        )
        assert row is not None
        return str(row[0])
    finally:
        connection.close()


def _transitions(
    connection_factory: Callable[[], mssql_python.Connection], action_id: str
) -> list[tuple[str, str]]:
    connection = connection_factory()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT state, outcome FROM ops.action_transition "
                "WHERE action_id = ? ORDER BY transition_sequence",
                action_id,
            )
            .fetchall()
        )
        return [(str(row[0]), str(row[1])) for row in rows]
    finally:
        connection.close()


def _set_sample_switch(
    connection_factory: Callable[[], mssql_python.Connection], column: str
) -> None:
    statements = {
        "lose_next_request": "UPDATE sample_action.test_switch "
        "SET lose_next_request = 1 WHERE switch_id = 1",
        "drop_next_request_response": "UPDATE sample_action.test_switch "
        "SET drop_next_request_response = 1 WHERE switch_id = 1",
        "drop_next_cancellation_response": "UPDATE sample_action.test_switch "
        "SET drop_next_cancellation_response = 1 WHERE switch_id = 1",
    }
    statement = statements.get(column)
    if statement is None:
        raise ValueError("Invalid sample switch")
    connection = connection_factory()
    try:
        connection.cursor().execute(statement)
        connection.commit()
    finally:
        connection.close()


def _cancel_case(
    connection_factory: Callable[[], mssql_python.Connection],
    clock: ManualClock,
    case_id: str,
) -> None:
    connection = connection_factory()
    try:
        DecisionActionCancellations(AuditWriter(clock)).cancel_case(
            connection.cursor(), case_id, reason="test-cancel"
        )
        connection.commit()
    finally:
        connection.close()


def _submit_first_proposal(
    connection_factory: Callable[[], mssql_python.Connection],
    tool_gateway_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_id: str,
    clock: ManualClock,
) -> dict[str, Any]:
    record_run_label(tool_gateway_connections, run_id)
    proposal = json.loads(
        (CONTRACTS / "decision" / "examples" / "proposal-version.json").read_text()
    )
    connection = connection_factory()
    try:
        cursor = connection.cursor()
        run = cursor.execute(
            "SELECT r.case_id, c.organisational_unit, c.decision_type "
            "FROM ops.run r JOIN ops.[case] c ON c.case_id = r.case_id WHERE r.run_id = ?",
            run_id,
        ).fetchone()
        if run is None:
            raise AssertionError("Expected the proposal run to exist")
        for citation in proposal["citations"]:
            if evidence.get(cursor, citation["hash"]) is None:
                citation["hash"] = evidence.put(
                    cursor,
                    content={"source": citation["source"]},
                    kind="cited-excerpt",
                    data_class="DC1",
                    access_attributes={"unit": str(run[1]), "restrictions": []},
                    case_id=str(run[0]),
                    decision_type=str(run[2]).split("@", 1)[0],
                    retention_rule="integration-retention",
                    retain_until=datetime.now(UTC) + timedelta(days=3650),
                )
        return proposals.submit(
            connection,
            run_id=run_id,
            submission=proposal,
            decision_types=decision_types,
            agents=agent_specifications(),
            contracts_dir=CONTRACTS,
            writer=AuditWriter(clock),
            clock=clock,
            cancellations=DecisionActionCancellations(AuditWriter(clock)),
        )
    finally:
        connection.close()


def _assert_action_chain(
    verifier: mssql_python.Connection, action_id: str, case_id: str, run_id: str
) -> list[str]:
    rows = (
        verifier.cursor()
        .execute(
            """SELECT event_type, chain_id, case_id, run_id, decision_id, action_id
           FROM log.audit_record WHERE action_id = ? ORDER BY record_sequence""",
            action_id,
        )
        .fetchall()
    )
    assert rows
    assert all(
        str(row[1]) == action_id
        and str(row[2]) == case_id
        and str(row[3]) == run_id
        and row[4] is None
        and str(row[5]) == action_id
        for row in rows
    )
    return [str(row[0]) for row in rows]


def test_status_query_after_lost_response(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    verifier_sql_connection: mssql_python.Connection,
) -> None:
    """A lost dispatch response resolves to Accepted through status by key."""
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    _set_sample_switch(action_executor_sql_connections, "drop_next_request_response")
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.OUTCOME_UNKNOWN
    clock.advance(timedelta(seconds=2))
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.ACCEPTED
    assert adapter.action_count(action.idempotency_key) == 1
    event_types = _assert_action_chain(verifier_sql_connection, action.action_id, case_id, run_id)
    assert "action.unknown" in event_types
    assert "action.status-queried" in event_types
    assert "action.accepted" in event_types


def test_resend_after_not_found_creates_one_action(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    verifier_sql_connection: mssql_python.Connection,
) -> None:
    """A not-found query permits a resend under the original key only."""
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    _set_sample_switch(action_executor_sql_connections, "lose_next_request")
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.OUTCOME_UNKNOWN
    clock.advance(timedelta(seconds=2))
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.REQUESTED
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.ACCEPTED
    assert adapter.action_count(action.idempotency_key) == 1
    event_types = _assert_action_chain(verifier_sql_connection, action.action_id, case_id, run_id)
    assert event_types.count("action.requested") == 2
    assert "action.status-queried" in event_types


def test_cancellation_of_unknown_outcome_never_resends(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    verifier_sql_connection: mssql_python.Connection,
) -> None:
    """A decision-service cancellation resolves unknown and prevents another request."""
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    _set_sample_switch(action_executor_sql_connections, "drop_next_request_response")
    executor.process_pending()
    _cancel_case(decision_service_sql_connections, clock, case_id)
    executor.process_pending()
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLED
    assert adapter.action_count(action.idempotency_key) == 1
    event_types = _assert_action_chain(verifier_sql_connection, action.action_id, case_id, run_id)
    assert "action.cancel-requested" in event_types
    assert "action.cancelled" in event_types


def test_lost_cancellation_response_is_resolved_by_status(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    verifier_sql_connection: mssql_python.Connection,
) -> None:
    """A cancellation remains pending until status confirms the counterparty state."""
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    executor, _ = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    _cancel_case(decision_service_sql_connections, clock, case_id)
    _set_sample_switch(action_executor_sql_connections, "drop_next_cancellation_response")
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLATION_PENDING
    clock.advance(timedelta(seconds=10))
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLED
    _assert_action_chain(verifier_sql_connection, action.action_id, case_id, run_id)


def test_r3_off_prevents_dispatch_before_and_after_switch(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """R3 shutdown cancels existing requests and blocks later requests at claim."""
    case_id, _, pending, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    decision_type = decision_types[("hello-decision", 1)]
    connection = decision_service_sql_connections()
    try:
        switches.set(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            decision_type,
            switches.Switches(True, False, True, False),
            DecisionActionCancellations(AuditWriter(clock)),
            ACTOR,
            new_id("cor"),
        )
        connection.commit()
    finally:
        connection.close()
    _, _, after_switch, _ = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        case_id=case_id,
        clock=clock,
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    assert _state(action_executor_sql_connections, pending.action_id) == State.CANCELLED
    assert _state(action_executor_sql_connections, after_switch.action_id) == State.CANCELLED
    assert adapter.action_count(pending.idempotency_key) == 0
    assert adapter.action_count(after_switch.idempotency_key) == 0


def test_first_run_actions_are_cancelled_when_decision_ends(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Find a decision's first-run action through its submitted proposal version."""
    _, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    proposal = _submit_first_proposal(
        decision_service_sql_connections,
        tool_gateway_sql_connections,
        decision_types,
        run_id,
        clock,
    )
    connection = decision_service_sql_connections()
    try:
        DecisionActionCancellations(AuditWriter(clock)).cancel_decision(
            connection.cursor(), proposal["decisionId"], reason="test-cancel"
        )
        connection.commit()
    finally:
        connection.close()
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLED
    assert adapter.action_count(action.idempotency_key) == 0


def test_first_run_actions_are_cancelled_when_version_is_superseded(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Find a first-run action through the proposal version being superseded."""
    _, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    proposal = _submit_first_proposal(
        decision_service_sql_connections,
        tool_gateway_sql_connections,
        decision_types,
        run_id,
        clock,
    )
    connection = decision_service_sql_connections()
    try:
        supersession.supersede(
            connection,
            decision_id=proposal["decisionId"],
            reason="supersession",
            writer=AuditWriter(clock),
            clock=clock,
            cancellations=DecisionActionCancellations(AuditWriter(clock)),
        )
    finally:
        connection.close()
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLED
    assert adapter.action_count(action.idempotency_key) == 0


def test_except_option_keeps_first_run_action(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Keep the approved option's action while cancelling other first-run actions."""
    proposal = json.loads(
        (CONTRACTS / "decision" / "examples" / "proposal-version.json").read_text()
    )
    option_id = proposal["options"][0]["optionId"]
    _, run_id, retained, clock = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        option_id=option_id,
    )
    other_connection = workflow_host_sql_connections()
    other = request_action(
        other_connection.cursor(),
        AuditWriter(clock),
        run_id=run_id,
        option_id="other-option",
        action_type="sample-hold",
        parameters={"quantity": 1},
        expires_at=clock.now() + timedelta(minutes=30),
        clock=clock,
        correlation_id=new_id("cor"),
    )
    other_connection.commit()
    other_connection.close()
    submitted = _submit_first_proposal(
        decision_service_sql_connections,
        tool_gateway_sql_connections,
        decision_types,
        run_id,
        clock,
    )
    cancellation_connection = decision_service_sql_connections()
    try:
        DecisionActionCancellations(AuditWriter(clock)).cancel_decision(
            cancellation_connection.cursor(),
            submitted["decisionId"],
            reason="test-cancel",
            except_option=option_id,
        )
        cancellation_connection.commit()
    finally:
        cancellation_connection.close()
    check = decision_service_sql_connections()
    try:
        rows = (
            check.cursor()
            .execute(
                "SELECT action_id FROM ops.action_cancellation WHERE action_id IN (?, ?)",
                retained.action_id,
                other.action_id,
            )
            .fetchall()
        )
        assert [str(row[0]) for row in rows] == [other.action_id]
    finally:
        check.close()


def test_workflow_action_uses_run_case_and_unknown_runs_are_refused(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    verifier_sql_connection: mssql_python.Connection,
) -> None:
    """Derive case lineage from the run and reject unknown run references."""
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    run_connection = workflow_host_sql_connections()
    try:
        assert (
            cancel_for_run(
                run_connection.cursor(),
                AuditWriter(clock),
                run_id=run_id,
                reason="run-ended",
            )
            == 1
        )
        with pytest.raises(ContentFreeError, match="not-found"):
            request_action(
                run_connection.cursor(),
                AuditWriter(clock),
                run_id="run-00000000000000000000000000",
                option_id="unknown-run-option",
                action_type="sample-hold",
                parameters={"quantity": 1},
                expires_at=clock.now() + timedelta(minutes=30),
                clock=clock,
                correlation_id=new_id("cor"),
            )
        with pytest.raises(ContentFreeError, match="not-found"):
            cancel_for_run(
                run_connection.cursor(),
                AuditWriter(clock),
                run_id="run-00000000000000000000000000",
                reason="run-ended",
            )
        run_connection.commit()
    finally:
        run_connection.close()
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    assert _state(action_executor_sql_connections, action.action_id) == State.CANCELLED
    assert adapter.action_count(action.idempotency_key) == 0
    assert _assert_action_chain(verifier_sql_connection, action.action_id, case_id, run_id)


def test_shared_case_limit_serialises_concurrent_claims(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Concurrent actions contend on the shared number counter for one case."""
    case_id, _, first, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    _, _, second, _ = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        case_id=case_id,
        clock=clock,
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(executor.process_pending) for _ in range(2)]
        for future in futures:
            future.result()
    states = {
        _state(action_executor_sql_connections, first.action_id),
        _state(action_executor_sql_connections, second.action_id),
    }
    assert states == {State.ACCEPTED, State.REFUSED}
    refused = next(
        action_id
        for action_id in (first.action_id, second.action_id)
        if _state(action_executor_sql_connections, action_id) == State.REFUSED
    )
    assert _transitions(action_executor_sql_connections, refused)[-1][1] == "limit-exceeded"
    assert (
        adapter.action_count(first.idempotency_key) + adapter.action_count(second.idempotency_key)
        == 1
    )


def test_quantity_and_duration_limits_are_checked_at_dispatch(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Quantity and fixed request duration are both enforced before dispatch."""
    for params, duration in (({"quantity": 2}, 60), ({"quantity": 1}, 4000)):
        _, _, action, clock = _new_request(
            workflow_host_sql_connections,
            decision_service_sql_connections,
            decision_types,
            parameters=params,
            expires_at=datetime.now(UTC) + timedelta(seconds=duration),
        )
        executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
        executor.process_pending()
        assert _state(action_executor_sql_connections, action.action_id) == State.REFUSED
        assert _transitions(action_executor_sql_connections, action.action_id)[-1][1] == (
            "limit-exceeded"
        )
        assert adapter.action_count(action.idempotency_key) == 0


def test_expiry_releases_counter_and_status_detects_conversion(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Accepted actions expire or convert through status and release their reservations."""
    clock = ManualClock(datetime.now(UTC))
    case_id, _, expires, _ = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        clock=clock,
        expires_at=clock.now() + timedelta(seconds=5),
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    clock.advance(timedelta(seconds=6))
    executor.process_pending()
    assert _state(action_executor_sql_connections, expires.action_id) == State.EXPIRED
    connection = action_executor_sql_connections()
    try:
        count = (
            connection.cursor()
            .execute(
                "SELECT active_number FROM ops.action_limit_counter "
                "WHERE decision_type = N'hello-decision' AND limit_kind = N'number' "
                "AND limit_scope = N'case' AND scope_key = ?",
                case_id,
            )
            .fetchone()
        )
        assert count is not None and count[0] == 0
    finally:
        connection.close()

    _, _, converted, clock = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        clock=clock,
        expires_at=clock.now() + timedelta(minutes=2),
    )
    executor, adapter = _executor(action_executor_sql_connections, decision_types, clock)
    executor.process_pending()
    assert adapter.convert(converted.idempotency_key)
    clock.advance(timedelta(seconds=31))
    executor.process_pending()
    assert _state(action_executor_sql_connections, converted.action_id) == State.CONVERTED


def test_action_record_schema_and_write_permissions(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Action records follow their contract and writers cannot access adapter state."""
    _, _, action, _ = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    action_schema = json.loads((CONTRACTS / "decision/action.schema.json").read_text())
    common = json.loads((CONTRACTS / "common.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    Draft202012Validator(action_schema, registry=registry).validate(
        action.model_dump(mode="json", by_alias=True, exclude_none=True)
    )
    statements = (
        "UPDATE ops.action SET state = state WHERE 1 = 0",
        "UPDATE sample_action.action SET state = state WHERE 1 = 0",
    )
    for connection_factory in (workflow_host_sql_connections, decision_service_sql_connections):
        for statement in statements:
            connection = connection_factory()
            try:
                with pytest.raises(mssql_python.Error):
                    connection.cursor().execute(statement)
            finally:
                connection.rollback()
                connection.close()
