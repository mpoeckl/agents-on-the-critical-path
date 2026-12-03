"""Exercise the sample guidance index and retrieval tool (sections 4.6 and 4.13)."""

import json
import shutil
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import mssql_python
import pytest
from critical_path.connectors import ConnectorClient
from critical_path.connectors.types import Query, SourceRecord
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.models import (
    EmbeddingModel,
    ModelCallError,
    ModelRole,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)
from critical_path.security.labels import DataClass
from critical_path.security.run_tokens import LocalRunTokenKeys, verify
from critical_path.security.scope import AccessScope
from tool_gateway.retrieval import index_documents, remove_documents, search
from tool_gateway.sample_tools import REGISTRY as TOOL_REGISTRY

from tests.integration.decision_test_support import record_run_label, seed_guidance_document
from tests.integration.workflow_test_support import WorkflowServices
from tests.model_double import ScriptedModel

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def guidance_configuration(tmp_path: Path) -> Path:
    """Release a bounded test agent with retrieval access under section 4.6."""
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
  - search_guidance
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
def model() -> ScriptedModel:
    """Provide deterministic embeddings under section 4.10."""
    return ScriptedModel()


@pytest.fixture
def role(guidance_configuration: Path) -> ModelRole:
    """Load the configured embedding role under section 4.10."""
    return load_model_roles(
        guidance_configuration / "models", zone="local", environment="inner-loop"
    )["embedding"]


@pytest.fixture
def embeddings(
    model: ScriptedModel, guidance_configuration: Path, role: ModelRole
) -> Iterator[EmbeddingModel]:
    """Use the configured embedding role with the deterministic endpoint."""
    profile = load_profiles(guidance_configuration / "models" / "profiles")[role.profile]
    with model.client() as client:
        yield create_embedding_model(role, profile, http_client=client)


@pytest.fixture
def services(
    workflow_services: Callable[..., WorkflowServices],
    guidance_configuration: Path,
    model: ScriptedModel,
) -> WorkflowServices:
    """Create the gateway with the same deterministic endpoint as the indexer."""
    return workflow_services("workflow-host", guidance_configuration, model)


