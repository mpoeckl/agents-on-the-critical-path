"""Partner message API routes under sections 9.5, 10.1 and 10.6."""

from typing import Annotated, Any, Literal

from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.clock import SystemClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.telemetry.correlation import get_correlation
from fastapi import APIRouter, Depends, Path, Request, status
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


def require_partner_identity(request: Request) -> PartnerIdentity:
    """Validate the bearer token before opening a partitioned connection."""
    validator: PartnerTokenValidator | None = request.app.state.partner_token_validator
    if validator is None:
        raise ContentFreeError("authentication-failed")
    header = request.headers.get("authorization", "")
    scheme, separator, token = header.partition(" ")
    if scheme.lower() != "bearer" or not separator or not token or token.strip() != token:
        raise ContentFreeError("authentication-failed")
    return validator.validate(token)


def _partition_connection(request: Request, identity: PartnerIdentity) -> Any:
    """Open a database connection with its partner partition set first."""
    connection_factory = request.app.state.database_connection
    connection = connection_factory()
    try:
        connection.cursor().execute(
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
    cursor = connection.cursor()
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
        row = (
            connection.cursor()
            .execute(
                "SELECT status FROM xs.partner_message WHERE message_id = ?",
                message_id,
            )
            .fetchone()
        )
        if row is None:
            raise ContentFreeError("not-found")
        status_value = {"forwarded": "received"}.get(str(row[0]), str(row[0]))
        if status_value not in {"received", "held", "accepted", "rejected"}:
            raise ContentFreeError("not-found")
        return {"messageId": message_id, "status": status_value}
    finally:
        connection.close()
