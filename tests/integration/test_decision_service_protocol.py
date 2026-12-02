"""Exercise decision-service protocol passes and run-registration reports."""

import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.actions import request_action
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import seed_protocol_record
from tests.integration.test_operational_decisions import (
    _approval_request,
    _protocol_submission,
    _queued_decision,
    _queued_proposal,
    _sample_commit,
)

ROOT = Path(__file__).resolve().parents[2]


class _FakeUsers:
    def validate(self, token: str) -> UserIdentity:
        return UserIdentity(
            "protocol-approver",
            frozenset({"HelloApprover"}),
            {"unit": ("unit-7",), "clearance": "DC2"},
            datetime.now(UTC) + timedelta(minutes=2),
        )


class _FakeServices:
    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity(token, "local", token)


class _FakeRuleEvaluator:
    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: Any
    ) -> list[dict[str, object]]:
        return copy.deepcopy(options)


def _client(
    connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> TestClient:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = connections
    client.app.state.decision_types = decision_types
    client.app.state.contracts_dir = ROOT / "contracts"
    client.app.state.user_validator = _FakeUsers()
    return client


def _approve_through_api(client: TestClient, decision_id: str) -> None:
    headers = {"Authorization": "Bearer " + "approver"}
    decision = client.get(f"/api/v1/decisions/{decision_id}", headers=headers)
    proposal = client.get(
        f"/api/v1/decisions/{decision_id}/versions/1",
        headers=headers,
    )
    assert decision.status_code == 200, decision.text
    assert proposal.status_code == 200, proposal.text
    response = client.post(
        f"/api/v1/decisions/{decision_id}/approvals",
        headers={
            **headers,
            "Idempotency-Key": "protocol-approval-" + uuid4().hex,
            "If-Match": decision.headers["ETag"],
        },
        json=_approval_request(proposal.json()),
    )
    assert response.status_code == 200, response.text


@pytest.mark.integration
def test_protocol_passes_issue_handoff_readback_and_expire_validity(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> None:
    now = datetime.now(UTC)
    app_client = _client(decision_service_sql_connections, decision_types)
    app_client.app.state.connector_client = protocol_connectors
    app_client.app.state.rule_evaluator = _FakeRuleEvaluator()

    object_id = f"m28b1:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    _case_id, decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(object_id),
        now=now,
    )
    _approve_through_api(app_client, decision_id)
    decision_service_app._run_background_pass(app_client.app, "decision-recheck")

    connection = decision_service_sql_connections()
    try:
        handoff_id = str(
            connection.cursor()
            .execute(
                "SELECT handoff_id FROM ops.handoff WHERE decision_id = ?",
                decision_id,
            )
            .fetchone()[0]
        )
        assert (
            connection.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE decision_id = ? "
                "AND event_type = 'handoff.issued'",
                decision_id,
            )
            .fetchone()
            is not None
        )
        connection.cursor().execute(
            "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
            now - timedelta(seconds=1),
            handoff_id,
        )
        connection.commit()
    finally:
        connection.close()

    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=6,
        handoff_id=handoff_id,
    )
    decision_service_app._run_background_pass(app_client.app, "readback")
    connection = decision_service_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute("SELECT state FROM ops.decision WHERE decision_id = ?", decision_id)
            .fetchone()[0]
            == "Closed"
        )
        assert (
            connection.cursor()
            .execute("SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?", handoff_id)
            .fetchone()[0]
            is None
        )
    finally:
        connection.close()

    expired_object_id = f"m28b1-expired:{uuid4().hex}"
    seed_protocol_record(sql_connections, expired_object_id)
    _case_id, expired_decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(expired_object_id),
        now=datetime.now(UTC),
    )
    _approve_through_api(app_client, expired_decision_id)
    decision_service_app._run_background_pass(app_client.app, "decision-recheck")
    expiry_time = datetime.now(UTC) - timedelta(minutes=2)
    readback_deadline = datetime.now(UTC) - timedelta(seconds=1)
    connection = decision_service_sql_connections()
    try:
        expired_handoff_id = str(
            connection.cursor()
            .execute(
                "SELECT handoff_id FROM ops.handoff WHERE decision_id = ?",
                expired_decision_id,
            )
            .fetchone()[0]
        )
        connection.cursor().execute(
            "UPDATE ops.handoff SET issued_at = ?, valid_until = ?, readback_deadline = ?, "
            "next_poll_at = ? "
            "WHERE handoff_id = ?",
            expiry_time - timedelta(minutes=1),
            expiry_time,
            readback_deadline,
            readback_deadline,
            expired_handoff_id,
        )
        connection.commit()
    finally:
        connection.close()
    decision_service_app._run_background_pass(app_client.app, "handoff-expiry")
    decision_service_app._run_background_pass(app_client.app, "readback")
    connection = decision_service_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute(
                "SELECT invalidated_at FROM ops.handoff WHERE handoff_id = ?",
                expired_handoff_id,
            )
            .fetchone()[0]
            is not None
        )
        assert (
            connection.cursor()
            .execute(
                "SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?",
                expired_handoff_id,
            )
            .fetchone()[0]
            is None
        )
    finally:
        connection.close()


