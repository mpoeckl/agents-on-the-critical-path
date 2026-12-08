"""Transactional local producer and refusal records under sections 7.1, 7.5 and 7.7."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from critical_path.core.canonical import canonical_json
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id
from critical_path.core.outcomes import is_outcome_code
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.envelope import build, encode, message_hash
from critical_path.exchange.release import (
    ReleaseContract,
    ReleaseRefused,
    build_data,
    check_release,
    recipient_of,
)
from critical_path.telemetry.logging import security_signal


@dataclass(frozen=True, slots=True)
class OutboxEntry:
    """A local outbox entry and its decoded envelope under section 7.5."""

    message_id: str
    source: str
    message_type: str
    recipient: str
    session_id: str | None
    envelope: dict[str, Any]
    message_hash: str
    data_class: str
    expires_at: datetime | None
    status: str
    outcome: str | None
    attempts: int
    next_attempt_at: datetime
    created_at: datetime
    sent_at: datetime | None
    updated_at: datetime
    produced_by: str


class SqlReferenceLookup:
    """Resolve released references in the caller's transaction under section 7.7."""

    def __init__(self, cursor: Cursor) -> None:
        self._cursor = cursor

    def recipient_of(self, reference: str, message_type: str) -> str | None:
        """Return the recorded recipient for the exact reference and type, section 7.7."""
        row = self._cursor.execute(
            "SELECT recipient FROM ops.released_reference WITH (READCOMMITTEDLOCK) "
            "WHERE reference = ? "
            "AND DATALENGTH(reference) = DATALENGTH(CONVERT(nvarchar(255), ?)) "
            "AND message_type COLLATE Latin1_General_100_BIN2 = ? "
            "AND DATALENGTH(message_type) = DATALENGTH(CONVERT(nvarchar(255), ?))",
            reference,
            reference,
            message_type,
            message_type,
        ).fetchone()
        return str(row[0]) if row is not None else None


def _lock(cursor: Cursor, category: str, values: tuple[str, ...]) -> None:
    # Application locks do not require UPDATE grants on producer-owned tables.
    digest = hashlib.sha256(canonical_json(values)).hexdigest()
    row = cursor.execute(
        "DECLARE @result int; EXEC @result = sys.sp_getapplock "
        "@Resource = ?, @LockMode = 'Exclusive', @LockOwner = 'Transaction', "
        "@DbPrincipal = 'public', @LockTimeout = 10000; SELECT @result",
        f"exchange:{category}:{digest}",
    ).fetchone()
    if row is None or not isinstance(row[0], int) or row[0] < 0:
        raise ContentFreeError("refused:database-error")


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def _record_references(
    cursor: Cursor,
    contract: ReleaseContract,
    data: Mapping[str, object],
    recipient: str,
    local_objects: Mapping[str, str],
    now: datetime,
) -> None:
    references: set[str] = set()
    for name, rule in contract.fields.items():
        if rule.kind == "opaque-reference":
            value = data[name]
            if not isinstance(value, str):
                raise ReleaseRefused("refused:release-reference")
            references.add(value)
    for reference in sorted(references):
        local_object = local_objects.get(reference)
        if (
            not is_generated_id(reference)
            or not isinstance(local_object, str)
            or not local_object
            or len(local_object) > 255
        ):
            raise ReleaseRefused("refused:release-reference")
        _lock(cursor, "reference", (reference,))
        row = cursor.execute(
            "SELECT local_object, recipient, message_type "
            "FROM ops.released_reference WITH (READCOMMITTEDLOCK) "
            "WHERE reference = ? "
            "AND DATALENGTH(reference) = DATALENGTH(CONVERT(nvarchar(255), ?))",
            reference,
            reference,
        ).fetchone()
        if row is not None:
            if tuple(row) != (local_object, recipient, contract.message_type):
                raise ReleaseRefused("refused:release-reference")
        else:
            cursor.execute(
                "INSERT INTO ops.released_reference "
                "(reference, local_object, recipient, message_type, issued_at) "
                "VALUES (?, ?, ?, ?, ?)",
                reference,
                local_object,
                recipient,
                contract.message_type,
                _timestamp(now),
            )


