"""Exercise agent manifests, budgets and data classes in the tool gateway."""

import json
import shutil
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.security.run_tokens import LocalRunTokenKeys, issue, verify

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]
_AGENT = "test-explorer@1"
_BUDGETS = {"toolCalls": 3, "rounds": 1, "wallClockSeconds": 60, "tokens": 1000}


@pytest.fixture
def agent_configuration(tmp_path: Path) -> Path:
    """Create the issue's bounded agent and workflow without changing repository config."""
    configuration = tmp_path / "config"
    shutil.copytree(ROOT / "config", configuration)
    (configuration / "workflows" / "hello-request-3.yaml").unlink()
    (configuration / "workflows" / "hello-request-4.yaml").unlink()
    (configuration / "workflows" / "hello-request-5.yaml").unlink()
    (configuration / "workflows" / "hello-request-6.yaml").unlink()
    (configuration / "agents" / "test-explorer-1.yaml").write_text(
        """agent: test-explorer
version: 1
purpose: Find candidate options for a hello request.
decisionRight: R1
zone: local
modelRole: reasoning
prompt: hello-explorer-v1
outputSchema: hello-options-v1
tools:
  - get_reference_record
  - estimate_effort
budgets:
  toolCalls: 3
  rounds: 1
  wallClockSeconds: 60
  tokens: 1000
secondRoundTriggers: []
accessScope: decision
evaluationSet: hello-v1
""",
        encoding="utf-8",
    )
    (configuration / "workflows" / "hello-request-2.yaml").write_text(
        """workflow: hello-request
version: 2
appliesTo: new-proposals
decisionType: hello-decision
trigger: org.example.exchange.candidate-event.v1
validation: get_reference_record
contextTools: [get_reference_record]
candidateProvider: list_hello_options
ruleSets: [hello-limits]
rankingObjective: [no_unacknowledged_warning, "lowest:effortHours", option_id]
agent: test-explorer@1
""",
        encoding="utf-8",
    )
    return configuration


@pytest.fixture
def agent_services(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    agent_configuration: Path,
) -> WorkflowServices:
    """Load the temporary agent manifest through the gateway application."""
    return workflow_services("workflow-host", agent_configuration)


