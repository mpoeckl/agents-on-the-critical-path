"""Bind reusable workflow checks to hello-request 1 under section 11.2."""

import asyncio
import importlib.util
import shutil
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
import yaml
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import (
    WorkflowDefinition,
    load_workflow_definitions,
    reference,
)
from critical_path.agents.execution import AgentRuntimeConfiguration, execute_run, register_case
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.runtime import resume, run
from critical_path.agents.workflow import Ports, RunInput
from critical_path.connectors.types import SourceRecord
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.exchange import inbox
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import AccessScope
from tool_gateway.sample_tools import REGISTRY as TOOL_REGISTRY

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.workflow_test_support import WorkflowServices
from tests.model_double import ScriptedModel
from tests.unit.agents.test_workflow import Rules, Snapshots, Submitter, Tools

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]

test_path = ROOT / "templates/workflow/test_workflow.py"
test_spec = importlib.util.spec_from_file_location("workflow_template_tests", test_path)
assert test_spec is not None and test_spec.loader is not None
template_tests = importlib.util.module_from_spec(test_spec)
sys.modules[test_spec.name] = template_tests
test_spec.loader.exec_module(template_tests)

provider_path = ROOT / "templates/workflow/candidate_provider.py"
provider_spec = importlib.util.spec_from_file_location(
    "workflow_template_candidate_provider", provider_path
)
assert provider_spec is not None and provider_spec.loader is not None
template_provider = importlib.util.module_from_spec(provider_spec)
sys.modules[provider_spec.name] = template_provider
provider_spec.loader.exec_module(template_provider)


def _registered_case(units: Connections, object_id: str) -> str:
    clock = SystemClock()
    source = f"urn:test:workflow-template:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {
        "messageId": message_id,
        "data": {"sender": "example-sender", "note": "Example input"},
    }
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
            connection, holder="workflow-template-test", source=source, now=clock.now()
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
    units: Connections,
    object_id: str,
    version: int = 1,
    case_id: str | None = None,
) -> Any:
    definition = services.definitions[("hello-request", version)]
    if case_id is None:
        case_id = _registered_case(units, object_id)
    return execute_run(
        unit="workflow-host",
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=services.gateway,
        definition=definition,
        decision_types=services.decision_types,
        case_id=case_id,
        subjects=[object_id],
        clock=SystemClock(),
        agent_runtime=(
            AgentRuntimeConfiguration(
                agents=services.agents,
                model_clients=services.model_clients,
                tool_declarations=services.tool_declarations,
            )
            if definition.agent is not None
            else None
        ),
        checkpoint_storage_factory=lambda run_id, workflow: SqlCheckpointStorage(
            services.connection_factory, run_id=run_id, workflow=workflow
        ),
    )


@pytest.fixture
def definition(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
) -> WorkflowDefinition:
    return workflow_services("workflow-host").definitions[("hello-request", 1)]


