"""Exercise Decision Log route role checks against the inner-loop database."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import actors, evidence, holds
from critical_path.decision_log.writer import AuditWriter
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient


@pytest.mark.integration
@pytest.mark.parametrize(
    ("operation", "role", "method", "path"),
    [
        ("getEvidence", "Auditor", "GET", "evidence"),
        ("listAuditRecords", "Auditor", "GET", "records"),
        ("listAuditRecords", "HelloApprover", "GET", "records"),
        ("startAuditExport", "Auditor", "POST", "start-export"),
        ("getAuditExport", "Auditor", "GET", "get-export"),
        ("getLatestVerification", "Auditor", "GET", "verification"),
        ("resolveActorReference", "Auditor", "GET", "resolve-actor"),
        ("eraseActorReference", "RecordsManager", "DELETE", "erase-actor"),
        ("setLegalHold", "RecordsManager", "POST", "set-hold"),
        ("releaseLegalHold", "RecordsManager", "DELETE", "release-hold"),
    ],
)
def test_decision_log_route_roles(
    operation: str,
    role: str,
    method: str,
    path: str,
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    correlation_id = new_id(IdPrefix.CORRELATION)
    client = TestClient(decision_service_app.create())

    class FakeUserValidator:
        roles = frozenset({role})

        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                f"person-{token}",
                self.roles,
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = FakeUserValidator()
    request_path, request_body, params = _route_request(path, decision_service_sql_connections)
    headers = {
        "Authorization": "Bearer " + "token",
        "X-Correlation-Id": correlation_id,
    }
    if path in {"start-export", "set-hold"}:
        headers["Idempotency-Key"] = f"{path}-{uuid4().hex}"
    allowed = client.request(
        method,
        request_path,
        headers=headers,
        json=request_body,
        params=params,
    )
    assert allowed.status_code not in {401, 403}, (operation, allowed.text)

    client.app.state.user_validator.roles = frozenset({"Reader"})
    denied_correlation = new_id(IdPrefix.CORRELATION)
    denied = client.request(
        method,
        request_path,
        headers={
            "Authorization": "Bearer " + "token",
            "X-Correlation-Id": denied_correlation,
            **(
                {"Idempotency-Key": f"denied-{path}-{uuid4().hex}"}
                if path in {"start-export", "set-hold"}
                else {}
            ),
        },
        json=request_body,
        params=params,
    )
    assert denied.status_code == 403, (operation, denied.status_code, denied.text)
    assert denied.json()["type"] == "urn:problem:forbidden"
    audit = sql_connections()
    try:
        recorded = (
            audit.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE event_type = N'access.denied' "
                "AND correlation_id = ?",
                denied_correlation,
            )
            .fetchone()
        )
        assert recorded is not None, operation
    finally:
        audit.close()


@pytest.mark.integration
def test_committer_without_another_role_is_denied_audit_record_listing(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    correlation_id = new_id(IdPrefix.CORRELATION)
    client = TestClient(decision_service_app.create())

    class FakeUserValidator:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "committer-only",
                frozenset({"HelloCommitter"}),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = FakeUserValidator()
    response = client.get(
        "/api/v1/log/records",
        headers={
            "Authorization": "Bearer " + "token",
            "X-Correlation-Id": correlation_id,
        },
    )
    assert response.status_code == 403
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
        )
    finally:
        audit.close()


def _route_request(
    path: str,
    connections: Callable[[], mssql_python.Connection],
) -> tuple[str, dict[str, object] | None, dict[str, str] | None]:
    if path == "evidence":
        connection = connections()
        try:
            hash_value = evidence.put(
                connection.cursor(),
                content={"test": "evidence"},
                kind="input-snapshot",
                data_class="DC1",
                access_attributes={"unit": "unit-a", "restrictions": []},
                case_id=None,
                decision_type=None,
                retention_rule="integration-retention",
                retain_until=datetime.now(UTC) + timedelta(days=1),
            )
            connection.commit()
        finally:
            connection.close()
        return f"/api/v1/evidence/{hash_value}", None, None
    if path == "records":
        return "/api/v1/log/records", None, None
    if path == "start-export":
        return "/api/v1/log/exports", {"scope": {"caseId": new_id(IdPrefix.CASE)}}, None
    if path == "get-export":
        return f"/api/v1/log/exports/{new_id(IdPrefix.AUDIT_EXPORT)}", None, None
    if path == "verification":
        return "/api/v1/log/verifications/latest", None, None
    if path in {"resolve-actor", "erase-actor"}:
        connection = connections()
        try:
            actor_ref = actors.reference_for(connection.cursor(), str(uuid4()))
            connection.commit()
        finally:
            connection.close()
        if path == "resolve-actor":
            return f"/api/v1/log/actor-references/{actor_ref}", None, None
        return f"/api/v1/log/actor-references/{actor_ref}", None, {"rule": "test-erasure"}
    if path == "set-hold":
        return "/api/v1/log/legal-holds", {"decisionType": "hello-decision"}, None
    if path == "release-hold":
        connection = connections()
        try:
            actor_ref = actors.reference_for(connection.cursor(), str(uuid4()))
            hold_id, _ = holds.set_hold(
                connection.cursor(),
                AuditWriter(SystemClock()),
                "decision-type",
                "hello-decision",
                {"type": "person", "ref": actor_ref},
                new_id(IdPrefix.CORRELATION),
            )
            connection.commit()
        finally:
            connection.close()
        return f"/api/v1/log/legal-holds/{hold_id}", None, None
    raise AssertionError(f"Unknown operation fixture: {path}")


@pytest.mark.integration
def test_evidence_without_clearance_is_denied_and_audited(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = decision_service_sql_connections()
    try:
        hash_value = evidence.put(
            connection.cursor(),
            content={"test": "restricted"},
            kind="input-snapshot",
            data_class="DC3",
            access_attributes={"unit": "unit-a", "restrictions": []},
            case_id=None,
            decision_type=None,
            retention_rule="integration-retention",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        )
        connection.commit()
    finally:
        connection.close()

    correlation_id = new_id(IdPrefix.CORRELATION)
    client = TestClient(decision_service_app.create())

    class LowClearanceAuditor:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "low-clearance-auditor",
                frozenset({"Auditor"}),
                {"unit": ("unit-a",), "clearance": "DC1"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = LowClearanceAuditor()
    response = client.get(
        f"/api/v1/evidence/{hash_value}",
        headers={
            "Authorization": "Bearer " + "token",
            "X-Correlation-Id": correlation_id,
        },
    )

    assert response.status_code == 403
    assert response.json()["type"] == "urn:problem:evidence-not-visible"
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
        )
    finally:
        audit.close()


@pytest.mark.integration
def test_deleted_evidence_returns_its_audit_record(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    expired_at = datetime.now(UTC) - timedelta(days=1)
    connection = decision_service_sql_connections()
    try:
        hash_value = evidence.put(
            connection.cursor(),
            content={"test": "expired"},
            kind="input-snapshot",
            data_class="DC1",
            access_attributes={"unit": "unit-a", "restrictions": []},
            case_id=None,
            decision_type=None,
            retention_rule="integration-retention",
            retain_until=expired_at,
        )
        connection.commit()
    finally:
        connection.close()

    retention = unit_sql_connections["retention-job"]()
    try:
        assert (
            evidence.delete_due(
                retention,
                AuditWriter(SystemClock()),
                datetime.now(UTC),
                100,
            )
            >= 1
        )
    finally:
        retention.close()

    client = TestClient(decision_service_app.create())

    class Auditor:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "evidence-auditor",
                frozenset({"Auditor"}),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.connection_factory = decision_service_sql_connections
    client.app.state.user_validator = Auditor()
    response = client.get(
        f"/api/v1/evidence/{hash_value}",
        headers={"Authorization": "Bearer " + "token"},
    )

    assert response.status_code == 200
    assert response.json()["eventType"] == "evidence.deleted"
    assert response.json()["evidence"] == [hash_value]