def enqueue(
    cursor: Cursor,
    *,
    catalogue: MessageCatalogue,
    message_type: str,
    data: dict[str, Any],
    source: str,
    correlation_id: str,
    now: datetime,
    session_id: str | None = None,
    idempotency_key: str | None = None,
    sequence: int | None = None,
) -> OutboxEntry:
    """Insert a cloud-to-local message in the caller's transaction, sections 5.7 and 7.5."""
    try:
        item = catalogue.type(message_type)
    except (KeyError, TypeError, AttributeError):
        raise ContentFreeError("refused:invalid-arguments") from None
    if (
        item.direction != "cloud-to-local"
        or not isinstance(source, str)
        or len(source) > 255
        or not source.startswith("urn:zone:cloud:")
        or (
            item.sessions == "partner"
            and (not isinstance(session_id, str) or not session_id or len(session_id) > 255)
        )
        or (item.sessions == "none" and session_id is not None)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    envelope = build(
        item,
        catalogue=catalogue,
        source=source,
        data=data,
        correlation_id=correlation_id,
        time=now,
        idempotency_key=idempotency_key,
        sequence=sequence,
    )
    try:
        valid = catalogue.validator(message_type).is_valid(envelope["data"])
    except Exception:
        valid = False
    if not valid:
        raise ContentFreeError("refused:schema")
    encoded = encode(envelope)
    if len(encoded) > item.max_bytes:
        raise ContentFreeError("refused:envelope")
    timestamp = _timestamp(now)
    digest = message_hash(envelope)
    row = cursor.execute(
        "SELECT ORIGINAL_LOGIN(), CONVERT(nvarchar(4000), SESSION_CONTEXT(N'partner'))"
    ).fetchone()
    if (
        row is None
        or not isinstance(row[0], str)
        or (row[1] is not None and not isinstance(row[1], str))
    ):
        raise ContentFreeError("refused:database-error")
    if item.sessions == "partner" and row[1] is not None and row[1] != session_id:
        raise ContentFreeError("refused:invalid-arguments")
    cursor.execute(
        "INSERT INTO ops.outbox_entry "
        "(message_id, source, message_type, recipient, session_id, envelope, message_hash, "
        "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
        "sent_at, updated_at) VALUES (?, ?, ?, N'local', ?, ?, ?, ?, NULL, N'pending', "
        "NULL, 0, ?, ?, NULL, ?)",
        envelope["id"],
        source,
        message_type,
        session_id,
        encoded.decode("utf-8"),
        digest,
        item.data_class,
        timestamp,
        timestamp,
        timestamp,
    )
    instant = now.astimezone(UTC)
    return OutboxEntry(
        envelope["id"],
        source,
        message_type,
        "local",
        session_id,
        json.loads(encoded),
        digest,
        item.data_class,
        None,
        "pending",
        None,
        0,
        instant,
        instant,
        None,
        instant,
        row[0],
    )


def produce(
    cursor: Cursor,
    *,
    catalogue: MessageCatalogue,
    contracts: Mapping[str, ReleaseContract],
    message_type: str,
    record: Mapping[str, object],
    local_objects: Mapping[str, str],
    source: str,
    correlation_id: str,
    now: datetime,
    idempotency_key: str | None = None,
    sequence: int | None = None,
    expires_at: datetime | None = None,
) -> OutboxEntry:
    """Check and insert an outgoing message in the caller's transaction, section 7.5."""
    if (
        not isinstance(now, datetime)
        or now.utcoffset() is None
        or not isinstance(record, Mapping)
        or not isinstance(local_objects, Mapping)
        or not isinstance(contracts, Mapping)
        or not isinstance(message_type, str)
        or not isinstance(source, str)
        or len(source) > 255
        or not source.startswith("urn:zone:local:")
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        item = catalogue.type(message_type)
        contract = contracts[item.release_contract or ""]
    except (KeyError, TypeError, AttributeError):
        raise ContentFreeError("refused:invalid-arguments") from None
    if (
        item.direction != "local-to-cloud"
        or not isinstance(contract, ReleaseContract)
        or contract.reference != item.release_contract
        or contract.message_type != item.type
        or contract.schema != item.schema_identifier
    ):
        raise ContentFreeError("refused:invalid-arguments")
    data = build_data(contract, record)
    recipient = recipient_of(contract, record)
    if not recipient or len(recipient) > 255:
        raise ReleaseRefused("refused:release-recipient")
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    _lock(cursor, "volume", (message_type, recipient, day.date().isoformat()))
    _record_references(cursor, contract, data, recipient, local_objects, now)
    # Read current committed rows even when the caller uses snapshot isolation.
    count = cursor.execute(
        "SELECT COUNT_BIG(*) FROM ops.outbox_entry WITH (READCOMMITTEDLOCK) "
        "WHERE message_type COLLATE Latin1_General_100_BIN2 = ? "
        "AND DATALENGTH(message_type) = DATALENGTH(CONVERT(nvarchar(255), ?)) "
        "AND recipient COLLATE Latin1_General_100_BIN2 = ? "
        "AND DATALENGTH(recipient) = DATALENGTH(CONVERT(nvarchar(255), ?)) "
        "AND status IN (N'pending', N'sent') AND created_at >= ?",
        message_type,
        message_type,
        recipient,
        recipient,
        _timestamp(day),
    ).fetchone()
    if count is None or not isinstance(count[0], int):
        raise ContentFreeError("refused:database-error")
    envelope = build(
        item,
        catalogue=catalogue,
        source=source,
        data=data,
        correlation_id=correlation_id,
        time=now,
        idempotency_key=idempotency_key,
        sequence=sequence,
        expires_at=expires_at,
    )
    try:
        valid = catalogue.validator(message_type).is_valid(data)
    except Exception:
        valid = False
    if not valid:
        raise ContentFreeError("refused:schema")
    encoded = encode(envelope)
    if len(encoded) > item.max_bytes:
        raise ContentFreeError("refused:envelope")
    if item.request and (
        not isinstance(expires_at, datetime) or expires_at.utcoffset() is None or expires_at <= now
    ):
        raise ContentFreeError("refused:invalid-arguments")
    check_release(
        contract,
        data,
        recipient=recipient,
        data_class=item.data_class,
        references=SqlReferenceLookup(cursor),
        now=now,
        sent_today=count[0],
    )
    timestamp = _timestamp(now)
    session_id = recipient if item.sessions == "partner" else None
    digest = message_hash(envelope)
    cursor.execute(
        "INSERT INTO ops.outbox_entry "
        "(message_id, source, message_type, recipient, session_id, envelope, message_hash, "
        "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
        "sent_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, N'pending', NULL, 0, ?, ?, "
        "NULL, ?)",
        envelope["id"],
        source,
        message_type,
        recipient,
        session_id,
        encoded.decode("utf-8"),
        digest,
        item.data_class,
        _timestamp(expires_at) if expires_at is not None else None,
        timestamp,
        timestamp,
        timestamp,
    )
    row = cursor.execute(
        "SELECT produced_by FROM ops.outbox_entry WHERE message_id = ?", envelope["id"]
    ).fetchone()
    if row is None or not isinstance(row[0], str):
        raise ContentFreeError("refused:database-error")
    instant = now.astimezone(UTC)
    expiry = expires_at.astimezone(UTC) if expires_at is not None else None
    return OutboxEntry(
        envelope["id"],
        source,
        message_type,
        recipient,
        session_id,
        json.loads(encoded),
        digest,
        item.data_class,
        expiry,
        "pending",
        None,
        0,
        instant,
        instant,
        None,
        instant,
        row[0],
    )


class _OwnedConnection(Connection, Protocol):
    def close(self) -> None: ...


def record_release_refusal(
    connection_factory: Callable[[], _OwnedConnection],
    writer: AuditWriter,
    *,
    unit: str,
    outcome: str,
    correlation_id: str,
) -> None:
    """Commit a content-free refusal and security signal after rollback, section 7.1."""
    if (
        unit not in {"workflow-host", "decision-service", "boundary-gateway"}
        or not is_outcome_code(outcome)
        or not is_generated_id(correlation_id, IdPrefix.CORRELATION)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    try:
        with closing(connection.cursor()) as cursor:
            writer.append(
                cursor,
                AuditRecord(
                    chain_id=f"unit:{unit}",
                    event_type="release.refused",
                    zone="local",
                    correlation_id=correlation_id,
                    actor={"type": "workload", "ref": unit},
                    versions={},
                    evidence=(),
                    outcome=outcome,
                ),
            )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    security_signal("release.refused", outcome)


def close(connection: Connection, message_id: str, *, outcome: str, now: datetime) -> None:
    """Close a pending or refused entry in its own transaction under section 7.10."""
    if (
        not is_generated_id(message_id, IdPrefix.MESSAGE)
        or not is_outcome_code(outcome)
        or not isinstance(now, datetime)
        or now.utcoffset() is None
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        with closing(connection.cursor()) as cursor:
            result = cursor.execute(
                "UPDATE ops.outbox_entry SET status = N'closed', outcome = ?, updated_at = ? "
                "WHERE message_id = ? AND status IN (N'pending', N'refused')",
                outcome,
                _timestamp(now),
                message_id,
            )
        if getattr(result, "rowcount", 0) != 1:
            raise ContentFreeError("state-conflict")
        connection.commit()
    except Exception:
        connection.rollback()
        raise
