"""Partner message API routes under sections 9.5, 10.1 and 10.6."""

from contextlib import ExitStack, closing
from typing import Annotated, Any, Literal

from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.clock import SystemClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import outbox
from critical_path.service.auth import _bearer
from critical_path.telemetry.correlation import get_correlation
from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field

from partner_exchange.auth import PartnerIdentity, PartnerTokenValidator

router = APIRouter()
_clock = SystemClock()
_audit_writer = AuditWriter(_clock)


class PartnerMessage(BaseModel):
    """Structured message body allowed by section 10.6."""

    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["sample-report"]
    references: list[Annotated[str, Field(min_length=1, max_length=255)]] = Field(
        min_length=1, max_length=10
    )
    text: str = Field(max_length=2000)


class PartnerResponse(BaseModel):
    """Partner answer body allowed by section 10.6."""

    model_config = ConfigDict(extra="forbid", strict=True)

    answer: Literal["accepted", "declined"]


def require_partner_identity(request: Request) -> PartnerIdentity:
    """Validate the bearer token before opening a partitioned connection."""
    validator: PartnerTokenValidator | None = request.app.state.partner_token_validator
    if validator is None:
        raise ContentFreeError("authentication-failed")
    return validator.validate(_bearer(request))


def _partition_connection(request: Request, identity: PartnerIdentity) -> Any:
    """Open a database connection with its partner partition set first."""
    connection_factory = request.app.state.database_connection
    connection = connection_factory()
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute(
                "EXEC sys.sp_set_session_context @key=N'partner', @value=?, @read_only=1",
                identity.partition,
            )
    except Exception:
        connection.close()
        raise
    return connection


