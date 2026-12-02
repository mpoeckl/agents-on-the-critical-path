"""Exercise the agent workflow and its fallbacks under sections 4.4 and 15.7."""

import json
import shutil
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
import yaml
from critical_path.agents.execution import AgentRuntimeConfiguration, execute_run, register_case
from critical_path.agents.intake import process_next_entry
from critical_path.core.clock import ManualClock, SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.security.user_tokens import UserIdentity
from decision_service.app import create as create_decision_app
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.test_hello_request import _data, _receive
from tests.integration.workflow_test_support import WorkflowServices
from tests.model_double import Content, Refusal, ScriptedModel, Stopped, ToolCalls, Truncated

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def agent_configuration(tmp_path: Path) -> Path:
    """Release isolated agent workflows and decision types under section 4.4."""
    config = tmp_path / "config"
    shutil.copytree(ROOT / "config", config)
    agent = yaml.safe_load((config / "agents" / "hello-explorer-1.yaml").read_text())
    agent["agent"] = "test-explorer"
    agent["tools"] = ["get_reference_record", "estimate_effort"]
    (config / "agents" / "test-explorer-1.yaml").write_text(yaml.safe_dump(agent))
    decision = yaml.safe_load((config / "decision-types" / "hello-decision.yaml").read_text())
    workflow = yaml.safe_load((config / "workflows" / "hello-request-1.yaml").read_text())
    decision["id"] = "test-no-fallback"
    decision["rulesOnlyFallback"] = False
    (config / "decision-types" / "test-no-fallback.yaml").write_text(yaml.safe_dump(decision))
    for version, type_id in ((2, "hello-decision"), (3, "test-no-fallback")):
        workflow.update(version=version, decisionType=type_id, agent="test-explorer@1")
        (config / "workflows" / f"hello-request-{version}.yaml").write_text(
            yaml.safe_dump(workflow)
        )
    return config


@pytest.fixture
def subject(sql_connections: Callable[[], mssql_python.Connection]) -> Iterator[str]:
    """Remove the test's reference record from the shared sample store."""
    object_id = f"agent-test:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    try:
        yield object_id
    finally:
        connection = sql_connections()
        try:
            connection.cursor().execute(
                "DELETE FROM ops.workflow_case WHERE EXISTS "
                "(SELECT 1 FROM OPENJSON(subjects) WHERE [value] = ?)",
                object_id,
            )
            connection.cursor().execute("DELETE FROM sample.record WHERE object_id = ?", object_id)
            connection.commit()
        finally:
            connection.close()


def _rows(factory: Callable[[], mssql_python.Connection], query: str, *args: Any) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(query, *args).fetchall()
    finally:
        connection.close()


def _run(services: WorkflowServices, subject: str, version: int = 2) -> tuple[str, Any]:
    definition = services.definitions[("hello-request", version)]
    clock = SystemClock()
    connection = services.connection_factory()
    try:
        case_id = cases.open_case(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            f"{definition.decision_type}@1",
            "unit-7",
            new_id(IdPrefix.CORRELATION),
            (),
            {"type": "system", "ref": "workflow-host"},
        )
        register_case(
            connection.cursor(),
            case_id=case_id,
            workflow=definition.workflow,
            subjects=[subject],
            now=clock.now(),
        )
        connection.commit()
    finally:
        connection.close()
    result = execute_run(
        unit="workflow-host",
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=services.gateway,
        definition=definition,
        decision_types=services.decision_types,
        case_id=case_id,
        subjects=[subject],
        clock=clock,
        agent_runtime=AgentRuntimeConfiguration(
            agents=services.agents,
            model_clients=services.model_clients,
            tool_declarations=services.tool_declarations,
        ),
    )
    outcomes = _rows(
        services.connection_factory,
        "SELECT o.outcome FROM ops.run_outcome o JOIN ops.run r ON r.run_id = o.run_id "
        "WHERE r.case_id = ?",
        case_id,
    )
    assert [row[0] for row in outcomes] == [result.outcome]
    return case_id, result


