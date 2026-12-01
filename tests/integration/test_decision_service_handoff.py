"""Exercise hand-off, reconciliation and closure API routes under sections 5.4 and 5.6."""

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

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


class _Users:
    def __init__(self) -> None:
        self.identities = {
            "approver": _identity("approver", "HelloApprover"),
            "high-approver": _identity("high-approver", "HelloApprover", clearance="DC4"),
            "committer": _identity("committer", "HelloCommitter"),
            "owner": _identity("owner", "HelloOwner"),
            "auditor": _identity("auditor", "Auditor"),
            "reader": _identity("reader", "Reader"),
            "outside": _identity("outside", "HelloCommitter", unit="other-unit"),
        }

    def validate(self, token: str) -> UserIdentity:
        return self.identities[token]


class _Rules:
    def evaluate(
        self, proposal: dict[str, object], options: list[dict[str, object]], scope: Any
    ) -> list[dict[str, object]]:
        return copy.deepcopy(options)


def _identity(
    object_id: str,
    role: str,
    *,
    unit: str = "unit-7",
    clearance: str = "DC2",
) -> UserIdentity:
    return UserIdentity(object_id, frozenset({role}), {"unit": (unit,), "clearance": clearance})


def _client(
    connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> TestClient:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = connections
    client.app.state.decision_types = decision_types
    client.app.state.contracts_dir = ROOT / "contracts"
    client.app.state.user_validator = _Users()
    client.app.state.connector_client = protocol_connectors
    client.app.state.rule_evaluator = _Rules()
    return client


def _headers(token: str, **headers: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token, **headers}


def _issue_handoff(
    client: TestClient,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    object_id: str,
) -> tuple[str, str, str]:
    seed_protocol_record(sql_connections, object_id)
    case_id, decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=_protocol_submission(object_id),
        now=datetime.now(UTC),
    )
    decision = client.get(f"/api/v1/decisions/{decision_id}", headers=_headers("approver"))
    proposal = client.get(
        f"/api/v1/decisions/{decision_id}/versions/1", headers=_headers("approver")
    )
    assert decision.status_code == proposal.status_code == 200
    approved = client.post(
        f"/api/v1/decisions/{decision_id}/approvals",
        headers=_headers(
            "approver",
            **{
                "Idempotency-Key": "handoff-approval-" + uuid4().hex,
                "If-Match": decision.headers["ETag"],
            },
        ),
        json=_approval_request(proposal.json()),
    )
    assert approved.status_code == 200, approved.text
    decision_service_app._run_background_pass(client.app, "decision-recheck")
    connection = client.app.state.connection_factory()
    try:
        handoff_id = str(
            connection.cursor()
            .execute("SELECT handoff_id FROM ops.handoff WHERE decision_id = ?", decision_id)
            .fetchone()[0]
        )
    finally:
        connection.close()
    return case_id, decision_id, handoff_id


def _decision_etag(client: TestClient, decision_id: str, token: str) -> str:
    response = client.get(f"/api/v1/decisions/{decision_id}", headers=_headers(token))
    assert response.status_code == 200, response.text
    return response.headers["ETag"]


def _finish_readback(
    client: TestClient, handoff_id: str, connections: Callable[[], mssql_python.Connection]
) -> None:
    now = datetime.now(UTC)
    connection = connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?", handoff_id)
            .fetchone()
        )
        assert row is not None
        if row[0] is not None:
            connection.cursor().execute(
                "UPDATE ops.handoff SET issued_at = ?, valid_until = ?, readback_deadline = ?, "
                "next_poll_at = ? WHERE handoff_id = ?",
                now - timedelta(minutes=3),
                now - timedelta(minutes=2),
                now - timedelta(minutes=1),
                now - timedelta(minutes=1),
                handoff_id,
            )
            connection.commit()
    finally:
        connection.close()

    decision_service_app._run_background_pass(client.app, "readback")
    connection = connections()
    try:
        row = (
            connection.cursor()
            .execute("SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?", handoff_id)
            .fetchone()
        )
        assert row is not None
        assert row[0] is None
    finally:
        connection.close()


