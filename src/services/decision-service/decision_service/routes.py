"""Decision API and run registration routes, sections 10.3, 10.5 and 10.7."""

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Callable
from contextlib import ExitStack, closing, suppress
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import urlencode

import yaml  # type: ignore[import-untyped]
from critical_path.actions import DecisionActionCancellations
from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.specifications import AgentSpecification
from critical_path.connectors import Query as ConnectorQuery
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError, RecordedRefusal
from critical_path.core.idempotency import (
    IdempotencyScope,
    StoredResponse,
    caller_hash,
    claim,
    is_valid_key,
    release,
    request_hash,
    store_response,
)
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.core.outcomes import is_outcome_code
from critical_path.decision_log import access, actors, evidence, export, holds
from critical_path.decision_log.digests import FileDigestStore
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.verification import latest_result, records_from_rows
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import (
    approvals,
    closures,
    events,
    proposals,
    reconciliation_commands,
    routing,
    runs,
    supersession,
    switches,
)
from critical_path.decisions.interfaces import RuleEvaluator
from critical_path.security.labels import DataClass, Label
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.scope import AccessScope, can_see, scope_from_identity
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from critical_path.service.auth import require_service, require_user
from critical_path.telemetry import correlation
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .paging import decode_cursor, encode_cursor, filter_digest, page_size

api_router = APIRouter()
internal_router = APIRouter()
_USER_AUTH = Depends(require_user)
_RUN_OPEN_AUTH = Depends(require_service("run.open"))
_RUN_RENEW_AUTH = Depends(require_service("run.renew"))
_RUN_SUBMIT_AUTH = Depends(require_service("run.submit"))
_RUN_REQUESTS_AUTH = Depends(require_service("run.requests"))
_OBJECTS_REPORT_AUTH = Depends(require_service("objects.report"))
_SOURCES_REPORT_AUTH = Depends(require_service("sources.report"))

_API_ROLE_REQUIREMENTS = {
    "listCases": ("Reader",),
    "getCase": ("Reader",),
    "listCaseActions": ("Reader",),
    "getAction": ("Reader",),
    "getRun": ("Reader",),
    "getRunTrace": ("Approver", "Auditor", "Operator"),
    "listDecisions": ("Reader",),
    "getDecision": ("Reader",),
    "getProposalVersion": ("Approver", "Escalation owner", "Auditor"),
    "getHandoff": ("Committer", "Approver"),
    "getReconciliation": ("Committer", "Approver", "Escalation owner", "Auditor"),
    "recordReconciliationReason": ("Committer",),
    "recordReconciliationDisposition": ("Approver", "Escalation owner"),
    "confirmReconciliation": ("Committer",),
    "closeCase": ("Escalation owner",),
    "getEvidence": ("Approver", "Auditor"),
    "listAuditRecords": ("Auditor", "Approver", "Records manager"),
    "startAuditExport": ("Auditor",),
    "getAuditExport": ("Auditor",),
    "getLatestVerification": ("Auditor", "Operator"),
    "resolveActorReference": ("Auditor", "Approver", "Committer"),
    "eraseActorReference": ("Records manager",),
    "setLegalHold": ("Records manager",),
    "releaseLegalHold": ("Records manager",),
    "approveDecision": ("Approver",),
    "consentDecision": ("Approver",),
    "rejectDecision": ("Approver",),
    "requestRun": ("Approver", "Use-case owner", "Escalation owner"),
    "listDecisionTypes": ("Reader",),
    "getDecisionType": ("Reader",),
    "updateDecisionTypeSwitches": ("Use-case owner", "Security operations"),
    "listAgents": ("Use-case owner", "Auditor"),
    "listRuleSets": ("Use-case owner", "Auditor"),
    "streamEvents": ("Reader",),
}
_AUDIT_RECORD_BATCH_SIZE = 200
_AUDIT_RECORD_MAX_BATCHES = 5

_ROLE_NAMES = {
    "Use-case owner": "UseCaseOwner",
    "Records manager": "RecordsManager",
    "Security operations": "SecurityOperations",
    "Escalation owner": "EscalationOwner",
}