def _success(model: ScriptedModel, subject: str) -> None:
    model.queue(
        ToolCalls([("get_reference_record", {"objectIds": [subject]})]),
        Content("ready"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": "OPT-1", "sources": [subject]},
                        {"optionId": "OPT-2", "sources": [subject]},
                        {"optionId": "OPT-3", "sources": [subject]},
                    ],
                }
            )
        ),
        Content(
            json.dumps(
                {
                    "kind": "explanation",
                    "rationales": [
                        {
                            "optionId": "OPT-1",
                            "text": "OPT-1 is supported.",
                            "citations": [subject],
                        },
                        {
                            "optionId": "OPT-2",
                            "text": "OPT-2 is supported.",
                            "citations": [subject],
                        },
                        {
                            "optionId": "OPT-3",
                            "text": "OPT-3 was considered.",
                            "citations": [subject],
                        },
                    ],
                }
            )
        ),
    )


def _events(factory: Callable[[], mssql_python.Connection], case_id: str) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in _rows(
            factory,
            "SELECT event_type, outcome FROM log.audit_record WHERE case_id = ?",
            case_id,
        )
    ]


def test_agent_success_records_citations_and_interactions(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    model = ScriptedModel()
    services = workflow_services("workflow-host", agent_configuration, model)
    _success(model, subject)
    case_id, result = _run(services, subject)
    assert result.outcome == "proposal"
    assert result.proposal is not None
    assert {item["source"] for item in result.proposal["citations"]} == {subject}
    assert all(item["rationale"]["origin"] == "ai" for item in result.proposal["options"])
    versions = result.proposal["versions"]
    assert versions["agent"] == "test-explorer@1"
    assert versions["prompt"] == "hello-explorer-v1"
    assert versions["model"] == "reasoning:test-model"
    _, rules_result = _run(services, subject, 1)
    assert rules_result.proposal is not None
    assert {
        option["optionId"]: (option["rank"], option["feasible"])
        for option in result.proposal["options"]
    } == {
        option["optionId"]: (option["rank"], option["feasible"])
        for option in rules_result.proposal["options"]
    }
    kinds = _rows(sql_connections, "SELECT kind FROM log.evidence_item WHERE case_id = ?", case_id)
    assert sum(row[0] == "model-interaction" for row in kinds) >= 3
    assert any(row[0] == "cited-excerpt" for row in kinds)
    model_events = _rows(
        sql_connections,
        "SELECT evidence FROM log.audit_record WHERE case_id = ? AND event_type = 'model.called'",
        case_id,
    )
    assert len(model_events) == len(model.requests)
    for row in model_events:
        hashes = json.loads(row[0])
        assert len(hashes) == 1
        assert (
            _rows(
                sql_connections,
                "SELECT kind FROM log.evidence_item WHERE hash = ? AND case_id = ?",
                hashes[0],
                case_id,
            )[0][0]
            == "model-interaction"
        )
    assert not any(event == "run.fallback" for event, _ in _events(sql_connections, case_id))


@pytest.mark.parametrize(
    "answers,code",
    [
        ([Content("ready"), Content("invalid"), Content("invalid")], "output-invalid"),
        ([Refusal()], "model-refused"),
        ([Truncated()], "output-truncated"),
        ([Stopped()], "model-unavailable"),
    ],
)
def test_agent_failure_uses_rules_only(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
    answers: list[Any],
    code: str,
) -> None:
    model = ScriptedModel()
    model.queue(*answers)
    services = workflow_services("workflow-host", agent_configuration, model)
    case_id, result = _run(services, subject)
    assert result.outcome == "proposal"
    assert result.proposal is not None
    assert {item["optionId"] for item in result.proposal["options"]} == {"OPT-1", "OPT-2", "OPT-3"}
    assert all(
        option["rationale"]["origin"] == "calculated" for option in result.proposal["options"]
    )
    events = _events(sql_connections, case_id)
    assert ("run.fallback", code) in events
    assert ("run.completed", "proposal") in events
    assert any(step.outcome == code for step in result.trace)
    if code == "output-invalid":
        assert ("output.invalid", code) in events


def test_stopped_model_without_fallback_escalates(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    model = ScriptedModel()
    model.queue(Stopped())
    services = workflow_services("workflow-host", agent_configuration, model)
    case_id, result = _run(services, subject, 3)
    assert result.outcome == "no-supported-option"
    assert result.proposal is not None and result.proposal["options"] == []
    assert any(event == "case.escalated" for event, _ in _events(sql_connections, case_id))
    assert not any(event == "run.fallback" for event, _ in _events(sql_connections, case_id))
    states = _rows(
        sql_connections,
        "SELECT c.state, d.state FROM ops.[case] c JOIN ops.decision d ON d.case_id = c.case_id "
        "WHERE c.case_id = ?",
        case_id,
    )
    assert states[0][0] == "Escalated"
    assert states[0][1] == "Escalated"


def test_explanation_failure_keeps_nominated_options(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    model = ScriptedModel()
    model.queue(
        Content("ready"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": "OPT-1", "sources": []},
                    ],
                }
            )
        ),
        Content("invalid"),
        Content("invalid"),
    )
    services = workflow_services("workflow-host", agent_configuration, model)
    case_id, result = _run(services, subject)
    assert result.outcome == "proposal"
    assert result.proposal is not None
    assert [option["optionId"] for option in result.proposal["options"]] == ["OPT-1"]
    assert result.proposal["options"][0]["rationale"]["origin"] == "calculated"
    events = _events(sql_connections, case_id)
    assert ("output.invalid", "output-invalid") in events
    assert ("run.fallback", "output-invalid") in events
    assert ("run.completed", "proposal") in events
    assert any(step.name == "explain" and step.outcome == "output-invalid" for step in result.trace)


