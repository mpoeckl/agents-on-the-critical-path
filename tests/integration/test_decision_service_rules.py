"""Exercise decision re-checks against the real rule gateway, sections 4.6 and 5.2."""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import mssql_python
import pytest
from connector_host.app import create as create_connector_app
from connector_host.sample import SqlReadConnector
from critical_path.agents.gateway import GatewayRuleEvaluator, ToolGatewayClient
from critical_path.connectors import ConnectorClient
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient
from tool_gateway.app import create as create_gateway_app

from tests.integration.decision_test_support import (
    ConnectorServiceValidator,
    UnitServiceValidator,
    seed_hello_record,
)
from tests.integration.test_decision_service_handoff import (
    _client,
    _decision_etag,
    _finish_readback,
    _headers,
)
from tests.integration.test_decision_service_protocol import _approve_through_api
from tests.integration.test_operational_decisions import (
    _protocol_submission,
    _queued_decision,
    _sample_commit,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def services(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, Path]]:
    """Use the actual connector and gateway over in-process HTTP."""
    token_file = Path("unused-service-token")
    monkeypatch.setattr(
        "critical_path.security.in_cluster.projected_token", lambda path: "decision-service"
    )
    connector_app = create_connector_app(
        connector=SqlReadConnector(connector_host_sql_connections),
        service_validator=ConnectorServiceValidator(),
    )
    gateway_app = create_gateway_app(service_validator=UnitServiceValidator())
    with (
        TestClient(connector_app, base_url="https://connector-host") as connector_http,
        TestClient(gateway_app, base_url="https://tool-gateway") as gateway_http,
    ):
        connector = ConnectorClient("https://connector-host", token_file, client=connector_http)
        gateway = ToolGatewayClient("https://tool-gateway", token_file, client=gateway_http)
        client = _client(decision_service_sql_connections, decision_types, connector)
        client.app.state.rule_evaluator = GatewayRuleEvaluator(gateway)
        try:
            yield client, token_file
        finally:
            gateway.close()
            connector.close()


def _queued(
    services: tuple[TestClient, Path],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    *,
    age_seconds: int = 86400,
) -> tuple[TestClient, str, str]:
    client, _ = services
    object_id = f"rules:{uuid4().hex}"
    seed_hello_record(
        sql_connections,
        object_id,
        options=(("OPT-1", 6), ("OPT-2", 9)),
        as_of_age_seconds=age_seconds,
    )
    submission = _protocol_submission(object_id)
    submission["options"][0]["values"][0].update(source="list_hello_options", sourceVersion="1")
    submission["options"][1]["values"] = [
        {
            "name": "effortHours",
            "value": 9,
            "origin": "calculated",
            "source": "list_hello_options",
            "sourceVersion": "1",
        }
    ]
    assert submission["versions"]["ruleSets"] == ["hello-limits@1.2.0"]
    _, decision_id = _queued_decision(
        unit_sql_connections, decision_types, submission=submission, now=datetime.now(UTC)
    )
    _approve_through_api(client, decision_id)
    return client, object_id, decision_id


def _handoff(connections: Callable[[], mssql_python.Connection], decision_id: str) -> str | None:
    connection = connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT handoff_id FROM ops.handoff WHERE decision_id = ?", decision_id)
            .fetchone()
        )
        return str(row[0]) if row else None
    finally:
        connection.close()


def _events(connections: Callable[[], mssql_python.Connection], decision_id: str) -> list[str]:
    connection = connections()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT event_type FROM log.audit_record WHERE decision_id = ? "
                "ORDER BY record_sequence",
                decision_id,
            )
            .fetchall()
        )
        return [str(row[0]) for row in rows]
    finally:
        connection.close()