def _open_run(
    units: Connections,
    keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    agent: str | None = _AGENT,
    workflow: str = "hello-request@2",
    budgets: dict[str, object] | None = None,
) -> tuple[str, str, str]:
    """Open an unsubmitted run with the trusted agent budgets."""
    clock = SystemClock()
    connection = units["workflow-host"]()
    try:
        case_id = cases.open_case(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            "unit-7",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        connection.commit()
    finally:
        connection.close()
    connection = units["decision-service"]()
    try:
        run_id, token = runs.open_run(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            keys,
            case_id,
            decision_types[("hello-decision", 1)],
            workflow,
            agent,
            budgets if budgets is not None else _BUDGETS,
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        connection.commit()
    finally:
        connection.close()
    return case_id, run_id, token


def _events(connection_factory: Callable[[], mssql_python.Connection], run_id: str) -> list:
    connection = connection_factory()
    try:
        return (
            connection.cursor()
            .execute(
                "SELECT event_type, outcome FROM log.audit_record WHERE run_id = ? "
                "ORDER BY record_sequence",
                run_id,
            )
            .fetchall()
        )
    finally:
        connection.close()


def _invoke(
    services: WorkflowServices,
    tool: str,
    arguments: dict[str, object],
    token: str,
    *,
    origin: str | None = None,
) -> dict[str, Any]:
    """Invoke through the service client using the requested origin."""
    return services.gateway.invoke(tool, arguments, run_token=token, origin=origin)


def test_agent_run_verifies_tokens_and_accepts_a_valid_token(
    agent_services: WorkflowServices,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Verify environment, expiry and run bindings before permitting agent tools."""
    object_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    claims = verify(token, run_token_keys)
    other_keys = LocalRunTokenKeys("other-environment", "test-key", run_token_keys.signing_key()[1])
    invalid_tokens = (
        issue(claims, other_keys),
        issue(claims, run_token_keys, now=datetime.now(UTC) - timedelta(minutes=11)),
        issue(replace(claims, workflow="other-workflow@1"), run_token_keys),
    )
    before_connection = sql_connections()
    try:
        before = len(
            before_connection.cursor()
            .execute("SELECT record_id FROM log.audit_record WHERE event_type = 'tool.refused'")
            .fetchall()
        )
    finally:
        before_connection.close()
    for invalid in invalid_tokens:
        with pytest.raises(ContentFreeError, match="authentication-failed"):
            _invoke(
                agent_services,
                "get_reference_record",
                {"objectIds": [object_id]},
                invalid,
                origin="agent",
            )
    after_connection = sql_connections()
    try:
        after = (
            after_connection.cursor()
            .execute("SELECT record_id FROM log.audit_record WHERE event_type = 'tool.refused'")
            .fetchall()
        )
    finally:
        after_connection.close()
    assert len(after) - before >= 3
    result = _invoke(
        agent_services,
        "get_reference_record",
        {"objectIds": [object_id]},
        token,
        origin="agent",
    )
    assert result["records"][0]["sourceId"] == object_id
    assert any(event[0] == "tool.called" for event in _events(sql_connections, run_id))


def test_agent_budget_survives_token_renewal_and_stops_expired_runs(
    agent_services: WorkflowServices,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Persist call use across renewed tokens and stop once at either budget limit."""
    object_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    for _ in range(3):
        _invoke(
            agent_services,
            "get_reference_record",
            {"objectIds": [object_id]},
            token,
            origin="agent",
        )
    for current_token in (token,):
        with pytest.raises(ContentFreeError, match="budget-exhausted"):
            _invoke(
                agent_services,
                "get_reference_record",
                {"objectIds": [object_id]},
                current_token,
                origin="agent",
            )
    connection = unit_sql_connections["decision-service"]()
    try:
        renewed = runs.renew_token(connection.cursor(), SystemClock(), run_token_keys, run_id)
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ContentFreeError, match="budget-exhausted"):
        _invoke(
            agent_services,
            "get_reference_record",
            {"objectIds": [object_id]},
            renewed,
            origin="agent",
        )
    connection = tool_gateway_sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT tool_calls, exhausted_at FROM ops.run_budget_use WHERE run_id = ?",
                run_id,
            )
            .fetchone()
        )
        assert row is not None and row[0] == 3 and row[1] is not None
    finally:
        connection.close()
    run_events = _events(sql_connections, run_id)
    assert sum(event[0] == "budget.exhausted" for event in run_events) == 1
    assert (
        sum(event[0] == "tool.refused" and event[1] == "budget-exhausted" for event in run_events)
        == 2
    )

    _, expired_run, expired_token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE ops.run SET started_at = DATEADD(second, -61, SYSUTCDATETIME()) "
            "WHERE run_id = ?",
            expired_run,
        )
        connection.commit()
    finally:
        connection.close()
    with pytest.raises(ContentFreeError, match="budget-exhausted"):
        _invoke(
            agent_services,
            "get_reference_record",
            {"objectIds": [object_id]},
            expired_token,
            origin="agent",
        )
    expired_events = _events(sql_connections, expired_run)
    assert sum(event[0] == "budget.exhausted" for event in expired_events) == 1
    assert any(
        event[0] == "tool.refused" and event[1] == "budget-exhausted" for event in expired_events
    )


def test_ended_agent_run_does_not_consume_budget(
    agent_services: WorkflowServices,
    unit_sql_connections: Connections,
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Refuse an ended run before writing any agent budget use."""
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "INSERT INTO ops.run_outcome (run_id, outcome, ended_at) "
            "VALUES (?, ?, TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'))",
            run_id,
            "run.stopped",
        )
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(ContentFreeError, match="refused:run-ended"):
        _invoke(
            agent_services,
            "get_reference_record",
            {"objectIds": ["not-read"]},
            token,
            origin="agent",
        )

    connection = tool_gateway_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM ops.run_budget_use WHERE run_id = ?", run_id)
            .fetchone()[0]
            == 0
        )
    finally:
        connection.close()


def test_agent_manifest_distinguishes_proposed_and_workflow_calls(
    agent_services: WorkflowServices,
    unit_sql_connections: Connections,
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Enforce the agent manifest separately from workflow context tools."""
    _, refused_run, refused_token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    for tool, origin in (("list_hello_options", "agent"), ("estimate_effort", None)):
        with pytest.raises(ContentFreeError, match="forbidden"):
            _invoke(agent_services, tool, {"objectIds": ["x"]}, refused_token, origin=origin)
    connection = tool_gateway_sql_connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT tool_calls FROM ops.run_budget_use WHERE run_id = ?", refused_run)
            .fetchone()
        )
        assert row is not None and row[0] == 2
    finally:
        connection.close()
    refused_events = _events(sql_connections, refused_run)
    assert (
        sum(
            event[0] == "tool.refused" and event[1] == "refused:manifest"
            for event in refused_events
        )
        == 2
    )

    object_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    _, _, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    _invoke(
        agent_services,
        "get_reference_record",
        {"objectIds": [object_id]},
        token,
        origin="agent",
    )
    _invoke(agent_services, "list_hello_options", {"objectIds": [object_id]}, token)

    _, _, rules_only_token = _open_run(
        unit_sql_connections,
        run_token_keys,
        decision_types,
        agent=None,
        workflow="hello-request@1",
        budgets={},
    )
    with pytest.raises(ContentFreeError, match="forbidden"):
        _invoke(
            agent_services,
            "get_reference_record",
            {"objectIds": [object_id]},
            rules_only_token,
            origin="agent",
        )