@pytest.fixture
def documents(
    sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[tuple[str, Callable[..., str]]]:
    """Create isolated document IDs and remove their index entries after each test."""
    unit = f"unit-{uuid4().hex}"
    object_ids: list[str] = []

    def seed(
        *,
        title: str,
        text: str,
        unit: str = unit,
        data_class: int = 1,
        restrictions: tuple[str, ...] = (),
    ) -> str:
        object_id = f"guidance:{uuid4().hex}"
        object_ids.append(object_id)
        seed_guidance_document(
            sql_connections,
            object_id,
            title=title,
            text=text,
            unit=unit,
            data_class=data_class,
            restrictions=restrictions,
        )
        return object_id

    try:
        yield unit, seed
    finally:
        try:
            if object_ids:
                remove_documents(tool_gateway_sql_connections, object_ids)
        finally:
            connection = sql_connections()
            try:
                for object_id in object_ids:
                    connection.cursor().execute(
                        "DELETE FROM sample.record WHERE object_id = ?", object_id
                    )
                connection.commit()
            finally:
                connection.close()


def _open_run(
    units: Connections,
    keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    unit: str,
) -> tuple[str, str, str]:
    """Open an agent run with the case unit as its trusted scope."""
    clock = SystemClock()
    connection = units["workflow-host"]()
    try:
        case_id = cases.open_case(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            "hello-decision@1",
            unit,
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
            "hello-request@2",
            "test-explorer@1",
            {"toolCalls": 3, "rounds": 1, "wallClockSeconds": 60, "tokens": 1000},
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        connection.commit()
    finally:
        connection.close()
    return case_id, run_id, token


def _invoke(services: WorkflowServices, token: str, text: str, limit: int = 5) -> dict[str, Any]:
    return services.gateway.invoke(
        "search_guidance", {"text": text, "limit": limit}, run_token=token, origin="agent"
    )


def test_search_records_segment_provenance_and_all_labels(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    services: WorkflowServices,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Rank matching segments and record each result label and evidence."""
    unit, seed = documents
    first = seed(title="Copper schedule", text="Copper schedule\n\nCopper schedule")
    second = seed(
        title="Orchard", text="Trees and harvest", data_class=2, restrictions=("special",)
    )
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [(first, unit, ()), (second, unit, ("special",))],
        role=role,
    )
    elevated_types = deepcopy(decision_types)
    elevated_types[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC2"
    elevated_types[("hello-decision", 1)]["approverMapping"]["restrictions"] = ["special"]
    case_id, run_id, token = _open_run(unit_sql_connections, run_token_keys, elevated_types, unit)
    result = _invoke(services, token, "Copper schedule")
    records = result["records"]
    assert [record["sourceId"] for record in records] == [first, first, second]
    assert all(record["source"] == "sample-guidance" for record in records)
    assert all(record["sourceVersion"] == "1" for record in records)
    assert [(record["dataClass"], set(record["restrictions"])) for record in records] == [
        ("DC1", {unit}),
        ("DC1", {unit}),
        ("DC2", {unit, "special"}),
    ]
    assert all(
        datetime.fromisoformat(record["retrievedAt"].replace("Z", "+00:00")).tzinfo
        for record in records
    )
    assert len({record["fields"]["segmentId"] for record in records}) == 3
    assert records[0]["fields"]["title"] == "Copper schedule"

    connection = sql_connections()
    try:
        cursor = connection.cursor()
        labels = cursor.execute(
            "SELECT data_class, restrictions FROM ops.run_input_label WHERE run_id = ?", run_id
        ).fetchall()
        assert sorted((row[0], tuple(json.loads(row[1]))) for row in labels) == sorted(
            (record["dataClass"], tuple(record["restrictions"])) for record in records
        )
        audit = cursor.execute(
            "SELECT evidence, outcome FROM log.audit_record "
            "WHERE run_id = ? AND event_type = 'tool.called'",
            run_id,
        ).fetchone()
        assert audit is not None and audit[1] == "called"
        hashes = json.loads(audit[0])
        assert hashes == [result["resultHash"]]
        evidence = cursor.execute(
            "SELECT kind, content, case_id FROM log.evidence_item WHERE hash = ?", hashes[0]
        ).fetchone()
        assert evidence is not None and evidence[0] == "tool-result" and evidence[2] == case_id
        assert json.loads(evidence[1])["records"] == records
    finally:
        connection.close()


def test_search_filters_before_ranking(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    services: WorkflowServices,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Exclude class, unit and restriction mismatches before selecting the top results."""
    unit, seed = documents
    other_unit = f"unit-{uuid4().hex}"
    visible = seed(title="Permitted", text="Orchard growing guide")
    high = seed(title="Copper schedule", text="\n\n".join(["Copper schedule"] * 21), data_class=3)
    other = seed(title="Copper schedule", text="Copper schedule", unit=other_unit)
    restricted = seed(title="Copper schedule", text="Copper schedule", restrictions=("restricted",))
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [
            (visible, unit, ()),
            (high, unit, ()),
            (other, other_unit, ()),
            (restricted, unit, ("restricted",)),
        ],
        role=role,
    )
    _, _, token = _open_run(unit_sql_connections, run_token_keys, decision_types, unit)
    result = _invoke(services, token, "Copper schedule")
    assert [record["sourceId"] for record in result["records"]] == [visible]


def test_long_paragraph_and_restriction_held_as_another_unit(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Split at word boundaries and recognise all scope units as held restrictions."""
    unit, seed = documents
    other_unit = f"unit-{uuid4().hex}"
    text = ("elongatedword\telongatedword\nelongatedword " * 40).strip()
    object_id = seed(title="Guidance", text=text, restrictions=(other_unit,))
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [(object_id, unit, (other_unit,))],
        role=role,
    )
    scope = AccessScope(frozenset({unit, other_unit}), DataClass.DC1, frozenset())
    records = search(tool_gateway_sql_connections, embeddings, scope, "elongatedword", 5, role=role)
    assert len(records) == 2
    segments = [record["fields"]["text"] for record in records]
    assert all(len(segment) <= 1000 for segment in segments)
    assert all(set(segment.split()) == {"elongatedword"} for segment in segments)
    assert sum(len(segment.split()) for segment in segments) == 120
    assert all(set(record["restrictions"]) == {unit, other_unit} for record in records)


def test_reindex_withdrawal_removal_and_model_filter(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    services: WorkflowServices,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Replace versions, withdraw missing sources, remove entries and ignore stale models."""
    unit, seed = documents
    updated = seed(title="Original", text="Old text\n\nOld second paragraph")
    withdrawn = seed(title="Withdrawn", text="Withdrawn text")
    removed = seed(title="Remove", text="Remove text")
    stale = seed(title="Stale", text="Stale text")
    items = [(object_id, unit, ()) for object_id in (updated, withdrawn, removed, stale)]
    connector = connector_client_for("tool-gateway")
    index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=role)
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        cursor.execute(
            "UPDATE sample.record SET version = 2, fields = ? WHERE object_id = ?",
            json.dumps({"title": "Updated", "text": "Replacement paragraph"}),
            updated,
        )
        cursor.execute("DELETE FROM sample.record WHERE object_id = ?", withdrawn)
        connection.commit()
    finally:
        connection.close()
    index_documents(tool_gateway_sql_connections, connector, embeddings, items[:2], role=role)
    remove_documents(tool_gateway_sql_connections, [removed])
    connection = tool_gateway_sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE retrieval.segment SET embedding_model = ? WHERE source_id = ?",
            "another-model",
            stale,
        )
        connection.commit()
        rows = (
            connection.cursor()
            .execute(
                "SELECT source_id, source_version, text FROM retrieval.segment WHERE source_id = ?",
                updated,
            )
            .fetchall()
        )
        assert [tuple(row) for row in rows] == [(updated, "2", "Replacement paragraph")]
        for object_id in (withdrawn, removed):
            assert (
                connection.cursor()
                .execute("SELECT COUNT(*) FROM retrieval.segment WHERE source_id = ?", object_id)
                .fetchone()[0]
                == 0
            )
    finally:
        connection.close()
    _, _, token = _open_run(unit_sql_connections, run_token_keys, decision_types, unit)
    result = _invoke(services, token, "Stale text")
    assert [record["sourceId"] for record in result["records"]] == [updated]
    assert result["records"][0]["sourceVersion"] == "2"


@pytest.mark.parametrize("mismatch", ["case", "trailing-space"])
def test_removal_requires_exact_source_id(
    mismatch: str,
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Keep indexed segments when a removal ID is not an exact match under section 4.6."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [(object_id, unit, ())],
        role=role,
    )
    other_id = object_id.upper() if mismatch == "case" else object_id + " "
    remove_documents(tool_gateway_sql_connections, [other_id])
    scope = AccessScope(frozenset({unit}), DataClass.DC1, frozenset())
    records = search(
        tool_gateway_sql_connections, embeddings, scope, "Copper schedule", 5, role=role
    )
    assert [record["sourceId"] for record in records] == [object_id]


@pytest.mark.parametrize("failure_point", ["read", "embedding"])
def test_failed_reindex_keeps_existing_segments(
    failure_point: str,
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Keep the previous version when a source read or embedding fails."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    connector = connector_client_for("tool-gateway")
    items = [(object_id, unit, ())]
    scope = AccessScope(frozenset({unit}), DataClass.DC1, frozenset())
    index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=role)
    assert search(tool_gateway_sql_connections, embeddings, scope, "Copper schedule", 5, role=role)

    connection = sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE sample.record SET data_class = 3, version = 2 WHERE object_id = ?", object_id
        )
        connection.commit()
    finally:
        connection.close()

    target, method, failure = (
        (connector, "read", ContentFreeError("source-unavailable"))
        if failure_point == "read"
        else (embeddings, "embed", ModelCallError("model-unavailable"))
    )
    with patch.object(target, method, side_effect=failure), pytest.raises(type(failure)):
        index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=role)
    assert (
        search(tool_gateway_sql_connections, embeddings, scope, "Copper schedule", 5, role=role)[0][
            "sourceVersion"
        ]
        == "1"
    )


