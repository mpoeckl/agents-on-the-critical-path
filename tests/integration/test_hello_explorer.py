"""Exercise hello-explorer intake, evidence and decision boundaries under section 15.7."""

import gc
import importlib.util
import json
import shutil
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import jwt
import mssql_python
import pytest
import yaml
from critical_path.actions import DecisionActionCancellations
from critical_path.agents.intake import process_next_entry
from critical_path.agents.signals import poll_change_feed
from critical_path.connectors import ConnectorClient
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import approvals, readback, recheck
from critical_path.exchange import inbox
from critical_path.models import create_embedding_model, load_model_roles, load_profiles
from critical_path.security.user_tokens import UserIdentity
from tool_gateway import invocations
from tool_gateway.retrieval import index_documents, remove_documents

from tests.integration.decision_test_support import seed_guidance_document, seed_hello_record
from tests.integration.sql_diagnostics import assert_connection_idle, describe_connection
from tests.integration.workflow_test_support import WorkflowServices
from tests.model_double import Content, ScriptedModel, ToolCalls

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
REPOSITORY_CONFIGURATION = ROOT / "config"
Connections = dict[str, Callable[[], mssql_python.Connection]]


def _rows(factory: Callable[[], mssql_python.Connection], query: str, *args: Any) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(query, *args).fetchall()
    finally:
        connection.close()


def _candidate_data(subject: str, now: datetime) -> dict[str, Any]:
    reported_at = (now - timedelta(seconds=1)).isoformat(timespec="microseconds")
    return {
        "references": [subject],
        "sender": "partner-017",
        "reportedAt": reported_at.replace("+00:00", "Z"),
    }


def _receive(
    units: Connections,
    source: str,
    subject: str,
    now: datetime,
    *,
    restrictions: tuple[str, ...] = ("r-intake",),
) -> tuple[str, str]:
    message_id = new_id(IdPrefix.MESSAGE)
    message = {
        "id": message_id,
        "correlationid": new_id(IdPrefix.CORRELATION),
        "data": _candidate_data(subject, now),
    }
    connection = units["boundary-gateway"]()
    try:
        inbox.receive(
            connection.cursor(),
            source=source,
            message_id=message_id,
            message_hash=content_hash(message),
            message_type="org.example.exchange.candidate-event.v1",
            data_class="DC2",
            restrictions=restrictions,
            session_id=None,
            message=message,
            now=now,
        )
        connection.commit()
    finally:
        connection.close()
    return message_id, str(message["correlationid"])


def _index_guidance(
    *,
    model: ScriptedModel,
    subject: str,
    guidance_id: str,
    unit: str,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_connections: Callable[[], mssql_python.Connection],
    connector: ConnectorClient,
    guidance_class: int = 1,
    guidance_restrictions: tuple[str, ...] = (),
    record_class: int = 1,
    record_restrictions: tuple[str, ...] = (),
    options: tuple[tuple[str, int], ...] = (("OPT-1", 6), ("OPT-2", 9), ("OPT-3", 12)),
) -> None:
    seed_hello_record(
        sql_connections,
        subject,
        unit=unit,
        data_class=record_class,
        restrictions=record_restrictions,
        options=options,
    )
    seed_guidance_document(
        sql_connections,
        guidance_id,
        title="Effort guidance",
        text="Prefer lower effort options. A near-limit option may be feasible.",
        unit=unit,
        data_class=guidance_class,
        restrictions=guidance_restrictions,
    )
    roles = load_model_roles(
        REPOSITORY_CONFIGURATION / "models", zone="local", environment="inner-loop"
    )
    role = roles["embedding"]
    profiles = load_profiles(REPOSITORY_CONFIGURATION / "models" / "profiles")
    with model.client() as client:
        embeddings = create_embedding_model(role, profiles[role.profile], http_client=client)
        indexed = index_documents(
            tool_gateway_connections,
            connector,
            embeddings,
            [(guidance_id, unit, guidance_restrictions)],
            role=role,
        )
    assert indexed[guidance_id] == "1"