def test_agent_scope_and_arguments_cannot_be_widened(
    agent_services: WorkflowServices,
    unit_sql_connections: Connections,
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Keep arguments, persisted scope and renewed-token scope bound to the run."""
    object_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id, unit="unit-other")
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    for arguments, expected in (
        ({"objectIds": [object_id]}, "source-refused"),
        ({"objectIds": [object_id], "organisationalUnit": "unit-other"}, "validation"),
    ):
        with pytest.raises(ContentFreeError, match=expected):
            _invoke(
                agent_services,
                "get_reference_record",
                arguments,
                token,
                origin="agent",
            )
    connection = tool_gateway_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT tool_calls FROM ops.run_budget_use WHERE run_id = ?", run_id)
            .fetchone()[0]
            == 2
        )
    finally:
        connection.close()
    original_claims = verify(token, run_token_keys)
    connection = unit_sql_connections["decision-service"]()
    try:
        renewed = runs.renew_token(connection.cursor(), SystemClock(), run_token_keys, run_id)
        connection.commit()
    finally:
        connection.close()
    assert verify(renewed, run_token_keys).access_scope == original_claims.access_scope
    connection = sql_connections()
    try:
        stored_scope = (
            connection.cursor()
            .execute("SELECT access_scope FROM ops.run WHERE run_id = ?", run_id)
            .fetchone()[0]
        )
        assert json.loads(stored_scope) == {
            "unit": ["unit-7"],
            "clearance": "DC1",
            "restrictions": [],
        }
        assert (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM ops.run_input_label WHERE run_id = ?", run_id)
            .fetchone()[0]
            == 0
        )
        assert (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.evidence_item WHERE case_id = "
                "(SELECT case_id FROM ops.run WHERE run_id = ?) AND kind = 'tool-result'",
                run_id,
            )
            .fetchone()[0]
            == 0
        )
    finally:
        connection.close()


def test_agent_data_class_refusal_and_estimate_effort(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    agent_configuration: Path,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Refuse labels outside the role and return scoped catalogue effort records."""
    role_path = agent_configuration / "models" / "local-inner-loop.yaml"
    role_text = role_path.read_text(encoding="utf-8").replace(
        "dataClasses: [DC1, DC2, DC3, DC4]", "dataClasses: [DC1]", 1
    )
    role_path.write_text(role_text, encoding="utf-8")
    services = workflow_services("workflow-host", agent_configuration)
    restricted_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, restricted_id, data_class=2)
    elevated_decision_types = deepcopy(decision_types)
    elevated_decision_types[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    _, run_id, token = _open_run(
        unit_sql_connections,
        run_token_keys,
        elevated_decision_types,
    )
    with pytest.raises(ContentFreeError, match="refused:data-class"):
        _invoke(
            services,
            "get_reference_record",
            {"objectIds": [restricted_id]},
            token,
            origin="agent",
        )
    connection = sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM ops.run_input_label WHERE run_id = ?", run_id)
            .fetchone()[0]
            == 0
        )
        assert (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.evidence_item WHERE kind = 'tool-result' "
                "AND case_id = (SELECT case_id FROM ops.run WHERE run_id = ?)",
                run_id,
            )
            .fetchone()[0]
            == 0
        )
        assert any(
            event[0] == "tool.refused" and event[1] == "refused:data-class"
            for event in _events(sql_connections, run_id)
        )
    finally:
        connection.close()

    role_path.write_text(
        role_text.replace("dataClasses: [DC1]", "dataClasses: [DC1, DC2, DC3, DC4]", 1),
        encoding="utf-8",
    )
    services = workflow_services("workflow-host", agent_configuration)
    object_id = f"agent:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    _, _, valid_token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    result = _invoke(
        services,
        "estimate_effort",
        {"objectIds": [object_id], "optionIds": ["OPT-3", "unknown", "OPT-1"]},
        valid_token,
        origin="agent",
    )
    assert [record["fields"] for record in result["records"]] == [
        {"optionId": "OPT-1", "effortHours": 6},
        {"optionId": "OPT-3", "effortHours": 12},
    ]
