"""Exercise configured workflow actions against the Tier 0 services."""

import asyncio
import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import mssql_python
import pytest
import yaml
from action_executor.executor import ActionExecutor
from action_executor.sample_adapter import SqlSampleActionAdapter
from agent_framework import WorkflowCheckpoint
from critical_path.actions import cancel_for_run
from critical_path.agents import execution
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import active
from critical_path.agents.execution import execute_run
from critical_path.core.clock import SystemClock, utc_timestamp
from critical_path.decision_log.writer import AuditWriter

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.test_workflow_execution import (
    _commit_without_handoff,
    _execute,
    _registered_case,
)
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
Connections = Callable[[], mssql_python.Connection]
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def action_config(tmp_path: Path) -> Path:
    """Release a versioned action workflow without changing repository configuration."""
    config = tmp_path / "config"
    shutil.copytree(ROOT / "config", config)
    (config / "workflows" / "hello-request-3.yaml").unlink()
    (config / "workflows" / "hello-request-4.yaml").unlink()
    (config / "workflows" / "hello-request-5.yaml").unlink()
    (config / "workflows" / "hello-request-6.yaml").unlink()
    workflow = yaml.safe_load((config / "workflows" / "hello-request-1.yaml").read_text())
    workflow["version"] = 2
    workflow["action"] = {
        "actionType": "sample-hold",
        "parameters": {"effortHours": "effortHours"},
        "validitySeconds": 1800,
    }
    (config / "workflows" / "hello-request-2.yaml").write_text(
        yaml.safe_dump(workflow), encoding="utf-8"
    )
    return config


@pytest.fixture
def action_cases(
    sql_connections: Connections,
    unit_sql_connections: dict[str, Connections],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> Iterator[list[str]]:
    """Restore the shared switch and finalise this test's actions."""
    created: list[str] = []
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        previous = cursor.execute(
            "SELECT agent_step, r3, intake, suspended, updated_at "
            "FROM ops.[switch] WHERE decision_type_id = N'hello-decision'"
        ).fetchone()
        cursor.execute("DELETE FROM ops.[switch] WHERE decision_type_id = N'hello-decision'")
        connection.commit()
    finally:
        connection.close()

    yield created

    clock = SystemClock()
    host = unit_sql_connections["workflow-host"]()
    admin = sql_connections()
    try:
        for case_id in created:
            rows = (
                admin.cursor()
                .execute("SELECT run_id FROM ops.run WHERE case_id = ?", case_id)
                .fetchall()
            )
            admin.rollback()
            for row in rows:
                cancel_for_run(host.cursor(), AuditWriter(clock), run_id=str(row[0]), reason="test")
                host.commit()
            requests = (
                admin.cursor()
                .execute(
                    "SELECT q.action_id FROM ops.action_request q "
                    "JOIN ops.run r ON r.run_id = q.run_id WHERE r.case_id = ?",
                    case_id,
                )
                .fetchall()
            )
            admin.rollback()
            executor = ActionExecutor(
                unit_sql_connections["action-executor"],
                SqlSampleActionAdapter(unit_sql_connections["action-executor"], clock),
                decision_types,
                clock=clock,
            )
            for row in requests:
                work = executor._claim(str(row[0]))
                if work is not None:
                    executor._perform(work)
    finally:
        host.close()
        try:
            admin.rollback()
            cursor = admin.cursor()
            for case_id in created:
                cursor.execute("DELETE FROM ops.workflow_case WHERE case_id = ?", case_id)
            cursor.execute("DELETE FROM ops.[switch] WHERE decision_type_id = N'hello-decision'")
            if previous is not None:
                cursor.execute(
                    "INSERT INTO ops.[switch] "
                    "(agent_step, r3, intake, suspended, updated_at, decision_type_id) "
                    "VALUES (?, ?, ?, ?, ?, N'hello-decision')",
                    *previous,
                )
            admin.commit()
        finally:
            admin.close()


def _case(
    units: dict[str, Connections],
    sql: Connections,
    created: list[str],
    *,
    options: tuple[tuple[str, int], ...] = (("OPT-1", 6), ("OPT-2", 9), ("OPT-3", 12)),
) -> tuple[str, str]:
    object_id = f"workflow-action:{uuid4().hex}"
    seed_hello_record(sql, object_id, options=options)
    case_id = _registered_case(units, object_id)
    created.append(case_id)
    return case_id, object_id


def _requests(sql: Connections, case_id: str) -> list[tuple[Any, ...]]:
    connection = sql()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT q.action_id, q.run_id, q.option_id, q.action_type, q.parameters, "
                "q.idempotency_key, q.requested_at, q.expires_at "
                "FROM ops.action_request q JOIN ops.run r ON r.run_id = q.run_id "
                "WHERE r.case_id = ? ORDER BY q.action_id",
                case_id,
            )
            .fetchall()
        )
        return [tuple(row) for row in rows]
    finally:
        connection.close()