@router.post("/messages", status_code=status.HTTP_202_ACCEPTED, name="submitPartnerMessage")
def submit_message(
    body: PartnerMessage,
    request: Request,
    identity: Annotated[PartnerIdentity, Depends(require_partner_identity)],
) -> dict[str, str]:
    """Store the message and its receipt record atomically under sections 6.2 and 10.6."""
    connection = _partition_connection(request, identity)
    message_id = new_id(IdPrefix.MESSAGE)
    correlation_id = get_correlation() or new_id(IdPrefix.CORRELATION)
    content = body.model_dump(mode="json")
    content_json = canonical_json(content).decode("utf-8")
    now = utc_timestamp(_clock.now())
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        cursor.execute(
            "INSERT INTO xs.partner_message "
            "(message_id, partner, message_type, content, content_hash, status, attempts, "
            "next_attempt_at, received_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, N'received', 0, SYSUTCDATETIME(), "
            "SYSUTCDATETIME(), SYSUTCDATETIME())",
            message_id,
            identity.partition,
            "sample-report",
            content_json,
            content_hash(content),
        )
        _audit_writer.append(
            cursor,
            AuditRecord(
                chain_id="unit:partner-exchange",
                event_type="signal.received",
                zone="cloud",
                correlation_id=correlation_id,
                message_id=message_id,
                # The authenticated partner partition identifies the external system.
                actor={"type": "system", "ref": identity.partition},
                versions={},
                evidence=(),
                outcome="received",
                occurred_at=now,
            ),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()
    return {"messageId": message_id, "status": "received"}


@router.get("/messages/{messageId}", name="getPartnerMessageStatus")
def get_message_status(
    message_id: Annotated[str, Path(alias="messageId")],
    request: Request,
    identity: Annotated[PartnerIdentity, Depends(require_partner_identity)],
) -> dict[str, str]:
    """Read only the caller's message status under section 9.5."""
    connection = _partition_connection(request, identity)
    try:
        with closing(connection.cursor()) as cursor:
            row = cursor.execute(
                "SELECT status FROM xs.partner_message WHERE message_id = ?",
                message_id,
            ).fetchone()
        if row is None:
            raise ContentFreeError("not-found")
        status_value = {"forwarded": "received"}.get(str(row[0]), str(row[0]))
        if status_value not in {"received", "held", "accepted", "rejected"}:
            raise ContentFreeError("not-found")
        return {"messageId": message_id, "status": status_value}
    finally:
        connection.close()


@router.get("/requests", name="listPartnerRequests")
def list_requests(
    request: Request,
    identity: Annotated[PartnerIdentity, Depends(require_partner_identity)],
) -> list[dict[str, str | int]]:
    """List unexpired requests in the caller's partition under section 10.6."""
    connection = _partition_connection(request, identity)
    try:
        with closing(connection.cursor()) as cursor:
            rows = cursor.execute(
                "SELECT request_ref, code, value, due_date, expires_at, state "
                "FROM xs.partner_request WHERE state = N'Requested' AND expires_at > ? "
                "ORDER BY expires_at, request_ref",
                utc_timestamp(_clock.now()),
            ).fetchall()
        return [
            {
                "requestRef": str(row[0]),
                "code": str(row[1]),
                "value": int(row[2]),
                "dueDate": row[3].isoformat(),
                "expiresAt": utc_timestamp(row[4]),
                "state": str(row[5]),
            }
            for row in rows
        ]
    finally:
        connection.close()


def _refusal(code: str) -> Response:
    """Return a content-free partner API refusal under section 10.6."""
    return Response(
        content=canonical_json(
            {
                "type": f"urn:problem:{code}",
                "title": "Refused",
                "status": 409,
            }
        ),
        status_code=409,
        media_type="application/problem+json",
    )


@router.post(
    "/requests/{requestRef}/responses",
    status_code=status.HTTP_200_OK,
    name="respondToPartnerRequest",
    response_model=None,
)
def respond_to_request(
    body: PartnerResponse,
    request_ref: Annotated[str, Path(alias="requestRef", min_length=1, max_length=255)],
    request: Request,
    identity: Annotated[PartnerIdentity, Depends(require_partner_identity)],
) -> dict[str, str] | Response:
    """Commit a partner transition, cloud record and report together under sections 5.5 and 5.7."""
    connection = _partition_connection(request, identity)
    now = _clock.now()
    cursor_stack = ExitStack()
    cursor = cursor_stack.enter_context(closing(connection.cursor()))
    try:
        row = cursor.execute(
            "SELECT idempotency_key, correlation_id, state, last_sequence, expires_at "
            "FROM xs.partner_request WITH (UPDLOCK, HOLDLOCK) WHERE request_ref = ?",
            request_ref,
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)

        expires_at = row[4]
        if row[2] == "Expired" or expires_at <= now:
            connection.rollback()
            return _refusal("refused:expired")
        if row[2] != "Requested":
            connection.rollback()
            return _refusal("refused:request-closed")

        to_state = "Accepted" if body.answer == "accepted" else "Refused"
        event_type = "action.accepted" if body.answer == "accepted" else "action.refused"
        sequence = int(row[3]) + 1
        timestamp = utc_timestamp(now)
        cursor.execute(
            "INSERT INTO xs.partner_request_transition "
            "(request_ref, report_sequence, to_state, occurred_at, actor, partner) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            request_ref,
            sequence,
            to_state,
            timestamp,
            identity.partition,
            identity.partition,
        )
        cursor.execute(
            "UPDATE xs.partner_request SET state = ?, last_sequence = ?, updated_at = ? "
            "WHERE request_ref = ?",
            to_state,
            sequence,
            timestamp,
            request_ref,
        )
        catalogue = request.app.state.message_catalogue
        report = outbox.enqueue(
            cursor,
            catalogue=catalogue,
            message_type="org.example.exchange.partner-report.v1",
            data={
                "requestRef": request_ref,
                "partner": identity.partition,
                "kind": "transition",
                "state": to_state,
                "transitions": [
                    {
                        "reportSequence": sequence,
                        "toState": to_state,
                        "occurredAt": timestamp,
                        "actor": identity.partition,
                    }
                ],
            },
            source=request.app.state.exchange_source,
            correlation_id=str(row[1]),
            now=now,
            session_id=identity.partition,
            idempotency_key=str(row[0]),
            sequence=sequence,
        )
        _audit_writer.append(
            cursor,
            AuditRecord(
                chain_id="unit:partner-exchange",
                event_type=event_type,
                zone="cloud",
                correlation_id=str(row[1]),
                # The authenticated partner partition identifies the external system.
                actor={"type": "system", "ref": identity.partition},
                versions={},
                evidence=(),
                outcome=to_state.lower(),
                occurred_at=timestamp,
                message_id=report.message_id,
                to_state=to_state,
                report_sequence=sequence,
            ),
        )
        connection.commit()
        return {"requestRef": request_ref, "state": to_state}
    except HTTPException:
        connection.rollback()
        raise
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()