def _process(
    services: WorkflowServices,
    *,
    units: Connections,
    source: str,
    subject: str,
    now: datetime,
    restrictions: tuple[str, ...] = ("r-intake",),
) -> tuple[str, str, str]:
    message_id, _ = _receive(units, source, subject, now, restrictions=restrictions)
    assert (
        process_next_entry(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=SystemClock(),
            holder=f"hello-explorer-{uuid4().hex}",
            source=source,
            agent_runtime=services.agent_runtime,
        )
        == "applied"
    )
    rows = _rows(
        services.connection_factory,
        "SELECT t.case_id, r.run_id FROM ops.case_trigger AS t "
        "JOIN ops.run AS r ON r.case_id = t.case_id "
        "WHERE t.source = ? AND t.message_id = ?",
        source,
        message_id,
    )
    assert len(rows) == 1
    return str(rows[0][0]), str(rows[0][1]), message_id


def _proposal(factory: Callable[[], mssql_python.Connection], run_id: str) -> dict[str, Any]:
    row = _rows(
        factory,
        "SELECT evidence_hash FROM ops.proposal_version WHERE run_id = ?",
        run_id,
    )[0]
    connection = factory()
    try:
        item = evidence.get(connection.cursor(), str(row[0]))
    finally:
        connection.close()
    assert item is not None and isinstance(item.content, dict)
    return item.content


def _tool_names(factory: Callable[[], mssql_python.Connection], case_id: str) -> set[str]:
    result: set[str] = set()
    connection = factory()
    try:
        records = (
            connection.cursor()
            .execute(
                "SELECT evidence FROM log.audit_record WHERE case_id = ? "
                "AND event_type = 'tool.called'",
                case_id,
            )
            .fetchall()
        )
        for (raw,) in records:
            for hash_value in json.loads(raw):
                item = evidence.get(connection.cursor(), hash_value)
                if item is not None and isinstance(item.content, dict):
                    result.add(str(item.content["tool"]))
    finally:
        connection.close()
    return result


def _events(factory: Callable[[], mssql_python.Connection], case_id: str) -> list[tuple[str, str]]:
    return [
        (str(row[0]), str(row[1]))
        for row in _rows(
            factory,
            "SELECT event_type, outcome FROM log.audit_record WHERE case_id = ?",
            case_id,
        )
    ]


def _queue_success(
    model: ScriptedModel,
    subject: str,
    guidance_id: str,
    *,
    citations: list[str] | None = None,
    repeat_explanation: bool = False,
) -> None:
    cited = citations if citations is not None else [subject, guidance_id]
    explanation = Content(
        json.dumps(
            {
                "kind": "explanation",
                "rationales": [
                    {
                        "optionId": "OPT-1",
                        "text": "OPT-1 ranks first with {{value:effortHours}} hours.",
                        "citations": cited,
                    },
                    {
                        "optionId": "OPT-2",
                        "text": "OPT-2 is near the limit at {{value:effortHours}} hours.",
                        "citations": cited,
                    },
                    {
                        "optionId": "OPT-3",
                        "text": "OPT-3 exceeds the limit at {{value:effortHours}} hours.",
                        "citations": cited,
                    },
                ],
            }
        )
    )
    model.queue(
        ToolCalls([("search_guidance", {"text": "effort guidance", "limit": 3})]),
        Content("done"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": option, "sources": [subject, guidance_id]}
                        for option in ("OPT-1", "OPT-2", "OPT-3")
                    ],
                }
            )
        ),
        explanation,
    )
    if repeat_explanation:
        model.queue(explanation)