def test_configured_action_requests_first_ranked_option(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    services = workflow_services("workflow-host", action_config)
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases)
    result = _execute(services, case_id, object_id)

    assert result.outcome == "proposal"
    assert result.proposal is not None
    requests = _requests(sql_connections, case_id)
    assert len(requests) == 1
    action_id, run_id, option, action_type, parameters, key, requested, expiry = requests[0]
    assert run_id == result.proposal["runId"]
    assert option == "OPT-1"
    assert action_type == "sample-hold"
    assert json.loads(parameters) == [{"name": "effortHours", "value": 6}]
    assert key
    assert 1795 <= (expiry - requested).total_seconds() <= 1800
    assert [(step.name, step.outcome) for step in result.trace if step.name == "act"] == [
        ("act", "requested")
    ]
    connection = sql_connections()
    try:
        events = (
            connection.cursor()
            .execute("SELECT event_type FROM log.audit_record WHERE action_id = ?", action_id)
            .fetchall()
        )
        assert [row[0] for row in events].count("action.requested") == 1
    finally:
        connection.close()
    clock = SystemClock()
    adapter = SqlSampleActionAdapter(unit_sql_connections["action-executor"], clock)
    executor = ActionExecutor(
        unit_sql_connections["action-executor"], adapter, decision_types, clock=clock
    )
    work = executor._claim(action_id)
    assert work is not None
    executor._perform(work)
    assert adapter.action_count(key) == 1
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT state FROM ops.action WHERE action_id = ?", action_id)
            .fetchone()
        )
        assert row is not None and row[0] == "Accepted"
    finally:
        connection.close()


def test_supersession_requests_action_for_new_run_and_cancels_previous_action(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    sample_committer_sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
) -> None:
    """Keep action requests bound to their proposal runs on supersession (section 15.7)."""
    services = workflow_services("workflow-host", action_config)
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases)
    first = _execute(services, case_id, object_id)
    assert first.outcome == "proposal"
    assert first.proposal is not None
    before = _requests(sql_connections, case_id)
    assert len(before) == 1
    assert before[0][1] == first.proposal["runId"]

    _commit_without_handoff(sample_committer_sql_connections, object_id)
    assert services.registration.report_object_changes({object_id: "2"}) == 1
    open_requests = services.registration.open_requests(case_id)
    assert len(open_requests) == 1
    request_id = open_requests[0]["requestId"]
    second = _execute(services, case_id, object_id, request_id=request_id)
    assert second.outcome == "proposal"
    assert second.proposal is not None
    assert second.proposal["decisionId"] == first.proposal["decisionId"]
    assert second.proposal["runId"] != first.proposal["runId"]
    assert [(step.name, step.outcome) for step in second.trace if step.name == "act"] == [
        ("act", "requested")
    ]

    requests = _requests(sql_connections, case_id)
    assert len(requests) == 2
    by_run = {request[1]: request for request in requests}
    assert set(by_run) == {first.proposal["runId"], second.proposal["runId"]}
    first_action = by_run[first.proposal["runId"]][0]
    second_action = by_run[second.proposal["runId"]][0]
    assert first_action != second_action
    connection = sql_connections()
    try:
        versions = (
            connection.cursor()
            .execute(
                "SELECT p.version, p.run_id, r.run_request_id FROM ops.proposal_version p "
                "JOIN ops.run r ON r.run_id = p.run_id "
                "WHERE p.decision_id = ? ORDER BY p.version",
                first.proposal["decisionId"],
            )
            .fetchall()
        )
        assert [tuple(row) for row in versions] == [
            (1, first.proposal["runId"], None),
            (2, second.proposal["runId"], request_id),
        ]
        cancellations = (
            connection.cursor()
            .execute(
                "SELECT action_id, reason FROM ops.action_cancellation WHERE action_id IN (?, ?)",
                first_action,
                second_action,
            )
            .fetchall()
        )
        assert [tuple(row) for row in cancellations] == [(first_action, "supersession")]
    finally:
        connection.close()