class SwitchesRequest(BaseModel):
    """Validate the switch body from the Decision API contract."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    agent_step: bool = Field(alias="agentStep")
    r3: bool
    intake: bool
    suspended: bool


class ObjectChangesRequest(BaseModel):
    """Validate reported object versions under section 10.7."""

    model_config = ConfigDict(extra="forbid")

    objects: dict[str, str]


class SourceChangesRequest(BaseModel):
    """Validate reported source changes under section 10.7."""

    model_config = ConfigDict(extra="forbid")

    sources: dict[str, str | None]


def _connection(request: Request) -> Any:
    factory = request.app.state.connection_factory
    if factory is None:
        raise ContentFreeError("not-ready")
    try:
        return factory()
    except Exception:
        raise ContentFreeError("not-ready") from None


def _scope(identity: UserIdentity) -> AccessScope:
    try:
        return scope_from_identity(identity)
    except (TypeError, ValueError):
        raise ContentFreeError("authentication-failed") from None


def _has_role(identity: UserIdentity, *roles: str) -> bool:
    granted = set(identity.app_roles)
    if granted:
        granted.add("Reader")
    return bool(granted.intersection(_ROLE_NAMES.get(role, role) for role in roles))


def _resource_config(request: Request) -> tuple[dict[str, Any], str | None] | None:
    decision_id = request.path_params.get("decisionId")
    case_id = request.path_params.get("caseId")
    run_id = request.path_params.get("runId")
    if (
        not isinstance(decision_id, str)
        and not isinstance(case_id, str)
        and not isinstance(run_id, str)
        and not isinstance(request.path_params.get("hash"), str)
    ):
        return None
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        if isinstance(decision_id, str):
            row = cursor.execute(
                "SELECT d.decision_type, c.organisational_unit FROM ops.decision d "
                "JOIN ops.[case] c ON c.case_id = d.case_id WHERE d.decision_id = ?",
                decision_id,
            ).fetchone()
        elif isinstance(case_id, str):
            row = cursor.execute(
                "SELECT decision_type, organisational_unit FROM ops.[case] WHERE case_id = ?",
                case_id,
            ).fetchone()
        elif isinstance(run_id, str):
            row = cursor.execute(
                "SELECT r.decision_type, c.organisational_unit FROM ops.run r "
                "JOIN ops.[case] c ON c.case_id = r.case_id WHERE r.run_id = ?",
                run_id,
            ).fetchone()
        else:
            hash_value = request.path_params["hash"]
            item = evidence.get(cursor, hash_value)
            if item is not None:
                if item.case_id is None:
                    return None
                row = cursor.execute(
                    "SELECT decision_type, organisational_unit FROM ops.[case] WHERE case_id = ?",
                    item.case_id,
                ).fetchone()
            else:
                deletion = cursor.execute(
                    "SELECT case_id FROM log.audit_record "
                    "WHERE event_type = N'evidence.deleted' AND evidence = ?",
                    json.dumps([hash_value], separators=(",", ":")),
                ).fetchone()
                if deletion is None:
                    raise ContentFreeError("not-found")
                if deletion[0] is None:
                    return None
                row = cursor.execute(
                    "SELECT decision_type, organisational_unit FROM ops.[case] WHERE case_id = ?",
                    str(deletion[0]),
                ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        reference = str(row[0])
        unit_value = row[1]
        type_id, separator, version = reference.rpartition("@")
        if not separator or not version.isdigit():
            raise ContentFreeError("refused:database-error")
        config = _types(request).get((type_id, int(version)))
        if config is None:
            raise ContentFreeError("refused:database-error")
        return config, str(unit_value)
    finally:
        cursors.close()


def _operation_roles(
    operation: str,
    resource: tuple[dict[str, Any], str | None] | None,
    request: Request | None = None,
) -> tuple[str, ...]:
    roles = _API_ROLE_REQUIREMENTS[operation]
    decision_roles: tuple[str, ...] = ()
    if request is not None and operation in {"listAuditRecords", "resolveActorReference"}:
        decision_roles = tuple(
            role
            for config in _types(request).values()
            for role in (
                config["approverMapping"]["role"],
                *(item["role"] for item in config["approverMapping"].get("consents", [])),
                *(
                    (config["committerRole"],)
                    if operation == "resolveActorReference"
                    and isinstance(config.get("committerRole"), str)
                    else ()
                ),
            )
            if isinstance(role, str)
        )
    if operation in {"listAuditRecords", "resolveActorReference"}:
        return (*roles, *decision_roles)
    if operation == "getEvidence":
        if resource is None:
            return ("Auditor",)
        mapping = resource[0]["approverMapping"]
        return (
            mapping["role"],
            *(item["role"] for item in mapping.get("consents", [])),
            "Auditor",
        )
    if operation in {
        "getHandoff",
        "getReconciliation",
        "recordReconciliationReason",
        "recordReconciliationDisposition",
        "confirmReconciliation",
        "closeCase",
    }:
        if resource is None:
            return roles
        config, _unit = resource
        mapping = config["approverMapping"]
        if operation == "getHandoff":
            return (
                config["committerRole"],
                mapping["role"],
                *(item["role"] for item in mapping.get("consents", [])),
            )
        if operation == "recordReconciliationDisposition":
            return (
                mapping["role"],
                *(item["role"] for item in mapping.get("consents", [])),
                config["escalationOwner"],
            )
        if operation == "getReconciliation":
            return (
                config["committerRole"],
                mapping["role"],
                *(item["role"] for item in mapping.get("consents", [])),
                config["escalationOwner"],
                "Auditor",
            )
        if operation in {"recordReconciliationReason", "confirmReconciliation"}:
            return (config["committerRole"],)
        return (config["escalationOwner"],)
    if operation not in {
        "getProposalVersion",
        "approveDecision",
        "consentDecision",
        "rejectDecision",
        "requestRun",
        "getRunTrace",
    }:
        return roles
    if resource is None:
        return roles
    config, _unit = resource
    mapping = config["approverMapping"]
    approver = mapping["role"]
    consents = tuple(item["role"] for item in mapping.get("consents", []))
    if operation == "approveDecision" or operation == "rejectDecision":
        return (approver,)
    if operation == "consentDecision":
        return consents
    if operation == "getProposalVersion":
        return (approver, *consents, config["escalationOwner"], "Auditor")
    if operation == "requestRun":
        return (approver, *consents, "Use-case owner", config["escalationOwner"])
    return (approver, *consents, "Auditor", "Operator")


def _request_correlation_id() -> str:
    correlation_id = correlation.get_correlation()
    if correlation_id is None:
        raise ContentFreeError("internal-error")
    return correlation_id


def _access_denied(cursor: Any, identity: UserIdentity) -> None:
    AuditWriter(SystemClock()).append(
        cursor,
        AuditRecord(
            chain_id="unit:decision-service",
            event_type="access.denied",
            zone="local",
            correlation_id=_request_correlation_id(),
            actor={"type": "person", "ref": actors.reference_for(cursor, identity.object_id)},
            versions={},
            evidence=(),
            outcome="forbidden",
        ),
    )


def require_operation(operation: str) -> Callable[..., UserIdentity]:
    """Require the OpenAPI-declared roles and record authenticated refusals, section 6.4."""
    _API_ROLE_REQUIREMENTS[operation]

    def check(
        request: Request,
        identity: UserIdentity = _USER_AUTH,
    ) -> UserIdentity:
        resource = (
            _resource_config(request)
            if operation
            in {
                "getProposalVersion",
                "approveDecision",
                "consentDecision",
                "rejectDecision",
                "requestRun",
                "getRunTrace",
                "getEvidence",
                "getHandoff",
                "getReconciliation",
                "recordReconciliationReason",
                "recordReconciliationDisposition",
                "confirmReconciliation",
                "closeCase",
            }
            else None
        )
        roles = _operation_roles(operation, resource, request)
        if (
            resource is not None
            and resource[1] is not None
            and resource[1] not in _scope(identity).organisational_units
        ):
            raise ContentFreeError("not-found")
        if not _has_role(identity, *roles):
            connection = _connection(request)
            try:
                with closing(connection.cursor()) as cursor:
                    _access_denied(cursor, identity)
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()
            raise ContentFreeError("forbidden")
        return identity

    check.__dict__["__decision_operation__"] = operation
    return check


_LIST_CASES_AUTH = Depends(require_operation("listCases"))
_GET_CASE_AUTH = Depends(require_operation("getCase"))
_LIST_CASE_ACTIONS_AUTH = Depends(require_operation("listCaseActions"))
_GET_ACTION_AUTH = Depends(require_operation("getAction"))
_GET_RUN_AUTH = Depends(require_operation("getRun"))
_LIST_DECISION_TYPES_AUTH = Depends(require_operation("listDecisionTypes"))
_GET_DECISION_TYPE_AUTH = Depends(require_operation("getDecisionType"))
_UPDATE_SWITCHES_AUTH = Depends(require_operation("updateDecisionTypeSwitches"))
_LIST_AGENTS_AUTH = Depends(require_operation("listAgents"))
_LIST_RULE_SETS_AUTH = Depends(require_operation("listRuleSets"))
_STREAM_EVENTS_AUTH = Depends(require_operation("streamEvents"))


def _types(request: Request) -> dict[tuple[str, int], dict[str, Any]]:
    return cast(dict[tuple[str, int], dict[str, Any]], request.app.state.decision_types)


def _workflows(request: Request) -> dict[tuple[str, int], WorkflowDefinition]:
    return cast(
        dict[tuple[str, int], WorkflowDefinition],
        request.app.state.workflows,
    )


def _agents(request: Request) -> dict[tuple[str, int], AgentSpecification]:
    return cast(
        dict[tuple[str, int], AgentSpecification],
        getattr(request.app.state, "agents", {}),
    )


def _type_ref(config: dict[str, Any]) -> str:
    return f"{config['id']}@{int(config['version']):010d}"


def _switch_document(cursor: Any, config: dict[str, Any]) -> dict[str, bool]:
    state = switches.get(cursor, config)
    return {
        "agentStep": state.agent_step,
        "r3": state.r3,
        "intake": state.intake,
        "suspended": state.suspended,
    }


def _decision_type_document(cursor: Any, config: dict[str, Any]) -> dict[str, Any]:
    value = dict(config)
    value["switches"] = _switch_document(cursor, config)
    return value


def _page_link(request: Request, cursor: str, limit: int) -> str:
    parameters = dict(request.query_params)
    parameters["limit"] = str(limit)
    parameters["cursor"] = cursor
    return f"{request.url.path}?{urlencode(parameters)}"


def _case_document(cursor: Any, row: tuple[Any, ...]) -> dict[str, Any]:
    case_id, type_ref, correlation_id, state, outcome = row[:5]
    decision_rows = cursor.execute(
        "SELECT decision_id FROM ops.decision WHERE case_id = ? ORDER BY decision_id",
        case_id,
    ).fetchall()
    action_rows = cursor.execute(
        "SELECT a.action_id FROM ops.action_request a "
        "JOIN ops.run r ON r.run_id = a.run_id "
        "WHERE r.case_id = ? ORDER BY a.action_id",
        case_id,
    ).fetchall()
    value: dict[str, Any] = {
        "caseId": str(case_id),
        "state": str(state),
        "decisionType": str(type_ref),
        "correlationId": str(correlation_id),
        "decisions": [str(item[0]) for item in decision_rows],
        "actions": [str(item[0]) for item in action_rows],
    }
    if outcome is not None:
        value["outcome"] = str(outcome)
    return value


def _visible_case(cursor: Any, case_id: str, scope: AccessScope) -> tuple[Any, ...]:
    if not scope.organisational_units:
        raise ContentFreeError("not-found")
    row = cursor.execute(
        "SELECT case_id, decision_type, correlation_id, state, outcome, "
        "organisational_unit, created_at FROM ops.[case] "
        "WHERE case_id = ? AND organisational_unit IN "
        "(SELECT value FROM OPENJSON(?))",
        case_id,
        json.dumps(sorted(scope.organisational_units)),
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    return cast(tuple[Any, ...], row)


def _utc(value: object) -> str:
    if not isinstance(value, datetime):
        raise ContentFreeError("refused:database-error")
    current = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return current.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _decision_document(cursor: Any, decision_id: str) -> tuple[dict[str, Any], str, str]:
    row = cursor.execute(
        "SELECT d.decision_id, d.case_id, d.decision_type, d.state, d.state_sequence, "
        "d.current_version, d.content_hash, d.deadline FROM ops.decision d "
        "JOIN ops.[case] c ON c.case_id = d.case_id WHERE d.decision_id = ?",
        decision_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    try:
        (
            decision_id,
            case_id,
            decision_type,
            state,
            sequence,
            version,
            content_hash,
            deadline,
        ) = row
        if not isinstance(sequence, int) or not isinstance(version, int):
            raise ValueError
        proposal = cursor.execute(
            "SELECT required_approvals, required_consents FROM ops.proposal_version "
            "WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if proposal is None:
            raise ValueError
        records = cursor.execute(
            "SELECT approval_id, version, content_hash, selected_option, kind, recorded_at, "
            "valid_until, actor_ref FROM ops.approval WHERE decision_id = ? AND version = ? "
            "AND replaced_at IS NULL ORDER BY recorded_at, approval_id",
            decision_id,
            version,
        ).fetchall()
        required_approvals = json.loads(str(proposal[0]))
        required_consents = json.loads(str(proposal[1]))
        approvals: list[dict[str, Any]] = []
        consents: list[dict[str, Any]] = []
        for item in records:
            recorded = {
                "approvalId": str(item[0]),
                "version": int(item[1]),
                "contentHash": str(item[2]),
                "selectedOption": str(item[3]),
                "kind": str(item[4]),
                "recordedAt": _utc(item[5]),
                "validUntil": _utc(item[6]),
                "actorRef": str(item[7]),
            }
            (consents if recorded["kind"] == "consent" else approvals).append(recorded)
        document = {
            "decisionId": str(decision_id),
            "caseId": str(case_id),
            "decisionType": str(decision_type),
            "state": str(state),
            "stateSequence": sequence,
            "currentVersion": version,
            "contentHash": str(content_hash),
            "deadline": _utc(deadline),
            "requiredApprovals": required_approvals,
            "requiredConsents": required_consents,
            "approvals": approvals,
            "consents": consents,
        }
    except (ValueError, TypeError, IndexError):
        raise ContentFreeError("refused:database-error") from None
    etag = f'"{version}:{content_hash}:{sequence}"'
    return document, etag, str(case_id)


def _decision_version(cursor: Any, decision_id: str, version: int) -> dict[str, Any]:
    row = cursor.execute(
        "SELECT evidence_hash, status FROM ops.proposal_version "
        "WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    item = evidence.get(cursor, str(row[0]))
    if item is None or not isinstance(item.content, dict):
        raise ContentFreeError("not-found")
    value = dict(item.content)
    value["status"] = str(row[1])
    return value


def _evidence_visible(scope: AccessScope, item: Any) -> bool:
    return access.evidence_visible(scope, item)


_LIST_DECISIONS_AUTH = Depends(require_operation("listDecisions"))
_GET_DECISION_AUTH = Depends(require_operation("getDecision"))
_GET_PROPOSAL_VERSION_AUTH = Depends(require_operation("getProposalVersion"))
_GET_HANDOFF_AUTH = Depends(require_operation("getHandoff"))
_GET_RECONCILIATION_AUTH = Depends(require_operation("getReconciliation"))
_RECORD_RECONCILIATION_REASON_AUTH = Depends(require_operation("recordReconciliationReason"))
_RECORD_RECONCILIATION_DISPOSITION_AUTH = Depends(
    require_operation("recordReconciliationDisposition")
)
_CONFIRM_RECONCILIATION_AUTH = Depends(require_operation("confirmReconciliation"))
_CLOSE_CASE_AUTH = Depends(require_operation("closeCase"))
_APPROVE_DECISION_AUTH = Depends(require_operation("approveDecision"))
_CONSENT_DECISION_AUTH = Depends(require_operation("consentDecision"))
_REJECT_DECISION_AUTH = Depends(require_operation("rejectDecision"))
_REQUEST_RUN_AUTH = Depends(require_operation("requestRun"))
_GET_RUN_TRACE_AUTH = Depends(require_operation("getRunTrace"))
_GET_EVIDENCE_AUTH = Depends(require_operation("getEvidence"))
_LIST_AUDIT_RECORDS_AUTH = Depends(require_operation("listAuditRecords"))
_START_AUDIT_EXPORT_AUTH = Depends(require_operation("startAuditExport"))
_GET_AUDIT_EXPORT_AUTH = Depends(require_operation("getAuditExport"))
_GET_LATEST_VERIFICATION_AUTH = Depends(require_operation("getLatestVerification"))
_RESOLVE_ACTOR_REFERENCE_AUTH = Depends(require_operation("resolveActorReference"))
_ERASE_ACTOR_REFERENCE_AUTH = Depends(require_operation("eraseActorReference"))
_SET_LEGAL_HOLD_AUTH = Depends(require_operation("setLegalHold"))
_RELEASE_LEGAL_HOLD_AUTH = Depends(require_operation("releaseLegalHold"))


@api_router.get("/evidence/{hash}", name="getEvidence")
def get_evidence(
    hash_value: Annotated[str, PathParam(alias="hash")],
    request: Request,
    identity: UserIdentity = _GET_EVIDENCE_AUTH,
) -> dict[str, Any]:
    """Return visible evidence or its deletion record under sections 6.5 and 10.3."""
    scope = _scope(identity)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        item = evidence.get(cursor, hash_value)
        if item is None:
            row = cursor.execute(
                "SELECT a.record_sequence, a.record_id, a.chain_id, a.recorded_at, "
                "a.occurred_at, a.late_entry, a.event_type, a.zone, a.correlation_id, "
                "a.case_id, a.run_id, a.decision_id, a.version, a.action_id, a.message_id, "
                "a.subject_ref, a.actor, a.from_state, a.to_state, a.versions, a.evidence, "
                "a.outcome, a.report_sequence, a.previous_hash, a.record_hash "
                "FROM log.audit_record a "
                "WHERE a.event_type = N'evidence.deleted' AND a.evidence = ?",
                json.dumps([hash_value], separators=(",", ":")),
            ).fetchone()
            if row is None:
                raise ContentFreeError("not-found")
            record = records_from_rows([row])[0]
            case_id = record.case_id
            if not _has_role(identity, "Auditor") and (
                case_id is None
                or not any(
                    _decision_is_eligible(cursor, identity, request, str(decision_id))
                    for (decision_id,) in cursor.execute(
                        "SELECT decision_id FROM ops.decision WHERE case_id = ?", case_id
                    ).fetchall()
                )
            ):
                _access_denied(cursor, identity)
                connection.commit()
                raise ContentFreeError("evidence-not-visible")
            return record.to_contract()

        if item.case_id is None:
            allowed = _has_role(identity, "Auditor")
        else:
            allowed = _has_role(identity, "Auditor") or any(
                _decision_is_eligible(cursor, identity, request, str(decision_id))
                for (decision_id,) in cursor.execute(
                    "SELECT decision_id FROM ops.decision WHERE case_id = ?", item.case_id
                ).fetchall()
            )
        if not allowed or not access.evidence_visible(scope, item):
            _access_denied(cursor, identity)
            connection.commit()
            raise ContentFreeError("evidence-not-visible")
        return {
            "reference": {"hash": item.hash, "kind": item.kind, "dataClass": item.data_class},
            "content": item.content,
        }
    finally:
        cursors.close()


@api_router.get("/log/records", name="listAuditRecords")
def list_audit_records(
    request: Request,
    correlation_id: Annotated[str | None, Query(alias="correlationId")] = None,
    case_id: Annotated[str | None, Query(alias="caseId")] = None,
    decision_id: Annotated[str | None, Query(alias="decisionId")] = None,
    action_id: Annotated[str | None, Query(alias="actionId")] = None,
    event_type: Annotated[str | None, Query(alias="eventType")] = None,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_AUDIT_RECORDS_AUTH,
) -> dict[str, Any]:
    """Page audit records visible to the caller under sections 6.4 and 6.8."""
    size = page_size(limit)
    filters: dict[str, object] = {
        "correlationId": correlation_id,
        "caseId": case_id,
        "decisionId": decision_id,
        "actionId": action_id,
        "eventType": event_type,
    }
    digest = filter_digest(filters, "record_sequence")
    last = decode_cursor(cursor, digest) if cursor else None
    try:
        after = int(last) if last is not None else 0
        if after < 0:
            raise ValueError
    except ValueError:
        raise ContentFreeError("cursor-expired") from None
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        auditor = _has_role(identity, "Auditor")
        records_manager = _has_role(identity, "Records manager")
        manager_events = {
            "evidence.deleted",
            "legal-hold.set",
            "legal-hold.released",
            "actor-reference.erased",
        }
        eligible_cache: dict[str, bool] = {}
        visible: list[dict[str, Any]] = []
        last_examined: int | None = None
        more = False
        for batch_index in range(_AUDIT_RECORD_MAX_BATCHES):
            rows = db_cursor.execute(
                "SELECT TOP (?) "
                "a.record_sequence, a.record_id, a.chain_id, a.recorded_at, "
                "a.occurred_at, a.late_entry, a.event_type, a.zone, a.correlation_id, "
                "a.case_id, a.run_id, a.decision_id, a.version, a.action_id, a.message_id, "
                "a.subject_ref, a.actor, a.from_state, a.to_state, a.versions, a.evidence, "
                "a.outcome, a.report_sequence, a.previous_hash, a.record_hash "
                "FROM log.audit_record a "
                "WHERE a.record_sequence > ? "
                "AND (? IS NULL OR a.correlation_id = ?) "
                "AND (? IS NULL OR a.case_id = ?) "
                "AND (? IS NULL OR a.decision_id = ?) "
                "AND (? IS NULL OR a.action_id = ?) "
                "AND (? IS NULL OR a.event_type = ?) "
                "ORDER BY a.record_sequence",
                _AUDIT_RECORD_BATCH_SIZE,
                after,
                correlation_id,
                correlation_id,
                case_id,
                case_id,
                decision_id,
                decision_id,
                action_id,
                action_id,
                event_type,
                event_type,
            ).fetchall()
            if not rows:
                break
            page_full = False
            for index, row in enumerate(rows):
                last_examined = int(row[0])
                record = records_from_rows([row])[0]
                allowed = auditor or (records_manager and record.event_type in manager_events)
                if not allowed and record.decision_id is not None:
                    if record.decision_id not in eligible_cache:
                        eligible_cache[record.decision_id] = _decision_is_eligible(
                            db_cursor, identity, request, record.decision_id
                        )
                    allowed = eligible_cache[record.decision_id]
                if allowed:
                    visible.append(record.to_contract())
                if len(visible) == size:
                    more = index + 1 < len(rows) or len(rows) == _AUDIT_RECORD_BATCH_SIZE
                    page_full = True
                    break
            if page_full:
                break
            if len(rows) < _AUDIT_RECORD_BATCH_SIZE:
                break
            if last_examined is None:
                break
            after = last_examined
            if batch_index == _AUDIT_RECORD_MAX_BATCHES - 1:
                more = True
        result: dict[str, Any] = {"items": visible}
        if more and last_examined is not None:
            result["next"] = _page_link(request, encode_cursor(str(last_examined), digest), size)
        return result
    finally:
        cursors.close()


@api_router.post("/log/exports", name="startAuditExport")
def start_audit_export(
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    identity: UserIdentity = _START_AUDIT_EXPORT_AUTH,
) -> JSONResponse:
    """Queue a signed, scoped audit export in the request transaction, section 6.8."""
    if not isinstance(idempotency_key, str) or set(body) - {"scope", "asOf"}:
        raise ContentFreeError("validation")
    scope = body.get("scope")
    if not isinstance(scope, dict):
        raise ContentFreeError("validation")
    prefixes = {
        "caseId": IdPrefix.CASE,
        "decisionId": IdPrefix.DECISION,
        "actionId": IdPrefix.ACTION,
    }
    if (
        set(scope) - set(prefixes)
        or len(scope) != 1
        or next(iter(scope), None) not in prefixes
        or not is_generated_id(next(iter(scope.values()), None), prefixes[next(iter(scope))])
    ):
        raise ContentFreeError("validation")
    as_of_value = body.get("asOf")
    if as_of_value is None:
        as_of = datetime.now(UTC)
    elif isinstance(as_of_value, str):
        try:
            as_of = datetime.fromisoformat(as_of_value.replace("Z", "+00:00"))
            if as_of.tzinfo is None or as_of.utcoffset() is None:
                raise ValueError
            as_of = as_of.astimezone(UTC)
        except ValueError:
            raise ContentFreeError("validation") from None
    else:
        raise ContentFreeError("validation")

    digest = request_hash("POST", "/log/exports", body)
    idempotency_scope = IdempotencyScope(
        caller_hash(identity.object_id), "/log/exports", idempotency_key
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(cursor, idempotency_scope, digest)
        if replay is not None:
            connection.rollback()
            if not isinstance(replay.body, dict):
                raise ContentFreeError("refused:database-error")
            replay_export_id = replay.body.get("exportId")
            if not is_generated_id(replay_export_id, IdPrefix.AUDIT_EXPORT):
                raise ContentFreeError("refused:database-error")
            export_id = replay_export_id
            return JSONResponse(
                replay.body,
                status_code=replay.status,
                headers={"Location": f"{request.url.path}/{export_id}"},
            )
        export_id = new_id(IdPrefix.AUDIT_EXPORT)
        now = datetime.now(UTC)
        actor_ref = actors.reference_for(cursor, identity.object_id)
        cursor.execute(
            "INSERT INTO ops.audit_export "
            "(export_id, scope, as_of, status, requester_actor_ref, created_at, updated_at) "
            "VALUES (?, ?, ?, N'pending', ?, ?, ?)",
            export_id,
            json.dumps(scope, separators=(",", ":")),
            as_of,
            actor_ref,
            now,
            now,
        )
        response_body = {"exportId": export_id, "status": "pending"}
        store_response(cursor, idempotency_scope, StoredResponse(202, None, response_body))
        connection.commit()
        return JSONResponse(
            response_body,
            status_code=202,
            headers={"Location": f"{request.url.path}/{export_id}"},
        )
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.get("/log/exports/{exportId}", name="getAuditExport")
def get_audit_export(
    export_id: Annotated[str, PathParam(alias="exportId")],
    request: Request,
    identity: UserIdentity = _GET_AUDIT_EXPORT_AUTH,
) -> dict[str, Any]:
    """Read the status and signed bundle of an audit export, section 6.8."""
    if not is_generated_id(export_id, IdPrefix.AUDIT_EXPORT):
        raise ContentFreeError("not-found")
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            row = cursor.execute(
                "SELECT status, failure_code, bundle FROM ops.audit_export WHERE export_id = ?",
                export_id,
            ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        status = str(row[0])
        if status == "failed":
            return {"status": status, "failure": str(row[1])}
        if status == "completed":
            return {"status": status, "bundle": json.loads(str(row[2]))}
        return {"status": status}
    finally:
        connection.close()


@api_router.get("/log/verifications/latest", name="getLatestVerification")
def get_latest_verification(
    request: Request,
    identity: UserIdentity = _GET_LATEST_VERIFICATION_AUTH,
) -> dict[str, Any]:
    """Return the latest stored ledger and chain verification result, section 6.3."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            result = latest_result(cursor)
        if result is None:
            raise ContentFreeError("not-found")
        return _verification_document(result)
    finally:
        connection.close()