def _cleanup(
    subject: str,
    guidance_id: str,
    *,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_connections: Callable[[], mssql_python.Connection],
) -> None:
    remove_documents(tool_gateway_connections, [guidance_id])
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "DELETE FROM ops.workflow_case WHERE EXISTS "
            "(SELECT 1 FROM OPENJSON(subjects) WHERE [value] = ?)",
            subject,
        )
        connection.cursor().execute(
            "DELETE FROM sample.change WHERE object_id IN (?, ?)", subject, guidance_id
        )
        connection.cursor().execute(
            "DELETE FROM sample.record WHERE object_id IN (?, ?)", subject, guidance_id
        )
        connection.commit()
    finally:
        connection.close()


def _test_configuration(
    tmp_path: Path, *, tokens: int | None = None, label_scope: bool = False
) -> Path:
    config = tmp_path / "config"
    shutil.copytree(REPOSITORY_CONFIGURATION, config)
    (config / "workflows" / "hello-request-4.yaml").unlink()
    (config / "workflows" / "hello-request-5.yaml").unlink()
    (config / "workflows" / "hello-request-6.yaml").unlink()
    agent_path = config / "agents" / "hello-explorer-1.yaml"
    agent = yaml.safe_load(agent_path.read_text(encoding="utf-8"))
    agent.update(agent="test-explorer")
    if tokens is not None:
        agent["budgets"]["tokens"] = tokens
    (config / "agents" / "test-explorer-1.yaml").write_text(yaml.safe_dump(agent), encoding="utf-8")
    workflow = yaml.safe_load((config / "workflows" / "hello-request-2.yaml").read_text())
    workflow.update(version=3, agent="test-explorer@1")
    if label_scope:
        decision_path = config / "decision-types" / "test-label-decision.yaml"
        decision = yaml.safe_load((config / "decision-types" / "hello-decision.yaml").read_text())
        decision.update(id="test-label-decision")
        decision["approverMapping"].update(
            clearance="DC2", restrictions=["r-guide", "r-record", "r-intake"]
        )
        decision_path.write_text(yaml.safe_dump(decision), encoding="utf-8")
        workflow["decisionType"] = "test-label-decision"
    (config / "workflows" / "hello-request-3.yaml").write_text(
        yaml.safe_dump(workflow), encoding="utf-8"
    )
    return config


def _model_calls(model: ScriptedModel) -> int:
    return sum(isinstance(request.get("messages"), list) for request in model.requests)


