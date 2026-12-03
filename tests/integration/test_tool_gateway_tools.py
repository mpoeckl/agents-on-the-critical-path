"""Exercise tool invocation, provenance and run labels against SQL (sections 4.6 and 4.13)."""

import copy
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.connectors import ConnectorClient
from critical_path.core.canonical import content_hash
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, proposals, runs
from critical_path.security.run_tokens import LocalRunTokenKeys, issue, verify
from fastapi.testclient import TestClient
from tool_gateway import app as gateway_app

from tests.integration.decision_test_support import UnitServiceValidator, seed_hello_record
from tests.integration.test_operational_decisions import Cancellations, _ensure_citation_evidence
from tests.integration.test_run_labels import _submission

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def gateway(
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
    run_token_keys: LocalRunTokenKeys,
) -> TestClient:
    """Provide the gateway with its own SQL and connector identities (section 9.3)."""
    app = gateway_app.create(service_validator=UnitServiceValidator(), run_keys=run_token_keys)
    app.state.connection_factory = tool_gateway_sql_connections
    app.state.connector_client = connector_client_for("tool-gateway")
    return TestClient(app)


def _open_run(
    units: Connections,
    keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    workflow: str = "hello-request@1",
) -> tuple[str, str, str]:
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
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        connection.commit()
    finally:
        connection.close()
    return case_id, run_id, token


def _call(client: TestClient, token: str, tool: str, arguments: dict[str, object]) -> Any:
    return client.post(
        f"/internal/v1/tools/{tool}",
        headers={"Authorization": "Bearer " + "workflow-host", "Run-Token": token},
        json={"arguments": arguments},
    )


def _labels(units: Connections, run_id: str) -> list[tuple[str, list[str]]]:
    connection = units["decision-service"]()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT data_class, restrictions FROM ops.run_input_label WHERE run_id = ? "
                "ORDER BY label_id",
                run_id,
            )
            .fetchall()
        )
        return [(row[0], json.loads(row[1])) for row in rows]
    finally:
        connection.close()