@pytest.mark.integration
def test_approval_cancels_an_open_action_for_another_option(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    client = _client(decision_service_sql_connections, decision_types)
    _case_id, decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        now=datetime.now(UTC),
    )
    connection = decision_service_sql_connections()
    try:
        proposal = _queued_proposal(connection, decision_id)
    finally:
        connection.close()
    action_connection = workflow_host_sql_connections()
    try:
        action = request_action(
            action_connection.cursor(),
            AuditWriter(SystemClock()),
            run_id=proposal["runId"],
            option_id="OPT-2",
            action_type="sample-hold",
            parameters={"quantity": 1},
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            clock=SystemClock(),
            correlation_id=new_id(IdPrefix.CORRELATION),
        )
        action_connection.commit()
    finally:
        action_connection.close()
    _approve_through_api(client, decision_id)

    connection = decision_service_sql_connections()
    try:
        assert (
            connection.cursor()
            .execute(
                "SELECT reason FROM ops.action_cancellation WHERE action_id = ?",
                action.action_id,
            )
            .fetchone()[0]
            == "approved"
        )
    finally:
        connection.close()


@pytest.mark.integration
def test_run_registration_reports_supersede_dependants_and_enforce_permissions(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.service_validator = _FakeServices()

    object_id = f"m28b1-report-object:{uuid4().hex}"
    _case_id, object_decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(object_id),
        now=datetime.now(UTC),
    )
    object_headers = {"Authorization": "Bearer " + "workflow-host"}
    object_body = {"objects": {object_id: "2"}}
    object_report = client.post(
        "/internal/v1/object-changes",
        headers={"Authorization": "Bearer " + "workflow-host"},
        json=object_body,
    )
    assert object_report.status_code == 200, object_report.text
    assert object_report.json() == {"superseded": 1}
    assert client.post(
        "/internal/v1/object-changes",
        headers=object_headers,
        json=object_body,
    ).json() == {"superseded": 0}

    source_id = f"src:m28b1:{uuid4().hex}"
    source_proposal = _protocol_submission(f"m28b1-source-object:{uuid4().hex}")
    source_proposal["citations"] = [
        {"source": source_id, "version": "1", "hash": "sha256:" + (uuid4().hex * 2)}
    ]
    source_proposal["options"][0]["rationale"]["citations"] = [f"{source_id}@1"]
    _case_id, source_decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=source_proposal,
        now=datetime.now(UTC),
    )
    current_proposal = _protocol_submission(f"m28b1-current-object:{uuid4().hex}")
    current_proposal["citations"] = [
        {"source": source_id, "version": "2", "hash": "sha256:" + (uuid4().hex * 2)}
    ]
    current_proposal["options"][0]["rationale"]["citations"] = [f"{source_id}@2"]
    _case_id, current_decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=current_proposal,
        now=datetime.now(UTC),
    )
    forbidden = client.post(
        "/internal/v1/source-changes",
        headers=object_headers,
        json={"sources": {source_id: "2"}},
    )
    assert forbidden.status_code == 403

    source_headers = {"Authorization": "Bearer " + "tool-gateway"}
    source_body = {"sources": {source_id: "2"}}
    source_report = client.post(
        "/internal/v1/source-changes",
        headers=source_headers,
        json=source_body,
    )
    assert source_report.status_code == 200, source_report.text
    assert source_report.json() == {"superseded": 1}
    repeated = client.post(
        "/internal/v1/source-changes",
        headers=source_headers,
        json=source_body,
    )
    assert repeated.status_code == 200
    assert repeated.json() == {"superseded": 0}
    withdrawn = client.post(
        "/internal/v1/source-changes",
        headers=source_headers,
        json={"sources": {source_id: None}},
    )
    assert withdrawn.status_code == 200
    assert withdrawn.json() == {"superseded": 1}

    connection = decision_service_sql_connections()
    try:
        for decision_id in (object_decision_id, source_decision_id, current_decision_id):
            assert (
                connection.cursor()
                .execute(
                    "SELECT state FROM ops.decision WHERE decision_id = ?",
                    decision_id,
                )
                .fetchone()[0]
                == "Proposed"
            )
            assert (
                connection.cursor()
                .execute(
                    "SELECT status FROM ops.proposal_version WHERE decision_id = ? AND version = 1",
                    decision_id,
                )
                .fetchone()[0]
                == "superseded"
            )
    finally:
        connection.close()


@pytest.mark.integration
def test_protocol_passes_are_optional_without_connector_settings(
    monkeypatch: pytest.MonkeyPatch,
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    monkeypatch.delenv("CONNECTOR_HOST_URL", raising=False)
    monkeypatch.delenv("CONNECTOR_HOST_TOKEN_FILE", raising=False)
    monkeypatch.delenv("CONNECTOR_HOST_CA_FILE", raising=False)
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "configured")
    monkeypatch.setattr(decision_service_app, "_database_ready", lambda: True)
    keys = LocalRunTokenKeys.generate("local", "integration")
    monkeypatch.setattr(LocalRunTokenKeys, "from_pem", lambda *args: keys)
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections

    assert client.app.state.connector_client is None
    assert decision_service_app._record_configuration(client.app)
    client.app.state.releases_ready = True
    assert client.get("/readyz").status_code == 200
    decision_service_app._run_background_pass(client.app, "decision-recheck")
    decision_service_app._run_background_pass(client.app, "readback")
