"""Salted evidence storage and logged retention under section 6.5."""

import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from critical_path.core.canonical import canonical_json, digest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.core.outcomes import is_outcome_code

from ._database import Connection, Cursor, database_error
from .records import AuditRecord
from .writer import AuditWriter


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
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Datetime must be timezone-aware")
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
    if not is_outcome_code(f"deleted:{retention_rule}") or (
        decision_type is not None and (not decision_type or "@" in decision_type)
    ):
        raise ContentFreeError("invalid-arguments")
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
        raise database_error(error) from None
    return hash_value


def get(cursor: Cursor, hash: str) -> EvidenceItem | None:
    """Read evidence and verify its salted content hash under section 6.5."""
    try:
        row = cursor.execute("EXEC log.read_evidence @hash = ?", hash).fetchone()
    except Exception as error:
        raise database_error(error) from None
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


def delete_due(connection: Connection, writer: AuditWriter, now: datetime, limit: int) -> int:
    """Delete due evidence and audit each deletion in its own transaction, section 6.5."""
    if limit <= 0:
        raise ContentFreeError("invalid-arguments")
    timestamp = _sql_timestamp(now)
    try:
        rows = connection.cursor().execute("EXEC log.list_due_evidence ?, ?", timestamp, limit)
        due = rows.fetchall()
        connection.rollback()
    except Exception as error:
        connection.rollback()
        raise database_error(error) from None
    deleted = 0
    for candidate in due:
        try:
            cursor = connection.cursor()
            row = cursor.execute(
                "EXEC log.delete_evidence ?, ?", candidate[0], timestamp
            ).fetchone()
            if row is None:
                connection.rollback()
                continue
            hash_value, rule = row
            outcome = f"deleted:{rule}"
            if not isinstance(hash_value, str) or not isinstance(rule, str):
                raise ContentFreeError("refused:database-error")
            if not is_outcome_code(outcome):
                raise ContentFreeError("invalid-arguments")
            writer.append(
                cursor,
                AuditRecord(
                    chain_id="unit:retention-job",
                    event_type="evidence.deleted",
                    zone="local",
                    correlation_id=new_id(IdPrefix.CORRELATION),
                    actor={"type": "system", "ref": "retention-job"},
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
            if refusal.code in {"refused:legal-hold", "refused:retention"}:
                continue
            raise refusal from None
    return deleted