@pytest.mark.parametrize("scenario", ["unconfigured", "r3-off", "limits-warning", "limits-fail"])
def test_action_is_not_requested_without_authorisation_or_passing_limits(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
    scenario: str,
) -> None:
    services = workflow_services(
        "workflow-host", None if scenario == "unconfigured" else action_config
    )
    if scenario == "r3-off":
        connection = sql_connections()
        try:
            connection.cursor().execute(
                "INSERT INTO ops.[switch] "
                "(decision_type_id, agent_step, r3, intake, suspended, updated_at) "
                "VALUES (N'hello-decision', 1, 0, 1, 0, SYSUTCDATETIME())"
            )
            connection.commit()
        finally:
            connection.close()
    options = {
        "limits-warning": (("OPT-1", 9),),
        "limits-fail": (("OPT-1", 12),),
    }.get(scenario, (("OPT-1", 6),))
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases, options=options)

    result = _execute(services, case_id, object_id)

    assert result.outcome in {"proposal", "no-supported-option"}
    assert _requests(sql_connections, case_id) == []
    expected = {
        "r3-off": "r3-off",
        "limits-warning": "limits-not-passed",
        "limits-fail": "no-ranked-option",
    }
    acts = [(step.name, step.outcome) for step in result.trace if step.name == "act"]
    assert acts == ([] if scenario == "unconfigured" else [("act", expected[scenario])])


def test_failed_submission_cancels_the_run_action(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = workflow_services("workflow-host", action_config)
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases)

    original = services.registration._client

    def conflict(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/proposals"):
            return httpx.Response(409, json={"type": "urn:problem:state-conflict"})
        return original.send(request)

    with httpx.Client(transport=httpx.MockTransport(conflict)) as client:
        monkeypatch.setattr(services.registration, "_client", client)
        result = _execute(services, case_id, object_id)
    assert result.outcome == "state-conflict"
    assert [(step.name, step.outcome) for step in result.trace if step.name == "submit"] == [
        ("submit", "state-conflict")
    ]
    requests = _requests(sql_connections, case_id)
    assert len(requests) == 1
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT reason FROM ops.action_cancellation WHERE action_id = ?", requests[0][0]
            )
            .fetchone()
        )
        assert row is not None and row[0] == "state-conflict"
        event = (
            connection.cursor()
            .execute(
                "SELECT actor FROM log.audit_record "
                "WHERE action_id = ? AND event_type = 'action.cancel-requested'",
                requests[0][0],
            )
            .fetchone()
        )
        assert event is not None
        assert json.loads(event[0]) == {"type": "workload", "ref": "workflow-host"}
    finally:
        connection.close()
    clock = SystemClock()
    adapter = SqlSampleActionAdapter(unit_sql_connections["action-executor"], clock)
    executor = ActionExecutor(
        unit_sql_connections["action-executor"], adapter, decision_types, clock=clock
    )
    assert executor._claim(requests[0][0]) is None
    assert adapter.action_count(requests[0][5]) == 0
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT state FROM ops.action WHERE action_id = ?", requests[0][0])
            .fetchone()
        )
        assert row is not None and row[0] == "Cancelled"
    finally:
        connection.close()


