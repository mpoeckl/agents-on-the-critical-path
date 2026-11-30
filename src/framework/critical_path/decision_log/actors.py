"""Pseudonymous actor references and their erasure under section 6.3."""

from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.core.outcomes import is_outcome_code

from ._database import Cursor, database_error
from .records import AuditRecord
from .writer import AuditWriter


def reference_for(cursor: Cursor, directory_object_id: str) -> str:
    """Issue or reuse a reference in the first audit transaction, section 6.3."""
    try:
        row = cursor.execute(
            "EXEC log.issue_actor_reference @directory_object_id = ?, @candidate = ?",
            directory_object_id,
            new_id(IdPrefix.ACTOR_REFERENCE),
        ).fetchone()
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    if row is None or not row or not isinstance(row[0], str):
        raise ContentFreeError("refused:database-error")
    return row[0]


def resolve(cursor: Cursor, actor_ref: str) -> str | None:
    """Resolve a mapping for authorised callers under section 6.3."""
    try:
        row = cursor.execute(
            "EXEC log.resolve_actor_reference @actor_ref = ?", actor_ref
        ).fetchone()
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    if row is None:
        return None
    if not row or not isinstance(row[0], str):
        raise ContentFreeError("refused:database-error")
    return row[0]


def erase(
    cursor: Cursor,
    writer: AuditWriter,
    actor_ref: str,
    rule: str,
    actor: dict[str, str],
    correlation_id: str,
) -> AuditRecord:
    """Erase a mapping and append its record in the caller's transaction, section 6.3."""
    outcome = f"erased:{rule}"
    if not is_outcome_code(outcome):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        row = cursor.execute("EXEC log.erase_actor_reference @actor_ref = ?", actor_ref).fetchone()
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    if row is None:
        raise ContentFreeError("not-found")
    return writer.append(
        cursor,
        AuditRecord(
            chain_id="unit:decision-service",
            event_type="actor-reference.erased",
            zone="local",
            correlation_id=correlation_id,
            actor=actor,
            subject_ref=actor_ref,
            versions={},
            evidence=(),
            outcome=outcome,
        ),
    )
