"""Agent run registration and proposal version bindings under sections 4.4 and 5.2."""

import copy
import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from critical_path.actions import DecisionActionCancellations
from critical_path.agents.specifications import (
    AgentSpecification,
    load_agent_specifications,
    load_tool_manifests,
)
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, proposals
from critical_path.exchange import inbox
from critical_path.security.run_tokens import LocalRunTokenKeys, verify
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient

from tests.integration.test_operational_decisions import (
    _ensure_citation_evidence,
)

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _agent_configuration(tmp_path: Path) -> Path:
    config = tmp_path / "config"
    shutil.copytree(ROOT / "config", config)
    (config / "workflows" / "hello-request-3.yaml").unlink()
    (config / "workflows" / "hello-request-4.yaml").unlink()
    (config / "workflows" / "hello-request-5.yaml").unlink()
    (config / "workflows" / "hello-request-6.yaml").unlink()
    specification = (config / "agents" / "hello-explorer-1.yaml").read_text(encoding="utf-8")
    specification = (
        specification.replace("agent: hello-explorer", "agent: test-explorer")
        .replace("  - search_guidance\n", "")
        .replace("  - estimate_effort\n", "")
    )
    (config / "agents" / "test-explorer-1.yaml").write_text(specification, encoding="utf-8")
    workflow = (config / "workflows" / "hello-request-1.yaml").read_text(encoding="utf-8")
    workflow = workflow.replace("version: 1", "version: 2", 1)
    (config / "workflows" / "hello-request-2.yaml").write_text(
        workflow + "agent: test-explorer@1\n", encoding="utf-8"
    )
    return config


def _triggered_case(
    units: dict[str, Callable[[], mssql_python.Connection]],
) -> str:
    source = f"urn:test:agent-runs:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"messageId": message_id}
    received_at = datetime.now(UTC)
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
            now=received_at,
        )
        boundary.commit()
    finally:
        boundary.close()

    workflow = units["workflow-host"]()
    try:
        entry = inbox.claim(workflow, holder="agent-runs-test", source=source, now=received_at)
        assert entry is not None
        clock = SystemClock()
        cursor = workflow.cursor()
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
        inbox.complete(cursor, entry, status="applied", now=datetime.now(UTC))
        workflow.commit()
        return case_id
    except Exception:
        workflow.rollback()
        raise
    finally:
        workflow.close()


def _agents(config: Path) -> dict[tuple[str, int], AgentSpecification]:
    manifests = load_tool_manifests(config / "tools" / "manifests.yaml")
    return load_agent_specifications(
        config / "agents",
        contracts_directory=ROOT / "contracts" / "agents",
        manifests=manifests,
    )


def _read_api(
    connections: Callable[[], mssql_python.Connection],
    agents: dict[tuple[str, int], object],
) -> TestClient:
    class Reader:
        def validate(self, _token: str) -> UserIdentity:
            return UserIdentity(
                "agent-runs-reader",
                frozenset({"UseCaseOwner"}),
                {"unit": ("unit-7",), "clearance": "DC2"},
            )

    client = TestClient(decision_service_app.create(), base_url="https://decision-service")
    client.app.state.connection_factory = connections
    client.app.state.user_validator = Reader()
    client.app.state.agents = agents
    return client


