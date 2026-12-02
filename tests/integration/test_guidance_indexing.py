"""Exercise change-feed guidance indexing under sections 4.6 and 11.6."""

import importlib.util
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock, patch
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.registration import RunRegistrationClient
from critical_path.connectors import ConnectorClient
from critical_path.models import (
    EmbeddingModel,
    ModelRole,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)
from fastapi.testclient import TestClient
from tool_gateway import app as gateway_app
from tool_gateway.indexing import index_pass
from tool_gateway.retrieval import index_documents, remove_documents

from tests.integration.decision_test_support import seed_guidance_document, seed_hello_record
from tests.integration.test_decision_service_protocol import _client, _FakeServices
from tests.integration.test_operational_decisions import _protocol_submission, _queued_decision
from tests.model_double import ScriptedModel

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Factory = Callable[[], mssql_python.Connection]


class Reports:
    def __init__(self) -> None:
        self.calls: list[dict[str, str | None]] = []
        self.fail = False

    def report_source_changes(self, sources: dict[str, str | None]) -> int:
        self.calls.append(dict(sources))
        if self.fail:
            raise RuntimeError("report unavailable")
        return 0


@pytest.fixture
def role() -> ModelRole:
    return load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")[
        "embedding"
    ]


@pytest.fixture
def embeddings(role: ModelRole) -> Iterator[EmbeddingModel]:
    profile = load_profiles(ROOT / "config/models/profiles")[role.profile]
    with ScriptedModel().client() as client:
        yield create_embedding_model(role, profile, http_client=client)


@pytest.fixture
def guidance(
    sql_connections: Factory, tool_gateway_sql_connections: Factory
) -> Iterator[tuple[str, str]]:
    unit, object_id = f"unit-{uuid4().hex}", f"guidance:{uuid4().hex}"
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        head = str(
            cursor.execute("SELECT COALESCE(MAX(position), 0) FROM sample.change").fetchone()[0]
        )
        cursor.execute(
            "DELETE FROM retrieval.feed_position WHERE feed = ?", "connector-host:sample"
        )
        cursor.execute(
            "INSERT INTO retrieval.feed_position (feed, position, updated_at) VALUES (?, ?, ?)",
            "connector-host:sample",
            head,
            datetime.now(UTC),
        )
        connection.commit()
    finally:
        connection.close()
    seed_guidance_document(sql_connections, object_id, title="Guidance", text="Initial", unit=unit)
    try:
        yield unit, object_id
    finally:
        remove_documents(tool_gateway_sql_connections, [object_id])