def _actor_is_own_decision_actor(
    cursor: Any, identity: UserIdentity, request: Request, actor_ref: str
) -> bool:
    records = cursor.execute(
        "SELECT DISTINCT decision_id FROM log.audit_record "
        "WHERE JSON_VALUE(actor, '$.ref') = ? AND decision_id IS NOT NULL",
        actor_ref,
    ).fetchall()
    referenced_decisions = {str(row[0]) for row in records}
    if not referenced_decisions:
        return False
    if any(
        _decision_is_eligible(cursor, identity, request, decision_id)
        for decision_id in referenced_decisions
    ):
        return True
    scope = _scope(identity)
    if not scope.organisational_units:
        return False
    handoffs = cursor.execute(
        "SELECT DISTINCT a.decision_id, d.decision_type FROM log.audit_record a "
        "JOIN ops.decision d ON d.decision_id = a.decision_id "
        "JOIN ops.[case] c ON c.case_id = d.case_id "
        "WHERE a.event_type = N'handoff.issued' AND c.organisational_unit IN "
        "(SELECT value FROM OPENJSON(?))",
        json.dumps(sorted(scope.organisational_units)),
    ).fetchall()
    for decision_id, type_ref in handoffs:
        type_id, separator, version_text = str(type_ref).rpartition("@")
        if not separator or not version_text.isdigit():
            continue
        config = _types(request).get((type_id, int(version_text)))
        if (
            config is not None
            and config.get("committerRole") in identity.app_roles
            and str(decision_id) in referenced_decisions
        ):
            return True
    return False