def test_handoff_expiry_reconciliation_confirmation_and_role_checks(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> None:
    client = _client(decision_service_sql_connections, decision_types, protocol_connectors)
    case_id, decision_id, handoff_id = _issue_handoff(
        client,
        unit_sql_connections,
        sql_connections,
        decision_types,
        f"m28b2-expiry:{uuid4().hex}",
    )

    assert (
        client.get(
            f"/api/v1/decisions/{decision_id}/handoff", headers=_headers("committer")
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/v1/decisions/{decision_id}/handoff", headers=_headers("approver")
        ).status_code
        == 200
    )
    assert (
        client.get(
            f"/api/v1/decisions/{decision_id}/handoff", headers=_headers("outside")
        ).status_code
        == 404
    )

    denied_requests = [
        ("get", f"/api/v1/decisions/{decision_id}/handoff", None),
        ("get", f"/api/v1/decisions/{decision_id}/reconciliation", None),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/reasons",
            {"handoffId": handoff_id, "reason": "Denied reason."},
        ),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
            {"handoffId": handoff_id, "outcome": "closed", "reason": "Denied disposition."},
        ),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/confirmations",
            {"handoffId": handoff_id, "outcome": "nothing-committed"},
        ),
        ("post", f"/api/v1/cases/{case_id}/closures", {"reason": "Denied closure."}),
    ]
    for index, (method, path, body) in enumerate(denied_requests):
        correlation_id = new_id(IdPrefix.CORRELATION)
        headers = _headers(
            "reader",
            **{
                "Idempotency-Key": "role-check-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "reader"),
                "X-Correlation-Id": correlation_id,
            },
        )
        response = (
            client.get(path, headers=headers)
            if method == "get"
            else client.post(path, headers=headers, json=body)
        )
        assert response.status_code == 403, response.text
        assert response.json()["type"] == "urn:problem:forbidden"
        audit = sql_connections()
        try:
            assert (
                audit.cursor()
                .execute(
                    "SELECT 1 FROM log.audit_record WHERE event_type = N'access.denied' "
                    "AND correlation_id = ?",
                    correlation_id,
                )
                .fetchone()
                is not None
            ), index
        finally:
            audit.close()

    outside_requests = [
        ("get", f"/api/v1/decisions/{decision_id}/handoff", None),
        ("get", f"/api/v1/decisions/{decision_id}/reconciliation", None),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/reasons",
            {"handoffId": handoff_id, "reason": "Outside-unit reason."},
        ),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
            {"handoffId": handoff_id, "outcome": "closed", "reason": "Outside-unit disposition."},
        ),
        (
            "post",
            f"/api/v1/decisions/{decision_id}/reconciliation/confirmations",
            {"handoffId": handoff_id, "outcome": "nothing-committed"},
        ),
        ("post", f"/api/v1/cases/{case_id}/closures", {"reason": "Outside-unit closure."}),
    ]
    for method, path, body in outside_requests:
        headers = _headers(
            "outside",
            **{
                "Idempotency-Key": "outside-unit-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "committer"),
            },
        )
        response = (
            client.get(path, headers=headers)
            if method == "get"
            else client.post(path, headers=headers, json=body)
        )
        assert response.status_code == 404, response.text

    now = datetime.now(UTC)
    connection = decision_service_sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE ops.handoff SET issued_at = ?, valid_until = ?, readback_deadline = ?, "
            "next_poll_at = ? "
            "WHERE handoff_id = ?",
            now - timedelta(minutes=3),
            now - timedelta(minutes=2),
            now - timedelta(minutes=1),
            now - timedelta(minutes=1),
            handoff_id,
        )
        connection.commit()
    finally:
        connection.close()
    assert (
        client.get(
            f"/api/v1/decisions/{decision_id}/handoff", headers=_headers("committer")
        ).status_code
        == 404
    )

    decision_service_app._run_background_pass(client.app, "readback")
    reconciliation = client.get(
        f"/api/v1/decisions/{decision_id}/reconciliation", headers=_headers("committer")
    )
    assert reconciliation.status_code == 200, reconciliation.text
    assert reconciliation.json()["outcome"] == "outcome-unknown"
    confirmation = client.post(
        f"/api/v1/decisions/{decision_id}/reconciliation/confirmations",
        headers=_headers(
            "committer",
            **{
                "Idempotency-Key": "confirm-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "committer"),
            },
        ),
        json={"handoffId": handoff_id, "outcome": "nothing-committed"},
    )
    assert confirmation.status_code == 200, confirmation.text
    _finish_readback(client, handoff_id, decision_service_sql_connections)