def test_agent_switch_off_and_on(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
) -> None:
    """Switch the agent through the API and restore its shared state, section 15.7."""
    model = ScriptedModel()
    services = workflow_services("workflow-host", agent_configuration, model)
    type_id = "hello-decision"
    original = _rows(
        sql_connections,
        "SELECT agent_step, r3, intake, suspended, updated_at FROM ops.[switch] "
        "WHERE decision_type_id = ?",
        type_id,
    )

    class Owner:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                str(uuid4()),
                frozenset({"UseCaseOwner"}),
                {"unit": ("unit-7",), "clearance": "DC2"},
                datetime.now(UTC) + timedelta(minutes=5),
            )

    app = create_decision_app()
    app.state.connection_factory = unit_sql_connections["decision-service"]
    app.state.decision_types = services.decision_types
    app.state.user_validator = Owner()
    correlation = new_id(IdPrefix.CORRELATION)
    headers = {"Authorization": "Bearer " + "owner", "X-Correlation-Id": correlation}
    path = f"/api/v1/decision-types/{type_id}/switches"
    defaults = services.decision_types[(type_id, 1)]["switches"]
    body = dict(defaults)
    client = TestClient(app)
    try:
        baseline_headers = {**headers, "X-Correlation-Id": new_id(IdPrefix.CORRELATION)}
        response = client.put(path, headers=baseline_headers, json=body)
        assert response.status_code == 200
        response = client.put(path, headers=headers, json={**body, "agentStep": False})
        assert response.status_code == 200
        case_id, result = _run(services, subject)
        assert result.outcome == "proposal"
        assert model.requests == []
        assert ("run.fallback", "agent-step-off") in _events(sql_connections, case_id)
        response = client.put(path, headers=headers, json={**body, "agentStep": True})
        assert response.status_code == 200
        _success(model, subject)
        _, result = _run(services, subject)
        assert result.outcome == "proposal"
        assert model.requests
        rows = _rows(
            sql_connections,
            "SELECT outcome FROM log.audit_record WHERE event_type = 'config.switched' "
            "AND correlation_id = ?",
            correlation,
        )
        assert {row[0] for row in rows} == {"switched:agent-step-off", "switched:agent-step-on"}
    finally:
        client.close()
        connection = sql_connections()
        try:
            cursor = connection.cursor()
            if original:
                cursor.execute(
                    "UPDATE ops.[switch] SET agent_step = ?, r3 = ?, intake = ?, suspended = ?, "
                    "updated_at = ? WHERE decision_type_id = ?",
                    *original[0],
                    type_id,
                )
            else:
                cursor.execute("DELETE FROM ops.[switch] WHERE decision_type_id = ?", type_id)
            connection.commit()
        finally:
            connection.close()