def test_hello_explorer_submits_ranked_cited_proposal(
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    services = workflow_services("workflow-host", REPOSITORY_CONFIGURATION, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:explorer:{uuid4().hex}"
    connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector,
    )
    _queue_success(model, subject, guidance_id)
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        proposal = _proposal(sql_connections, run_id)
        events = _events(sql_connections, case_id)
        assert {event for event, _ in events} >= {
            "tool.called",
            "model.called",
            "rules.evaluated",
            "proposal.versioned",
            "run.completed",
        }
        assert "run.fallback" not in {event for event, _ in events}
        assert _tool_names(sql_connections, case_id) == {
            "get_reference_record",
            "search_guidance",
            "list_hello_options",
        }
        assert _model_calls(model) == sum(event == "model.called" for event, _ in events)
        assert proposal["versions"]["workflow"] == "hello-request@6"
        assert proposal["versions"]["agent"] == "hello-explorer@5"
        assert proposal["versions"]["prompt"] == "hello-explorer-v4"
        assert proposal["versions"]["model"] == "reasoning:test-model"
        options = {item["optionId"]: item for item in proposal["options"]}
        assert set(options) == {"OPT-1", "OPT-2", "OPT-3"}
        assert options["OPT-1"]["rank"] == 1
        assert options["OPT-2"]["rank"] == 2
        assert options["OPT-3"]["feasible"] is False
        assert any(item.get("reason") == "near-limit" for item in options["OPT-2"]["ruleResults"])
        assert any(
            item.get("reason") == "over-limit" and item["result"] == "fail"
            for item in options["OPT-3"]["ruleResults"]
        )
        assert all(item["rationale"]["origin"] == "ai" for item in options.values())
        assert guidance_id in {item["source"] for item in proposal["citations"]}
        connection = sql_connections()
        try:
            for citation in proposal["citations"]:
                excerpt = evidence.get(connection.cursor(), citation["hash"])
                assert excerpt is not None and excerpt.kind == "cited-excerpt"
                assert excerpt.content["source"] == citation["source"]
                assert excerpt.content["version"] == citation["version"]
        finally:
            connection.close()
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


@pytest.mark.parametrize(
    ("second_effort", "outcome"), [(6, "proposal"), (12, "no-supported-option")]
)
def test_second_round_reranks_all_nominations(
    second_effort: int,
    outcome: str,
    tmp_path: Path,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    configuration = tmp_path / "config"
    shutil.copytree(REPOSITORY_CONFIGURATION, configuration)
    specification_path = configuration / "agents" / "hello-explorer-5.yaml"
    specification = yaml.safe_load(specification_path.read_text(encoding="utf-8"))
    specification["nominationCoverage"] = "selective"
    specification_path.write_text(yaml.safe_dump(specification), encoding="utf-8")
    services = workflow_services("workflow-host", configuration, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:rerank:{uuid4().hex}"
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector_client_for("tool-gateway"),
        options=(("OPT-1", 12), ("OPT-2", second_effort)),
    )
    nomination = lambda option: Content(  # noqa: E731
        json.dumps(
            {"kind": "nomination", "candidates": [{"optionId": option, "sources": [subject]}]}
        )
    )
    model.queue(
        Content("ready"),
        nomination("OPT-1"),
        nomination("OPT-2"),
        Content(
            json.dumps(
                {
                    "kind": "explanation",
                    "rationales": [
                        {
                            "optionId": option,
                            "text": "Uses {{value:effortHours}}.",
                            "citations": [subject],
                        }
                        for option in ("OPT-1", "OPT-2")
                    ],
                }
            )
        ),
    )
    try:
        case_id, run_id, _ = _process(
            services,
            units=unit_sql_connections,
            source=source,
            subject=subject,
            now=datetime.now(UTC),
        )
        events = _events(sql_connections, case_id)
        assert ("run.completed", outcome) in events
        assert sum(event == "rules.evaluated" for event, _ in events) == 2
        options = {item["optionId"]: item for item in _proposal(sql_connections, run_id)["options"]}
        assert set(options) == {"OPT-1", "OPT-2"}
        assert options["OPT-1"]["feasible"] is False
        assert options["OPT-2"]["feasible"] is (outcome == "proposal")
        assert options["OPT-2"]["rank"] == (1 if outcome == "proposal" else None)
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


def test_new_record_version_supersedes_proposals_citing_the_old_source(
    request: pytest.FixtureRequest,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    """Signal intake supersedes a cited source version, section 5.2."""
    model = ScriptedModel()
    services = workflow_services("workflow-host", REPOSITORY_CONFIGURATION, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:source-change:{uuid4().hex}"
    feed = f"source-change-{uuid4().hex}"
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector_client_for("tool-gateway"),
    )
    request.addfinalizer(
        lambda: _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )
    )
    _queue_success(model, subject, guidance_id)
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    proposal = _proposal(sql_connections, run_id)
    decision_id = str(proposal["decisionId"])
    dependencies = _rows(
        sql_connections,
        "SELECT source_version FROM ops.proposal_dependency WHERE decision_id = ? "
        "AND version = 1 AND kind = 'source' AND reference = ?",
        decision_id,
        subject,
    )
    assert len(dependencies) == 1
    assert str(dependencies[0][0]) == "1"

    connection = sql_connections()
    try:
        position = str(
            connection.cursor()
            .execute("SELECT COALESCE(MAX(position), 0) FROM sample.change")
            .fetchone()[0]
        )
        connection.cursor().execute(
            "INSERT INTO ops.feed_position (feed, position, updated_at) VALUES (?, ?, ?)",
            feed,
            position,
            datetime.now(UTC).isoformat(),
        )
        connection.commit()
    finally:
        connection.close()

    script = ROOT / "samples" / "hello-world" / "commit_sample_change.py"
    spec = importlib.util.spec_from_file_location("hello_source_change_committer", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.commit_sample_change(
        sample_committer_sql_connections(),
        changes={subject: {"plannedEffort": 6}},
    )
    assert (
        poll_change_feed(
            connection_factory=services.connection_factory,
            connector=connector_client_for("workflow-host"),
            feed=feed,
            now=datetime.now(UTC),
        )
        == 1
    )
    assert (
        process_next_entry(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=SystemClock(),
            holder=f"hello-explorer-change-{uuid4().hex}",
            source=f"urn:connector-host:{feed}",
            agent_runtime=services.agent_runtime,
        )
        == "applied"
    )
    superseded = _rows(
        sql_connections,
        "SELECT status FROM ops.proposal_version WHERE decision_id = ? AND version = 1",
        decision_id,
    )
    assert [str(row[0]) for row in superseded] == ["superseded"]
    events = _rows(
        sql_connections,
        "SELECT event_type FROM log.audit_record WHERE case_id = ? "
        "AND event_type = 'proposal.superseded'",
        case_id,
    )
    assert [str(row[0]) for row in events] == ["proposal.superseded"]


def test_hello_explorer_manifest_refusal_returns_to_model_as_data(
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    services = workflow_services("workflow-host", REPOSITORY_CONFIGURATION, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:manifest:{uuid4().hex}"
    connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector,
    )
    model.queue(
        ToolCalls([("list_hello_options", {"objectIds": [subject]})]),
        Content("ready"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": option, "sources": [subject]}
                        for option in ("OPT-1", "OPT-2", "OPT-3")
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
                            "optionId": option,
                            "text": f"{option} uses {{{{value:effortHours}}}}.",
                            "citations": [subject],
                        }
                        for option in ("OPT-1", "OPT-2", "OPT-3")
                    ],
                }
            )
        ),
    )
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        assert _proposal(sql_connections, run_id)["options"]
        assert ("tool.refused", "refused:manifest") in _events(sql_connections, case_id)
        assert any(
            any(
                message.get("role") == "tool"
                and isinstance(message.get("content"), str)
                and message["content"].startswith("<data>")
                and json.loads(message["content"][6:-7]) == {"outcome": "forbidden"}
                for message in request["messages"]
            )
            for request in model.requests
            if isinstance(request.get("messages"), list)
        )
        assert ("run.completed", "proposal") in _events(sql_connections, case_id)
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