def test_unknown_reconciliation_roles_and_escalation_owner_disposition(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> None:
    client = _client(decision_service_sql_connections, decision_types, protocol_connectors)
    case_id, decision_id, handoff_id = _issue_handoff(
        client,
        unit_sql_connections,
        sql_connections,
        decision_types,
        f"m28b2-not-verified:{uuid4().hex}",
    )
    now = datetime.now(UTC)
    connection = decision_service_sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE ops.handoff SET issued_at = ?, valid_until = ?, readback_deadline = ?, "
            "next_poll_at = ? WHERE handoff_id = ?",
            now - timedelta(minutes=3),
            now - timedelta(minutes=2),
            now - timedelta(minutes=1),
            now - timedelta(minutes=1),
            handoff_id,
        )
        connection.commit()
    finally:
        connection.close()

    decision_service_app._run_background_pass(client.app, "readback")
    for token in ("committer", "approver", "owner", "auditor"):
        reconciliation = client.get(
            f"/api/v1/decisions/{decision_id}/reconciliation", headers=_headers(token)
        )
        assert reconciliation.status_code == 200, (token, reconciliation.text)
        assert reconciliation.json()["outcome"] == "outcome-unknown"

    disposition = client.post(
        f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
        headers=_headers(
            "owner",
            **{
                "Idempotency-Key": "not-verified-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "committer"),
            },
        ),
        json={
            "handoffId": handoff_id,
            "outcome": "not-verified",
            "reason": "The outcome remains unknown.",
        },
    )
    assert disposition.status_code == 200, disposition.text
    assert disposition.json()["state"] == "Closed"
    connection = decision_service_sql_connections()
    try:
        assert tuple(
            connection.cursor()
            .execute("SELECT state, outcome FROM ops.[case] WHERE case_id = ?", case_id)
            .fetchone()
        ) == ("Closed", "not-verified")
    finally:
        connection.close()
    _finish_readback(client, handoff_id, decision_service_sql_connections)


