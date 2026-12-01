"""Decision API and run registration routes, sections 10.3, 10.5 and 10.7."""

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import urlencode

import yaml  # type: ignore[import-untyped]
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.idempotency import (
    IdempotencyScope,
    StoredResponse,
    caller_hash,
    claim,
    request_hash,
    store_response,
)
from critical_path.core.ids import IdPrefix, is_generated_id
from critical_path.decision_log import actors
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events, proposals, runs, switches
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.scope import AccessScope, scope_from_identity
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from critical_path.service.auth import require_service, require_user
from critical_path.telemetry import correlation
from fastapi import APIRouter, Body, Depends, Header, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .paging import decode_cursor, encode_cursor, filter_digest, page_size

api_router = APIRouter()
internal_router = APIRouter()
_USER_AUTH = Depends(require_user)
_RUN_OPEN_AUTH = Depends(require_service("run.open"))
_RUN_RENEW_AUTH = Depends(require_service("run.renew"))
_RUN_SUBMIT_AUTH = Depends(require_service("run.submit"))
_RUN_REQUESTS_AUTH = Depends(require_service("run.requests"))

_API_ROLE_REQUIREMENTS = {
    "listCases": ("Reader",),
    "getCase": ("Reader",),
    "getRun": ("Reader",),
    "listDecisionTypes": ("Reader",),
    "getDecisionType": ("Reader",),
    "updateDecisionTypeSwitches": ("Use-case owner", "Security operations"),
    "listAgents": ("Use-case owner", "Auditor"),
    "listRuleSets": ("Use-case owner", "Auditor"),
    "streamEvents": ("Reader",),
}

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


class _NoActionCancellations:
    def cancel_decision(
        self, cursor: Any, decision_id: str, *, reason: str, except_option: str | None = None
    ) -> None:
        return None

    def cancel_version(self, cursor: Any, decision_id: str, version: int, *, reason: str) -> None:
        return None

    def cancel_case(self, cursor: Any, case_id: str, *, reason: str) -> None:
        return None

    def cancel_decision_type(self, cursor: Any, decision_type_id: str, *, reason: str) -> None:
        return None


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
    roles = _API_ROLE_REQUIREMENTS[operation]

    def check(
        request: Request,
        identity: UserIdentity = _USER_AUTH,
    ) -> UserIdentity:
        if not _has_role(identity, *roles):
            connection = _connection(request)
            try:
                _access_denied(connection.cursor(), identity)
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
_GET_RUN_AUTH = Depends(require_operation("getRun"))
_LIST_DECISION_TYPES_AUTH = Depends(require_operation("listDecisionTypes"))
_GET_DECISION_TYPE_AUTH = Depends(require_operation("getDecisionType"))
_UPDATE_SWITCHES_AUTH = Depends(require_operation("updateDecisionTypeSwitches"))
_LIST_AGENTS_AUTH = Depends(require_operation("listAgents"))
_LIST_RULE_SETS_AUTH = Depends(require_operation("listRuleSets"))
_STREAM_EVENTS_AUTH = Depends(require_operation("streamEvents"))


def _types(request: Request) -> dict[tuple[str, int], dict[str, Any]]:
    return cast(dict[tuple[str, int], dict[str, Any]], request.app.state.decision_types)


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
    value: dict[str, Any] = {
        "caseId": str(case_id),
        "state": str(state),
        "decisionType": str(type_ref),
        "correlationId": str(correlation_id),
        "decisions": [str(item[0]) for item in decision_rows],
        "actions": [],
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
    try:
        db_cursor = connection.cursor()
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
        connection.close()


@api_router.get("/cases/{caseId}", name="getCase")
def get_case(
    case_id: Annotated[str, PathParam(alias="caseId")],
    request: Request,
    identity: UserIdentity = _GET_CASE_AUTH,
) -> dict[str, Any]:
    """Read one case and its decision identifiers within the caller's scope."""
    connection = _connection(request)
    try:
        cursor = connection.cursor()
        return _case_document(cursor, _visible_case(cursor, case_id, _scope(identity)))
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
        row = (
            connection.cursor()
            .execute(
                "SELECT r.run_id, r.case_id, r.decision_type, r.workflow, r.agent, "
                "r.input_snapshot_hash, r.started_at, o.outcome, o.ended_at, o.input_snapshot_hash "
                "FROM ops.run r JOIN ops.[case] c ON c.case_id = r.case_id "
                "LEFT JOIN ops.run_outcome o ON o.run_id = r.run_id "
                "WHERE r.run_id = ? AND c.organisational_unit IN "
                "(SELECT value FROM OPENJSON(?))",
                run_id,
                json.dumps(units),
            )
            .fetchone()
        )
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
    try:
        db_cursor = connection.cursor()
        result: dict[str, Any] = {
            "items": [_decision_type_document(db_cursor, config) for config in selected]
        }
        if more and selected:
            result["next"] = _page_link(
                request, encode_cursor(_type_ref(selected[-1]), digest), size
            )
        return result
    finally:
        connection.close()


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
        return _decision_type_document(connection.cursor(), config)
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
    try:
        cursor = connection.cursor()
        changes = switches.Switches(body.agent_step, body.r3, body.intake, body.suspended)
        current = switches.set(
            cursor,
            AuditWriter(SystemClock()),
            SystemClock(),
            config,
            changes,
            _NoActionCancellations(),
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
        connection.close()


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
    return _list_files(request, "agents", limit=limit, cursor=cursor)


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
        cursor = connection.cursor()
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
        return events.head(connection.cursor())
    finally:
        connection.close()


def _check_event_position(request: Request, position: int) -> None:
    connection = _connection(request)
    try:
        events.read_after(connection.cursor(), position, 1)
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
    try:
        cursor = connection.cursor()
        existing = claim(cursor, scope, digest)
        if existing is not None:
            headers = {"ETag": existing.etag} if existing.etag else None
            connection.rollback()
            return JSONResponse(existing.body, status_code=existing.status, headers=headers)
        if set(body) - {"caseId", "decisionType", "workflow", "requestId", "agent"}:
            raise ContentFreeError("refused:invalid-arguments")
        if body.get("agent") is not None:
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
        run_id, token = runs.open_run(
            cursor,
            AuditWriter(SystemClock()),
            SystemClock(),
            _run_keys(request),
            case_id,
            config,
            workflow,
            None,
            {},
            {"type": "system", "ref": "decision-service"},
            decision_types=_types(request),
            request_id=request_id,
        )
        response_body = {"runId": run_id, "runToken": token}
        store_response(cursor, scope, StoredResponse(201, None, response_body), case_id=case_id)
        connection.commit()
        return JSONResponse(response_body, status_code=201)
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


@internal_router.post("/runs/{runId}/token", name="renewRunToken")
def renew_run_token(
    run_id: Annotated[str, PathParam(alias="runId")],
    request: Request,
    identity: ServiceIdentity = _RUN_RENEW_AUTH,
) -> dict[str, str]:
    """Renew an open run token without changing run state, section 10.7."""
    connection = _connection(request)
    try:
        token = runs.renew_token(connection.cursor(), SystemClock(), _run_keys(request), run_id)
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
    connection = _connection(request)
    try:
        result = proposals.submit(
            connection,
            run_id=run_id,
            submission=body,
            decision_types=_types(request),
            contracts_dir=Path(request.app.state.contracts_dir),
            writer=AuditWriter(SystemClock()),
            clock=SystemClock(),
            cancellations=_NoActionCancellations(),
        )
        return result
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
        values = runs.open_requests(connection.cursor(), case_id)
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
