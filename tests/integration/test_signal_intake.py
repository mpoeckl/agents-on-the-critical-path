"""Exercise connector signal receipt and supersession under sections 5.7 and 7.6."""

import importlib.util
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.execution import process_run_requests
from critical_path.agents.intake import process_next_entry
from critical_path.agents.signals import poll_change_feed
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.test_workflow_execution import _execute, _registered_case
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
Connections = dict[str, Callable[[], mssql_python.Connection]]


def _head(factory: Callable[[], mssql_python.Connection], feed: str) -> str:
    connection = factory()
    try:
        cursor = connection.cursor()
        position = str(
            cursor.execute("SELECT COALESCE(MAX(position), 0) FROM sample.change").fetchone()[0]
        )
        cursor.execute(
            "INSERT INTO ops.feed_position (feed, position, updated_at) VALUES (?, ?, ?)",
            feed,
            position,
            datetime.now(UTC).isoformat(),
        )
        connection.commit()
        return position
    finally:
        connection.close()


def _commit(
    factory: Callable[[], mssql_python.Connection], object_id: str, handoff: str | None = None
) -> None:
    path = Path(__file__).resolve().parents[2] / "samples/hello-world/commit_sample_change.py"
    spec = importlib.util.spec_from_file_location("signal_test_committer", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    connection = factory()
    try:
        module.commit_sample_change(
            connection, changes={object_id: {"plannedEffort": 8}}, handoff_id=handoff
        )
    finally:
        connection.close()


def _process(services: WorkflowServices, feed: str, *, definitions: bool = True) -> str | None:
    return process_next_entry(
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=services.gateway,
        definitions=services.definitions if definitions else {},
        decision_types=services.decision_types,
        clock=SystemClock(),
        holder=f"signal-test-{uuid4().hex}",
        source=f"urn:connector-host:{feed}",
    )


def _rows(factory: Callable[[], mssql_python.Connection], sql: str, *args: object) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(sql, *args).fetchall()
    finally:
        connection.close()


def test_change_supersedes_and_recalculates(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    connector_client_for: Callable[[str], ConnectorClient],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    feed = f"signal-{uuid4().hex}"
    _head(sql_connections, feed)
    object_id = f"signal:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id)
    result = _execute(services, case_id, object_id)
    assert result.proposal is not None
    decision_id = result.proposal["decisionId"]
    _commit(sample_committer_sql_connections, object_id)
    assert (
        poll_change_feed(
            connection_factory=services.connection_factory,
            connector=connector_client_for("workflow-host"),
            feed=feed,
            now=datetime.now(UTC),
        )
        == 1
    )
    rows = _rows(
        sql_connections,
        "SELECT data_class, restrictions, status FROM ops.inbox_entry WHERE source = ?",
        f"urn:connector-host:{feed}",
    )
    assert [(row[0], json.loads(row[1]), row[2]) for row in rows] == [("DC1", [], "received")]
    assert _process(services, feed) == "applied"
    assert (
        len(
            _rows(
                sql_connections,
                "SELECT 1 FROM log.audit_record WHERE decision_id = ? "
                "AND event_type = 'proposal.superseded'",
                decision_id,
            )
        )
        == 1
    )
    assert len(services.registration.open_requests(case_id)) == 1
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
        == 1
    )
    assert (
        len(
            _rows(
                sql_connections,
                "SELECT 1 FROM ops.proposal_version WHERE decision_id = ? AND version = 2",
                decision_id,
            )
        )
        == 1
    )


def test_handoff_change_is_not_reported(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    connector_client_for: Callable[[str], ConnectorClient],
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    feed = f"signal-{uuid4().hex}"
    _head(sql_connections, feed)
    object_id = f"signal:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id = _registered_case(unit_sql_connections, object_id)
    result = _execute(services, case_id, object_id)
    assert result.proposal is not None
    _commit(sample_committer_sql_connections, object_id, handoff="handoff-test")
    assert (
        poll_change_feed(
            connection_factory=services.connection_factory,
            connector=connector_client_for("workflow-host"),
            feed=feed,
            now=datetime.now(UTC),
        )
        == 1
    )
    assert _process(services, feed, definitions=False) == "applied"
    assert not services.registration.open_requests(case_id)
    assert not _rows(
        sql_connections,
        "SELECT 1 FROM log.audit_record WHERE decision_id = ? "
        "AND event_type = 'proposal.superseded'",
        result.proposal["decisionId"],
    )
    assert _rows(
        sql_connections,
        "SELECT outcome FROM log.audit_record WHERE event_type = 'signal.received' "
        "AND outcome = 'handoff-commit'",
    )


def test_replayed_batch_is_idempotent_and_versions_keep_order(
    workflow_services: Callable[[str, Path | None], WorkflowServices],
    connector_client_for: Callable[[str], ConnectorClient],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    services = workflow_services("workflow-host")
    feed = f"signal-{uuid4().hex}"
    position = _head(sql_connections, feed)
    object_id = f"signal:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id, data_class=2, restrictions=("restricted",))
    connection = sql_connections()
    connection.cursor().execute(
        "UPDATE sample.record SET version = 8 WHERE object_id = ?", object_id
    )
    connection.commit()
    connection.close()
    _commit(sample_committer_sql_connections, object_id, handoff="first")
    _commit(sample_committer_sql_connections, object_id, handoff="second")
    connector = connector_client_for("workflow-host")
    assert (
        poll_change_feed(
            connection_factory=services.connection_factory,
            connector=connector,
            feed=feed,
            now=datetime.now(UTC),
        )
        == 2
    )
    connection = sql_connections()
    connection.cursor().execute(
        "UPDATE ops.feed_position SET position = ? WHERE feed = ?", position, feed
    )
    connection.commit()
    connection.close()
    assert (
        poll_change_feed(
            connection_factory=services.connection_factory,
            connector=connector,
            feed=feed,
            now=datetime.now(UTC),
        )
        == 0
    )
    assert _process(services, feed, definitions=False) == "applied"
    states = _rows(
        sql_connections,
        "SELECT message_id, status, data_class, restrictions FROM ops.inbox_entry "
        "WHERE source = ? ORDER BY received_at",
        f"urn:connector-host:{feed}",
    )
    assert [(row[0], row[1]) for row in states] == [
        (f"{object_id}@9", "applied"),
        (f"{object_id}@10", "received"),
    ]
    assert all(row[2] == "DC2" and json.loads(row[3]) == ["restricted"] for row in states)
    assert _process(services, feed, definitions=False) == "applied"
