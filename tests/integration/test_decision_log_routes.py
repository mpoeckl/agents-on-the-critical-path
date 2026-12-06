"""Exercise Decision Log route role checks against the inner-loop database."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from critical_path.actions import DecisionActionCancellations
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import actors, evidence, holds
from critical_path.decision_log.digests import FileDigestStore, generate_digest
from critical_path.decision_log.export import verify_bundle
from critical_path.decision_log.verification import store_result, verify
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, proposals, readback, runs
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.user_tokens import UserIdentity
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from decision_service import app as decision_service_app
from decision_service import routes as decision_service_routes
from decision_service.routes import audit_export_pass
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

from tests.integration.decision_test_support import agent_specifications, seed_protocol_record
from tests.integration.test_operational_decisions import _approve_and_hand_off, _protocol_submission

ROOT = Path(__file__).resolve().parents[2]
_DECISION_ACTOR = {"type": "workload", "ref": "decision-service"}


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
    if path == "set-hold":
        released = client.delete(
            f"/api/v1/log/legal-holds/{allowed.json()['holdId']}",
            headers={
                "Authorization": "Bearer " + "token",
                "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
            },
        )
        assert released.status_code == 204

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
        return "/api/v1/log/legal-holds", {"caseId": new_id(IdPrefix.CASE)}, None
    if path == "release-hold":
        connection = connections()
        try:
            actor_ref = actors.reference_for(connection.cursor(), str(uuid4()))
            hold_id, _ = holds.set_hold(
                connection.cursor(),
                AuditWriter(SystemClock()),
                "case",
                new_id(IdPrefix.CASE),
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


@pytest.mark.integration
def test_hidden_citation_masks_proposal_content_and_blocks_eligibility(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    client = TestClient(decision_service_app.create())
    decision_types = client.app.state.decision_types
    config = decision_types[("hello-decision", 1)]
    client.app.state.connection_factory = decision_service_sql_connections
    approver_id = str(uuid4())

    class ProposalUserValidator:
        low_clearance = False

        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                str(uuid4()) if self.low_clearance else approver_id,
                frozenset({"HelloApprover"}),
                {
                    "unit": ("unit-a",),
                    "clearance": "DC1" if self.low_clearance else "DC2",
                },
                datetime.now(UTC) + timedelta(minutes=2),
            )

    user_validator = ProposalUserValidator()
    client.app.state.user_validator = user_validator
    correlation_id = new_id(IdPrefix.CORRELATION)
    workflow = workflow_host_sql_connections()
    try:
        case_id = cases.open_case(
            workflow.cursor(),
            AuditWriter(SystemClock()),
            SystemClock(),
            "hello-decision@1",
            "unit-a",
            correlation_id,
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        workflow.commit()
    finally:
        workflow.close()

    service = decision_service_sql_connections()
    try:
        run_id, _token = runs.open_run(
            service.cursor(),
            AuditWriter(SystemClock()),
            SystemClock(),
            LocalRunTokenKeys.generate("local", "integration"),
            case_id,
            config,
            "hello-request@1",
            "hello-explorer@1",
            {},
            _DECISION_ACTOR,
            decision_types=decision_types,
        )
        service.commit()
    finally:
        service.close()

    gateway = unit_sql_connections["tool-gateway"]()
    try:
        gateway.cursor().execute(
            "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
            "VALUES (?, N'DC2', N'[]')",
            run_id,
        )
        gateway.commit()
    finally:
        gateway.close()

    submission = json.loads(
        (ROOT / "contracts/decision/examples/proposal-version.json").read_text(encoding="utf-8")
    )
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    source = "src:guidance-12"
    source_version = "4"
    submission["citations"][0]["source"] = source
    submission["citations"][0]["version"] = source_version
    submission["options"][0]["rationale"]["citations"] = [f"{source}@{source_version}"]
    submission["options"][0]["values"][0]["source"] = source
    submission["options"][0]["values"][0]["sourceVersion"] = source_version
    evidence_connection = decision_service_sql_connections()
    try:
        submission["citations"][0]["hash"] = evidence.put(
            evidence_connection.cursor(),
            content={"source": source, "restricted": True},
            kind="cited-excerpt",
            data_class="DC1",
            access_attributes={"unit": "unit-a", "restrictions": ["restricted-source"]},
            case_id=case_id,
            decision_type="hello-decision",
            retention_rule="integration-retention",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        )
        proposal = proposals.submit(
            evidence_connection,
            run_id=run_id,
            submission=submission,
            decision_types=decision_types,
            agents=agent_specifications(),
            contracts_dir=ROOT / "contracts",
            writer=AuditWriter(SystemClock()),
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(AuditWriter(SystemClock())),
        )
    finally:
        evidence_connection.close()
    decision_id = proposal["decisionId"]
    approver_headers = {"Authorization": "Bearer " + "approver"}

    visible_label = client.get(
        f"/api/v1/decisions/{decision_id}/versions/1",
        headers=approver_headers,
    )
    assert visible_label.status_code == 200
    represented = visible_label.json()
    assert represented["contentHash"] == proposal["contentHash"]
    assert represented["citations"] == [{"withheld": True}]
    assert represented["options"][0]["rationale"] == {"withheld": True}
    assert represented["options"][0]["values"] == [{"withheld": True}]

    user_validator.low_clearance = True
    low_label = client.get(
        f"/api/v1/decisions/{decision_id}/versions/1",
        headers={"Authorization": "Bearer " + "token"},
    )
    user_validator.low_clearance = False
    assert low_label.status_code == 200
    assert low_label.json()["contentHash"] == proposal["contentHash"]
    assert low_label.json()["options"] == [
        {"optionId": "OPT-1", "withheld": True},
        {"optionId": "OPT-2", "withheld": True},
    ]

    decision = client.get(f"/api/v1/decisions/{decision_id}", headers=approver_headers)
    assert decision.status_code == 200
    approval = client.post(
        f"/api/v1/decisions/{decision_id}/approvals",
        headers={
            **approver_headers,
            "Idempotency-Key": "hidden-citation-" + uuid4().hex,
            "If-Match": decision.headers["ETag"],
        },
        json={
            "version": 1,
            "contentHash": proposal["contentHash"],
            "selectedOption": "OPT-1",
            "acknowledgements": [],
            "reason": "The option is appropriate.",
        },
    )
    assert approval.status_code == 403
    assert approval.json()["type"] == "urn:problem:not-eligible"
    assigned = client.get("/api/v1/decisions?assignedTo=me", headers=approver_headers)
    assert assigned.status_code == 200
    assert decision_id not in {item["decisionId"] for item in assigned.json()["items"]}
    audit = sql_connections()
    try:
        refused = (
            audit.cursor()
            .execute(
                "SELECT 1 FROM log.audit_record WHERE event_type = N'access.denied' "
                "AND decision_id = ? AND outcome = N'not-eligible'",
                decision_id,
            )
            .fetchone()
        )
        assert refused is not None
    finally:
        audit.close()


def _create_proposed_decision(
    unit: str,
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> tuple[str, str]:
    decision_types = decision_service_app.create().state.decision_types
    config = decision_types[("hello-decision", 1)]
    correlation_id = new_id(IdPrefix.CORRELATION)
    workflow = workflow_host_sql_connections()
    try:
        case_id = cases.open_case(
            workflow.cursor(),
            AuditWriter(SystemClock()),
            SystemClock(),
            "hello-decision@1",
            unit,
            correlation_id,
            (),
            {"type": "workload", "ref": "workflow-host"},
        )
        workflow.commit()
    finally:
        workflow.close()

    service = decision_service_sql_connections()
    try:
        run_id, _token = runs.open_run(
            service.cursor(),
            AuditWriter(SystemClock()),
            SystemClock(),
            LocalRunTokenKeys.generate("local", "integration"),
            case_id,
            config,
            "hello-request@1",
            "hello-explorer@1",
            {},
            _DECISION_ACTOR,
            decision_types=decision_types,
        )
        service.commit()
    finally:
        service.close()

    gateway = unit_sql_connections["tool-gateway"]()
    try:
        gateway.cursor().execute(
            "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) "
            "VALUES (?, N'DC2', N'[]')",
            run_id,
        )
        gateway.commit()
    finally:
        gateway.close()

    submission = json.loads(
        (ROOT / "contracts/decision/examples/proposal-version.json").read_text(encoding="utf-8")
    )
    for field in ("decisionId", "runId", "version", "contentHash", "label", "status"):
        submission.pop(field, None)
    citation = submission["citations"][0]
    evidence_connection = decision_service_sql_connections()
    try:
        citation["hash"] = evidence.put(
            evidence_connection.cursor(),
            content={"source": citation["source"]},
            kind="cited-excerpt",
            data_class="DC1",
            access_attributes={"unit": unit, "restrictions": []},
            case_id=case_id,
            decision_type="hello-decision",
            retention_rule="integration-retention",
            retain_until=datetime.now(UTC) + timedelta(days=1),
        )
        proposal = proposals.submit(
            evidence_connection,
            run_id=run_id,
            submission=submission,
            decision_types=decision_types,
            agents=agent_specifications(),
            contracts_dir=ROOT / "contracts",
            writer=AuditWriter(SystemClock()),
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(AuditWriter(SystemClock())),
        )
    finally:
        evidence_connection.close()
    return case_id, str(proposal["decisionId"])


def _approve_proposed_decision(
    client: TestClient,
    decision_id: str,
    approver_token: str,
    sql_connections: Callable[[], mssql_python.Connection],
) -> str:
    headers = {"Authorization": "Bearer " + approver_token}
    decision = client.get(f"/api/v1/decisions/{decision_id}", headers=headers)
    assert decision.status_code == 200
    proposal = client.get(f"/api/v1/decisions/{decision_id}/versions/1", headers=headers)
    assert proposal.status_code == 200
    response = client.post(
        f"/api/v1/decisions/{decision_id}/approvals",
        headers={
            **headers,
            "Idempotency-Key": "actor-reference-approval-" + uuid4().hex,
            "If-Match": decision.headers["ETag"],
        },
        json={
            "version": 1,
            "contentHash": proposal.json()["contentHash"],
            "selectedOption": "OPT-1",
            "acknowledgements": [],
            "reason": "The option is appropriate.",
        },
    )
    assert response.status_code == 200, response.text
    connection = sql_connections()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT actor_ref FROM ops.approval WHERE decision_id = ? "
                "AND version = 1 AND kind = N'approval' AND replaced_at IS NULL",
                decision_id,
            )
            .fetchone()
        )
        assert row is not None
        return str(row[0])
    finally:
        connection.close()


@pytest.mark.integration
def test_actor_reference_resolution_uses_auditor_approver_and_handoff_roles(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    protocol_connectors: ConnectorClient,
) -> None:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    object_ids = {
        "approver": str(uuid4()),
        "second-approver": str(uuid4()),
        "outsider": str(uuid4()),
        "committer": str(uuid4()),
        "auditor": str(uuid4()),
    }

    class ActorReferenceUsers:
        def validate(self, token: str) -> UserIdentity:
            roles_and_units = {
                "approver": ({"HelloApprover"}, "unit-a"),
                "second-approver": ({"HelloApprover"}, "unit-a"),
                "outsider": ({"HelloApprover"}, "unit-b"),
                "committer": ({"HelloCommitter"}, "unit-a"),
                "unit-7-committer": ({"HelloCommitter"}, "unit-7"),
                "auditor": ({"Auditor"}, "unit-a"),
            }
            roles, unit = roles_and_units[token]
            return UserIdentity(
                object_ids.get(token, "handoff-committer"),
                frozenset(roles),
                {"unit": (unit,), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.user_validator = ActorReferenceUsers()
    case_id, decision_id = _create_proposed_decision(
        "unit-a",
        decision_service_sql_connections,
        workflow_host_sql_connections,
        unit_sql_connections,
    )
    actor_ref = _approve_proposed_decision(client, decision_id, "approver", sql_connections)

    def resolve(token: str, reference: str, *, allowed: bool) -> str | None:
        correlation_id = new_id(IdPrefix.CORRELATION)
        response = client.get(
            f"/api/v1/log/actor-references/{reference}",
            headers={
                "Authorization": "Bearer " + token,
                "X-Correlation-Id": correlation_id,
            },
        )
        if allowed:
            assert response.status_code == 200, response.text
            return response.json()["directoryObjectId"]
        assert response.status_code == 403
        assert response.json()["type"] == "urn:problem:forbidden"
        audit = sql_connections()
        try:
            denied = (
                audit.cursor()
                .execute(
                    "SELECT 1 FROM log.audit_record WHERE event_type = N'access.denied' "
                    "AND correlation_id = ?",
                    correlation_id,
                )
                .fetchone()
            )
            assert denied is not None
        finally:
            audit.close()
        return None

    assert resolve("auditor", actor_ref, allowed=True) == object_ids["approver"]
    assert resolve("second-approver", actor_ref, allowed=True) == object_ids["approver"]
    assert resolve("outsider", actor_ref, allowed=False) is None
    assert resolve("committer", actor_ref, allowed=False) is None

    object_id = f"actor-reference-{uuid4().hex}"
    seed_protocol_record(sql_connections, object_id)
    now = datetime.now(UTC)
    handoff_case, handoff_decision, _, handoff, cancellations = _approve_and_hand_off(
        unit_sql_connections,
        client.app.state.decision_types,
        object_id=object_id,
        now=now,
        submission=_protocol_submission(object_id),
        connectors=protocol_connectors,
    )
    assert handoff_case != case_id
    approval = (
        sql_connections()
        .cursor()
        .execute(
            "SELECT actor_ref FROM ops.approval WHERE decision_id = ? "
            "AND version = 1 AND kind = N'approval' AND replaced_at IS NULL",
            handoff_decision,
        )
        .fetchone()
    )
    assert approval is not None
    handoff_actor_ref = str(approval[0])
    mapping = (
        sql_connections()
        .cursor()
        .execute(
            "SELECT directory_object_id FROM log.actor_mapping WHERE actor_ref = ?",
            handoff_actor_ref,
        )
        .fetchone()
    )
    assert mapping is not None
    assert resolve("unit-7-committer", handoff_actor_ref, allowed=True) == str(mapping[0])

    handoff_connection = unit_sql_connections["decision-service"]()
    try:
        deadline = (
            handoff_connection.cursor()
            .execute(
                "SELECT readback_deadline FROM ops.handoff WHERE handoff_id = ?",
                handoff["handoffId"],
            )
            .fetchone()[0]
        )
        poll_time = deadline + timedelta(seconds=1)
        readback.poll_due(
            handoff_connection,
            AuditWriter(SystemClock()),
            decision_types=client.app.state.decision_types,
            connectors=protocol_connectors,
            cancellations=cancellations,
            now=poll_time,
        )
        pending = (
            handoff_connection.cursor()
            .execute(
                "SELECT next_poll_at FROM ops.handoff WHERE handoff_id = ?",
                handoff["handoffId"],
            )
            .fetchone()
        )
        assert pending is not None and pending[0] is None
    finally:
        handoff_connection.close()

    audit = sql_connections()
    try:
        resolved = (
            audit.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record "
                "WHERE event_type = N'actor-reference.resolved' "
                "AND subject_ref IN (?, ?)",
                actor_ref,
                handoff_actor_ref,
            )
            .fetchone()
        )
        assert resolved is not None
        assert int(resolved[0]) == 3
    finally:
        audit.close()


@pytest.mark.integration
def test_legal_hold_blocks_erasure_until_released(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    object_ids = {
        "approver": str(uuid4()),
        "records-manager": str(uuid4()),
        "auditor": str(uuid4()),
    }

    class HoldUsers:
        def validate(self, token: str) -> UserIdentity:
            roles = {
                "approver": {"HelloApprover"},
                "records-manager": {"RecordsManager"},
                "auditor": {"Auditor"},
            }
            return UserIdentity(
                object_ids[token],
                frozenset(roles[token]),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.user_validator = HoldUsers()
    case_id, decision_id = _create_proposed_decision(
        "unit-a",
        decision_service_sql_connections,
        workflow_host_sql_connections,
        unit_sql_connections,
    )
    actor_ref = _approve_proposed_decision(client, decision_id, "approver", sql_connections)
    manager_authorization = "Bearer " + "records-manager"
    manager_headers = {
        "Authorization": manager_authorization,
        "Idempotency-Key": "hold-case-" + uuid4().hex,
        "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
    }
    hold = client.post(
        "/api/v1/log/legal-holds",
        headers=manager_headers,
        json={"caseId": case_id},
    )
    assert hold.status_code == 201, hold.text
    hold_id = hold.json()["holdId"]

    blocked = client.delete(
        f"/api/v1/log/actor-references/{actor_ref}?rule=integration-erasure",
        headers={"Authorization": manager_authorization},
    )
    assert blocked.status_code == 409
    assert blocked.json()["type"] == "urn:problem:legal-hold"

    released = client.delete(
        f"/api/v1/log/legal-holds/{hold_id}",
        headers={
            "Authorization": manager_authorization,
            "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
        },
    )
    assert released.status_code == 204
    erased = client.delete(
        f"/api/v1/log/actor-references/{actor_ref}?rule=integration-erasure",
        headers={
            "Authorization": manager_authorization,
            "X-Correlation-Id": new_id(IdPrefix.CORRELATION),
        },
    )
    assert erased.status_code == 204

    resolved = client.get(
        f"/api/v1/log/actor-references/{actor_ref}",
        headers={"Authorization": "Bearer " + "auditor"},
    )
    assert resolved.status_code == 404
    assert resolved.json()["type"] == "urn:problem:not-found"

    audit = sql_connections()
    try:
        records = (
            audit.cursor()
            .execute(
                "SELECT event_type, outcome, subject_ref FROM log.audit_record "
                "WHERE case_id = ? AND event_type IN "
                "(N'legal-hold.set', N'legal-hold.released') "
                "UNION ALL "
                "SELECT event_type, outcome, subject_ref FROM log.audit_record "
                "WHERE subject_ref = ? AND event_type = N'actor-reference.erased'",
                case_id,
                actor_ref,
            )
            .fetchall()
        )
        assert {(str(row[0]), str(row[1]), str(row[2])) for row in records} == {
            ("legal-hold.set", "set", hold_id),
            ("legal-hold.released", "released", hold_id),
            ("actor-reference.erased", "erased:integration-erasure", actor_ref),
        }
    finally:
        audit.close()


@pytest.mark.integration
def test_approver_lists_records_only_for_eligible_decisions(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections
    approver_id = str(uuid4())

    class Approver:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                approver_id,
                frozenset({"HelloApprover"}),
                {"unit": ("unit-a",), "clearance": "DC2"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.user_validator = Approver()
    _case_id, own_decision = _create_proposed_decision(
        "unit-a",
        decision_service_sql_connections,
        workflow_host_sql_connections,
        unit_sql_connections,
    )
    _other_case_id, other_decision = _create_proposed_decision(
        "unit-b",
        decision_service_sql_connections,
        workflow_host_sql_connections,
        unit_sql_connections,
    )
    own_records = client.get(
        "/api/v1/log/records",
        headers={"Authorization": "Bearer " + "approver"},
        params={"decisionId": own_decision},
    )
    assert own_records.status_code == 200
    assert own_records.json()["items"]
    assert {record["decisionId"] for record in own_records.json()["items"]} == {own_decision}

    other_records = client.get(
        "/api/v1/log/records",
        headers={"Authorization": "Bearer " + "approver"},
        params={"decisionId": other_decision},
    )
    assert other_records.status_code == 200
    assert other_records.json()["items"] == []


@pytest.mark.integration
def test_case_export_completes_with_verified_signed_bundle(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    verifier_sql_connection: mssql_python.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case_id, _decision_id = _create_proposed_decision(
        "unit-a",
        decision_service_sql_connections,
        workflow_host_sql_connections,
        unit_sql_connections,
    )
    digest_directory = tmp_path / "digests"
    digest_store = FileDigestStore(digest_directory)
    database = sql_connections()
    try:
        digest_store.put(generate_digest(database.cursor()))
    finally:
        database.close()
    verification = verify(verifier_sql_connection.cursor(), digest_store, SystemClock())
    assert verification.passed
    store_result(verifier_sql_connection.cursor(), verification)

    private_key = Ed25519PrivateKey.generate()
    key_path = tmp_path / "audit-export-key"
    key_path.write_bytes(
        private_key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setenv("DIGEST_STORE_DIRECTORY", str(digest_directory))
    monkeypatch.setenv("AUDIT_EXPORT_KEY_FILE", str(key_path))
    monkeypatch.setenv("AUDIT_EXPORT_KEY_ID", "integration-key")

    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections

    class Auditor:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "export-auditor",
                frozenset({"Auditor"}),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.user_validator = Auditor()
    started = client.post(
        "/api/v1/log/exports",
        headers={
            "Authorization": "Bearer " + "auditor",
            "Idempotency-Key": "completed-export-" + uuid4().hex,
        },
        json={"scope": {"caseId": case_id}},
    )
    assert started.status_code == 202
    export_id = started.json()["exportId"]

    for _ in range(10):
        audit_export_pass(client.app)
        exported = client.get(
            f"/api/v1/log/exports/{export_id}",
            headers={"Authorization": "Bearer " + "auditor"},
        )
        if exported.json()["status"] != "pending":
            break
    assert exported.json()["status"] == "completed"
    bundle = exported.json()["bundle"]
    schemas = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (ROOT / "contracts").rglob("*.schema.json")
    ]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    export_schema = next(
        schema for schema in schemas if schema["$id"] == "urn:schema:audit-export:1"
    )
    Draft202012Validator(export_schema, registry=registry).validate(bundle)
    assert verify_bundle(bundle, private_key.public_key()) == []


@pytest.mark.integration
def test_export_fails_when_verification_is_unavailable(
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(decision_service_routes, "latest_result", lambda cursor: None)
    client = TestClient(decision_service_app.create())
    client.app.state.connection_factory = decision_service_sql_connections

    class Auditor:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "unverified-export-auditor",
                frozenset({"Auditor"}),
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client.app.state.user_validator = Auditor()
    started = client.post(
        "/api/v1/log/exports",
        headers={
            "Authorization": "Bearer " + "auditor",
            "Idempotency-Key": "unverified-export-" + uuid4().hex,
        },
        json={"scope": {"caseId": new_id(IdPrefix.CASE)}},
    )
    assert started.status_code == 202
    export_id = started.json()["exportId"]

    for _ in range(10):
        audit_export_pass(client.app)
        exported = client.get(
            f"/api/v1/log/exports/{export_id}",
            headers={"Authorization": "Bearer " + "auditor"},
        )
        if exported.json()["status"] != "pending":
            break
    assert exported.json() == {
        "status": "failed",
        "failure": "verification-unavailable",
    }