@pytest.mark.parametrize("change", ["source", "unit", "restriction", "class", "title"])
def test_ineligible_document_is_removed(
    change: str,
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Remove indexed segments when their document no longer qualifies."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    connector = connector_client_for("tool-gateway")
    items = [(object_id, unit, ())]
    index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=role)
    statements = {
        "source": ("UPDATE sample.record SET source_id = ? WHERE object_id = ?", "other"),
        "unit": ("UPDATE sample.record SET organisational_unit = ? WHERE object_id = ?", "other"),
        "restriction": (
            "UPDATE sample.record SET restrictions = ? WHERE object_id = ?",
            '["other"]',
        ),
        "class": ("UPDATE sample.record SET data_class = ? WHERE object_id = ?", 3),
        "title": ("UPDATE sample.record SET fields = ? WHERE object_id = ?", '{"text":"text"}'),
    }
    connection = sql_connections()
    try:
        statement, value = statements[change]
        connection.cursor().execute(statement, value, object_id)
        connection.commit()
    finally:
        connection.close()
    limited_role = replace(role, data_classes=frozenset({"DC1"}))
    index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=limited_role)
    connection = tool_gateway_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM retrieval.segment WHERE source_id = ?", object_id)
            .fetchone()[0]
            == 0
        )
    finally:
        connection.close()