def test_hello_explorer_rejects_repeated_unretrieved_citations(
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    services = workflow_services("workflow-host", REPOSITORY_CONFIGURATION, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:citations:{uuid4().hex}"
    connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector,
    )
    missing = f"guidance:not-retrieved-{uuid4().hex}"
    _queue_success(model, subject, guidance_id, citations=[missing], repeat_explanation=True)
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        proposal = _proposal(sql_connections, run_id)
        assert ("citations.failed", "citations-failed") in _events(sql_connections, case_id)
        assert all(item["source"] != missing for item in proposal["citations"])
        assert all(option["rationale"]["origin"] == "calculated" for option in proposal["options"])
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


def test_hello_explorer_label_includes_uncited_guidance(
    tmp_path: Path,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    config = _test_configuration(tmp_path, label_scope=True)
    services = workflow_services("workflow-host", config, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:label:{uuid4().hex}"
    connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector,
        guidance_class=2,
        guidance_restrictions=("r-guide",),
        record_restrictions=("r-record",),
    )
    _queue_success(model, subject, guidance_id, citations=[subject])
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        proposal = _proposal(sql_connections, run_id)
        assert proposal["label"] == {
            "dataClass": "DC2",
            "restrictions": ["r-guide", "r-intake", "r-record", unit],
        }
        assert guidance_id not in {item["source"] for item in proposal["citations"]}
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


def test_hello_explorer_budget_stop_submits_template_explanation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    model = ScriptedModel()
    config = _test_configuration(tmp_path, tokens=45)
    services = workflow_services("workflow-host", config, model)
    open_run = services.registration.open_run

    def require_open_run(**kwargs: Any) -> tuple[str, str]:
        try:
            return open_run(**kwargs)
        except ContentFreeError as error:
            pytest.fail(f"Run registration failed: {error.code}", pytrace=False)

    monkeypatch.setattr(services.registration, "open_run", require_open_run)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:budget:{uuid4().hex}"
    connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=connector,
    )
    model.queue(
        ToolCalls([("search_guidance", {"text": "effort guidance", "limit": 3})]),
        Content("ready"),
        Content(
            json.dumps(
                {
                    "kind": "nomination",
                    "candidates": [
                        {"optionId": option, "sources": [subject, guidance_id]}
                        for option in ("OPT-1", "OPT-2", "OPT-3")
                    ],
                }
            )
        ),
    )
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        proposal = _proposal(sql_connections, run_id)
        assert ("budget.exhausted", "budget-exhausted") in _events(sql_connections, case_id)
        assert ("run.completed", "proposal-incomplete") in _events(sql_connections, case_id)
        assert _model_calls(model) == 3
        assert proposal["searchComplete"] is False
        assert all(option["rationale"]["origin"] == "calculated" for option in proposal["options"])
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )


