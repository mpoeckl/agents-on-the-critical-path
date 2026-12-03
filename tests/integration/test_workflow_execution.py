"""Exercise registered workflow runs against SQL and both internal services."""

import importlib.util
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import mssql_python
import pytest
from critical_path.actions import DecisionActionCancellations, cancel_for_run
from critical_path.agents import execution
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import WorkflowActionDefinition, active, reference
from critical_path.agents.execution import execute_run, process_run_requests, register_case
from critical_path.agents.workflow import RunResult
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, closures
from critical_path.exchange import inbox
from critical_path.security.user_tokens import UserIdentity

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.mark.parametrize("order", ["closure-commit", "closure-rollback", "action-first"])
def test_action_request_serialises_with_case_closure(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
    order: str,
) -> None:
    """Serialise workflow-host action requests with handled-outside closure, section 5.6."""
    services = workflow_services("workflow-host")
    case_id = _registered_case(unit_sql_connections, f"workflow:{uuid4().hex}")
    base = active(services.definitions, "org.example.exchange.candidate-event.v1")
    assert base is not None
    definition = replace(
        base,
        action=WorkflowActionDefinition(
            action_type="sample-hold",
            parameters={"effort": "effortHours"},
            validity_seconds=1800,
            limits_rule_set="hello-limits@1.2.0",
        ),
    )
    run_id, token = services.registration.open_run(
        case_id=case_id,
        decision_type="hello-decision@1",
        workflow=reference(definition),
        idempotency_key=uuid4().hex,
    )
    clock = SystemClock()

    def cleanup_action() -> None:
        workflow = unit_sql_connections["workflow-host"]()
        try:
            cancel_for_run(
                workflow.cursor(), AuditWriter(clock), run_id=run_id, reason="test-cleanup"
            )
            workflow.commit()
        except BaseException:
            workflow.rollback()
            raise
        finally:
            workflow.close()

    request.addfinalizer(cleanup_action)
    service = unit_sql_connections["decision-service"]()
    service.cursor().execute("SET LOCK_TIMEOUT 5000")
    started = threading.Event()
    release = threading.Event()
    before_action = threading.Event()
    real_request = execution.request_action

    def request_action(*args: Any, **kwargs: Any) -> Any:
        result = real_request(*args, **kwargs)
        if order == "action-first":
            started.set()
            assert release.wait(5)
        return result

    async def run(definition: Any, run_input: Any, ports: Any, **kwargs: Any) -> RunResult:
        if order != "action-first":
            started.set()
            assert before_action.wait(5)
        ports.actions.request("OPT-1", {"effort": 3}, 1800)
        return RunResult("proposal", None, None, [])

    monkeypatch.setattr(execution.runtime, "run", run)
    monkeypatch.setattr(execution, "request_action", request_action)
    monkeypatch.setattr(execution, "record_outcome", lambda *args, **kwargs: None)

    def run_action() -> RunResult:
        return execute_run(
            unit="workflow-host",
            connection_factory=services.connection_factory,
            registration=SimpleNamespace(open_run=lambda **kwargs: (run_id, token)),
            gateway=services.gateway,
            definition=definition,
            decision_types=services.decision_types,
            case_id=case_id,
            subjects=[],
            clock=clock,
        )

    def close_case() -> None:
        closures.close_case_handled_outside_with_cursor(
            service.cursor(),
            AuditWriter(clock),
            case_id,
            identity=UserIdentity("owner", frozenset({"HelloOwner"}), {"unit": "unit-7"}),
            decision_types=services.decision_types,
            clock=clock,
            cancellations=DecisionActionCancellations(AuditWriter(clock)),
            reason="Handled outside",
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        if order == "action-first":
            action = pool.submit(run_action)
            try:
                assert started.wait(5)
                close_started = threading.Event()

                def close_after_action() -> None:
                    close_started.set()
                    close_case()

                with ThreadPoolExecutor(max_workers=1) as closer:
                    closure = closer.submit(close_after_action)
                    assert close_started.wait(5)
                    assert not wait([closure], timeout=0.3).done
                    release.set()
                    assert action.result(timeout=10).outcome == "proposal"
                    closure.result(timeout=10)
                    service.commit()
            finally:
                release.set()
                service.rollback()
        else:
            action = pool.submit(run_action)
            try:
                assert started.wait(5)
                close_case()
                before_action.set()
                assert not wait([action], timeout=0.3).done
            finally:
                before_action.set()
                if order == "closure-commit":
                    service.commit()
                else:
                    service.rollback()
            result = action.result(timeout=10)
            assert result.outcome == ("state-conflict" if order == "closure-commit" else "proposal")

    connection = sql_connections()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT q.action_id, c.reason FROM ops.action_request q "
                "LEFT JOIN ops.action_cancellation c ON c.action_id = q.action_id "
                "WHERE q.run_id = ?",
                run_id,
            )
            .fetchall()
        )
        if order == "closure-commit":
            assert not rows
        elif order == "action-first":
            assert len(rows) == 1 and rows[0][1] == "handled-outside"
        else:
            assert len(rows) == 1 and rows[0][1] is None
    finally:
        connection.close()