def _commit(factory: Factory, object_id: str, fields: dict[str, object]) -> None:
    spec = importlib.util.spec_from_file_location(
        "guidance_test_committer", ROOT / "samples/hello-world/commit_sample_change.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    connection = factory()
    try:
        module.commit_sample_change(connection, changes={object_id: fields})
    finally:
        connection.close()


def _rows(factory: Factory, sql: str, *args: object) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(sql, *args).fetchall()
    finally:
        connection.close()


def _position(factory: Factory) -> str:
    return str(
        _rows(
            factory,
            "SELECT position FROM retrieval.feed_position WHERE feed = ?",
            "connector-host:sample",
        )[0][0]
    )


def _versions(factory: Factory, object_id: str) -> list[str]:
    return [
        str(row[0])
        for row in _rows(
            factory, "SELECT source_version FROM retrieval.segment WHERE source_id = ?", object_id
        )
    ]


def test_change_indexes_and_reports(
    guidance: tuple[str, str],
    tool_gateway_sql_connections: Factory,
    sample_committer_sql_connections: Factory,
    connector_client_for: Callable[[str], ConnectorClient],
    embeddings: EmbeddingModel,
    role: ModelRole,
) -> None:
    unit, object_id = guidance
    connector = connector_client_for("tool-gateway")
    index_documents(
        tool_gateway_sql_connections, connector, embeddings, [(object_id, unit, ())], role=role
    )
    before = _position(tool_gateway_sql_connections)
    _commit(sample_committer_sql_connections, object_id, {"text": "Updated"})
    reports = Reports()
    assert (
        index_pass(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            role,
            reports,
            now=datetime.now(UTC),
        )
        == 1
    )
    assert _versions(tool_gateway_sql_connections, object_id) == ["2"]
    assert reports.calls == [{object_id: "2"}]
    assert int(_position(tool_gateway_sql_connections)) > int(before)


def test_withdrawal_supersedes_proposal(
    guidance: tuple[str, str],
    tool_gateway_sql_connections: Factory,
    sample_committer_sql_connections: Factory,
    connector_client_for: Callable[[str], ConnectorClient],
    embeddings: EmbeddingModel,
    role: ModelRole,
    tmp_path: Path,
    unit_sql_connections: dict[str, Factory],
    decision_service_sql_connections: Factory,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    unit, object_id = guidance
    connector = connector_client_for("tool-gateway")
    index_documents(
        tool_gateway_sql_connections, connector, embeddings, [(object_id, unit, ())], role=role
    )
    proposal = _protocol_submission(f"index-object:{uuid4().hex}")
    proposal["citations"] = [
        {"source": object_id, "version": "1", "hash": "sha256:" + uuid4().hex * 2}
    ]
    proposal["options"][0]["rationale"]["citations"] = [f"{object_id}@1"]
    _, decision_id = _queued_decision(
        unit_sql_connections, decision_types, submission=proposal, now=datetime.now(UTC)
    )
    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.service_validator = _FakeServices()
    token_file = tmp_path / "token"
    token_file.write_text("tool-gateway", encoding="utf-8")
    registration = RunRegistrationClient("https://decision-service", token_file, client=client)
    _commit(sample_committer_sql_connections, object_id, {"withdrawn": True})
    assert (
        index_pass(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            role,
            registration,
            now=datetime.now(UTC),
        )
        == 1
    )
    assert _versions(tool_gateway_sql_connections, object_id) == []
    assert (
        _rows(
            decision_service_sql_connections,
            "SELECT status FROM ops.proposal_version WHERE decision_id = ?",
            decision_id,
        )[0][0]
        == "superseded"
    )
    assert _rows(
        decision_service_sql_connections,
        "SELECT event_type FROM ops.decision_event WHERE decision_id = ? "
        "AND event_type = 'proposal.superseded'",
        decision_id,
    )


def test_failed_report_retries_batch(
    guidance: tuple[str, str],
    tool_gateway_sql_connections: Factory,
    sample_committer_sql_connections: Factory,
    connector_client_for: Callable[[str], ConnectorClient],
    embeddings: EmbeddingModel,
    role: ModelRole,
) -> None:
    _, object_id = guidance
    _commit(sample_committer_sql_connections, object_id, {"text": "Updated"})
    before = _position(tool_gateway_sql_connections)
    reports = Reports()
    reports.fail = True
    connector = connector_client_for("tool-gateway")
    with pytest.raises(RuntimeError):
        index_pass(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            role,
            reports,
            now=datetime.now(UTC),
        )
    assert _position(tool_gateway_sql_connections) == before
    reports.fail = False
    assert (
        index_pass(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            role,
            reports,
            now=datetime.now(UTC),
        )
        == 1
    )
    assert reports.calls == [{object_id: "2"}, {object_id: "2"}]
    assert _versions(tool_gateway_sql_connections, object_id) == ["2"]


def test_retry_reports_a_document_no_longer_returned(
    guidance: tuple[str, str],
    tool_gateway_sql_connections: Factory,
    sample_committer_sql_connections: Factory,
    connector_client_for: Callable[[str], ConnectorClient],
    embeddings: EmbeddingModel,
    role: ModelRole,
) -> None:
    unit, object_id = guidance
    connector = connector_client_for("tool-gateway")
    index_documents(
        tool_gateway_sql_connections, connector, embeddings, [(object_id, unit, ())], role=role
    )
    _commit(sample_committer_sql_connections, object_id, {"withdrawn": True})
    reports = Reports()
    reports.fail = True
    with patch.object(connector, "read", return_value=[]):
        with pytest.raises(RuntimeError):
            index_pass(
                tool_gateway_sql_connections,
                connector,
                embeddings,
                role,
                reports,
                now=datetime.now(UTC),
            )
        reports.fail = False
        assert (
            index_pass(
                tool_gateway_sql_connections,
                connector,
                embeddings,
                role,
                reports,
                now=datetime.now(UTC),
            )
            == 1
        )
    assert reports.calls == [{object_id: None}, {object_id: None}]
    assert _versions(tool_gateway_sql_connections, object_id) == []


def test_reference_change_is_skipped(
    guidance: tuple[str, str],
    sql_connections: Factory,
    tool_gateway_sql_connections: Factory,
    sample_committer_sql_connections: Factory,
    connector_client_for: Callable[[str], ConnectorClient],
    embeddings: EmbeddingModel,
    role: ModelRole,
) -> None:
    unit, object_id = guidance
    connector = connector_client_for("tool-gateway")
    index_documents(
        tool_gateway_sql_connections, connector, embeddings, [(object_id, unit, ())], role=role
    )
    reference = f"index-reference:{uuid4().hex}"
    seed_hello_record(sql_connections, reference)
    _commit(sample_committer_sql_connections, reference, {"plannedEffort": 8})
    reports = Reports()
    assert (
        index_pass(
            tool_gateway_sql_connections,
            connector,
            embeddings,
            role,
            reports,
            now=datetime.now(UTC),
        )
        == 0
    )
    assert _versions(tool_gateway_sql_connections, object_id) == ["1"]
    assert reports.calls == []


def test_background_worker_continues_after_failure(
    embeddings: EmbeddingModel, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("test-token", encoding="utf-8")
    monkeypatch.setenv("CONFIG_DIRECTORY", str(ROOT / "config"))
    monkeypatch.setenv("DECISION_SERVICE_URL", "https://decision-service")
    monkeypatch.setenv("DECISION_SERVICE_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("INDEX_INTERVAL_SECONDS", "0.01")
    completed = Event()
    attempts: list[int] = []

    def background_pass(*args: Any, **kwargs: Any) -> int:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("untrusted content")
        completed.set()
        return 0

    monkeypatch.setattr(gateway_app, "index_pass", background_pass)
    app = gateway_app.create(embedding_model=embeddings)
    app.state.connection_factory = Mock()
    app.state.connector_client = Mock()
    assert app.state.registration_client is not None
    assert app.state.embedding_model is embeddings
    with TestClient(app):
        assert completed.wait(5)
    assert len(attempts) >= 2
    assert "internal-error" in caplog.text
    assert "untrusted content" not in caplog.text
