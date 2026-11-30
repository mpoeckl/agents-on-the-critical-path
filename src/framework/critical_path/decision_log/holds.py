"""Legal hold changes and their audit records under section 6.5."""

from uuid import uuid4

from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id

from ._database import Cursor, database_error
from .records import AuditRecord
from .writer import AuditWriter


def _valid_scope(scope_type: str, scope_value: str) -> bool:
    if scope_type == "case":
        return is_generated_id(scope_value, IdPrefix.CASE)
    return scope_type == "decision-type" and bool(scope_value) and "@" not in scope_value


def _record(
    writer: AuditWriter,
    cursor: Cursor,
    event_type: str,
    scope_type: str,
    scope_value: str,
    actor: dict[str, str],
    correlation_id: str,
) -> AuditRecord:
    case_id = scope_value if scope_type == "case" else None
    return writer.append(
        cursor,
        AuditRecord(
            chain_id=case_id or "unit:decision-service",
            event_type=event_type,
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            actor=actor,
            versions={},
            evidence=(),
            outcome="set" if event_type == "legal-hold.set" else "released",
        ),
    )


def set_hold(
    cursor: Cursor,
    writer: AuditWriter,
    scope_type: str,
    scope_value: str,
    actor: dict[str, str],
    correlation_id: str,
) -> tuple[str, AuditRecord]:
    """Set a case or decision-type hold and audit it in one transaction, section 6.5."""
    if not _valid_scope(scope_type, scope_value):
        raise ContentFreeError("invalid-arguments")
    hold_id = str(uuid4())
    try:
        cursor.execute("EXEC log.set_legal_hold ?, ?, ?", hold_id, scope_type, scope_value)
    except Exception as error:
        raise database_error(error) from None
    return hold_id, _record(
        writer, cursor, "legal-hold.set", scope_type, scope_value, actor, correlation_id
    )


def release_hold(
    cursor: Cursor,
    writer: AuditWriter,
    hold_id: str,
    actor: dict[str, str],
    correlation_id: str,
) -> AuditRecord:
    """Release a hold and audit it in the caller's transaction, section 6.5."""
    try:
        row = cursor.execute("EXEC log.release_legal_hold @hold_id = ?", hold_id).fetchone()
    except Exception as error:
        raise database_error(error) from None
    if row is None:
        raise ContentFreeError("not-found")
    if len(row) != 3 or not isinstance(row[1], str) or not isinstance(row[2], str):
        raise ContentFreeError("refused:database-error")
    if not _valid_scope(row[1], row[2]):
        raise ContentFreeError("refused:database-error")
    return _record(writer, cursor, "legal-hold.released", row[1], row[2], actor, correlation_id)