class _CurrentRules:
    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: Any
    ) -> list[dict[str, object]]:
        return options


def test_run_token_expiry_does_not_block_recheck_or_readback(
    monkeypatch: pytest.MonkeyPatch,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
) -> None:
    monkeypatch.setenv("RUN_TOKEN_LIFETIME_SECONDS", "600")
    model = ScriptedModel()
    services = workflow_services("workflow-host", REPOSITORY_CONFIGURATION, model)
    subject, guidance_id = f"explorer:{uuid4().hex}", f"guidance:{uuid4().hex}"
    unit, source = f"unit-{uuid4().hex}", f"urn:test:expiry:{uuid4().hex}"
    decision_connector = connector_client_for("decision-service")
    tool_connector = connector_client_for("tool-gateway")
    _index_guidance(
        model=model,
        subject=subject,
        guidance_id=guidance_id,
        unit=unit,
        sql_connections=sql_connections,
        tool_gateway_connections=tool_gateway_sql_connections,
        connector=tool_connector,
    )
    _queue_success(model, subject, guidance_id)
    tokens: list[str] = []
    open_run = services.registration.open_run
    renew_token = services.registration.renew_token

    def capture_open(**kwargs: Any) -> tuple[str, str]:
        run_id, token = open_run(**kwargs)
        tokens.append(token)
        return run_id, token

    def capture_renew(run_id: str) -> str:
        token = renew_token(run_id)
        tokens.append(token)
        return token

    services.registration.open_run = capture_open  # type: ignore[method-assign]
    services.registration.renew_token = capture_renew  # type: ignore[method-assign]
    case_id, run_id, _ = _process(
        services,
        units=unit_sql_connections,
        source=source,
        subject=subject,
        now=datetime.now(UTC),
    )
    try:
        assert tokens
        proposal_rows = _rows(
            sql_connections,
            "SELECT decision_id FROM ops.proposal_version WHERE run_id = ?",
            run_id,
        )
        outcome_rows = _rows(
            sql_connections,
            "SELECT outcome FROM ops.run_outcome WHERE run_id = ?",
            run_id,
        )
        outcome = str(outcome_rows[0][0]) if outcome_rows else "not recorded"
        assert proposal_rows, f"Run recorded no proposal; outcome: {outcome}"
        decision_id = str(proposal_rows[0][0])
        proposal = _proposal(sql_connections, run_id)
        expiry = datetime.fromtimestamp(
            jwt.decode(tokens[-1], options={"verify_signature": False})["exp"], UTC
        )
        verify = invocations.verify
        verified_run_ids: list[str] = []

        def verify_at_expiry(token: str, keys: Any) -> Any:
            claims = verify(token, keys, now=expiry - timedelta(seconds=1))
            verified_run_ids.append(claims.run_id)
            return verify(token, keys, now=expiry)

        with monkeypatch.context() as patch:
            patch.setattr(invocations, "verify", verify_at_expiry)
            with pytest.raises(ContentFreeError, match="authentication-failed"):
                services.gateway.invoke(
                    "get_reference_record", {"objectIds": [subject]}, run_token=tokens[-1]
                )
        assert verified_run_ids == [run_id]

        clock = SystemClock()
        connection = unit_sql_connections["decision-service"]()
        gc_was_enabled = gc.isenabled()
        gc.disable()
        phase = "approval"
        failure: Exception | None = None
        try:
            approvals.approve(
                connection,
                decision_id=decision_id,
                request={
                    "version": proposal["version"],
                    "contentHash": proposal["contentHash"],
                    "selectedOption": "OPT-1",
                    "acknowledgements": [],
                    "reason": "The selected option is appropriate.",
                },
                identity=UserIdentity(
                    f"approver-{uuid4().hex}",
                    frozenset({"HelloApprover"}),
                    {
                        "unit": unit,
                        "clearance": "DC2",
                        "restrictions": ("r-intake", "r-record", "r-guide"),
                    },
                    datetime.now(UTC) + timedelta(minutes=5),
                ),
                decision_types=services.decision_types,
                contracts_dir=ROOT / "contracts",
                writer=AuditWriter(clock),
                clock=clock,
                cancellations=DecisionActionCancellations(AuditWriter(clock)),
            )
            assert_connection_idle(connection, phase)
            phase = "recheck"
            handoff = recheck.recheck_and_hand_off(
                connection,
                AuditWriter(clock),
                decision_id,
                decision_types=services.decision_types,
                connectors=decision_connector,
                rules=_CurrentRules(),
                cancellations=DecisionActionCancellations(AuditWriter(clock)),
                now=clock.now(),
            )
            assert_connection_idle(connection, phase)
            assert handoff is not None
            handoff_id = str(handoff["handoffId"])
            script = ROOT / "samples" / "hello-world" / "commit_sample_change.py"
            spec = importlib.util.spec_from_file_location("hello_explorer_committer", script)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            phase = "sample-commit"
            module.commit_sample_change(
                sample_committer_sql_connections(),
                changes={subject: {"plannedEffort": 6}},
                handoff_id=handoff_id,
            )
            assert_connection_idle(connection, phase)
            phase = "schedule-readback"
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
                    utc_timestamp(clock.now() - timedelta(seconds=1)),
                    handoff_id,
                )
            connection.commit()
            assert_connection_idle(connection, phase)
            phase = "readback"
            assert (
                readback.poll_due(
                    connection,
                    AuditWriter(clock),
                    decision_types=services.decision_types,
                    connectors=decision_connector,
                    now=clock.now(),
                    cancellations=DecisionActionCancellations(AuditWriter(clock)),
                )
                == 1
            )
            assert_connection_idle(connection, phase)
            phase = "after-collection"
            gc.collect()
            assert_connection_idle(connection, phase)
        except Exception as error:
            failure = error
            error.add_note(describe_connection(connection, phase))
            raise
        finally:
            if gc_was_enabled:
                gc.enable()
            try:
                connection.close()
            except Exception as error:
                if failure is None:
                    error.add_note(describe_connection(connection, "close"))
                    raise
                failure.add_note(f"SQL connection cleanup also failed: {type(error).__name__}")
        assert ("run.completed", "proposal") in _events(sql_connections, case_id)
        assert (
            _rows(
                sql_connections,
                "SELECT outcome FROM ops.reconciliation WHERE handoff_id = ?",
                handoff_id,
            )[0][0]
            == "committed-as-approved"
        )
    finally:
        _cleanup(
            subject,
            guidance_id,
            sql_connections=sql_connections,
            tool_gateway_connections=tool_gateway_sql_connections,
        )