def test_agent_run_records_released_agent_budget_and_renewed_claims(
    workflow_services: Callable[[str, Path | None], object],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    run_token_keys: LocalRunTokenKeys,
    tmp_path: Path,
) -> None:
    config = _agent_configuration(tmp_path)
    specification = _agents(config)[("test-explorer", 1)]
    services = workflow_services("workflow-host", config)
    case_id = _triggered_case(unit_sql_connections)
    run_id, token = services.registration.open_run(
        case_id=case_id,
        decision_type="hello-decision@1",
        workflow="hello-request@2",
        idempotency_key="agent-run-" + uuid4().hex,
    )
    claims = verify(token, run_token_keys, now=datetime.now(UTC))
    assert claims.run_id == run_id
    assert claims.agent == "test-explorer@1"

    connection = unit_sql_connections["decision-service"]()
    try:
        row = (
            connection.cursor()
            .execute("SELECT agent, budgets FROM ops.run WHERE run_id = ?", run_id)
            .fetchone()
        )
        assert row is not None
        assert row[0] == "test-explorer@1"
        assert json.loads(row[1]) == {
            "toolCalls": specification.budgets.tool_calls,
            "rounds": specification.budgets.rounds,
            "wallClockSeconds": specification.budgets.wall_clock_seconds,
            "tokens": specification.budgets.tokens,
        }
        event = (
            connection.cursor()
            .execute(
                "SELECT versions FROM log.audit_record "
                "WHERE run_id = ? AND event_type = 'run.started'",
                run_id,
            )
            .fetchone()
        )
        assert event is not None
        assert json.loads(event[0])["agent"] == "test-explorer@1"
    finally:
        connection.close()

    renewed = verify(
        services.registration.renew_token(run_id),
        run_token_keys,
        now=datetime.now(UTC),
    )
    assert renewed.agent == claims.agent
    assert renewed.access_scope == claims.access_scope

    reader = _read_api(unit_sql_connections["decision-service"], _agents(config))
    try:
        listed = reader.get(
            "/api/v1/agents",
            headers={"Authorization": "Bearer " + "integration-token"},
        )
        assert listed.status_code == 200
        assert listed.json()["items"] == [
            {
                "name": "hello-explorer",
                "version": "1",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
            {
                "name": "hello-explorer",
                "version": "2",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
            {
                "name": "hello-explorer",
                "version": "3",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
            {
                "name": "hello-explorer",
                "version": "4",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
            {
                "name": "hello-explorer",
                "version": "5",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
            {
                "name": "test-explorer",
                "version": "1",
                "decisionRight": "R1",
                "modelRole": "reasoning",
            },
        ]
        run = reader.get(
            f"/api/v1/runs/{run_id}",
            headers={"Authorization": "Bearer " + "integration-token"},
        )
        assert run.status_code == 200
        assert run.json()["agent"] == "test-explorer@1"
    finally:
        reader.close()


def test_unagented_run_stays_empty_and_request_agent_is_refused(
    workflow_services: Callable[[str, Path | None], object],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    run_token_keys: LocalRunTokenKeys,
    tmp_path: Path,
) -> None:
    config = _agent_configuration(tmp_path)
    services = workflow_services("workflow-host", config)
    case_id = _triggered_case(unit_sql_connections)
    run_id, token = services.registration.open_run(
        case_id=case_id,
        decision_type="hello-decision@1",
        workflow="hello-request@1",
        idempotency_key="plain-run-" + uuid4().hex,
    )
    assert verify(token, run_token_keys, now=datetime.now(UTC)).agent is None

    connection = unit_sql_connections["decision-service"]()
    try:
        row = (
            connection.cursor()
            .execute("SELECT agent, budgets FROM ops.run WHERE run_id = ?", run_id)
            .fetchone()
        )
        assert row is not None
        assert row[0] is None
        assert json.loads(row[1]) == {}
    finally:
        connection.close()

    with pytest.raises(ContentFreeError) as raised:
        services.registration._request(
            "POST",
            "/internal/v1/runs",
            body={
                "caseId": case_id,
                "decisionType": "hello-decision@1",
                "workflow": "hello-request@1",
                "agent": "hello-explorer@1",
            },
            headers={"Idempotency-Key": "agent-from-request-" + uuid4().hex},
        )
    assert raised.value.code == "validation"

    proposal_path = ROOT / "contracts" / "decision" / "examples" / "proposal-version.json"
    submission = json.loads(proposal_path.read_text(encoding="utf-8"))
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    submission["versions"].pop("agent")
    submission["versions"].pop("prompt")
    submission["versions"].pop("model")
    connection = unit_sql_connections["decision-service"]()
    try:
        _ensure_citation_evidence(connection, run_id, submission)
        connection.commit()
    finally:
        connection.close()
    for version_field in ("prompt", "model"):
        invalid = copy.deepcopy(submission)
        invalid["versions"][version_field] = (
            "hello-explorer-v1" if version_field == "prompt" else "reasoning:model@1"
        )
        with pytest.raises(ContentFreeError) as raised:
            services.registration.submit(run_id, invalid)
        assert raised.value.code == "validation"
    accepted = services.registration.submit(run_id, submission)
    assert "prompt" not in accepted["versions"]
    assert "model" not in accepted["versions"]


def test_agent_proposal_requires_matching_agent_and_prompt_versions(
    workflow_services: Callable[[str, Path | None], object],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, object]],
    tmp_path: Path,
) -> None:
    config = _agent_configuration(tmp_path)
    services = workflow_services("workflow-host", config)
    case_id = _triggered_case(unit_sql_connections)
    run_id, _ = services.registration.open_run(
        case_id=case_id,
        decision_type="hello-decision@1",
        workflow="hello-request@2",
        idempotency_key="agent-proposal-" + uuid4().hex,
    )
    proposal_path = ROOT / "contracts" / "decision" / "examples" / "proposal-version.json"
    submission = json.loads(proposal_path.read_text(encoding="utf-8"))
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    submission["versions"].update(
        {
            "workflow": "hello-request@2",
            "agent": "test-explorer@1",
            "prompt": "hello-explorer-v1",
        }
    )
    connection = unit_sql_connections["decision-service"]()
    try:
        _ensure_citation_evidence(connection, run_id, submission)
        connection.commit()
    finally:
        connection.close()

    unbound = copy.deepcopy(submission)
    unbound["versions"].pop("agent")
    wrong_agent = copy.deepcopy(submission)
    wrong_agent["versions"]["agent"] = "hello-explorer@1"
    wrong_prompt = copy.deepcopy(submission)
    wrong_prompt["versions"]["prompt"] = "different-prompt@1"
    for invalid in (unbound, wrong_agent, wrong_prompt):
        with pytest.raises(ContentFreeError) as raised:
            services.registration.submit(run_id, invalid)
        assert raised.value.code == "validation"

    # Existing direct callers must supply released specifications for agent runs.
    direct = unit_sql_connections["decision-service"]()
    writer = AuditWriter(SystemClock())
    try:
        with pytest.raises(ContentFreeError) as raised:
            proposals.submit(
                direct,
                run_id=run_id,
                submission=submission,
                decision_types=decision_types,
                contracts_dir=ROOT / "contracts",
                writer=writer,
                clock=SystemClock(),
                cancellations=DecisionActionCancellations(writer),
            )
        assert raised.value.code == "validation"
    finally:
        direct.close()

    accepted = services.registration.submit(run_id, submission)
    assert accepted["versions"]["agent"] == "test-explorer@1"
    assert accepted["versions"]["prompt"] == "hello-explorer-v1"
    stored = unit_sql_connections["decision-service"]()
    try:
        row = (
            stored.cursor()
            .execute("SELECT evidence_hash FROM ops.proposal_version WHERE run_id = ?", run_id)
            .fetchone()
        )
        assert row is not None
        proposal = evidence.get(stored.cursor(), str(row[0]))
        assert proposal is not None
        assert proposal.content["versions"]["agent"] == "test-explorer@1"
        assert proposal.content["versions"]["prompt"] == "hello-explorer-v1"
        assert proposal.content["versions"]["model"] == submission["versions"]["model"]
    finally:
        stored.close()