def _submit(
    units: Connections, run_id: str, decision_types: dict[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    connection = units["decision-service"]()
    clock = SystemClock()
    submission = _submission()
    try:
        _ensure_citation_evidence(connection, run_id, submission)
        connection.commit()
        return proposals.submit(
            connection,
            run_id=run_id,
            submission=submission,
            decision_types=decision_types,
            contracts_dir=ROOT / "contracts",
            writer=AuditWriter(clock),
            clock=clock,
            cancellations=Cancellations(),
        )
    finally:
        connection.close()


def test_context_result_is_recorded_with_evidence_and_label(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Persist the context record, evidence and its label together (sections 4.6 and 6.5)."""
    object_id = f"tool:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    case_id, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    arguments = {"objectIds": [object_id]}
    response = _call(gateway, token, "get_reference_record", arguments)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tool"] == "get_reference_record"
    assert len(body["records"]) == 1
    record = body["records"][0]
    assert record["source"] == "sample-record"
    assert record["sourceId"] == object_id
    assert record["sourceVersion"] == "1"
    assert datetime.fromisoformat(record["retrievedAt"].replace("Z", "+00:00")).tzinfo
    assert record["dataClass"] == "DC1"
    assert record["restrictions"] == ["unit-7"]
    assert record["fields"]["plannedEffort"] == 5
    assert _labels(unit_sql_connections, run_id) == [("DC1", ["unit-7"])]

    connection = sql_connections()
    try:
        cursor = connection.cursor()
        row = cursor.execute(
            "SELECT chain_id, zone, actor, versions, evidence, outcome FROM log.audit_record "
            "WHERE run_id = ? AND event_type = 'tool.called'",
            run_id,
        ).fetchone()
        assert row is not None
        assert tuple(row[0:2]) == (case_id, "local")
        assert json.loads(row[2]) == {"type": "workload", "ref": "tool-gateway"}
        assert json.loads(row[3]) == {
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
        }
        assert row[5] == "called"
        hashes = json.loads(row[4])
        assert len(hashes) == 1
        assert body["resultHash"] == hashes[0]
        item = cursor.execute(
            "SELECT kind, data_class, access_attributes, content, case_id, decision_type "
            "FROM log.evidence_item WHERE hash = ?",
            hashes[0],
        ).fetchone()
        assert item is not None
        assert tuple(item[0:2]) == ("tool-result", "DC1")
        assert "unit-7" in json.loads(item[2])["restrictions"]
        content = json.loads(item[3])
        assert content["tool"] == "get_reference_record"
        assert content["argumentsHash"] == content_hash(arguments)
        assert content["records"] == body["records"]
        assert item[4] == case_id
        assert item[5] in {"hello-decision", "hello-decision@1"}
    finally:
        connection.close()


def test_candidate_order_is_stable(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Return the same ordered options on repeated calls (section 11.2)."""
    object_id = f"tool:{uuid4().hex}"
    seed_hello_record(
        sql_connections, object_id, options=(("OPT-3", 12), ("OPT-1", 6), ("OPT-2", 9))
    )
    _, _, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    responses = [
        _call(gateway, token, "list_hello_options", {"objectIds": [object_id]}) for _ in range(2)
    ]
    assert all(response.status_code == 200 for response in responses)
    for response in responses:
        records = response.json()["records"]
        assert [record["fields"] for record in records] == [
            {"optionId": "OPT-1", "effortHours": 6},
            {"optionId": "OPT-2", "effortHours": 9},
            {"optionId": "OPT-3", "effortHours": 12},
        ]
        assert all(record["sourceId"] == object_id for record in records)


def test_candidate_provider_records_labels_of_sources_with_no_options(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Include every source consumed by the provider in the run label (section 4.13)."""
    config = copy.deepcopy(decision_types)
    config[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    config[("hello-decision", 1)]["approverMapping"]["restrictions"] = ["r-empty"]
    populated, empty = (f"tool:{uuid4().hex}" for _ in range(2))
    seed_hello_record(sql_connections, populated)
    seed_hello_record(sql_connections, empty, options=(), data_class=3, restrictions=("r-empty",))
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, config)
    response = _call(gateway, token, "list_hello_options", {"objectIds": [populated, empty]})
    assert response.status_code == 200, response.text
    records = response.json()["records"]
    assert len(records) == 3
    assert {record["sourceId"] for record in records} == {populated}
    labels = _labels(unit_sql_connections, run_id)
    assert ("DC3", ["r-empty", "unit-7"]) in labels
    connection = sql_connections()
    try:
        item = (
            connection.cursor()
            .execute(
                "SELECT data_class, access_attributes, content FROM log.evidence_item "
                "WHERE hash = ?",
                response.json()["resultHash"],
            )
            .fetchone()
        )
        assert item is not None
        assert item[0] == "DC3"
        assert sorted(json.loads(item[1])["restrictions"]) == ["r-empty", "unit-7"]
        assert {source["sourceId"] for source in json.loads(item[2])["sources"]} == {
            populated,
            empty,
        }
    finally:
        connection.close()
    result = _submit(unit_sql_connections, run_id, config)
    assert result["label"] == {
        "dataClass": "DC3",
        "restrictions": ["r-empty", "unit-7"],
    }


def test_candidate_provider_records_label_when_no_options_exist(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Record a consumed source label even when no candidates exist (section 4.13)."""
    empty = f"tool:{uuid4().hex}"
    seed_hello_record(sql_connections, empty, options=())
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    response = _call(gateway, token, "list_hello_options", {"objectIds": [empty]})
    assert response.status_code == 200, response.text
    assert response.json()["records"] == []
    assert _labels(unit_sql_connections, run_id) == [("DC1", ["unit-7"])]
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT evidence, outcome FROM log.audit_record "
                "WHERE run_id = ? AND event_type = 'tool.called'",
                run_id,
            )
            .fetchone()
        )
        assert row is not None
        assert row[1] == "called"
        assert json.loads(row[0]) == [response.json()["resultHash"]]
        item = (
            connection.cursor()
            .execute(
                "SELECT content FROM log.evidence_item WHERE hash = ?",
                response.json()["resultHash"],
            )
            .fetchone()
        )
        assert item is not None
        assert json.loads(item[0])["records"] == []
    finally:
        connection.close()


def test_scope_and_strict_arguments(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Apply the token scope and reject attempted scope widening (section 4.6)."""
    visible, hidden = (f"tool:{uuid4().hex}" for _ in range(2))
    seed_hello_record(sql_connections, visible)
    seed_hello_record(sql_connections, hidden, unit="unit-other")
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    response = _call(gateway, token, "get_reference_record", {"objectIds": [hidden, visible]})
    assert response.status_code == 200, response.text
    assert [record["sourceId"] for record in response.json()["records"]] == [visible]
    rejected = _call(
        gateway,
        token,
        "get_reference_record",
        {"objectIds": [hidden], "scope": {"unit": ["unit-other"]}},
    )
    assert rejected.status_code == 400
    assert rejected.json()["type"] == "urn:problem:validation"
    assert _labels(unit_sql_connections, run_id) == [("DC1", ["unit-7"])]


def test_manifest_refuses_tool_outside_workflow(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Use the token's workflow definition as the manifest (section 4.6)."""
    original = gateway.app.state.workflows[("hello-request", 1)]
    definition = replace(
        original,
        workflow="restricted-test",
        context_tools=("get_reference_record",),
        candidate_provider="get_reference_record",
    )
    gateway.app.state.workflows[("restricted-test", 1)] = definition
    _, run_id, token = _open_run(
        unit_sql_connections, run_token_keys, decision_types, workflow="restricted-test@1"
    )
    response = _call(gateway, token, "list_hello_options", {"objectIds": ["x"]})
    assert response.status_code == 403
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT outcome FROM log.audit_record WHERE run_id = ? "
                "AND event_type = 'tool.refused'",
                run_id,
            )
            .fetchone()
        )
        assert row is not None and row[0] == "refused:manifest"
    finally:
        connection.close()
    assert _labels(unit_sql_connections, run_id) == []


def test_invalid_run_bindings_and_expiry_are_refused(
    gateway: TestClient,
    unit_sql_connections: Connections,
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Refuse mismatched, cross-environment and expired tokens (section 4.6)."""
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    _, other_run, _ = _open_run(unit_sql_connections, run_token_keys, decision_types)
    claims = verify(token, run_token_keys)
    other_keys = LocalRunTokenKeys("other-environment", "test-key", run_token_keys.signing_key()[1])
    invalid_tokens = (
        issue(replace(claims, run_id=other_run), run_token_keys),
        issue(claims, other_keys),
        issue(claims, run_token_keys, now=datetime.now(UTC) - timedelta(minutes=11)),
    )
    for invalid in invalid_tokens:
        response = _call(gateway, invalid, "get_reference_record", {"objectIds": ["x"]})
        assert response.status_code == 401, response.text
    assert _labels(unit_sql_connections, run_id) == []
    assert _labels(unit_sql_connections, other_run) == []


def test_submission_combines_tool_labels_and_prevents_later_calls(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Combine all source labels and reject a late label insert (section 4.13)."""
    config = copy.deepcopy(decision_types)
    config[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    config[("hello-decision", 1)]["approverMapping"]["restrictions"] = ["r-1", "r-2"]
    first, second = (f"tool:{uuid4().hex}" for _ in range(2))
    seed_hello_record(sql_connections, first, data_class=1, restrictions=("r-1",))
    seed_hello_record(sql_connections, second, data_class=3, restrictions=("r-2",))
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, config)
    response = _call(gateway, token, "get_reference_record", {"objectIds": [first, second]})
    assert response.status_code == 200, response.text
    labels = _labels(unit_sql_connections, run_id)
    assert sorted((c, sorted(r)) for c, r in labels) == [
        ("DC1", ["r-1", "unit-7"]),
        ("DC3", ["r-2", "unit-7"]),
    ]
    result = _submit(unit_sql_connections, run_id, config)
    assert result["label"] == {
        "dataClass": "DC3",
        "restrictions": ["r-1", "r-2", "unit-7"],
    }
    late = _call(gateway, token, "get_reference_record", {"objectIds": [first]})
    assert late.status_code == 409, late.text
    assert late.json()["type"] == "urn:problem:refused:run-submitted"
    assert _labels(unit_sql_connections, run_id) == labels
    missing = _call(
        gateway,
        token,
        "get_reference_record",
        {"objectIds": [f"missing:{uuid4().hex}"]},
    )
    assert missing.status_code == 404, missing.text
    assert missing.json()["type"] == "urn:problem:not-found"
    assert _labels(unit_sql_connections, run_id) == labels
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT TOP (1) outcome FROM log.audit_record "
                "WHERE run_id = ? AND event_type = 'tool.called' "
                "ORDER BY record_sequence DESC",
                run_id,
            )
            .fetchone()
        )
        assert row is not None and row[0] == "not-found"
    finally:
        connection.close()


def test_run_outcome_prevents_later_calls(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    """Reject calls after a run outcome without adding labels (section 4.6)."""
    object_id = f"tool:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id)
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    connection = unit_sql_connections["workflow-host"]()
    try:
        connection.cursor().execute(
            "INSERT INTO ops.run_outcome (run_id, outcome, ended_at, input_snapshot_hash) "
            "VALUES (?, 'completed', ?, NULL)",
            run_id,
            datetime.now(UTC),
        )
        connection.commit()
    finally:
        connection.close()
    response = _call(gateway, token, "get_reference_record", {"objectIds": [object_id]})
    assert response.status_code == 409, response.text
    assert response.json()["type"] == "urn:problem:refused:run-ended"
    assert _labels(unit_sql_connections, run_id) == []