def test_repeated_run_reuses_action_and_fixed_expiry(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = workflow_services("workflow-host", action_config)
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases)
    original_submit = services.registration.submit

    def crash(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("Simulated interruption")

    monkeypatch.setattr(services.registration, "submit", crash)
    with pytest.raises(Exception, match="Simulated interruption"):
        _execute(services, case_id, object_id)
    before = _requests(sql_connections, case_id)
    assert len(before) == 1

    monkeypatch.setattr(services.registration, "submit", original_submit)

    def unexpected_replay(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Completed workflow steps must not be replayed")

    monkeypatch.setattr(services.gateway, "invoke", unexpected_replay)
    monkeypatch.setattr(services.gateway, "rank", unexpected_replay)
    definition = active(services.definitions, "org.example.exchange.candidate-event.v1")
    assert definition is not None
    run_id = before[0][1]
    result = execute_run(
        unit="workflow-host",
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=services.gateway,
        definition=definition,
        decision_types=services.decision_types,
        case_id=case_id,
        subjects=[object_id],
        clock=SystemClock(),
        checkpoint_storage_factory=lambda run, workflow: SqlCheckpointStorage(
            services.connection_factory, run_id=run, workflow=workflow
        ),
        _resume_run_id=run_id,
        _resume_token=services.registration.renew_token(run_id),
    )
    assert result.outcome == "proposal"
    assert _requests(sql_connections, case_id) == before


def test_action_replay_after_checkpoint_save_failure_is_idempotent(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    action_cases: list[str],
    action_config: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    services = workflow_services("workflow-host", action_config)
    case_id, object_id = _case(unit_sql_connections, sql_connections, action_cases)
    definition = active(services.definitions, "org.example.exchange.candidate-event.v1")
    assert definition is not None
    requested: list[tuple[str, Any]] = []
    request_action = execution.request_action

    def observe_request(*args: Any, **kwargs: Any) -> Any:
        action = request_action(*args, **kwargs)
        requested.append((action.action_id, action.expires_at))
        return action

    monkeypatch.setattr(execution, "request_action", observe_request)

    class FailActCheckpoint(SqlCheckpointStorage):
        async def save(self, checkpoint: WorkflowCheckpoint) -> str:
            if checkpoint.iteration_count == 4:
                raise RuntimeError("Simulated checkpoint failure")
            return await super().save(checkpoint)

    with pytest.raises(RuntimeError, match="Checkpoint persistence failed"):
        execute_run(
            unit="workflow-host",
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definition=definition,
            decision_types=services.decision_types,
            case_id=case_id,
            subjects=[object_id],
            clock=SystemClock(),
            checkpoint_storage_factory=lambda run, workflow: FailActCheckpoint(
                services.connection_factory, run_id=run, workflow=workflow
            ),
        )
    before = _requests(sql_connections, case_id)
    assert len(before) == 1
    action_id, run_id = before[0][:2]
    assert len(requested) == 1 and requested[0][0] == action_id
    storage = SqlCheckpointStorage(
        services.connection_factory, run_id=run_id, workflow="hello-request@2"
    )
    latest = asyncio.run(storage.latest_for_run())
    assert latest is not None
    assert latest[0].iteration_count == 3

    result = execute_run(
        unit="workflow-host",
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=services.gateway,
        definition=definition,
        decision_types=services.decision_types,
        case_id=case_id,
        subjects=[object_id],
        clock=SystemClock(),
        checkpoint_storage_factory=lambda run, workflow: SqlCheckpointStorage(
            services.connection_factory, run_id=run, workflow=workflow
        ),
        _resume_run_id=run_id,
        _resume_token=services.registration.renew_token(run_id),
    )
    assert result.outcome == "proposal"
    assert len(requested) == 2
    assert requested[0][0] == requested[1][0] == action_id
    assert utc_timestamp(requested[0][1]) == utc_timestamp(requested[1][1])
    assert requested[1][1] == before[0][7]
    assert _requests(sql_connections, case_id) == before
    connection = sql_connections()
    try:
        count = (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record "
                "WHERE action_id = ? AND event_type = 'action.requested'",
                action_id,
            )
            .fetchone()
        )
        assert count is not None and count[0] == 1
    finally:
        connection.close()
