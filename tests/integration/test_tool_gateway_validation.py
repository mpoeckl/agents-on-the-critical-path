"""Exercise rule audit and candidate validation against the inner loop."""

import copy
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from connector_host.app import create as create_connector_app
from connector_host.sample import SqlReadConnector
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.security.run_tokens import LocalRunTokenKeys
from fastapi.testclient import TestClient
from tool_gateway import app as gateway_app

from tests.integration.decision_test_support import UnitServiceValidator, seed_hello_record

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]


def _auth(unit: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + unit}


@pytest.fixture
def gateway(
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
    run_token_keys: LocalRunTokenKeys,
) -> TestClient:
    app = gateway_app.create(service_validator=UnitServiceValidator(), run_keys=run_token_keys)
    app.state.connection_factory = tool_gateway_sql_connections
    app.state.connector_client = connector_client_for("tool-gateway")
    return TestClient(app)


def _open_run(
    units: Connections,
    keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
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
            "hello-request@1",
            None,
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        connection.commit()
    finally:
        connection.close()
    return case_id, run_id, token


def _rule_body(object_id: str) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "options": [
            {
                "optionId": option_id,
                "values": [
                    {
                        "name": "effortHours",
                        "value": effort,
                        "origin": "tool",
                        "source": "list_hello_options",
                        "sourceVersion": "1",
                        "retrievedAt": now,
                    }
                ],
            }
            for option_id, effort in (("OPT-1", 6), ("OPT-2", 9))
        ],
        "records": [
            {
                "source": "sample-record",
                "sourceId": object_id,
                "sourceVersion": "1",
                "retrievedAt": now,
                "fields": {"asOf": now},
            }
        ],
    }


def test_run_rule_calls_record_evidence_and_recheck_records_nothing(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    object_id = f"validation:{uuid4().hex}"
    seed_hello_record(sql_connections, object_id, data_class=3, restrictions=("rule-input",))
    run_config = copy.deepcopy(decision_types)
    run_config[("hello-decision", 1)]["approverMapping"]["clearance"] = "DC3"
    run_config[("hello-decision", 1)]["approverMapping"]["restrictions"] = ["rule-input"]
    case_id, run_id, token = _open_run(unit_sql_connections, run_token_keys, run_config)
    headers = {**_auth("workflow-host"), "Run-Token": token}
    tool_result = gateway.post(
        "/internal/v1/tools/get_reference_record",
        headers=headers,
        json={"arguments": {"objectIds": [object_id]}},
    )
    assert tool_result.status_code == 200
    body = _rule_body(object_id)
    body["records"][0]["dataClass"] = "DC1"
    body["records"][0]["restrictions"] = ["body-only"]

    evaluation = gateway.post("/internal/v1/rules/evaluations", json=body, headers=headers)
    ranking = gateway.post("/internal/v1/rules/rankings", json=body, headers=headers)
    assert evaluation.status_code == ranking.status_code == 200
    assert ranking.json()["ranking"] == [
        {"optionId": "OPT-1", "rank": 1},
        {"optionId": "OPT-2", "rank": 2},
    ]

    connection = sql_connections()
    try:
        cursor = connection.cursor()
        rows = cursor.execute(
            "SELECT chain_id, case_id, run_id, actor, versions, evidence, outcome "
            "FROM log.audit_record WHERE run_id = ? AND event_type = 'rules.evaluated' "
            "ORDER BY record_sequence",
            run_id,
        ).fetchall()
        assert len(rows) == 2
        for row in rows:
            assert tuple(row[0:3]) == (case_id, case_id, run_id)
            assert json.loads(row[3]) == {"type": "workload", "ref": "tool-gateway"}
            versions = json.loads(row[4])
            assert versions == {
                "decisionType": "hello-decision@1",
                "workflow": "hello-request@1",
                "ruleSets": ["hello-limits@1.2.0"],
            }
            assert row[6] == "evaluated"
            hashes = json.loads(row[5])
            assert len(hashes) == 1
            item = cursor.execute(
                "SELECT kind, data_class, access_attributes, content "
                "FROM log.evidence_item WHERE hash = ?",
                hashes[0],
            ).fetchone()
            assert item is not None and tuple(item[0:2]) == ("rule-evaluation", "DC3")
            assert json.loads(item[2]) == {
                "unit": "unit-7",
                "restrictions": ["rule-input", "unit-7"],
            }
            detail = json.loads(item[3])
            assert {entry["option"] for entry in detail["evaluations"]} == {"OPT-1", "OPT-2"}
            assert all(
                any(fact["name"] == "effortHours" for fact in result["facts"])
                for entry in detail["evaluations"]
                for result in entry["results"]
                if result["rule"] == "within-limit"
            )
            assert all(
                any(fact["name"] == "asOf" for fact in result["facts"])
                for entry in detail["evaluations"]
                for result in entry["results"]
                if result["rule"] == "input-fresh"
            )
    finally:
        connection.close()

    recheck = gateway.post(
        "/internal/v1/rules/evaluations",
        json={**body, "ruleSets": ["hello-limits@1.2.0"]},
        headers=_auth("decision-service"),
    )
    assert recheck.status_code == 200
    connection = sql_connections()
    try:
        count = (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record "
                "WHERE run_id = ? AND event_type = 'rules.evaluated'",
                run_id,
            )
            .fetchone()
        )
        assert count is not None and count[0] == 2
    finally:
        connection.close()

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
    ended = gateway.post("/internal/v1/rules/evaluations", json=body, headers=headers)
    assert ended.status_code == 409
    assert ended.json()["type"] == "urn:problem:refused:run-ended"