@pytest.mark.parametrize("stale", [False, True])
def test_real_rules_recheck(
    services: tuple[TestClient, Path],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    stale: bool,
) -> None:
    client, _, decision_id = _queued(
        services,
        unit_sql_connections,
        sql_connections,
        decision_types,
        age_seconds=31 * 86400 if stale else 86400,
    )
    try:
        decision_service_app._run_background_pass(client.app, "decision-recheck")
        handoff_id = _handoff(decision_service_sql_connections, decision_id)
        events = _events(decision_service_sql_connections, decision_id)
        assert "decision.rechecked" in events
        if stale:
            assert handoff_id is None
            assert "proposal.superseded" in events
            connection = decision_service_sql_connections()
            try:
                assert (
                    connection.cursor()
                    .execute(
                        "SELECT reason FROM ops.run_request WHERE decision_id = ?", decision_id
                    )
                    .fetchone()[0]
                    == "supersession"
                )
            finally:
                connection.close()
        else:
            assert handoff_id is not None
            assert "handoff.issued" in events
    finally:
        handoff_id = _handoff(decision_service_sql_connections, decision_id)
        if handoff_id:
            _finish_readback(client, handoff_id, decision_service_sql_connections)


def test_unreachable_gateway_leaves_approval_pending(
    services: tuple[TestClient, Path],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    client, _, decision_id = _queued(
        services, unit_sql_connections, sql_connections, decision_types
    )
    original = client.app.state.rule_evaluator

    def unavailable(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unavailable", request=request)

    with httpx.Client(transport=httpx.MockTransport(unavailable)) as http:
        gateway = ToolGatewayClient("https://tool-gateway", services[1], client=http)
        client.app.state.rule_evaluator = GatewayRuleEvaluator(gateway)
        try:
            decision_service_app._run_background_pass(client.app, "decision-recheck")
            connection = decision_service_sql_connections()
            try:
                assert (
                    connection.cursor()
                    .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
                    .fetchone()[0]
                    == "Approved"
                )
            finally:
                connection.close()
            assert _handoff(decision_service_sql_connections, decision_id) is None
            assert "decision.rechecked" in _events(decision_service_sql_connections, decision_id)
        finally:
            client.app.state.rule_evaluator = original
            gateway.close()
            decision_service_app._run_background_pass(client.app, "decision-recheck")
            handoff_id = _handoff(decision_service_sql_connections, decision_id)
            if handoff_id:
                _finish_readback(client, handoff_id, decision_service_sql_connections)


@pytest.mark.parametrize("committed,expected", [(7, 200), (12, 422)])
def test_deviation_disposition_uses_real_rules(
    services: tuple[TestClient, Path],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    committed: int,
    expected: int,
) -> None:
    client, object_id, decision_id = _queued(
        services, unit_sql_connections, sql_connections, decision_types
    )
    try:
        decision_service_app._run_background_pass(client.app, "decision-recheck")
        handoff_id = _handoff(decision_service_sql_connections, decision_id)
        assert handoff_id is not None
        connection = decision_service_sql_connections()
        try:
            connection.cursor().execute(
                "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
                datetime.now(UTC) - timedelta(seconds=1),
                handoff_id,
            )
            connection.commit()
        finally:
            connection.close()
        _sample_commit(
            sample_committer_sql_connections,
            object_id=object_id,
            value=committed,
            handoff_id=handoff_id,
        )
        decision_service_app._run_background_pass(client.app, "readback")
        reconciliation = client.get(
            f"/api/v1/decisions/{decision_id}/reconciliation", headers=_headers("committer")
        )
        assert reconciliation.status_code == 200, reconciliation.text
        assert reconciliation.json()["outcome"] == "committed-with-deviation"
        reason = client.post(
            f"/api/v1/decisions/{decision_id}/reconciliation/reasons",
            headers=_headers(
                "committer",
                **{
                    "Idempotency-Key": uuid4().hex,
                    "If-Match": _decision_etag(client, decision_id, "committer"),
                },
            ),
            json={"handoffId": handoff_id, "reason": "The stored value differs."},
        )
        assert reason.status_code == 200, reason.text
        disposition = client.post(
            f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
            headers=_headers(
                "approver",
                **{
                    "Idempotency-Key": uuid4().hex,
                    "If-Match": _decision_etag(client, decision_id, "approver"),
                },
            ),
            json={"handoffId": handoff_id, "outcome": "accepted", "reason": "Accept deviation."},
        )
        assert disposition.status_code == expected, disposition.text
        if expected == 422:
            assert "rules-failed" in disposition.text
    finally:
        handoff_id = _handoff(decision_service_sql_connections, decision_id)
        if handoff_id:
            _finish_readback(client, handoff_id, decision_service_sql_connections)
