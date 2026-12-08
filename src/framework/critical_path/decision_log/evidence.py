"""Salted evidence storage and logged retention under section 6.5."""

import json
import secrets
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from critical_path.core.canonical import canonical_json, digest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.core.outcomes import is_outcome_code

from ._database import Connection, Cursor, database_error
from .holds import _valid_scope
from .records import AuditRecord
from .writer import AuditWriter


class EvidenceKind(StrEnum):
    """Evidence kinds in the section 6.5 evidence reference contract."""

    INPUT_SNAPSHOT = "input-snapshot"
    TOOL_RESULT = "tool-result"
    MODEL_INTERACTION = "model-interaction"
    CITED_EXCERPT = "cited-excerpt"
    RULE_EVALUATION = "rule-evaluation"
    HANDOFF_RECORD = "handoff-record"
    READBACK = "readback"
    EXCHANGE_MESSAGE = "exchange-message"
    DECISION_RECORD = "decision-record"
    SCREENING_RESULT = "screening-result"


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    """Evidence content and access and retention metadata under section 6.5."""

    hash: str
    kind: str
    data_class: str
    access_attributes: object
    content: object
    case_id: str | None
    decision_type: str | None
    retention_rule: str
    retain_until: object
    stored_at: object


def _sql_timestamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ContentFreeError("refused:invalid-arguments")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _invalid_constant(value: str) -> object:
    raise ValueError("Invalid JSON constant")


def put(
    cursor: Cursor,
    *,
    content: object,
    kind: str,
    data_class: str,
    access_attributes: object,
    case_id: str | None,
    decision_type: str | None,
    retention_rule: str,
    retain_until: datetime,
) -> str:
    """Store canonical content under its salted hash in section 6.5."""
    if (
        not isinstance(retention_rule, str)
        or not is_outcome_code(f"deleted:{retention_rule}")
        or not isinstance(kind, str)
        or kind not in set(EvidenceKind)
        or not isinstance(data_class, str)
        or data_class not in {"DC1", "DC2", "DC3", "DC4"}
        or (case_id is not None and not is_generated_id(case_id, IdPrefix.CASE))
        or (decision_type is not None and not _valid_scope("decision-type", decision_type))
    ):
        raise ContentFreeError("refused:invalid-arguments")
    content_json = canonical_json(content)
    attributes_json = canonical_json(access_attributes)
    salt = secrets.token_bytes(16)
    hash_value = digest(salt + content_json)
    timestamp = _sql_timestamp(retain_until)
    try:
        cursor.execute(
            "EXEC log.store_evidence ?, ?, ?, ?, ?, ?, ?, ?, ?, ?",
            hash_value,
            salt,
            kind,
            data_class,
            attributes_json.decode("utf-8"),
            content_json.decode("utf-8"),
            case_id,
            decision_type,
            retention_rule,
            timestamp,
        )
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    return hash_value


def get(cursor: Cursor, hash: str) -> EvidenceItem | None:
    """Read evidence and verify its salted content hash under section 6.5."""
    try:
        row = cursor.execute("EXEC log.read_evidence @hash = ?", hash).fetchone()
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    if row is None:
        return None
    try:
        (
            stored_hash,
            salt,
            kind,
            data_class,
            attributes,
            content,
            case_id,
            decision_type,
            rule,
            retain_until,
            stored_at,
        ) = row
        if (
            not isinstance(stored_hash, str)
            or not isinstance(salt, bytes | bytearray | memoryview)
            or len(salt) != 16
        ):
            raise ValueError
        if not isinstance(attributes, str) or not isinstance(content, str):
            raise ValueError
        parsed_content = json.loads(content, parse_constant=_invalid_constant)
        parsed_attributes = json.loads(attributes, parse_constant=_invalid_constant)
        canonical_json(parsed_attributes)
        if stored_hash != hash or digest(bytes(salt) + canonical_json(parsed_content)) != hash:
            raise ValueError
        if (
            not isinstance(kind, str)
            or not isinstance(data_class, str)
            or not isinstance(rule, str)
        ):
            raise ValueError
        if case_id is not None and not isinstance(case_id, str):
            raise ValueError
        if decision_type is not None and not isinstance(decision_type, str):
            raise ValueError
    except (ValueError, TypeError, ContentFreeError):
        raise ContentFreeError("evidence-corrupt") from None
    return EvidenceItem(
        hash=stored_hash,
        kind=kind,
        data_class=data_class,
        access_attributes=parsed_attributes,
        content=parsed_content,
        case_id=case_id,
        decision_type=decision_type,
        retention_rule=rule,
        retain_until=retain_until,
        stored_at=stored_at,
    )


def extend_retention(cursor: Cursor, hash: str, retain_until: datetime) -> None:
    """Extend an item's deadline without shortening it under section 6.5."""
    timestamp = _sql_timestamp(retain_until)
    try:
        row = cursor.execute("EXEC log.extend_evidence_retention ?, ?", hash, timestamp).fetchone()
    except Exception as error:
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    if row is None:
        raise ContentFreeError("not-found")


def delete_due(connection: Connection, writer: AuditWriter, now: datetime, limit: int) -> int:
    """Delete due evidence and audit each deletion in its own transaction, section 6.5."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit <= 0:
        raise ContentFreeError("refused:invalid-arguments")
    timestamp = _sql_timestamp(now)
    cursors = ExitStack()
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
        due = cursor.execute("EXEC log.list_due_evidence ?, ?", timestamp, limit).fetchall()
        connection.rollback()
    except Exception as error:
        connection.rollback()
        refusal = database_error(error)
        if refusal is None:
            raise
        raise refusal from None
    finally:
        cursors.close()
    deleted = 0
    correlation_id = new_id(IdPrefix.CORRELATION)
    for candidate in due:
        cursors = ExitStack()
        try:
            cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
            row = cursor.execute(
                "EXEC log.delete_evidence ?, ?", candidate[0], timestamp
            ).fetchone()
            if row is None:
                connection.rollback()
                continue
            hash_value, rule, case_id = row
            outcome = f"deleted:{rule}"
            if not isinstance(hash_value, str) or not isinstance(rule, str):
                raise ContentFreeError("refused:database-error")
            if not is_outcome_code(outcome):
                raise ContentFreeError("refused:invalid-arguments")
            if case_id is not None and (
                not isinstance(case_id, str) or not is_generated_id(case_id, IdPrefix.CASE)
            ):
                raise ContentFreeError("refused:database-error")
            writer.append(
                cursor,
                AuditRecord(
                    chain_id=case_id or "unit:retention-job",
                    event_type="evidence.deleted",
                    zone="local",
                    correlation_id=correlation_id,
                    case_id=case_id,
                    actor={"type": "workload", "ref": "retention-job"},
                    versions={},
                    evidence=(hash_value,),
                    outcome=outcome,
                ),
            )
            connection.commit()
            deleted += 1
        except ContentFreeError:
            connection.rollback()
            raise
        except Exception as error:
            connection.rollback()
            refusal = database_error(error)
            if refusal is None:
                raise
            if refusal.code in {"refused:legal-hold", "refused:retention"}:
                continue
            raise refusal from None
        finally:
            cursors.close()
    return deleted