def test_search_does_not_wait_for_failed_reindex(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Search the committed index while a connector read is in flight."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    connector = connector_client_for("tool-gateway")
    items = [(object_id, unit, ())]
    scope = AccessScope(frozenset({unit}), DataClass.DC1, frozenset())
    index_documents(tool_gateway_sql_connections, connector, embeddings, items, role=role)
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE sample.record SET data_class = 3, version = 2 WHERE object_id = ?", object_id
        )
        connection.commit()
    finally:
        connection.close()

    read_started, release_read, search_started = Event(), Event(), Event()

    def failing_read(query: Query, read_scope: AccessScope) -> list[SourceRecord]:
        read_started.set()
        if not release_read.wait(15):
            raise TimeoutError("Timed out waiting to release the connector read")
        raise ContentFreeError("source-unavailable")

    def run_search() -> list[dict[str, Any]]:
        search_started.set()
        return search(
            tool_gateway_sql_connections, embeddings, scope, "Copper schedule", 5, role=role
        )

    with (
        patch.object(connector, "read", side_effect=failing_read),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        indexing = executor.submit(
            index_documents, tool_gateway_sql_connections, connector, embeddings, items, role=role
        )
        try:
            assert read_started.wait(10)
            searching = executor.submit(run_search)
            assert search_started.wait(10)
            assert searching.result(timeout=5)[0]["sourceId"] == object_id
        finally:
            release_read.set()
        with pytest.raises(ContentFreeError, match="source-unavailable"):
            indexing.result(timeout=20)
        assert (
            search(
                tool_gateway_sql_connections, embeddings, scope, "Copper schedule", 5, role=role
            )[0]["sourceVersion"]
            == "1"
        )


def test_search_reads_committed_segments_during_uncommitted_deletion(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Read the committed snapshot while an index deletion is uncommitted under section 4.6."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [(object_id, unit, ())],
        role=role,
    )
    scope = AccessScope(frozenset({unit}), DataClass.DC1, frozenset())
    connection = tool_gateway_sql_connections()
    try:
        connection.cursor().execute("DELETE FROM retrieval.segment WHERE source_id = ?", object_id)
        with ThreadPoolExecutor(max_workers=1) as executor:
            searching = executor.submit(
                search,
                tool_gateway_sql_connections,
                embeddings,
                scope,
                "Copper schedule",
                5,
                role=role,
            )
            try:
                records = searching.result(timeout=5)
                assert [record["sourceId"] for record in records] == [object_id]
            finally:
                connection.rollback()
    finally:
        connection.close()


def test_agent_cannot_supply_scope(
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    services: WorkflowServices,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: Connections,
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Permit agent retrieval but refuse an attempted scope override under section 4.6."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    index_documents(
        tool_gateway_sql_connections,
        connector_client_for("tool-gateway"),
        embeddings,
        [(object_id, unit, ())],
        role=role,
    )
    _, _, token = _open_run(unit_sql_connections, run_token_keys, decision_types, unit)
    assert _invoke(services, token, "Copper schedule")["records"][0]["sourceId"] == object_id
    with pytest.raises(ContentFreeError, match="validation"):
        services.gateway.invoke(
            "search_guidance",
            {"text": "Copper schedule", "scope": {"unit": ["other"]}},
            run_token=token,
            origin="agent",
        )


def test_search_refuses_unsupported_data_class_before_embedding(
    documents: tuple[str, Callable[..., str]],
    guidance_configuration: Path,
    model: ScriptedModel,
    workflow_services: Callable[..., WorkflowServices],
    connector_client_for: Callable[[str], ConnectorClient],
    unit_sql_connections: Connections,
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Check actual input labels, not scope clearance, before embedding."""
    unit, seed = documents
    role_path = guidance_configuration / "models" / "local-inner-loop.yaml"
    role_text = role_path.read_text(encoding="utf-8")
    role_path.write_text(
        role_text.replace(
            "    dataClasses: [DC1, DC2, DC3, DC4]\n    limits: {timeoutSeconds: 60",
            "    dataClasses: [DC1]\n    limits: {timeoutSeconds: 60",
        ),
        encoding="utf-8",
    )
    models = guidance_configuration / "models"
    permitted_role = load_model_roles(models, zone="local", environment="inner-loop")["embedding"]
    assert permitted_role.data_classes == frozenset({"DC1"})
    profile = load_profiles(models / "profiles")[permitted_role.profile]
    object_id = seed(title="Guidance", text="Copper schedule", data_class=1)
    with model.client() as client:
        embedding = create_embedding_model(permitted_role, profile, http_client=client)
        index_documents(
            tool_gateway_sql_connections,
            connector_client_for("tool-gateway"),
            embedding,
            [(object_id, unit, ())],
            role=permitted_role,
        )
    services = workflow_services("workflow-host", guidance_configuration, model)
    elevated_types = deepcopy(decision_types)
    elevated_types[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    _, scope_run, scope_token = _open_run(
        unit_sql_connections, run_token_keys, elevated_types, unit
    )
    label_types = deepcopy(decision_types)
    label_types[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC1"
    _, label_run, label_token = _open_run(unit_sql_connections, run_token_keys, label_types, unit)
    assert verify(label_token, run_token_keys).access_scope.clearance == DataClass.DC1
    record_run_label(tool_gateway_sql_connections, label_run, data_class="DC3")
    before = len(model.requests)
    with pytest.raises(ContentFreeError, match="refused:data-class"):
        _invoke(services, label_token, "Copper schedule")
    assert len(model.requests) == before
    connection = sql_connections()
    try:
        assert (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE run_id = ? "
                "AND event_type = 'tool.refused' AND outcome = 'refused:data-class'",
                label_run,
            )
            .fetchone()[0]
            == 1
        )
    finally:
        connection.close()

    assert verify(scope_token, run_token_keys).access_scope.clearance == DataClass.DC3
    record_run_label(tool_gateway_sql_connections, scope_run, data_class="DC1")
    before = len(model.requests)
    result = _invoke(services, scope_token, "Copper schedule")
    assert len(model.requests) > before
    assert [record["sourceId"] for record in result["records"]] == [object_id]
    assert result["records"][0]["dataClass"] == "DC1"


def test_argument_model_role_applies_to_other_tools(
    documents: tuple[str, Callable[..., str]],
    guidance_configuration: Path,
    model: ScriptedModel,
    workflow_services: Callable[..., WorkflowServices],
    unit_sql_connections: Connections,
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Apply the input-label model-role check to another tool under section 4.13."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Copper schedule")
    role_path = guidance_configuration / "models" / "local-inner-loop.yaml"
    role_text = role_path.read_text(encoding="utf-8")
    role_path.write_text(
        role_text.replace(
            "    dataClasses: [DC1, DC2, DC3, DC4]\n    limits: {timeoutSeconds: 60",
            "    dataClasses: [DC1]\n    limits: {timeoutSeconds: 60",
        ),
        encoding="utf-8",
    )
    tool = TOOL_REGISTRY["get_reference_record"]
    implementation = Mock(wraps=tool.implementation)
    with patch.dict(
        TOOL_REGISTRY,
        {
            "get_reference_record": replace(
                tool, argument_model_role="embedding", implementation=implementation
            )
        },
    ):
        services = workflow_services("workflow-host", guidance_configuration, model)

    elevated_types = deepcopy(decision_types)
    elevated_types[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    _, forbidden_run, forbidden_token = _open_run(
        unit_sql_connections, run_token_keys, elevated_types, unit
    )
    record_run_label(tool_gateway_sql_connections, forbidden_run, data_class="DC3")
    with pytest.raises(ContentFreeError, match="refused:data-class"):
        services.gateway.invoke(
            "get_reference_record",
            {"objectIds": [object_id]},
            run_token=forbidden_token,
            origin="agent",
        )
    implementation.assert_not_called()

    _, permitted_run, permitted_token = _open_run(
        unit_sql_connections, run_token_keys, elevated_types, unit
    )
    record_run_label(tool_gateway_sql_connections, permitted_run, data_class="DC1")
    result = services.gateway.invoke(
        "get_reference_record",
        {"objectIds": [object_id]},
        run_token=permitted_token,
        origin="agent",
    )
    implementation.assert_called_once()
    assert [record["sourceId"] for record in result["records"]] == [object_id]


@pytest.mark.parametrize("operation", ["remove", "withdraw"])
def test_withdrawal_serialises_with_inflight_indexing(
    operation: str,
    documents: tuple[str, Callable[..., str]],
    embeddings: EmbeddingModel,
    role: ModelRole,
    connector_client_for: Callable[[str], ConnectorClient],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Do not restore stale source content after removal or withdrawal (section 4.6)."""
    unit, seed = documents
    object_id = seed(title="Guidance", text="Original paragraph")
    connector = connector_client_for("tool-gateway")
    original_read = connector.read
    read_complete = Event()
    release_read = Event()
    operation_started = Event()

    def delayed_read(query: Query, scope: AccessScope) -> list[SourceRecord]:
        records = original_read(query, scope)
        if not read_complete.is_set():
            read_complete.set()
            if not release_read.wait(15):
                raise TimeoutError("Timed out waiting to release the connector read")
        return records

    def withdraw() -> None:
        operation_started.set()
        if operation == "remove":
            remove_documents(tool_gateway_sql_connections, [object_id])
        else:
            index_documents(
                tool_gateway_sql_connections,
                connector,
                embeddings,
                [(object_id, unit, ())],
                role=role,
            )

    with (
        patch.object(connector, "read", side_effect=delayed_read),
        ThreadPoolExecutor(max_workers=2) as executor,
    ):
        indexing = executor.submit(
            index_documents,
            tool_gateway_sql_connections,
            connector,
            embeddings,
            [(object_id, unit, ())],
            role=role,
        )
        try:
            assert read_complete.wait(10)
            if operation == "withdraw":
                connection = sql_connections()
                try:
                    connection.cursor().execute(
                        "DELETE FROM sample.record WHERE object_id = ?", object_id
                    )
                    connection.commit()
                finally:
                    connection.close()
            removal = executor.submit(withdraw)
            assert operation_started.wait(10)
            with pytest.raises(TimeoutError):
                removal.result(timeout=0.5)
        finally:
            release_read.set()
        indexing.result(timeout=20)
        removal.result(timeout=20)

    connection = tool_gateway_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM retrieval.segment WHERE source_id = ?", object_id)
            .fetchone()[0]
            == 0
        )
    finally:
        connection.close()