def test_deviation_reason_disposition_and_withheld_handoff_source(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> None:
    client = _client(decision_service_sql_connections, decision_types, protocol_connectors)
    object_id = f"m28b2-deviation:{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    source = object_id
    submission = _protocol_submission(object_id)
    submission["citations"] = [
        {"source": source, "version": "1", "hash": "sha256:" + (uuid4().hex * 2)}
    ]
    submission["options"][0]["values"][0]["source"] = source
    submission["options"][0]["values"][0]["sourceVersion"] = "1"
    _case_id, decision_id = _queued_decision(
        unit_sql_connections,
        decision_types,
        submission=submission,
        now=datetime.now(UTC),
    )
    approver = _headers("high-approver")
    decision = client.get(f"/api/v1/decisions/{decision_id}", headers=approver)
    proposal = client.get(f"/api/v1/decisions/{decision_id}/versions/1", headers=approver)
    assert decision.status_code == proposal.status_code == 200
    approved = client.post(
        f"/api/v1/decisions/{decision_id}/approvals",
        headers=_headers(
            "high-approver",
            **{
                "Idempotency-Key": "deviation-approval-" + uuid4().hex,
                "If-Match": decision.headers["ETag"],
            },
        ),
        json=_approval_request(proposal.json()),
    )
    assert approved.status_code == 200, approved.text

    decision_service_app._run_background_pass(client.app, "decision-recheck")
    connection = decision_service_sql_connections()
    try:
        handoff_id = str(
            connection.cursor()
            .execute("SELECT handoff_id FROM ops.handoff WHERE decision_id = ?", decision_id)
            .fetchone()[0]
        )
        connection.cursor().execute(
            "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
            datetime.now(UTC) - timedelta(seconds=1),
            handoff_id,
        )
        connection.commit()
    finally:
        connection.close()
    evidence_connection = sql_connections()
    try:
        evidence_connection.cursor().execute(
            "UPDATE log.evidence_item SET data_class = 'DC3' WHERE hash = ?",
            submission["citations"][0]["hash"],
        )
        evidence_connection.commit()
    finally:
        evidence_connection.close()
    handoff = client.get(f"/api/v1/decisions/{decision_id}/handoff", headers=_headers("committer"))
    assert handoff.status_code == 200, handoff.text
    assert handoff.json()["change"][0] == {
        "object": object_id,
        "field": "plannedEffort",
        "withheld": True,
    }

    _sample_commit(
        sample_committer_sql_connections,
        object_id=object_id,
        value=7,
        handoff_id=handoff_id,
    )
    decision_service_app._run_background_pass(client.app, "readback")
    reconciliation = client.get(
        f"/api/v1/decisions/{decision_id}/reconciliation", headers=_headers("committer")
    )
    assert reconciliation.status_code == 200, reconciliation.text
    assert reconciliation.json()["outcome"] == "committed-with-deviation"
    assert reconciliation.json()["candidates"][0]["changedFields"][0] == {
        "object": object_id,
        "field": "plannedEffort",
        "withheld": True,
    }

    reason = client.post(
        f"/api/v1/decisions/{decision_id}/reconciliation/reasons",
        headers=_headers(
            "committer",
            **{
                "Idempotency-Key": "reason-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "committer"),
            },
        ),
        json={"handoffId": handoff_id, "reason": "The stored value differs."},
    )
    assert reason.status_code == 200, reason.text
    accepted_disposition = {
        "handoffId": handoff_id,
        "outcome": "accepted",
        "reason": "Accept the deviation.",
    }
    client.app.state.rule_evaluator = None
    not_ready = client.post(
        f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
        headers=_headers(
            "high-approver",
            **{
                "Idempotency-Key": "disposition-not-ready-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "approver"),
            },
        ),
        json=accepted_disposition,
    )
    assert not_ready.status_code == 503, not_ready.text
    client.app.state.rule_evaluator = _Rules()
    disposition = client.post(
        f"/api/v1/decisions/{decision_id}/reconciliation/dispositions",
        headers=_headers(
            "high-approver",
            **{
                "Idempotency-Key": "disposition-" + uuid4().hex,
                "If-Match": _decision_etag(client, decision_id, "approver"),
            },
        ),
        json=accepted_disposition,
    )
    assert disposition.status_code == 200, disposition.text
    version = client.get(
        f"/api/v1/decisions/{decision_id}/versions/1", headers=_headers("approver")
    )
    assert version.status_code == 200, version.text
    assert version.json()["handoff"]["change"][0]["withheld"] is True
    assert version.json()["reconciliations"][0]["outcome"] == "committed-with-deviation"
    assert version.json()["reconciliations"][0]["candidates"][0]["changedFields"][0] == {
        "object": object_id,
        "field": "plannedEffort",
        "withheld": True,
    }
    _finish_readback(client, handoff_id, decision_service_sql_connections)


def test_case_closure_is_idempotent_and_cancels_actions(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    protocol_connectors: Any,
) -> None:
    client = _client(decision_service_sql_connections, decision_types, protocol_connectors)
    object_id = f"m28b2-closure:{uuid4().hex}"
    case_id, decision_id, handoff_id = _issue_handoff(
        client, unit_sql_connections, sql_connections, decision_types, object_id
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

    headers = _headers("owner", **{"Idempotency-Key": "closure-" + uuid4().hex})
    first = client.post(
        f"/api/v1/cases/{case_id}/closures",
        headers=headers,
        json={"reason": "Continue through existing procedures."},
    )
    repeated = client.post(
        f"/api/v1/cases/{case_id}/closures",
        headers=headers,
        json={"reason": "Continue through existing procedures."},
    )
    assert first.status_code == repeated.status_code == 200
    assert first.json() == repeated.json()
    assert first.json()["state"] == "Closed"
    assert first.json()["outcome"] == "handled-outside"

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
            .execute("SELECT invalidated_at FROM ops.handoff WHERE handoff_id = ?", handoff_id)
            .fetchone()[0]
            is not None
        )
        assert (
            connection.cursor()
            .execute(
                "SELECT reason FROM ops.action_cancellation WHERE action_id = ?", action.action_id
            )
            .fetchone()[0]
            == "handled-outside"
        )
    finally:
        connection.close()
    _finish_readback(client, handoff_id, decision_service_sql_connections)
