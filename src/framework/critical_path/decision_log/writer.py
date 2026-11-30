"""Transactional audit writer for sections 6.2, 6.3 and 15.4."""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Protocol

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id

from .records import AuditRecord, record_hash

_SQL_ERROR = re.compile(r"\b(5100[1-8]|2601|2627)\b")
_REFUSALS = {
    "51001": "unmapped-login",
    "51002": "event-type",
    "51003": "cloud-writer",
    "51004": "chain-id",
    "51005": "person-actor",
    "51006": "workload-actor",
    "51007": "invalid-record",
    "51008": "chain-conflict",
}


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> _Cursor: ...

    def fetchone(self) -> tuple[object, ...] | None: ...


def _json(value: object) -> str:
    return canonical_json(value).decode("utf-8")


def _refusal(error: Exception) -> ContentFreeError | None:
    message = str(error)
    match = _SQL_ERROR.search(message)
    native_error = getattr(error, "native_error", None)
    if isinstance(native_error, int) and str(native_error) in _REFUSALS:
        error_code = str(native_error)
    elif match is not None:
        error_code = match.group(1)
    else:
        error_code = ""
    if error_code in {"2601", "2627"}:
        if "UX_audit_record_chain_previous" in message:
            reason = "chain-conflict"
        elif "UX_audit_record_id" in message:
            reason = "duplicate-record"
        else:
            return None
    else:
        mapped_reason = _REFUSALS.get(error_code)
        if mapped_reason is None:
            return None
        reason = mapped_reason
    code = "chain-conflict" if reason == "chain-conflict" else f"refused:{reason}"
    return ContentFreeError(code)


class AuditWriter:
    """Append audit records in the caller's state-change transaction."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def append(self, cursor: _Cursor, draft: AuditRecord) -> AuditRecord:
        """Append a record under the database checks in sections 6.2 and 15.4."""
        try:
            head = cursor.execute("EXEC log.chain_head @chain_id = ?", draft.chain_id).fetchone()
        except Exception as error:
            refusal = _refusal(error)
            if refusal is None:
                raise
            raise refusal from None
        previous_hash = str(head[0]) if head is not None and head[0] is not None else None
        record = replace(
            draft,
            record_id=new_id(IdPrefix.AUDIT_RECORD),
            recorded_at=utc_timestamp(self._clock.now()),
            previous_hash=previous_hash,
            record_sequence=None,
            record_hash=None,
        )
        record = replace(record, record_hash=record_hash(record))
        parameters = (
            record.record_id,
            record.chain_id,
            record.recorded_at,
            record.occurred_at,
            record.late_entry,
            record.event_type,
            record.zone,
            record.correlation_id,
            record.case_id,
            record.run_id,
            record.decision_id,
            record.version,
            record.action_id,
            record.message_id,
            record.subject_ref,
            _json(record.actor),
            record.from_state,
            record.to_state,
            _json(record.versions),
            _json(record.evidence),
            record.outcome,
            record.report_sequence,
            record.previous_hash,
            record.record_hash,
        )
        placeholders = ", ".join("?" for _ in parameters)
        try:
            sequence = cursor.execute(
                f"EXEC log.append_audit_record {placeholders}", *parameters
            ).fetchone()
        except Exception as error:
            refusal = _refusal(error)
            if refusal is None:
                raise
            raise refusal from None
        if sequence is None or not sequence or not isinstance(sequence[0], int):
            raise ContentFreeError("refused:database-refusal")
        return replace(record, record_sequence=sequence[0])