@pytest.fixture
def run_case(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Callable[[], tuple[Any, int]]:
    services = workflow_services("workflow-host")

    def execute() -> tuple[Any, int]:
        object_id = f"workflow-template:{uuid4().hex}"
        seed_hello_record(sql_connections, object_id)
        result = _execute(services, unit_sql_connections, object_id)
        assert result.proposal is not None
        return result, result.proposal["version"]

    return execute


@pytest.fixture
def list_candidates(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    definition: WorkflowDefinition,
) -> Callable[[], tuple[Sequence[dict[str, Any]], Sequence[dict[str, Any]]]]:
    services = workflow_services("workflow-host")
    object_id = f"workflow-template-candidates:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)

    def candidates() -> tuple[Sequence[dict[str, Any]], Sequence[dict[str, Any]]]:
        outputs = []
        for _ in range(2):
            result = _execute(services, unit_sql_connections, object_id)
            assert result.proposal is not None
            outputs.append(
                [
                    {
                        "source": definition.candidate_provider,
                        "sourceId": object_id,
                        "sourceVersion": option["values"][0]["sourceVersion"],
                        "fields": {
                            "optionId": option["optionId"],
                            "effortHours": option["values"][0]["value"],
                        },
                    }
                    for option in result.proposal["options"]
                ]
            )
        return outputs[0], outputs[1]

    return candidates


@pytest.fixture
def resume_with(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    definition: WorkflowDefinition,
) -> Iterator[Callable[[WorkflowDefinition], Any]]:
    services = workflow_services("workflow-host")

    class CrashSubmitter(Submitter):
        def submit(self, proposal: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("Simulated interruption before submission")

    run_records: list[tuple[str, str, str, str]] = []

    def execute(changed: WorkflowDefinition) -> Any:
        object_id = f"workflow-template-resume:{uuid4().hex}"
        seed_hello_record(sql_connections, object_id)
        case_id = _registered_case(unit_sql_connections, object_id)
        run_id, _ = services.registration.open_run(
            case_id=case_id,
            decision_type="hello-decision@1",
            workflow=reference(definition),
            idempotency_key=f"workflow-template-{uuid4().hex}",
        )
        run_input = RunInput(run_id, case_id, [object_id], definition, "hello-decision@1")
        tools, rules, snapshots = Tools(), Rules(), Snapshots()
        ports = Ports(tools, rules, snapshots, CrashSubmitter())
        storage = SqlCheckpointStorage(
            services.connection_factory, run_id=run_id, workflow=reference(definition)
        )
        try:
            with pytest.raises(RuntimeError, match="Simulated interruption"):
                asyncio.run(run(definition, run_input, ports, checkpoint_storage=storage))
            changed_input = RunInput(run_id, case_id, [object_id], changed, "hello-decision@1")
            result = asyncio.run(resume(changed, changed_input, ports, checkpoint_storage=storage))
            host = services.connection_factory()
            try:
                record_outcome(
                    host.cursor(),
                    AuditWriter(SystemClock()),
                    SystemClock(),
                    run_id=run_id,
                    case_id=case_id,
                    decision_id=None,
                    decision_type="hello-decision@1",
                    workflow=reference(changed),
                    outcome=result.outcome,
                    input_snapshot_hash=result.input_snapshot_hash,
                    trace=result.trace,
                )
                host.commit()
            finally:
                host.close()
            return result
        finally:
            run_records.append((run_id, case_id, reference(definition), "source-unavailable"))

    yield execute
    for run_id, case_id, workflow, fallback in run_records:
        host = sql_connections()
        try:
            exists = (
                host.cursor()
                .execute("SELECT COUNT(*) FROM ops.run_outcome WHERE run_id = ?", run_id)
                .fetchone()[0]
            )
            host.rollback()
        finally:
            host.close()
        if not exists:
            host = services.connection_factory()
            try:
                record_outcome(
                    host.cursor(),
                    AuditWriter(SystemClock()),
                    SystemClock(),
                    run_id=run_id,
                    case_id=case_id,
                    decision_id=None,
                    decision_type="hello-decision@1",
                    workflow=workflow,
                    outcome=fallback,
                    input_snapshot_hash=None,
                    trace=[],
                )
                host.commit()
            finally:
                host.close()


class TestHelloWorkflowTemplate(template_tests.TestWorkflowContract):
    """Apply the reusable workflow suite to the released hello workflow."""


@pytest.fixture
def run_agent_step_off(
    tmp_path: Path,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Callable[[], template_tests.AgentStepOffResult]:
    """Run a temporary agent workflow with its shared switch safely restored."""
    config = tmp_path / "agent-config"
    shutil.copytree(ROOT / "config", config)
    (config / "workflows" / "hello-request-3.yaml").unlink()
    (config / "workflows" / "hello-request-4.yaml").unlink()
    (config / "workflows" / "hello-request-5.yaml").unlink()
    (config / "workflows" / "hello-request-6.yaml").unlink()
    agent = yaml.safe_load((config / "agents/hello-explorer-1.yaml").read_text(encoding="utf-8"))
    agent["agent"] = "workflow-template-agent"
    agent["tools"] = ["get_reference_record"]
    (config / "agents/workflow-template-agent-1.yaml").write_text(
        yaml.safe_dump(agent), encoding="utf-8"
    )
    workflow = yaml.safe_load(
        (config / "workflows/hello-request-1.yaml").read_text(encoding="utf-8")
    )
    workflow.update(version=2, agent="workflow-template-agent@1")
    (config / "workflows/hello-request-2.yaml").write_text(
        yaml.safe_dump(workflow), encoding="utf-8"
    )
    model = ScriptedModel()
    services = workflow_services("workflow-host", config, model)

    def execute() -> template_tests.AgentStepOffResult:
        object_id = f"workflow-template-agent-off:{uuid4().hex}"
        candidate_options = (("PROVIDER-A", 6), ("PROVIDER-B", 9))
        seed_hello_record(sql_connections, object_id, options=candidate_options)
        case_id = _registered_case(unit_sql_connections, object_id)
        connection = sql_connections()
        try:
            original = (
                connection.cursor()
                .execute(
                    "SELECT agent_step, r3, intake, suspended, updated_at "
                    "FROM ops.[switch] WHERE decision_type_id = ?",
                    "hello-decision",
                )
                .fetchone()
            )
            if original is None:
                defaults = services.decision_types[("hello-decision", 1)]["switches"]
                connection.cursor().execute(
                    "INSERT INTO ops.[switch] "
                    "(agent_step, r3, intake, suspended, updated_at, decision_type_id) "
                    "VALUES (0, ?, ?, ?, SYSUTCDATETIME(), ?)",
                    defaults["r3"],
                    defaults["intake"],
                    defaults["suspended"],
                    "hello-decision",
                )
            else:
                connection.cursor().execute(
                    "UPDATE ops.[switch] SET agent_step = 0 WHERE decision_type_id = ?",
                    "hello-decision",
                )
            connection.commit()
        finally:
            connection.close()

        try:
            result = _execute(services, unit_sql_connections, object_id, version=2, case_id=case_id)
            connection = sql_connections()
            try:
                events = [
                    (str(row[0]), str(row[1]))
                    for row in connection.cursor()
                    .execute(
                        "SELECT event_type, outcome FROM log.audit_record "
                        "WHERE case_id = ? AND event_type = 'run.fallback'",
                        case_id,
                    )
                    .fetchall()
                ]
            finally:
                connection.close()
            return result, model.requests, events, [option_id for option_id, _ in candidate_options]
        finally:
            connection = sql_connections()
            try:
                cursor = connection.cursor()
                if original is None:
                    cursor.execute(
                        "DELETE FROM ops.[switch] WHERE decision_type_id = ?",
                        "hello-decision",
                    )
                else:
                    cursor.execute(
                        "UPDATE ops.[switch] SET agent_step = ?, r3 = ?, intake = ?, "
                        "suspended = ?, updated_at = ? WHERE decision_type_id = ?",
                        *original,
                        "hello-decision",
                    )
                connection.commit()
                restored = cursor.execute(
                    "SELECT agent_step, r3, intake, suspended, updated_at "
                    "FROM ops.[switch] WHERE decision_type_id = ?",
                    "hello-decision",
                ).fetchone()
                assert (
                    (restored is None) if original is None else tuple(restored) == tuple(original)
                )
            finally:
                connection.close()

    return execute


def test_workflow_template_loads_with_released_configuration(
    tmp_path: Path,
) -> None:
    config = yaml.safe_load((ROOT / "templates/workflow/workflow.yaml").read_text(encoding="utf-8"))
    template = tmp_path / f"{config['workflow']}-{config['version']}.yaml"
    template.write_text(yaml.safe_dump(config), encoding="utf-8")
    from critical_path.decisions.config import load_decision_types
    from critical_path.rules.releases import load_rule_sets

    loaded = load_workflow_definitions(
        tmp_path,
        decision_types=load_decision_types(ROOT / "config/decision-types", ROOT / "contracts"),
        rule_sets=load_rule_sets(ROOT / "config/rule-sets"),
        tools=TOOL_REGISTRY,
    )
    assert (
        loaded[(config["workflow"], config["version"])].candidate_provider == "list_hello_options"
    )


def test_candidate_provider_template_returns_provenance_in_stable_order() -> None:
    record = SourceRecord(
        source_system="example-catalogue",
        source_id="record-1",
        source_version="7",
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        fields={
            "candidateOptions": [
                {"optionId": "OPTION-B", "exampleMeasure": 2},
                {"optionId": "OPTION-A", "exampleMeasure": 1},
            ]
        },
        label=Label(DataClass.DC1, frozenset()),
        organisational_unit="unit-7",
    )

    class Connector:
        def read(self, query: object, scope: object) -> list[SourceRecord]:
            return [record]

    scope = AccessScope(frozenset({"unit-7"}), DataClass.DC1, frozenset())
    result = template_provider.REGISTRY["list_candidates"].execute(
        {"objectIds": ["record-1"]}, scope, Connector()
    )
    assert [item["fields"]["optionId"] for item in result.records] == ["OPTION-A", "OPTION-B"]
    assert all(item["sourceVersion"] == "7" for item in result.records)
    assert result.records[0]["retrievedAt"] == "2026-01-01T00:00:00Z"


def test_candidate_provider_template_refuses_out_of_scope_records() -> None:
    record = SourceRecord(
        source_system="example-catalogue",
        source_id="record-1",
        source_version="7",
        retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
        fields={"candidateOptions": [{"optionId": "OPTION-A"}]},
        label=Label(DataClass.DC1, frozenset()),
        organisational_unit="unit-outside",
    )

    class Connector:
        def read(self, query: object, scope: object) -> list[SourceRecord]:
            return [record]

    scope = AccessScope(frozenset({"unit-7"}), DataClass.DC1, frozenset())
    with pytest.raises(ContentFreeError, match="source-refused"):
        template_provider.REGISTRY["list_candidates"].execute(
            {"objectIds": ["record-1"]}, scope, Connector()
        )