def test_model_change_is_recorded_only_for_agent_runs(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Record a changed actual model and exclude rules-only runs, section 4.10."""
    first = ScriptedModel(model_name="test-model-first")
    first_services = workflow_services("workflow-host", agent_configuration, first)
    _success(first, subject)
    _, first_result = _run(first_services, subject)
    assert first_result.outcome == "proposal"

    second = ScriptedModel(model_name="test-model-second")
    second_services = workflow_services("workflow-host", agent_configuration, second)
    _success(second, subject)
    changed_case, changed_result = _run(second_services, subject)
    assert changed_result.outcome == "proposal"
    assert any(event == "model.changed" for event, _ in _events(sql_connections, changed_case))
    changed_versions = _rows(
        sql_connections,
        "SELECT versions FROM log.audit_record WHERE case_id = ? AND event_type = 'model.changed'",
        changed_case,
    )
    assert all(
        json.loads(row[0])["model"] == "reasoning:test-model-second" for row in changed_versions
    )

    rules_case, rules_result = _run(second_services, subject, 1)
    assert rules_result.outcome == "proposal"
    assert not any(event == "model.changed" for event, _ in _events(sql_connections, rules_case))


def test_intake_passes_host_agent_configuration(
    workflow_services: Callable[..., WorkflowServices],
    agent_configuration: Path,
    subject: str,
    sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
    request: pytest.FixtureRequest,
) -> None:
    """Run an agent through intake using host-scoped dependencies, section 4.15."""
    model = ScriptedModel()
    services = workflow_services("workflow-host", agent_configuration, model)
    agent_runtime = AgentRuntimeConfiguration(
        agents=services.agents,
        model_clients=services.model_clients,
        tool_declarations=services.tool_declarations,
    )
    _success(model, subject)
    clock = ManualClock(datetime.now(UTC))
    source = f"urn:test:agent:{uuid4().hex}"
    message_id = _receive(
        unit_sql_connections,
        source,
        _data([subject], "2026-01-15T10:00:00Z"),
        clock,
    )

    def remove_entry() -> None:
        connection = sql_connections()
        try:
            connection.cursor().execute(
                "DELETE FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                source,
                message_id,
            )
            connection.commit()
        finally:
            connection.close()

    request.addfinalizer(remove_entry)
    definitions = {
        key: value for key, value in services.definitions.items() if key != ("hello-request", 3)
    }
    assert (
        process_next_entry(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=definitions,
            decision_types=services.decision_types,
            clock=clock,
            holder=f"agent-intake-{uuid4().hex}",
            source=source,
            agent_runtime=agent_runtime,
        )
        == "applied"
    )
    rows = _rows(
        sql_connections,
        "SELECT t.case_id, o.outcome FROM ops.case_trigger t "
        "JOIN ops.run r ON r.case_id = t.case_id "
        "JOIN ops.run_outcome o ON o.run_id = r.run_id "
        "WHERE t.source = ? AND t.message_id = ?",
        source,
        message_id,
    )
    assert len(rows) == 1 and rows[0][1] == "proposal"
    events = _events(sql_connections, str(rows[0][0]))
    assert any(event == "model.called" for event, _ in events)
    assert not any(event == "run.fallback" for event, _ in events)