@api_router.get("/log/actor-references/{actorRef}", name="resolveActorReference")
def resolve_actor_reference(
    actor_ref: Annotated[str, PathParam(alias="actorRef")],
    request: Request,
    identity: UserIdentity = _RESOLVE_ACTOR_REFERENCE_AUTH,
) -> dict[str, str]:
    """Resolve and record an authorised actor reference under sections 6.3 and 6.8."""
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        directory_object_id = actors.resolve(cursor, actor_ref)
        if directory_object_id is None:
            raise ContentFreeError("not-found")
        if not _has_role(identity, "Auditor") and not _actor_is_own_decision_actor(
            cursor, identity, request, actor_ref
        ):
            _access_denied(cursor, identity)
            connection.commit()
            raise ContentFreeError("forbidden")
        writer = AuditWriter(SystemClock())
        writer.append(
            cursor,
            AuditRecord(
                chain_id="unit:decision-service",
                event_type="actor-reference.resolved",
                zone="local",
                correlation_id=_request_correlation_id(),
                actor={"type": "person", "ref": actors.reference_for(cursor, identity.object_id)},
                subject_ref=actor_ref,
                versions={},
                evidence=(),
                outcome="resolved",
            ),
        )
        connection.commit()
        return {"actorRef": actor_ref, "directoryObjectId": directory_object_id}
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.delete("/log/actor-references/{actorRef}", name="eraseActorReference")
def erase_actor_reference(
    actor_ref: Annotated[str, PathParam(alias="actorRef")],
    request: Request,
    rule: str = Query(...),
    identity: UserIdentity = _ERASE_ACTOR_REFERENCE_AUTH,
) -> Response:
    """Erase an actor mapping under a named retention rule, section 6.3."""
    if not is_outcome_code(rule):
        raise ContentFreeError("validation")
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        actors.erase(
            cursor,
            AuditWriter(SystemClock()),
            actor_ref,
            rule,
            {"type": "person", "ref": actors.reference_for(cursor, identity.object_id)},
            _request_correlation_id(),
        )
        connection.commit()
        return Response(status_code=204)
    except ContentFreeError as error:
        connection.rollback()
        if error.code == "refused:legal-hold":
            raise ContentFreeError("legal-hold") from None
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.post("/log/legal-holds", name="setLegalHold")
def set_legal_hold(
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    identity: UserIdentity = _SET_LEGAL_HOLD_AUTH,
) -> JSONResponse:
    """Set a legal hold and append its record in the idempotent transaction, section 6.5."""
    if (
        not isinstance(idempotency_key, str)
        or len(body) != 1
        or next(iter(body), None) not in {"caseId", "decisionType"}
        or not isinstance(next(iter(body.values()), None), str)
    ):
        raise ContentFreeError("validation")
    scope_name, scope_value = next(iter(body.items()))
    if scope_name == "caseId":
        valid_scope = is_generated_id(scope_value, IdPrefix.CASE)
    else:
        valid_scope = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", scope_value) is not None
    if not valid_scope:
        raise ContentFreeError("validation")
    digest = request_hash("POST", "/log/legal-holds", body)
    idempotency_scope = IdempotencyScope(
        caller_hash(identity.object_id), "/log/legal-holds", idempotency_key
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(cursor, idempotency_scope, digest)
        if replay is not None:
            connection.rollback()
            return JSONResponse(replay.body, status_code=replay.status)
        hold_id, _record = holds.set_hold(
            cursor,
            AuditWriter(SystemClock()),
            "case" if scope_name == "caseId" else "decision-type",
            scope_value,
            {"type": "person", "ref": actors.reference_for(cursor, identity.object_id)},
            _request_correlation_id(),
        )
        response_body = {"holdId": hold_id, scope_name: scope_value}
        store_response(cursor, idempotency_scope, StoredResponse(201, None, response_body))
        connection.commit()
        return JSONResponse(response_body, status_code=201)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.delete("/log/legal-holds/{holdId}", name="releaseLegalHold")
def release_legal_hold(
    hold_id: Annotated[str, PathParam(alias="holdId")],
    request: Request,
    identity: UserIdentity = _RELEASE_LEGAL_HOLD_AUTH,
) -> Response:
    """Release a legal hold and append its record in one transaction, section 6.5."""
    if not is_generated_id(hold_id, IdPrefix.LEGAL_HOLD):
        raise ContentFreeError("not-found")
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        holds.release_hold(
            cursor,
            AuditWriter(SystemClock()),
            hold_id,
            {"type": "person", "ref": actors.reference_for(cursor, identity.object_id)},
            _request_correlation_id(),
        )
        connection.commit()
        return Response(status_code=204)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def _decision_is_eligible(
    cursor: Any, identity: UserIdentity, request: Request, decision_id: str
) -> bool:
    row = cursor.execute(
        "SELECT d.case_id, d.decision_type, d.current_version, c.organisational_unit "
        "FROM ops.decision d JOIN ops.[case] c ON c.case_id = d.case_id "
        "WHERE d.decision_id = ?",
        decision_id,
    ).fetchone()
    if row is None or not isinstance(row[2], int):
        return False
    type_id, separator, version_text = str(row[1]).rpartition("@")
    if not separator or not version_text.isdigit():
        return False
    config = _types(request).get((type_id, int(version_text)))
    if config is None:
        return False
    proposal = _decision_version(cursor, decision_id, row[2])
    try:
        label_data = proposal["label"]
        label = Label(
            DataClass[label_data["dataClass"]],
            frozenset(label_data["restrictions"]),
        )
        cited_hashes = tuple(item["hash"] for item in proposal["citations"])
        mapping = config["approverMapping"]
        roles = (mapping["role"], *(item["role"] for item in mapping.get("consents", [])))
    except (KeyError, TypeError, ValueError):
        return False
    return any(
        isinstance(role, str)
        and routing.eligible(
            cursor,
            identity,
            case_id=str(row[0]),
            organisational_unit=str(row[3]),
            label=label,
            decision_type=config,
            role=role,
            cited_hashes=cited_hashes,
        )
        for role in roles
    )


def _verification_document(result: Any) -> dict[str, Any]:
    return {
        "passed": result.passed,
        "recordCount": result.record_count,
        "chainCount": result.chain_count,
        "failureCodes": list(result.failure_codes),
        "failedChains": list(result.failed_chains),
        "verifiedAt": result.verified_at,
    }


def _export_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        current = value
    elif isinstance(value, str):
        try:
            current = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ContentFreeError("refused:database-error") from None
    else:
        raise ContentFreeError("refused:database-error")
    if current.tzinfo is None or current.utcoffset() is None:
        raise ContentFreeError("refused:database-error")
    return current.astimezone(UTC)


def audit_export_pass(app: Any) -> None:
    """Complete pending signed audit exports as a content-free background pass, section 6.8."""
    factory = app.state.connection_factory
    if factory is None:
        return
    connection = factory()
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        rows = cursor.execute(
            "SELECT TOP (10) export_id, scope, as_of FROM ops.audit_export "
            "WITH (UPDLOCK, READPAST, ROWLOCK) WHERE status = N'pending' "
            "ORDER BY created_at, export_id"
        ).fetchall()
        for export_id, scope_json, as_of in rows:
            code = "export-failed"
            try:
                verification = latest_result(cursor)
                if verification is None:
                    code = "verification-unavailable"
                    raise ValueError
                digest_directory = os.environ.get("DIGEST_STORE_DIRECTORY")
                if not digest_directory or not Path(digest_directory).is_dir():
                    code = "digest-store-unavailable"
                    raise ValueError
                key_file = os.environ.get("AUDIT_EXPORT_KEY_FILE")
                key_id = os.environ.get("AUDIT_EXPORT_KEY_ID")
                if not key_file or not key_id:
                    code = "signing-key-unavailable"
                    raise ValueError
                try:
                    key_data = Path(key_file).read_bytes()
                    loaded_key = (
                        serialization.load_pem_private_key(key_data, None)
                        if key_data.startswith(b"-----BEGIN")
                        else Ed25519PrivateKey.from_private_bytes(key_data)
                    )
                    if not isinstance(loaded_key, Ed25519PrivateKey):
                        raise ValueError
                    signer = export.Ed25519Signer(key_id, loaded_key)
                except Exception:
                    code = "signing-key-unavailable"
                    raise ValueError from None
                bundle = export.export_bundle(
                    cursor,
                    json.loads(str(scope_json)),
                    _export_datetime(as_of),
                    signer,
                    FileDigestStore(Path(digest_directory)),
                    verification,
                )
                cursor.execute(
                    "UPDATE ops.audit_export SET status = N'completed', bundle = ?, "
                    "updated_at = ?, completed_at = ? WHERE export_id = ? "
                    "AND status = N'pending'",
                    json.dumps(bundle, separators=(",", ":")),
                    datetime.now(UTC),
                    datetime.now(UTC),
                    export_id,
                )
            except Exception:
                cursor.execute(
                    "UPDATE ops.audit_export SET status = N'failed', failure_code = ?, "
                    "updated_at = ?, completed_at = ? WHERE export_id = ? "
                    "AND status = N'pending'",
                    code,
                    datetime.now(UTC),
                    datetime.now(UTC),
                    export_id,
                )
            connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.get("/decisions", name="listDecisions")
def list_decisions(
    request: Request,
    assigned_to: Annotated[str | None, Query(alias="assignedTo")] = None,
    state: str | None = None,
    deadline: datetime | None = None,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_DECISIONS_AUTH,
) -> dict[str, Any]:
    """List visible decisions with stable cursor paging under section 10.3."""
    scope = _scope(identity)
    size = page_size(limit)
    filters: dict[str, object] = {
        "assignedTo": assigned_to,
        "state": state,
        "deadline": deadline.isoformat() if deadline else None,
    }
    digest = filter_digest(filters, "deadline,decision_id")
    last = decode_cursor(cursor, digest) if cursor else None
    if assigned_to not in {None, "me"}:
        raise ContentFreeError("validation")
    if not scope.organisational_units:
        return {"items": []}
    last_deadline: datetime | None = None
    last_id: str | None = None
    if last:
        raw_deadline, separator, last_id = last.partition("|")
        if not separator:
            raise ContentFreeError("cursor-expired")
        try:
            last_deadline = datetime.fromisoformat(raw_deadline)
        except ValueError:
            raise ContentFreeError("cursor-expired") from None
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        rows = db_cursor.execute(
            "SELECT d.decision_id, d.deadline FROM ops.decision d "
            "JOIN ops.[case] c ON c.case_id = d.case_id "
            "WHERE c.organisational_unit IN (SELECT value FROM OPENJSON(?)) "
            "AND (? IS NULL OR d.state = ?) AND (? IS NULL OR d.deadline <= ?) "
            "AND (? IS NULL OR d.deadline > ? OR (d.deadline = ? AND d.decision_id > ?)) "
            "ORDER BY d.deadline, d.decision_id",
            json.dumps(sorted(scope.organisational_units)),
            state,
            state,
            deadline,
            deadline,
            last_deadline,
            last_deadline,
            last_deadline,
            last_id,
        ).fetchall()
        eligible_rows = []
        for decision_id, raw_deadline in rows:
            document, _etag, case_id = _decision_document(db_cursor, str(decision_id))
            if assigned_to == "me":
                if document["state"] != "AwaitingDecision":
                    continue
                version = db_cursor.execute(
                    "SELECT label FROM ops.proposal_version WHERE decision_id = ? AND version = ?",
                    decision_id,
                    document["currentVersion"],
                ).fetchone()
                if version is None:
                    continue
                label_data = json.loads(str(version[0]))
                label = Label(
                    DataClass[label_data["dataClass"]],
                    frozenset(label_data["restrictions"]),
                )
                case = db_cursor.execute(
                    "SELECT organisational_unit FROM ops.[case] WHERE case_id = ?", case_id
                ).fetchone()
                type_name, version_text = document["decisionType"].rsplit("@", 1)
                config = _types(request).get((type_name, int(version_text)))
                if config is None:
                    raise ContentFreeError("refused:database-error")
                now = datetime.now(UTC)
                recorded = db_cursor.execute(
                    "SELECT selected_option, kind, requirement, actor_ref FROM ops.approval "
                    "WHERE decision_id = ? AND version = ? AND replaced_at IS NULL "
                    "AND valid_until > ?",
                    decision_id,
                    document["currentVersion"],
                    now,
                ).fetchall()
                open_requirements = []
                used_actors: dict[str, set[str]] = {}
                for requirement, kind in [
                    *((item, "approval") for item in document["requiredApprovals"]),
                    *((item, "consent") for item in document["requiredConsents"]),
                ]:
                    option_actors = used_actors.setdefault(requirement["optionId"], set())
                    match = next(
                        (
                            item
                            for item in recorded
                            if str(item[0]) == requirement["optionId"]
                            and str(item[1]) == kind
                            and json.loads(str(item[2])) == requirement
                            and str(item[3]) not in option_actors
                        ),
                        None,
                    )
                    if match is None:
                        open_requirements.append((requirement, kind))
                    else:
                        option_actors.add(str(match[3]))
                if not any(
                    isinstance(item, dict)
                    and routing.eligible(
                        db_cursor,
                        identity,
                        case_id=case_id,
                        organisational_unit=str(case[0]),
                        label=label,
                        decision_type=config,
                        role=item["role"],
                        cited_hashes=tuple(
                            citation["hash"]
                            for citation in _decision_version(
                                db_cursor, str(decision_id), document["currentVersion"]
                            ).get("citations", [])
                        ),
                    )
                    for item, _kind in open_requirements
                ):
                    continue
            eligible_rows.append((document, raw_deadline, str(decision_id)))
        more = len(eligible_rows) > size
        selected = eligible_rows[:size]
        result: dict[str, Any] = {"items": [item[0] for item in selected]}
        if more and selected:
            result["next"] = _page_link(
                request,
                encode_cursor(f"{selected[-1][1].isoformat()}|{selected[-1][2]}", digest),
                size,
            )
        return result
    finally:
        cursors.close()


@api_router.get("/decisions/{decisionId}", name="getDecision")
def get_decision(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    identity: UserIdentity = _GET_DECISION_AUTH,
) -> JSONResponse:
    """Read current decision state and its concurrency tag under section 10.1."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            document, etag, case_id = _decision_document(cursor, decision_id)
            _visible_case(cursor, case_id, _scope(identity))
        return JSONResponse(document, headers={"ETag": etag})
    finally:
        connection.close()


def _handoff_for_version(
    cursor: Any,
    decision_id: str,
    version: int,
    proposal: dict[str, Any],
    scope: AccessScope,
) -> dict[str, Any] | None:
    row = cursor.execute(
        "SELECT evidence_hash FROM ops.handoff WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    if row is None:
        return None
    item = evidence.get(cursor, str(row[0]))
    if item is None or not isinstance(item.content, dict):
        raise ContentFreeError("refused:database-error")
    return access.handoff_for_caller(
        item.content,
        proposal,
        scope,
        lambda hash_value: (
            evidence.get(cursor, hash_value) if isinstance(hash_value, str) else None
        ),
    )


def _reconciliations_for_handoff(
    cursor: Any,
    handoff_id: str,
    handoff: dict[str, Any],
    proposal: dict[str, Any],
    scope: AccessScope,
) -> list[dict[str, Any]]:
    rows = cursor.execute(
        "SELECT outcome, candidates, committer_reason, disposition FROM ops.reconciliation "
        "WHERE handoff_id = ? ORDER BY recorded_at, reconciliation_id",
        handoff_id,
    ).fetchall()
    documents = []
    try:
        for outcome, candidates, reason, disposition in rows:
            document: dict[str, Any] = {
                "handoffId": handoff_id,
                "outcome": str(outcome),
                "candidates": access.reconciliation_candidates_for_caller(
                    json.loads(str(candidates)),
                    handoff,
                    proposal,
                    scope,
                    lambda hash_value: (
                        evidence.get(cursor, hash_value) if isinstance(hash_value, str) else None
                    ),
                ),
            }
            if reason is not None:
                document["committerReason"] = str(reason)
            if disposition is not None:
                document["disposition"] = json.loads(str(disposition))
            documents.append(document)
    except (TypeError, ValueError):
        raise ContentFreeError("refused:database-error") from None
    return documents


@api_router.get("/decisions/{decisionId}/handoff", name="getHandoff")
def get_handoff(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    identity: UserIdentity = _GET_HANDOFF_AUTH,
) -> dict[str, Any]:
    """Return the valid hand-off for the current version under sections 5.3 and 10.3."""
    scope = _scope(identity)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        decision, _etag, case_id = _decision_document(cursor, decision_id)
        _visible_case(cursor, case_id, scope)
        config, unit = _resource_config(request) or (None, None)
        if config is None or unit is None:
            raise ContentFreeError("not-found")
        is_committer = config["committerRole"] in identity.app_roles
        if not is_committer and not _decision_is_eligible(cursor, identity, request, decision_id):
            _access_denied(cursor, identity)
            connection.commit()
            raise RecordedRefusal("not-eligible")
        row = cursor.execute(
            "SELECT h.evidence_hash, h.valid_until, h.invalidated_at FROM ops.handoff h "
            "WHERE h.decision_id = ? AND h.version = ?",
            decision_id,
            decision["currentVersion"],
        ).fetchone()
        if (
            row is None
            or row[2] is not None
            or not isinstance(row[1], datetime)
            or row[1] <= SystemClock().now()
        ):
            raise ContentFreeError("not-found")
        proposal = _decision_version(cursor, decision_id, decision["currentVersion"])
        item = evidence.get(cursor, str(row[0]))
        if item is None or not isinstance(item.content, dict):
            raise ContentFreeError("not-found")
        return access.handoff_for_caller(
            item.content,
            proposal,
            scope,
            lambda hash_value: (
                evidence.get(cursor, hash_value) if isinstance(hash_value, str) else None
            ),
        )
    finally:
        cursors.close()


@api_router.get("/decisions/{decisionId}/reconciliation", name="getReconciliation")
def get_reconciliation(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    identity: UserIdentity = _GET_RECONCILIATION_AUTH,
) -> dict[str, Any]:
    """Return read-back candidates and outcomes for the current hand-off, section 5.4."""
    scope = _scope(identity)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        decision, _etag, case_id = _decision_document(cursor, decision_id)
        _visible_case(cursor, case_id, scope)
        proposal = _decision_version(cursor, decision_id, decision["currentVersion"])
        handoff = _handoff_for_version(
            cursor, decision_id, decision["currentVersion"], proposal, scope
        )
        if handoff is None:
            raise ContentFreeError("not-found")
        documents = _reconciliations_for_handoff(
            cursor, str(handoff["handoffId"]), handoff, proposal, scope
        )
        if not documents:
            raise ContentFreeError("not-found")
        return documents[-1]
    finally:
        cursors.close()


@api_router.get("/decisions/{decisionId}/versions/{version}", name="getProposalVersion")
def get_proposal_version(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    version: int,
    request: Request,
    identity: UserIdentity = _GET_PROPOSAL_VERSION_AUTH,
) -> dict[str, Any]:
    """Return proposal content with inaccessible elements withheld under section 4.14."""
    scope = _scope(identity)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        document, _etag, case_id = _decision_document(db_cursor, decision_id)
        _visible_case(db_cursor, case_id, scope)
        proposal = _decision_version(db_cursor, decision_id, version)
        result = access.proposal_for_caller(
            proposal,
            scope,
            lambda hash_value: (
                evidence.get(db_cursor, hash_value) if isinstance(hash_value, str) else None
            ),
        )
        handoff = _handoff_for_version(db_cursor, decision_id, version, proposal, scope)
        if handoff is not None:
            result["handoff"] = handoff
            result["reconciliations"] = _reconciliations_for_handoff(
                db_cursor, str(handoff["handoffId"]), handoff, proposal, scope
            )
        return result
    finally:
        cursors.close()


class _EvaluationInput:
    def __init__(
        self, proposal: dict[str, Any], options: list[dict[str, Any]], scope: AccessScope
    ) -> None:
        self.proposal = deepcopy(proposal)
        self.options = deepcopy(options)
        self.scope = scope


class _CheckedEvaluation:
    def __init__(self, pending: _EvaluationInput, result: list[dict[str, Any]]) -> None:
        self.pending = pending
        self.result = result

    def evaluate(
        self, proposal: dict[str, Any], options: list[dict[str, Any]], scope: AccessScope
    ) -> list[dict[str, Any]]:
        if (
            proposal != self.pending.proposal
            or options != self.pending.options
            or scope != self.pending.scope
        ):
            raise ContentFreeError("state-conflict")
        return self.result


class _FailedEvaluation:
    def __init__(self, error: ContentFreeError) -> None:
        self.error = error

    def evaluate(
        self, proposal: dict[str, Any], options: list[dict[str, Any]], scope: AccessScope
    ) -> list[dict[str, Any]]:
        raise self.error


class _SnapshotEvaluation:
    def __init__(
        self,
        cursor: Any,
        decision_id: str,
        handoff_id: Any,
        snapshot: Any,
        evaluator: RuleEvaluator,
    ) -> None:
        self.cursor = cursor
        self.decision_id = decision_id
        self.handoff_id = handoff_id
        self.snapshot = snapshot
        self.evaluator = evaluator

    def evaluate(
        self, proposal: dict[str, Any], options: list[dict[str, Any]], scope: AccessScope
    ) -> list[dict[str, Any]]:
        if _disposition_snapshot(self.cursor, self.decision_id, self.handoff_id) != self.snapshot:
            raise ContentFreeError("state-conflict")
        return self.evaluator.evaluate(proposal, options, scope)


def _reconciliation_snapshot(cursor: Any, decision_id: str, handoff_id: Any) -> Any:
    return cursor.execute(
        "SELECT TOP (1) r.reconciliation_id, r.outcome, r.candidates, r.committer_reason, "
        "r.disposition, r.command_evidence_hashes, r.confirmation, h.evidence_hash, "
        "h.invalidated_at FROM ops.reconciliation AS r JOIN ops.handoff AS h "
        "ON h.handoff_id = r.handoff_id WHERE h.decision_id = ? AND h.handoff_id = ? "
        "ORDER BY r.recorded_at DESC",
        decision_id,
        handoff_id,
    ).fetchone()


def _evaluate_current_data(
    pending: _EvaluationInput, connector: Any, evaluator: Any, ids: set[str]
) -> _CheckedEvaluation:
    """Evaluate the committed option on current scoped inputs, section 5.4."""
    records = connector.read(ConnectorQuery(object_ids=tuple(sorted(ids))), pending.scope)
    if (
        len(records) != len(ids)
        or {record.source_id for record in records} != ids
        or any(
            not can_see(pending.scope, record.label)
            or record.organisational_unit not in pending.scope.organisational_units
            for record in records
        )
    ):
        raise ContentFreeError("rules-failed")
    proposal = {
        **pending.proposal,
        "currentData": [record.model_dump(mode="json", by_alias=True) for record in records],
    }
    return _CheckedEvaluation(pending, evaluator.evaluate(proposal, pending.options, pending.scope))


def _read_replay(cursor: Any, scope: IdempotencyScope, digest: str) -> StoredResponse | None:
    if not is_valid_key(scope.key):
        raise ContentFreeError("validation")
    try:
        cursor.execute("SET LOCK_TIMEOUT 0")
        row = cursor.execute(
            "SELECT request_hash, response_status, response_etag, response_body "
            "FROM ops.idempotency_key WHERE caller_hash = ? AND resource = ? "
            "AND idempotency_key = ?",
            scope.caller,
            scope.resource,
            scope.key,
        ).fetchone()
    except Exception as error:
        message = str(error).lower()
        if (
            getattr(error, "native_error", None) == 1222
            or "1222" in message
            or "timeout expired" in message
        ):
            raise ContentFreeError("request-in-progress") from None
        raise
    finally:
        with suppress(Exception):
            cursor.execute("SET LOCK_TIMEOUT -1")
    if row is None:
        return None
    if str(row[0]) != digest:
        raise ContentFreeError("idempotency-conflict")
    if row[1] is None or row[3] is None:
        raise ContentFreeError("request-in-progress")
    if not isinstance(row[1], int):
        raise ContentFreeError("refused:database-error")
    return StoredResponse(
        row[1], str(row[2]) if row[2] is not None else None, json.loads(str(row[3]))
    )


def _disposition_snapshot(cursor: Any, decision_id: str, handoff_id: Any) -> Any:
    row = cursor.execute(
        "SELECT d.state, d.state_sequence, d.current_version, d.content_hash, "
        "p.evidence_hash, h.evidence_hash, r.access_scope "
        "FROM ops.decision AS d JOIN ops.proposal_version AS p "
        "ON p.decision_id = d.decision_id AND p.version = d.current_version "
        "JOIN ops.run AS r ON r.run_id = p.run_id "
        "JOIN ops.handoff AS h ON h.decision_id = d.decision_id "
        "AND h.version = d.current_version AND h.handoff_id = ? "
        "WHERE d.decision_id = ?",
        handoff_id,
        decision_id,
    ).fetchone()
    reconciliation = _reconciliation_snapshot(cursor, decision_id, handoff_id)
    if row is None or reconciliation is None:
        raise ContentFreeError("state-conflict")
    return tuple(row), tuple(reconciliation)


def _prepare_disposition(
    cursor: Any, request: Request, decision_id: str, body: dict[str, Any], if_match: str | None
) -> tuple[Any, _EvaluationInput | None, set[str]]:
    snapshot = _disposition_snapshot(cursor, decision_id, body.get("handoffId"))
    row, reconciliation = snapshot
    if if_match is None:
        raise ContentFreeError("precondition-required")
    if if_match != f'"{row[2]}:{row[3]}:{row[1]}"':
        raise ContentFreeError("state-conflict")
    proposal_item = evidence.get(cursor, str(row[4]))
    handoff_item = evidence.get(cursor, str(row[5]))
    if (
        proposal_item is None
        or not isinstance(proposal_item.content, dict)
        or handoff_item is None
        or not isinstance(handoff_item.content, dict)
    ):
        raise ContentFreeError("refused:database-error")
    proposal = deepcopy(proposal_item.content)
    handoff = handoff_item.content
    bases = handoff.get("baseVersions")
    if (
        not isinstance(bases, list)
        or not bases
        or any(
            not isinstance(item, dict)
            or not isinstance(item.get("object"), str)
            or not item["object"]
            for item in bases
        )
    ):
        raise ContentFreeError("refused:database-error")
    ids = {item["object"] for item in bases}
    config = reconciliation_commands._config(proposal, _types(request))
    candidates = json.loads(str(reconciliation[2]))
    option = reconciliation_commands._candidate_option(
        proposal, handoff, candidates, config, handoff["optionId"]
    )
    pending = (
        _EvaluationInput(proposal, [option], runs._decode_scope(row[6]))
        if option is not None
        else None
    )
    return snapshot, pending, ids


def _reconciliation_command(
    request: Request,
    decision_id: str,
    body: dict[str, Any],
    identity: UserIdentity,
    idempotency_key: str | None,
    if_match: str | None,
    *,
    operation: str,
) -> JSONResponse:
    if not isinstance(idempotency_key, str):
        raise ContentFreeError("validation")
    route_template = f"/decisions/{{decisionId}}/reconciliation/{operation}"
    digest = request_hash("POST", route_template, body)
    scope = IdempotencyScope(
        caller_hash(identity.object_id),
        f"/decisions/{decision_id}/reconciliation/{operation}",
        idempotency_key,
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cached_evaluation: _CheckedEvaluation | _FailedEvaluation | None = None
        snapshot_before = None
        if operation == "dispositions" and body.get("outcome") == "accepted":
            cursor = cursors.enter_context(closing(connection.cursor()))
            replay = _read_replay(cursor, scope, digest)
            if replay is not None:
                connection.rollback()
                return JSONResponse(
                    replay.body,
                    status_code=replay.status,
                    headers={"ETag": replay.etag} if replay.etag else None,
                )
            try:
                reconciliation_commands._validate_request(
                    body, Path(request.app.state.contracts_dir), "dispositionRequest"
                )
                snapshot_before, pending, ids = _prepare_disposition(
                    cursor, request, decision_id, body, if_match
                )
                connection.rollback()
                if pending is not None:
                    connector = getattr(request.app.state, "connector_client", None)
                    evaluator = getattr(request.app.state, "rule_evaluator", None)
                    if connector is None or evaluator is None:
                        raise ContentFreeError("not-ready")
                    cached_evaluation = _evaluate_current_data(pending, connector, evaluator, ids)
                else:
                    cached_evaluation = _FailedEvaluation(ContentFreeError("state-conflict"))
            except ContentFreeError as error:
                connection.rollback()
                cached_evaluation = _FailedEvaluation(error)
        return _reconciliation_command_transaction(
            request,
            decision_id,
            body,
            identity,
            if_match,
            operation,
            scope,
            digest,
            connection,
            cached_evaluation,
            snapshot_before,
        )
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def _reconciliation_command_transaction(
    request: Request,
    decision_id: str,
    body: dict[str, Any],
    identity: UserIdentity,
    if_match: str | None,
    operation: str,
    scope: IdempotencyScope,
    digest: str,
    connection: Any,
    cached_evaluation: _CheckedEvaluation | _FailedEvaluation | None,
    snapshot_before: Any,
) -> JSONResponse:
    cursors = ExitStack()
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(cursor, scope, digest)
        if replay is not None:
            connection.rollback()
            return JSONResponse(
                replay.body,
                status_code=replay.status,
                headers={"ETag": replay.etag} if replay.etag else None,
            )
        if if_match is None:
            raise ContentFreeError("precondition-required")
        decision_case = cursor.execute(
            "SELECT case_id FROM ops.decision WHERE decision_id = ?",
            decision_id,
        ).fetchone()
        if decision_case is None:
            raise ContentFreeError("not-found")
        case_id = str(decision_case[0])
        case_lock = cursor.execute(
            "SELECT case_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        row = cursor.execute(
            "SELECT state_sequence, current_version, content_hash FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
            decision_id,
            case_id,
        ).fetchone()
        if case_lock is None or row is None:
            raise ContentFreeError("not-found")
        sequence, version, current_hash = row
        if not isinstance(sequence, int) or not isinstance(version, int):
            raise ContentFreeError("refused:database-error")
        etag = f'"{version}:{current_hash}:{sequence}"'
        if if_match != etag:
            raise ContentFreeError("state-conflict")
        writer = AuditWriter(SystemClock())
        clock = SystemClock()
        cancellations = DecisionActionCancellations(writer)
        options: dict[str, Callable[..., Any]] = {
            "reasons": reconciliation_commands.record_reason_with_cursor,
            "dispositions": reconciliation_commands.dispose_with_cursor,
            "confirmations": reconciliation_commands.confirm_with_cursor,
        }
        command = options[operation]
        command_arguments: dict[str, Any] = {
            "handoff_id": body.get("handoffId"),
            "request": body,
            "identity": identity,
            "decision_types": _types(request),
            "contracts_dir": Path(request.app.state.contracts_dir),
            "clock": clock,
            "expected_sequence": sequence,
        }
        if operation == "dispositions":
            rule_evaluator = getattr(request.app.state, "rule_evaluator", None)
            if body.get("outcome") == "accepted":
                if (
                    rule_evaluator is None
                    or getattr(request.app.state, "connector_client", None) is None
                ):
                    raise ContentFreeError("not-ready")
                rule_evaluator = cached_evaluation
                if snapshot_before is not None and rule_evaluator is not None:
                    rule_evaluator = _SnapshotEvaluation(
                        cursor, decision_id, body.get("handoffId"), snapshot_before, rule_evaluator
                    )
            command_arguments.update(
                cancellations=cancellations,
                rules=rule_evaluator,
            )
        elif operation == "confirmations":
            command_arguments["cancellations"] = cancellations
        command(cursor, writer, decision_id, **command_arguments)
        document, response_etag, current_case_id = _decision_document(cursor, decision_id)
        store_response(
            cursor,
            scope,
            StoredResponse(200, response_etag, document),
            case_id=current_case_id,
        )
        connection.commit()
        return JSONResponse(document, status_code=200, headers={"ETag": response_etag})
    except RecordedRefusal:
        release(cursor, scope)
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.post(
    "/decisions/{decisionId}/reconciliation/reasons", name="recordReconciliationReason"
)
def record_reconciliation_reason(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _RECORD_RECONCILIATION_REASON_AUTH,
) -> JSONResponse:
    """Record the committer's reconciliation reason under sections 5.4 and 10.3."""
    return _reconciliation_command(
        request,
        decision_id,
        body,
        identity,
        idempotency_key,
        if_match,
        operation="reasons",
    )


@api_router.post(
    "/decisions/{decisionId}/reconciliation/dispositions",
    name="recordReconciliationDisposition",
)
def record_reconciliation_disposition(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _RECORD_RECONCILIATION_DISPOSITION_AUTH,
) -> JSONResponse:
    """Record a reconciliation disposition under sections 5.4 and 10.3."""
    return _reconciliation_command(
        request,
        decision_id,
        body,
        identity,
        idempotency_key,
        if_match,
        operation="dispositions",
    )


@api_router.post(
    "/decisions/{decisionId}/reconciliation/confirmations",
    name="confirmReconciliation",
)
def confirm_reconciliation(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _CONFIRM_RECONCILIATION_AUTH,
) -> JSONResponse:
    """Confirm an unknown reconciliation outcome under sections 5.4 and 10.3."""
    return _reconciliation_command(
        request,
        decision_id,
        body,
        identity,
        idempotency_key,
        if_match,
        operation="confirmations",
    )


@api_router.post("/cases/{caseId}/closures", name="closeCase")
def close_case(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    identity: UserIdentity = _CLOSE_CASE_AUTH,
) -> JSONResponse:
    """Close a case as handled outside the solution under sections 5.6 and 10.3."""
    if not isinstance(idempotency_key, str):
        raise ContentFreeError("validation")
    if set(body) != {"reason"} or not isinstance(body.get("reason"), str):
        raise ContentFreeError("validation")
    digest = request_hash("POST", "/cases/{caseId}/closures", body)
    scope = IdempotencyScope(
        caller_hash(identity.object_id),
        f"/cases/{case_id}/closures",
        idempotency_key,
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(cursor, scope, digest)
        if replay is not None:
            connection.rollback()
            return JSONResponse(replay.body, status_code=replay.status)
        writer = AuditWriter(SystemClock())
        closures.close_case_handled_outside_with_cursor(
            cursor,
            writer,
            case_id,
            identity=identity,
            decision_types=_types(request),
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(writer),
            reason=body["reason"],
        )
        row = cursor.execute(
            "SELECT case_id, decision_type, correlation_id, state, outcome "
            "FROM ops.[case] WHERE case_id = ?",
            case_id,
        ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        document = _case_document(cursor, row)
        store_response(cursor, scope, StoredResponse(200, None, document), case_id=case_id)
        connection.commit()
        return JSONResponse(document, status_code=200)
    except RecordedRefusal:
        release(cursor, scope)
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def _decision_command(
    request: Request,
    decision_id: str,
    body: dict[str, Any],
    identity: UserIdentity,
    idempotency_key: str | None,
    if_match: str | None,
    *,
    operation: str,
) -> JSONResponse:
    if not isinstance(idempotency_key, str):
        raise ContentFreeError("validation")
    route_template = f"/decisions/{{decisionId}}/{operation}"
    digest = request_hash("POST", route_template, body)
    scope = IdempotencyScope(
        caller_hash(identity.object_id),
        f"/decisions/{decision_id}/{operation}",
        idempotency_key,
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(db_cursor, scope, digest)
        if replay is not None:
            connection.rollback()
            return JSONResponse(
                replay.body,
                status_code=replay.status,
                headers={"ETag": replay.etag} if replay.etag else None,
            )
        if if_match is None:
            raise ContentFreeError("precondition-required")
        decision_case = db_cursor.execute(
            "SELECT case_id FROM ops.decision WHERE decision_id = ?",
            decision_id,
        ).fetchone()
        if decision_case is None:
            raise ContentFreeError("not-found")
        case_lock = db_cursor.execute(
            "SELECT case_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            str(decision_case[0]),
        ).fetchone()
        if case_lock is None:
            raise ContentFreeError("not-found")
        row = db_cursor.execute(
            "SELECT state_sequence, current_version, content_hash FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
            decision_id,
            str(decision_case[0]),
        ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        sequence, version, current_hash = row
        if not isinstance(sequence, int) or not isinstance(version, int):
            raise ContentFreeError("refused:database-error")
        etag = f'"{version}:{current_hash}:{sequence}"'
        if if_match != etag:
            raise ContentFreeError("state-conflict")
        writer = AuditWriter(SystemClock())
        clock = SystemClock()
        cancellations = DecisionActionCancellations(writer)
        if operation == "rejections":
            approvals.record_rejection(
                db_cursor,
                decision_id=decision_id,
                request=body,
                identity=identity,
                decision_types=_types(request),
                contracts_dir=Path(request.app.state.contracts_dir),
                writer=writer,
                clock=clock,
                cancellations=cancellations,
                expected_sequence=sequence,
            )
        else:
            approvals.record_approval(
                db_cursor,
                decision_id=decision_id,
                request=body,
                identity=identity,
                decision_types=_types(request),
                contracts_dir=Path(request.app.state.contracts_dir),
                writer=writer,
                clock=clock,
                cancellations=cancellations,
                expected_sequence=sequence,
                kind="consent" if operation == "consents" else "approval",
            )
        document, response_etag, case_id = _decision_document(db_cursor, decision_id)
        store_response(
            db_cursor,
            scope,
            StoredResponse(200, response_etag, document),
            case_id=case_id,
        )
        connection.commit()
        return JSONResponse(document, status_code=200, headers={"ETag": response_etag})
    except RecordedRefusal:
        release(db_cursor, scope)
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.post("/decisions/{decisionId}/approvals", name="approveDecision")
def approve_decision(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _APPROVE_DECISION_AUTH,
) -> JSONResponse:
    """Approve a version-bound option under sections 5.2 and 10.1."""
    return _decision_command(
        request, decision_id, body, identity, idempotency_key, if_match, operation="approvals"
    )


@api_router.post("/decisions/{decisionId}/consents", name="consentDecision")
def consent_decision(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _CONSENT_DECISION_AUTH,
) -> JSONResponse:
    """Record consent for a version-bound option under sections 5.2 and 10.1."""
    return _decision_command(
        request, decision_id, body, identity, idempotency_key, if_match, operation="consents"
    )


@api_router.post("/decisions/{decisionId}/rejections", name="rejectDecision")
def reject_decision(
    decision_id: Annotated[str, PathParam(alias="decisionId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    identity: UserIdentity = _REJECT_DECISION_AUTH,
) -> JSONResponse:
    """Reject options or record no change under sections 5.2 and 10.1."""
    return _decision_command(
        request, decision_id, body, identity, idempotency_key, if_match, operation="rejections"
    )


@api_router.post("/cases/{caseId}/runs", name="requestRun")
def request_case_run(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    identity: UserIdentity = _REQUEST_RUN_AUTH,
) -> JSONResponse:
    """Queue a person-scoped run request without adding requesters, sections 4.13 and 10.3."""
    if not isinstance(idempotency_key, str):
        raise ContentFreeError("validation")
    digest = request_hash("POST", "/cases/{caseId}/runs", body)
    scope = IdempotencyScope(
        caller_hash(identity.object_id), f"/cases/{case_id}/runs", idempotency_key
    )
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        replay = claim(db_cursor, scope, digest)
        if replay is not None:
            connection.rollback()
            return JSONResponse(replay.body, status_code=replay.status)
        if body:
            raise ContentFreeError("validation")
        case = _visible_case(db_cursor, case_id, _scope(identity))
        runs.request_run(
            db_cursor,
            SystemClock(),
            case_id,
            "person-request",
            requesting_scope=_scope(identity),
        )
        document = _case_document(db_cursor, case)
        store_response(db_cursor, scope, StoredResponse(202, None, document), case_id=case_id)
        connection.commit()
        return JSONResponse(document, status_code=202)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@api_router.get("/runs/{runId}/trace", name="getRunTrace")
def get_run_trace(
    run_id: Annotated[str, PathParam(alias="runId")],
    request: Request,
    identity: UserIdentity = _GET_RUN_TRACE_AUTH,
) -> dict[str, Any]:
    """Read trace steps and expose evidence references only to approvers and auditors."""
    scope = _scope(identity)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        run = db_cursor.execute(
            "SELECT r.case_id, c.organisational_unit, r.decision_type FROM ops.run r "
            "JOIN ops.[case] c ON c.case_id = r.case_id WHERE r.run_id = ?",
            run_id,
        ).fetchone()
        if run is None or str(run[1]) not in scope.organisational_units:
            raise ContentFreeError("not-found")
        items = db_cursor.execute(
            "SELECT step, name, started_at, duration_ms, outcome, evidence_hashes "
            "FROM ops.run_trace_step WHERE run_id = ? ORDER BY step",
            run_id,
        ).fetchall()
        type_id, separator, version = str(run[2]).rpartition("@")
        if not separator or not version.isdigit():
            raise ContentFreeError("refused:database-error")
        config = _types(request).get((type_id, int(version)))
        if config is None:
            raise ContentFreeError("refused:database-error")
        allow_evidence = _has_role(
            identity,
            config["approverMapping"]["role"],
            *(item["role"] for item in config["approverMapping"].get("consents", [])),
            "Auditor",
        )
        steps = []
        for item in items:
            hashes = json.loads(str(item[5]))
            references = []
            if allow_evidence:
                for hash_value in hashes:
                    evidence_item = evidence.get(db_cursor, str(hash_value))
                    if evidence_item is not None and _evidence_visible(scope, evidence_item):
                        references.append(str(hash_value))
            steps.append(
                {
                    "step": int(item[0]),
                    "name": str(item[1]),
                    "startedAt": _utc(item[2]),
                    "durationMs": int(item[3]),
                    "outcome": str(item[4]),
                    "evidenceReferences": references,
                }
            )
        return {"runId": run_id, "steps": steps}
    finally:
        cursors.close()


@api_router.get("/cases", name="listCases")
def list_cases(
    request: Request,
    state: str | None = None,
    decision_type: str | None = Query(default=None, alias="decisionType"),
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_CASES_AUTH,
) -> dict[str, Any]:
    """List cases in the caller's organisational units under section 10.3."""
    scope = _scope(identity)
    size = page_size(limit)
    filters: dict[str, object] = {
        "state": state,
        "decisionType": decision_type,
        "from": from_.isoformat() if from_ else None,
        "to": to.isoformat() if to else None,
    }
    digest = filter_digest(filters, "created_at,case_id")
    last = decode_cursor(cursor, digest) if cursor else None
    if not scope.organisational_units:
        return {"items": []}
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        units = sorted(scope.organisational_units)
        last_time: datetime | None = None
        last_case_id: str | None = None
        if last is not None:
            timestamp, separator, last_case_id = last.partition("|")
            if not separator:
                raise ContentFreeError("cursor-expired")
            try:
                last_time = datetime.fromisoformat(timestamp)
            except ValueError:
                raise ContentFreeError("cursor-expired") from None
        rows = db_cursor.execute(
            "SELECT TOP (?) case_id, decision_type, correlation_id, state, outcome, "
            "organisational_unit, created_at FROM ops.[case] "
            "WHERE organisational_unit IN (SELECT value FROM OPENJSON(?)) "
            "AND (? IS NULL OR state = ?) AND (? IS NULL OR decision_type = ?) "
            "AND (? IS NULL OR created_at >= ?) AND (? IS NULL OR created_at <= ?) "
            "AND (? IS NULL OR created_at > TRY_CONVERT(datetimeoffset, ?) "
            "OR (created_at = TRY_CONVERT(datetimeoffset, ?) AND case_id > ?)) "
            "ORDER BY created_at, case_id",
            size + 1,
            json.dumps(units),
            state,
            state,
            decision_type,
            decision_type,
            from_,
            from_,
            to,
            to,
            last_time,
            last_time,
            last_time,
            last_case_id,
        ).fetchall()
        more = len(rows) > size
        rows = rows[:size]
        result: dict[str, Any] = {
            "items": [_case_document(db_cursor, row) for row in rows],
        }
        if more:
            row = rows[-1]
            key = f"{row[6].isoformat()}|{row[0]}"
            result["next"] = _page_link(request, encode_cursor(key, digest), size)
        return result
    finally:
        cursors.close()


@api_router.get("/cases/{caseId}", name="getCase")
def get_case(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    identity: UserIdentity = _GET_CASE_AUTH,
) -> dict[str, Any]:
    """Read one case and its decision identifiers within the caller's scope."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            return _case_document(cursor, _visible_case(cursor, case_id, _scope(identity)))
    finally:
        connection.close()


def _action_document(
    cursor: Any, action_id: str, identity: UserIdentity, request: Request
) -> dict[str, Any]:
    row = cursor.execute(
        "SELECT a.action_id, r.case_id, a.run_id, a.option_id, a.action_type, "
        "a.idempotency_key, a.expires_at, a.parameters, r.decision_type, "
        "p.decision_id, p.version, r.decision_id "
        "FROM ops.action_request a JOIN ops.run r ON r.run_id = a.run_id "
        "LEFT JOIN ops.proposal_version p ON p.run_id = r.run_id "
        "WHERE a.action_id = ?",
        action_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    scope = _scope(identity)
    case = _visible_case(cursor, str(row[1]), scope)
    case_type, case_separator, case_version = str(case[1]).rpartition("@")
    type_id, separator, version = str(row[8]).rpartition("@")
    if (
        not case_separator
        or not case_version.isdigit()
        or not separator
        or not version.isdigit()
        or case_type != type_id
    ):
        raise ContentFreeError("refused:database-error")
    config = _types(request).get((type_id, int(version)))
    if config is None:
        raise ContentFreeError("refused:database-error")
    transitions = cursor.execute(
        "SELECT state, occurred_at, outcome FROM ops.action_transition "
        "WHERE action_id = ? ORDER BY transition_sequence",
        action_id,
    ).fetchall()
    document: dict[str, Any] = {
        "actionId": str(row[0]),
        "caseId": str(row[1]),
        "runId": str(row[2]),
        "optionId": str(row[3]),
        "actionType": str(row[4]),
        "idempotencyKey": str(row[5]),
        "expiresAt": _utc(row[6]),
        "state": str(transitions[-1][0]) if transitions else "Requested",
        "transitions": [
            {"state": str(item[0]), "time": _utc(item[1]), "outcome": str(item[2])}
            for item in transitions
        ],
    }
    decision_id = row[9] if row[9] is not None else row[11]
    if decision_id is not None:
        document["decisionId"] = str(decision_id)
    if row[10] is not None:
        document["version"] = int(row[10])
    mapping = config["approverMapping"]
    roles = ("Auditor", mapping["role"], *(item["role"] for item in mapping.get("consents", [])))
    if _has_role(identity, *roles):
        label_data = proposals._label(cursor, str(row[2]))
        if label_data is not None:
            label = Label(DataClass[label_data["dataClass"]], frozenset(label_data["restrictions"]))
            if can_see(scope, label):
                document["parameters"] = json.loads(str(row[7]))
    return document


@api_router.get("/cases/{caseId}/actions", name="listCaseActions")
def list_case_actions(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_CASE_ACTIONS_AUTH,
) -> dict[str, Any]:
    """List a visible case's actions with stable cursor paging under section 10.3."""
    size = page_size(limit)
    digest = filter_digest({"caseId": case_id}, "action_id")
    last = decode_cursor(cursor, digest) if cursor else None
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        _visible_case(db_cursor, case_id, _scope(identity))
        rows = db_cursor.execute(
            "SELECT TOP (?) a.action_id FROM ops.action_request a "
            "JOIN ops.run r ON r.run_id = a.run_id "
            "WHERE r.case_id = ? AND (? IS NULL OR a.action_id > ?) "
            "ORDER BY a.action_id",
            size + 1,
            case_id,
            last,
            last,
        ).fetchall()
        items = rows[:size]
        result: dict[str, Any] = {
            "items": [_action_document(db_cursor, str(row[0]), identity, request) for row in items]
        }
        if len(rows) > size:
            result["next"] = _page_link(request, encode_cursor(str(items[-1][0]), digest), size)
        return result
    finally:
        cursors.close()


@api_router.get("/actions/{actionId}", name="getAction")
def get_action(
    action_id: Annotated[str, PathParam(alias="actionId")],
    request: Request,
    identity: UserIdentity = _GET_ACTION_AUTH,
) -> dict[str, Any]:
    """Read an action and its transitions within the caller's scope, section 10.3."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            return _action_document(cursor, action_id, identity, request)
    finally:
        connection.close()


@api_router.get("/runs/{runId}", name="getRun")
def get_run(
    run_id: Annotated[str, PathParam(alias="runId")],
    request: Request,
    identity: UserIdentity = _GET_RUN_AUTH,
) -> dict[str, Any]:
    """Read a run only when its case is in the caller's scope, section 10.3."""
    scope = _scope(identity)
    if not scope.organisational_units:
        raise ContentFreeError("not-found")
    connection = _connection(request)
    try:
        units = sorted(scope.organisational_units)
        with closing(connection.cursor()) as db_cursor:
            row = db_cursor.execute(
                "SELECT r.run_id, r.case_id, r.decision_type, r.workflow, r.agent, "
                "r.input_snapshot_hash, r.started_at, o.outcome, o.ended_at, o.input_snapshot_hash "
                "FROM ops.run r JOIN ops.[case] c ON c.case_id = r.case_id "
                "LEFT JOIN ops.run_outcome o ON o.run_id = r.run_id "
                "WHERE r.run_id = ? AND c.organisational_unit IN "
                "(SELECT value FROM OPENJSON(?))",
                run_id,
                json.dumps(units),
            ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        value: dict[str, Any] = {
            "runId": str(row[0]),
            "caseId": str(row[1]),
            "decisionType": str(row[2]),
            "workflow": str(row[3]),
            "startedAt": row[6].isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        }
        if row[4] is not None:
            value["agent"] = str(row[4])
        if row[7] is not None:
            value["outcome"] = str(row[7])
            value["endedAt"] = row[8].isoformat(timespec="milliseconds").replace("+00:00", "Z")
        snapshot_hash = row[9] or row[5]
        if snapshot_hash is not None:
            value["inputSnapshotHash"] = str(snapshot_hash)
        return value
    finally:
        connection.close()


@api_router.get("/decision-types", name="listDecisionTypes")
def list_decision_types(
    request: Request,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_DECISION_TYPES_AUTH,
) -> dict[str, Any]:
    """List every released decision type version and current switches."""
    size = page_size(limit)
    configs = sorted(_types(request).values(), key=lambda item: (item["id"], item["version"]))
    digest = filter_digest({}, "id,version")
    last = decode_cursor(cursor, digest) if cursor else None
    if last:
        configs = [item for item in configs if _type_ref(item) > last]
    more = len(configs) > size
    selected = configs[:size]
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        db_cursor = cursors.enter_context(closing(connection.cursor()))
        result: dict[str, Any] = {
            "items": [_decision_type_document(db_cursor, config) for config in selected]
        }
        if more and selected:
            result["next"] = _page_link(
                request, encode_cursor(_type_ref(selected[-1]), digest), size
            )
        return result
    finally:
        cursors.close()


@api_router.get("/decision-types/{id}", name="getDecisionType")
def get_decision_type(
    id: str,
    request: Request,
    identity: UserIdentity = _GET_DECISION_TYPE_AUTH,
) -> dict[str, Any]:
    """Read the current released version and switches for a decision type."""
    configs = [item for item in _types(request).values() if item["id"] == id]
    if not configs:
        raise ContentFreeError("not-found")
    config = max(configs, key=lambda item: item["version"])
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            return _decision_type_document(cursor, config)
    finally:
        connection.close()


@api_router.put("/decision-types/{id}/switches", name="updateDecisionTypeSwitches")
def update_decision_type_switches(
    id: str,
    request: Request,
    body: SwitchesRequest,
    identity: UserIdentity = _UPDATE_SWITCHES_AUTH,
) -> dict[str, Any]:
    """Set emergency switches and audit the change, sections 6.4 and 13.4."""
    configs = [item for item in _types(request).values() if item["id"] == id]
    if not configs:
        raise ContentFreeError("not-found")
    config = max(configs, key=lambda item: item["version"])
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        changes = switches.Switches(body.agent_step, body.r3, body.intake, body.suspended)
        writer = AuditWriter(SystemClock())
        current = switches.set(
            cursor,
            writer,
            SystemClock(),
            config,
            changes,
            DecisionActionCancellations(writer),
            {"type": "person", "ref": identity.object_id},
            _request_correlation_id(),
        )
        connection.commit()
        result = dict(config)
        result["switches"] = {
            "agentStep": current.agent_step,
            "r3": current.r3,
            "intake": current.intake,
            "suspended": current.suspended,
        }
        return result
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def _list_files(
    request: Request, default: str, *, limit: int, cursor: str | None
) -> dict[str, Any]:
    size = page_size(limit)
    root = Path(request.app.state.config_root) / default
    files = []
    for path in sorted(root.glob("*")) if root.is_dir() else ():
        if path.suffix not in {".yaml", ".yml", ".json"} or not path.is_file():
            continue
        try:
            if path.suffix == ".json":
                value = json.loads(path.read_text())
            else:
                value = yaml.safe_load(path.read_text())
            name = value.get("name", value.get("id", path.stem))
            version = value.get("version", 1)
            if isinstance(name, str) and isinstance(version, (str, int)):
                files.append({"name": name, "version": str(version)})
        except (OSError, ValueError, AttributeError):
            continue
    files.sort(key=lambda item: (item["name"], item["version"]))
    digest = filter_digest({}, "name,version")
    last = decode_cursor(cursor, digest) if cursor else None
    if last:
        files = [item for item in files if f"{item['name']}@{item['version']}" > last]
    more = len(files) > size
    selected = files[:size]
    result: dict[str, Any] = {"items": selected}
    if more:
        key = f"{selected[-1]['name']}@{selected[-1]['version']}"
        result["next"] = _page_link(request, encode_cursor(key, digest), size)
    return result


@api_router.get("/agents", name="listAgents")
def list_agents(
    request: Request,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_AGENTS_AUTH,
) -> dict[str, Any]:
    """List released agent specification names and versions, section 10.3."""
    size = page_size(limit)
    agents = sorted(
        (
            {
                "name": specification.agent,
                "version": str(specification.version),
                "decisionRight": specification.decision_right,
                "modelRole": specification.model_role,
            }
            for specification in _agents(request).values()
        ),
        key=lambda item: (item["name"], item["version"]),
    )
    digest = filter_digest({}, "name,version")
    last = decode_cursor(cursor, digest) if cursor else None
    if last:
        agents = [item for item in agents if f"{item['name']}@{item['version']}" > last]
    more = len(agents) > size
    selected = agents[:size]
    result: dict[str, Any] = {"items": selected}
    if more:
        key = f"{selected[-1]['name']}@{selected[-1]['version']}"
        result["next"] = _page_link(request, encode_cursor(key, digest), size)
    return result


@api_router.get("/rule-sets", name="listRuleSets")
def list_rule_sets(
    request: Request,
    cursor: str | None = None,
    limit: int = 50,
    identity: UserIdentity = _LIST_RULE_SETS_AUTH,
) -> dict[str, Any]:
    """List released rule set names and versions, section 10.3."""
    return _list_files(request, "rule-sets", limit=limit, cursor=cursor)


def _read_event_batch(
    request: Request, scope: AccessScope, position: int
) -> tuple[list[str], int, bool]:
    connection = _connection(request)
    messages = []
    try:
        with closing(connection.cursor()) as cursor:
            batch = events.read_after(cursor, position, 100)
            for item in batch:
                position = item.position
                event_data = item.event.get("data")
                case_id = event_data.get("caseId") if isinstance(event_data, dict) else None
                if not isinstance(case_id, str) or not scope.organisational_units:
                    continue
                visible = cursor.execute(
                    "SELECT 1 FROM ops.[case] WHERE case_id = ? "
                    "AND organisational_unit IN (SELECT value FROM OPENJSON(?))",
                    case_id,
                    json.dumps(sorted(scope.organisational_units)),
                ).fetchone()
                if visible is not None:
                    messages.append(
                        f"id: {item.position}\ndata: "
                        f"{json.dumps(item.event, separators=(',', ':'))}\n\n"
                    )
            return messages, position, not batch
    finally:
        connection.close()


def _event_head(request: Request) -> int:
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            return events.head(cursor)
    finally:
        connection.close()


def _check_event_position(request: Request, position: int) -> None:
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            events.read_after(cursor, position, 1)
    finally:
        connection.close()


async def _event_stream(
    request: Request, identity: UserIdentity, scope: AccessScope, position: int
) -> AsyncIterator[str]:
    expiry = identity.expires_at
    while expiry is not None and datetime.now(UTC) < expiry:
        messages, position, empty = await asyncio.to_thread(
            _read_event_batch, request, scope, position
        )
        for message in messages:
            yield message
        if empty:
            yield ": heartbeat\n\n"
            await asyncio.sleep(5)


@api_router.get("/events", name="streamEvents")
async def stream_events(
    request: Request,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
    identity: UserIdentity = _STREAM_EVENTS_AUTH,
) -> StreamingResponse:
    """Stream scoped CloudEvents and resume from a retained position, section 10.5."""
    if last_event_id is not None:
        try:
            position = int(last_event_id)
            if position < 0:
                raise ValueError
        except ValueError:
            raise ContentFreeError("cursor-expired") from None
    else:
        position = await asyncio.to_thread(_event_head, request)
    await asyncio.to_thread(_check_event_position, request, position)
    return StreamingResponse(
        _event_stream(request, identity, _scope(identity), position),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _run_keys(request: Request) -> LocalRunTokenKeys:
    keys = request.app.state.run_token_keys
    if keys is None:
        raise ContentFreeError("not-ready")
    return cast(LocalRunTokenKeys, keys)


def _run_token_lifetime(request: Request) -> timedelta:
    seconds = request.app.state.run_token_lifetime_seconds
    if type(seconds) is not int or not 1 <= seconds <= 600:
        raise ContentFreeError("not-ready")
    return timedelta(seconds=seconds)


@internal_router.post("/runs", name="registerRun")
def register_run(
    request: Request,
    body: Annotated[dict[str, Any], Body()],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    identity: ServiceIdentity = _RUN_OPEN_AUTH,
) -> JSONResponse:
    """Open a run through the decision service's scoped registration interface."""
    if not isinstance(idempotency_key, str):
        raise ContentFreeError("validation")
    digest = request_hash("POST", "/internal/v1/runs", body)
    scope = IdempotencyScope(caller_hash(identity.unit), "/internal/v1/runs", idempotency_key)
    connection = _connection(request)
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        existing = claim(cursor, scope, digest)
        if existing is not None:
            headers = {"ETag": existing.etag} if existing.etag else None
            connection.rollback()
            return JSONResponse(existing.body, status_code=existing.status, headers=headers)
        if set(body) - {"caseId", "decisionType", "workflow", "requestId", "agent"}:
            raise ContentFreeError("refused:invalid-arguments")
        if "agent" in body:
            raise ContentFreeError("validation")
        try:
            case_id = body["caseId"]
            reference = body["decisionType"]
            workflow = body["workflow"]
            request_id = body.get("requestId")
            if (
                not isinstance(case_id, str)
                or not is_generated_id(case_id, IdPrefix.CASE)
                or not isinstance(reference, str)
                or not isinstance(workflow, str)
                or request_id is not None
                and not isinstance(request_id, str)
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}", workflow) is None
            ):
                raise ValueError
            type_id, separator, version_text = reference.rpartition("@")
            if not separator or not version_text.isdigit():
                raise ValueError
            config = _types(request)[(type_id, int(version_text))]
        except (KeyError, TypeError, ValueError):
            raise ContentFreeError("validation") from None
        definition = None
        workflow_name, separator, workflow_version = workflow.rpartition("@")
        if separator and workflow_version.isdecimal():
            definition = _workflows(request).get((workflow_name, int(workflow_version)))
            if definition is not None and workflow != f"{definition.workflow}@{definition.version}":
                definition = None
        agent = None
        budgets: dict[str, object] = {}
        if definition is not None and definition.agent is not None:
            agent_name, separator, agent_version = definition.agent.rpartition("@")
            if not separator or not agent_version.isdecimal():
                raise ContentFreeError("validation")
            specification = _agents(request).get((agent_name, int(agent_version)))
            if specification is None:
                raise ContentFreeError("validation")
            agent = definition.agent
            budgets = {
                "toolCalls": specification.budgets.tool_calls,
                "rounds": specification.budgets.rounds,
                "wallClockSeconds": specification.budgets.wall_clock_seconds,
                "tokens": specification.budgets.tokens,
            }
        run_id, token = runs.open_run(
            cursor,
            AuditWriter(SystemClock()),
            SystemClock(),
            _run_keys(request),
            case_id,
            config,
            workflow,
            agent,
            budgets,
            {"type": "workload", "ref": "decision-service"},
            decision_types=_types(request),
            request_id=request_id,
            lifetime=_run_token_lifetime(request),
        )
        response_body = {"runId": run_id, "runToken": token}
        store_response(cursor, scope, StoredResponse(201, None, response_body), case_id=case_id)
        connection.commit()
        return JSONResponse(response_body, status_code=201)
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


@internal_router.post("/runs/{runId}/token", name="renewRunToken")
def renew_run_token(
    run_id: Annotated[str, PathParam(alias="runId")],
    request: Request,
    identity: ServiceIdentity = _RUN_RENEW_AUTH,
) -> dict[str, str]:
    """Renew an open run token without changing run state, section 10.7."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            token = runs.renew_token(
                cursor,
                SystemClock(),
                _run_keys(request),
                run_id,
                lifetime=_run_token_lifetime(request),
            )
        connection.commit()
        return {"runToken": token}
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@internal_router.post("/runs/{runId}/proposals", name="submitProposal")
def submit_proposal(
    run_id: Annotated[str, PathParam(alias="runId")],
    request: Request,
    body: dict[str, Any],
    identity: ServiceIdentity = _RUN_SUBMIT_AUTH,
) -> dict[str, Any]:
    """Submit the run's single proposal version through its owning transaction."""
    notifications = getattr(request.app.state, "notifications", None)
    if getattr(request.app.state, "notifications_enabled", False) and notifications is None:
        raise ContentFreeError("not-ready")
    connection = _connection(request)
    try:
        writer = AuditWriter(SystemClock())
        result = proposals.submit(
            connection,
            run_id=run_id,
            submission=body,
            decision_types=_types(request),
            agents=_agents(request),
            contracts_dir=Path(request.app.state.contracts_dir),
            writer=writer,
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(writer),
            notifications=notifications,
        )
        return result
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@internal_router.get("/cases/{caseId}/run-requests", name="listOpenRunRequests")
def list_open_run_requests(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    identity: ServiceIdentity = _RUN_REQUESTS_AUTH,
) -> list[dict[str, Any]]:
    """Read pending run requests for an authorised workflow host, section 10.7."""
    connection = _connection(request)
    try:
        with closing(connection.cursor()) as cursor:
            values = runs.open_requests(cursor, case_id)
        return [
            {
                "requestId": item.request_id,
                "caseId": item.case_id,
                "decisionId": item.decision_id,
                "reason": item.reason,
            }
            for item in values
        ]
    finally:
        connection.close()


@internal_router.post("/object-changes", name="reportObjectChanges")
def report_object_changes(
    request: Request,
    body: ObjectChangesRequest,
    identity: ServiceIdentity = _OBJECTS_REPORT_AUTH,
) -> dict[str, int]:
    """Supersede decisions based on older validated object versions, section 10.7."""
    connection = _connection(request)
    try:
        writer = AuditWriter(SystemClock())
        count = supersession.supersede_dependants(
            connection,
            writer,
            objects=body.objects,
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(writer),
        )
        return {"superseded": count}
    finally:
        connection.close()


@internal_router.post("/source-changes", name="reportSourceChanges")
def report_source_changes(
    request: Request,
    body: SourceChangesRequest,
    identity: ServiceIdentity = _SOURCES_REPORT_AUTH,
) -> dict[str, int]:
    """Supersede decisions that cite withdrawn or changed sources, section 10.7."""
    connection = _connection(request)
    try:
        writer = AuditWriter(SystemClock())
        count = supersession.supersede_dependants(
            connection,
            writer,
            sources=body.sources,
            clock=SystemClock(),
            cancellations=DecisionActionCancellations(writer),
        )
        return {"superseded": count}
    finally:
        connection.close()