def test_unlabelled_run_refuses_rule_evaluation_without_gateway_records(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    object_id = f"validation:{uuid4().hex}"
    _, run_id, token = _open_run(unit_sql_connections, run_token_keys, decision_types)
    response = gateway.post(
        "/internal/v1/rules/evaluations",
        headers={**_auth("workflow-host"), "Run-Token": token},
        json=_rule_body(object_id),
    )
    assert response.status_code == 409
    assert response.json()["type"] == "urn:problem:refused:unlabelled-run"
    connection = sql_connections()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE run_id = ? AND actor = ?",
                run_id,
                '{"ref":"tool-gateway","type":"workload"}',
            )
            .fetchone()
        )
        assert rows is not None and rows[0] == 0
        labels = (
            connection.cursor()
            .execute("SELECT COUNT(*) FROM ops.run_input_label WHERE run_id = ?", run_id)
            .fetchone()
        )
        assert labels is not None and labels[0] == 0
    finally:
        connection.close()


def test_validation_returns_only_reference_results_and_enforces_callers(
    gateway: TestClient,
    sql_connections: Callable[[], mssql_python.Connection],
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    first, second = (f"validation:{uuid4().hex}" for _ in range(2))
    seed_hello_record(sql_connections, first)
    seed_hello_record(sql_connections, second, unit="unit-other")

    def validate(object_ids: list[str], sender: str) -> Any:
        return gateway.post(
            "/internal/v1/validations",
            headers=_auth("workflow-host"),
            json={
                "workflow": "hello-request@1",
                "objectIds": object_ids,
                "sender": sender,
            },
        )

    valid = validate([first], "partner-017")
    assert valid.status_code == 200
    assert valid.json() == {
        "valid": True,
        "objects": [{"objectId": first, "version": "1", "organisationalUnit": "unit-7"}],
    }
    assert "fields" not in valid.text and "plannedEffort" not in valid.text
    assert validate([f"missing:{uuid4().hex}"], "partner-017").json() == {
        "valid": False,
        "outcome": "not-found",
    }
    assert validate([first], "unlisted-sender").json() == {
        "valid": False,
        "outcome": "sender-refused",
    }
    assert validate([first, second], "partner-017").json() == {
        "valid": False,
        "outcome": "units-differ",
    }
    for unit in ("decision-service", "evaluation-runner"):
        response = gateway.post(
            "/internal/v1/validations",
            headers={"Authorization": "Bearer " + unit},
            json={
                "workflow": "hello-request@1",
                "objectIds": [first],
                "sender": "partner-017",
            },
        )
        assert response.status_code == 403

    connector = TestClient(
        create_connector_app(
            connector=SqlReadConnector(connector_host_sql_connections),
            service_validator=UnitServiceValidator(),
        )
    )
    refused = connector.post(
        "/internal/v1/connectors/validate",
        headers=_auth("workflow-host"),
        json={"objectIds": [first], "sender": "partner-017"},
    )
    assert refused.status_code == 403