def _registered_case(
    units: Connections,
    object_id: str,
    *,
    register: bool = True,
) -> str:
    clock = SystemClock()
    source = f"urn:test:workflow:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"messageId": message_id}
    boundary = units["boundary-gateway"]()
    try:
        inbox.receive(
            boundary.cursor(),
            source=source,
            message_id=message_id,
            message_hash=content_hash(message),
            message_type="example.received",
            data_class="DC2",
            restrictions=(),
            session_id=None,
            message=message,
            now=clock.now(),
        )
        boundary.commit()
    finally:
        boundary.close()

    connection = units["workflow-host"]()
    try:
        entry = inbox.claim(
            connection, holder="workflow-execution-test", source=source, now=clock.now()
        )
        assert entry is not None
        cursor = connection.cursor()
        case_id = cases.open_case(
            cursor,
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-7",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        cases.record_trigger(cursor, case_id, source=source, message_id=message_id)
        if register:
            register_case(
                cursor,
                case_id=case_id,
                workflow="hello-request",
                subjects=[object_id],
                now=clock.now(),
            )
        inbox.complete(cursor, entry, status="applied", now=clock.now())
        connection.commit()
        return case_id
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _execute(
    services: WorkflowServices,
    case_id: str,
    object_id: str,
    *,
    request_id: str | None = None,
    gateway: Any | None = None,
    checkpoints: bool = True,
) -> Any:
    definition = active(services.definitions, "org.example.exchange.candidate-event.v1")
    assert definition is not None
    return execute_run(
        unit="workflow-host",
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=gateway or services.gateway,
        definition=definition,
        decision_types=services.decision_types,
        case_id=case_id,
        subjects=[object_id],
        clock=SystemClock(),
        request_id=request_id,
        checkpoint_storage_factory=(
            lambda run_id, workflow: (
                SqlCheckpointStorage(services.connection_factory, run_id=run_id, workflow=workflow)
                if checkpoints
                else None
            )
        ),
    )


def _commit_without_handoff(
    connection_factory: Callable[[], mssql_python.Connection], object_id: str
) -> None:
    script = ROOT / "samples" / "hello-world" / "commit_sample_change.py"
    spec = importlib.util.spec_from_file_location("workflow_test_committer", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    connection = connection_factory()
    try:
        module.commit_sample_change(connection, changes={object_id: {"plannedEffort": 8}})
    finally:
        connection.close()


def test_workflow_run_records_snapshot_trace_and_proposal(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    object_id = f"workflow:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id)

    result = _execute(services, case_id, object_id)

    assert result.outcome == "proposal"
    assert [step.name for step in result.trace] == [
        "context",
        "candidates",
        "rank",
        "explain",
        "validate",
        "submit",
    ]
    proposal = result.proposal
    assert proposal is not None
    decision_id = proposal["decisionId"]
    run_id = proposal["runId"]
    options = {item["optionId"]: item for item in proposal["options"]}
    assert options["OPT-1"]["rank"] == 1
    assert options["OPT-2"]["rank"] == 2
    assert any(item.get("reason") == "near-limit" for item in options["OPT-2"]["ruleResults"])
    assert any(item.get("reason") == "over-limit" for item in options["OPT-3"]["ruleResults"])
    assert proposal["label"] == {"dataClass": "DC2", "restrictions": ["unit-7"]}

    connection = sql_connections()
    try:
        decision = (
            connection.cursor()
            .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
            .fetchone()
        )
        assert tuple(decision) == ("AwaitingDecision",)
        run = (
            connection.cursor()
            .execute("SELECT input_snapshot_hash FROM ops.run_outcome WHERE run_id = ?", run_id)
            .fetchone()
        )
        assert tuple(run) == (result.input_snapshot_hash,)
        evidence_item = evidence.get(connection.cursor(), result.input_snapshot_hash)
        assert evidence_item is not None
        assert evidence_item.kind == "input-snapshot"
        assert evidence_item.access_attributes == {
            "unit": "unit-7",
            "restrictions": ["unit-7"],
        }
        assert evidence_item.content["records"][0]["sourceId"] == object_id
        events = (
            connection.cursor()
            .execute(
                "SELECT event_type FROM log.audit_record WHERE run_id = ? ORDER BY record_sequence",
                run_id,
            )
            .fetchall()
        )
        assert {row[0] for row in events} >= {
            "tool.called",
            "run.completed",
        }
        trace = (
            connection.cursor()
            .execute("SELECT name FROM ops.run_trace_step WHERE run_id = ? ORDER BY step", run_id)
            .fetchall()
        )
        assert [row[0] for row in trace] == [step.name for step in result.trace]
    finally:
        connection.close()


def test_stale_record_submits_no_supported_option(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    object_id = f"workflow-stale:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id, as_of_age_seconds=31 * 86400)
    case_id = _registered_case(unit_sql_connections, object_id)

    result = _execute(services, case_id, object_id)

    assert result.outcome == "no-supported-option"
    assert result.proposal is not None
    connection = sql_connections()
    try:
        state = (
            connection.cursor()
            .execute(
                "SELECT state FROM ops.decision WHERE decision_id = ?",
                result.proposal["decisionId"],
            )
            .fetchone()
        )
        assert tuple(state) == ("Escalated",)
    finally:
        connection.close()


def test_run_requests_pass_executes_supersession_and_first_runs(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    object_id = f"workflow-pass:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id)
    assert (
        process_run_requests(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=SystemClock(),
            case_ids=[case_id],
            checkpoint_storage_factory=lambda run_id, workflow: SqlCheckpointStorage(
                services.connection_factory, run_id=run_id, workflow=workflow
            ),
        )
        == 1
    )

    connection = sql_connections()
    try:
        original = (
            connection.cursor()
            .execute(
                "SELECT r.run_id, p.decision_id FROM ops.run AS r "
                "JOIN ops.proposal_version AS p ON p.run_id = r.run_id WHERE r.case_id = ?",
                case_id,
            )
            .fetchone()
        )
        assert original is not None
    finally:
        connection.close()

    _commit_without_handoff(sample_committer_sql_connections, object_id)
    assert services.registration.report_object_changes({object_id: "2"}) == 1
    request_id = services.registration.open_requests(case_id)[0]["requestId"]
    assert (
        process_run_requests(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=SystemClock(),
            case_ids=[case_id],
            checkpoint_storage_factory=lambda run_id, workflow: SqlCheckpointStorage(
                services.connection_factory, run_id=run_id, workflow=workflow
            ),
        )
        == 1
    )

    connection = sql_connections()
    try:
        repeated_run = (
            connection.cursor()
            .execute(
                "SELECT run_id FROM ops.run WHERE case_id = ? AND run_request_id = ?",
                case_id,
                request_id,
            )
            .fetchone()
        )
        assert repeated_run is not None
        audit_before = [
            tuple(row)
            for row in connection.cursor()
            .execute(
                "SELECT event_type, COUNT(*) FROM log.audit_record "
                "WHERE run_id = ? GROUP BY event_type ORDER BY event_type",
                repeated_run[0],
            )
            .fetchall()
        ]
    finally:
        connection.close()

    repeated = _execute(services, case_id, object_id, request_id=request_id, checkpoints=False)
    connection = sql_connections()
    try:
        versions = [
            tuple(row)
            for row in connection.cursor()
            .execute(
                "SELECT version FROM ops.proposal_version WHERE decision_id = ? ORDER BY version",
                original[1],
            )
            .fetchall()
        ]
        request_runs = (
            connection.cursor()
            .execute(
                "SELECT run_request_id, input_snapshot_hash FROM ops.run WHERE case_id = ? "
                "AND run_request_id = ?",
                case_id,
                request_id,
            )
            .fetchall()
        )
        run_count = (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM ops.run WHERE case_id = ?", case_id)
            .fetchone()
        )
        dependency = (
            connection.cursor()
            .execute(
                "SELECT source_version FROM ops.proposal_dependency WHERE decision_id = ? "
                "AND version = 2 AND kind = 'object' AND reference = ?",
                original[1],
                object_id,
            )
            .fetchone()
        )
        audit_after = [
            tuple(row)
            for row in connection.cursor()
            .execute(
                "SELECT event_type, COUNT(*) FROM log.audit_record "
                "WHERE run_id = ? GROUP BY event_type ORDER BY event_type",
                repeated_run[0],
            )
            .fetchall()
        ]
        assert versions == [(1,), (2,)]
        assert len(request_runs) == 1
        assert tuple(run_count) == (2,)
        assert request_runs[0][0] == request_id
        assert request_runs[0][1]
        assert tuple(dependency) == ("2",)
        assert repeated.outcome == "proposal"
        assert ("tool.called", 2) in audit_before
        assert audit_after == audit_before
    finally:
        connection.close()


def test_unregistered_case_keeps_its_run_request(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    object_id = f"workflow-unregistered:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id, register=False)
    initial = _execute(services, case_id, object_id)
    assert initial.outcome == "proposal"

    _commit_without_handoff(sample_committer_sql_connections, object_id)
    assert services.registration.report_object_changes({object_id: "2"}) == 1
    request = services.registration.open_requests(case_id)
    assert len(request) == 1

    assert (
        process_run_requests(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=SystemClock(),
            case_ids=[case_id],
        )
        == 0
    )
    assert services.registration.open_requests(case_id) == request


def test_unavailable_tool_gateway_stops_without_submitting(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    monkeypatch,
) -> None:
    services = workflow_services("workflow-host")
    object_id = f"workflow-unavailable:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id)

    def unavailable(request):
        raise httpx.ConnectError("unavailable", request=request)

    unreachable = httpx.Client(transport=httpx.MockTransport(unavailable))
    monkeypatch.setattr(services.gateway, "_client", unreachable)
    try:
        result = _execute(services, case_id, object_id)
    finally:
        unreachable.close()

    assert result.outcome == "tools-unavailable"
    assert result.proposal is None
    connection = sql_connections()
    try:
        decisions = (
            connection.cursor()
            .execute("SELECT decision_id FROM ops.decision WHERE case_id = ?", case_id)
            .fetchall()
        )
        outcome = (
            connection.cursor()
            .execute(
                "SELECT outcome FROM ops.run_outcome WHERE run_id = "
                "(SELECT TOP (1) run_id FROM ops.run WHERE case_id = ?)",
                case_id,
            )
            .fetchone()
        )
        assert decisions == []
        assert tuple(outcome) == ("tools-unavailable",)
    finally:
        connection.close()
