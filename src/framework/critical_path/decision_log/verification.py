"""Verify decision-log ledger, chains and writers for sections 6.3 and 15.4."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.decision_log.digests import DigestStore
from critical_path.decision_log.records import AuditRecord, record_hash

_RECORD_COLUMNS = 25


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> _Cursor: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def fetchone(self) -> tuple[object, ...] | None: ...


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Content-free result of ledger verification for sections 6.3 and 15.4."""

    passed: bool
    record_count: int
    chain_count: int
    failure_codes: tuple[str, ...]
    failed_chains: tuple[str, ...]
    verified_at: str


def _json_value(value: object) -> Any:
    if isinstance(value, (str, bytes, bytearray)):
        return json.loads(value)
    return value


def _optional_string(value: object) -> str | None:
    return None if value is None else str(value)


def _optional_integer(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    raise ValueError("Invalid integer in audit record row")


def records_from_rows(rows: Sequence[Sequence[object]]) -> list[AuditRecord]:
    """Map audit table rows to records, including optional fields, for section 6.3."""
    records = []
    for row in rows:
        if len(row) < _RECORD_COLUMNS:
            raise ValueError("Incomplete audit record row")
        actor = _json_value(row[16])
        versions = _json_value(row[19])
        evidence = _json_value(row[20])
        if (
            not isinstance(actor, dict)
            or not isinstance(versions, dict)
            or not isinstance(evidence, list)
        ):
            raise ValueError("Invalid audit record row")
        records.append(
            AuditRecord(
                record_sequence=_optional_integer(row[0]),
                record_id=_optional_string(row[1]),
                chain_id=str(row[2]),
                recorded_at=_optional_string(row[3]),
                occurred_at=_optional_string(row[4]),
                late_entry=bool(row[5]) if row[5] is not None else None,
                event_type=str(row[6]),
                zone=str(row[7]),
                correlation_id=str(row[8]),
                case_id=_optional_string(row[9]),
                run_id=_optional_string(row[10]),
                decision_id=_optional_string(row[11]),
                version=_optional_integer(row[12]),
                action_id=_optional_string(row[13]),
                message_id=_optional_string(row[14]),
                subject_ref=_optional_string(row[15]),
                actor=actor,
                from_state=_optional_string(row[17]),
                to_state=_optional_string(row[18]),
                versions=versions,
                evidence=tuple(str(item) for item in evidence),
                outcome=str(row[21]),
                report_sequence=_optional_integer(row[22]),
                previous_hash=_optional_string(row[23]),
                record_hash=_optional_string(row[24]),
            )
        )
    return records


def verify_chain(records: Sequence[AuditRecord]) -> list[str]:
    """Check record hashes and predecessor links for section 6.3."""
    if not records:
        return []
    ordered = sorted(
        records,
        key=lambda record: (
            record.record_sequence is None,
            record.record_sequence if record.record_sequence is not None else 0,
        ),
    )
    failures: list[str] = []

    def changed(record: AuditRecord) -> bool:
        try:
            return record.record_hash is None or record_hash(record) != record.record_hash
        except Exception:
            return True

    if any(changed(record) for record in ordered):
        failures.append("changed-record")
    if any(count > 1 for count in Counter(record.previous_hash for record in ordered).values()):
        failures.append("chain-fork")
    if ordered[0].previous_hash is not None:
        failures.append("chain-gap")
    for previous, current in zip(ordered, ordered[1:], strict=False):
        if current.previous_hash != previous.record_hash:
            code = (
                "chain-fork"
                if current.previous_hash
                in {record.record_hash for record in ordered if record is not current}
                else "chain-gap"
            )
            failures.append(code)
    return list(dict.fromkeys(failures))


_VERIFICATION_QUERY = """
SELECT
    a.record_sequence, a.record_id, a.chain_id, a.recorded_at, a.occurred_at,
    a.late_entry, a.event_type, a.zone, a.correlation_id, a.case_id, a.run_id,
    a.decision_id, a.version, a.action_id, a.message_id, a.subject_ref,
    a.actor, a.from_state, a.to_state, a.versions, a.evidence, a.outcome,
    a.report_sequence, a.previous_hash, a.record_hash,
    t.principal_name, up.unit, etw.unit
FROM log.audit_record AS a
LEFT JOIN sys.database_ledger_transactions AS t
    ON t.transaction_id = a.ledger_start_transaction_id
LEFT JOIN log.unit_principal AS up
    ON up.login_name = t.principal_name
LEFT JOIN log.event_type_writer AS etw
    ON etw.event_type = a.event_type AND etw.unit = up.unit
ORDER BY a.record_sequence
"""


def verify(cursor: _Cursor, digest_store: DigestStore, clock: Clock) -> VerificationResult:
    """Verify ledger digests, chains and writers for sections 6.3 and 15.4.

    The database must allow snapshot isolation, and the cursor must use an autocommit
    connection because SQL Server cannot run ledger verification inside a user transaction.
    """
    failure_codes: list[str] = []
    failed_chains: set[str] = set()
    snapshot_row = cursor.execute(
        "SELECT snapshot_isolation_state FROM sys.databases WHERE database_id = DB_ID()"
    ).fetchone()
    snapshot_isolation_enabled = snapshot_row is not None and snapshot_row[0] == 1
    if not snapshot_isolation_enabled:
        failure_codes.append("snapshot-isolation-off")

    digests = digest_store.all()
    ledger_digests = [
        {key: value for key, value in digest.items() if key != "location"} for digest in digests
    ]
    if snapshot_isolation_enabled:
        if not ledger_digests:
            failure_codes.append("ledger-digests-missing")
        else:
            try:
                cursor.execute(
                    "DECLARE @ledger_digests nvarchar(max) = "
                    "CONVERT(nvarchar(max), ?); "
                    "EXEC sys.sp_verify_database_ledger @digests = @ledger_digests",
                    canonical_json(ledger_digests).decode("utf-8"),
                )
            except Exception:
                failure_codes.append("ledger-verification-failed")

    rows = cursor.execute(_VERIFICATION_QUERY).fetchall()
    try:
        records = records_from_rows(rows)
    except Exception:
        records = []
        failure_codes.append("invalid-record")
        failed_chains.update(str(row[2]) for row in rows)

    chains: dict[str, list[AuditRecord]] = defaultdict(list)
    for record in records:
        chains[record.chain_id].append(record)

    for chain_id, chain_records in chains.items():
        chain_failures = verify_chain(chain_records)
        if chain_failures:
            failure_codes.extend(chain_failures)
            failed_chains.add(chain_id)

    for row in rows:
        chain_id = str(row[2])
        principal, unit, allowed_unit = row[_RECORD_COLUMNS : _RECORD_COLUMNS + 3]
        zone = str(row[7])
        writer_is_valid = (
            principal is not None
            and unit is not None
            and (
                (zone == "cloud" and str(unit) == "boundary-gateway")
                or (zone == "local" and allowed_unit is not None and str(allowed_unit) == str(unit))
            )
        )
        if not writer_is_valid:
            failure_codes.append("invalid-writer")
            failed_chains.add(chain_id)

    return VerificationResult(
        passed=not failure_codes,
        record_count=len(rows),
        chain_count=len(chains),
        failure_codes=tuple(dict.fromkeys(failure_codes)),
        failed_chains=tuple(sorted(failed_chains)),
        verified_at=utc_timestamp(clock.now()),
    )


def store_result(cursor: _Cursor, result: VerificationResult) -> None:
    """Persist only content-free verification metadata for section 6.3."""
    cursor.execute(
        "INSERT INTO log.verification_result "
        "(verified_at, passed, record_count, chain_count, failure_codes, failed_chains) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        result.verified_at,
        result.passed,
        result.record_count,
        result.chain_count,
        json.dumps(list(result.failure_codes), separators=(",", ":")),
        json.dumps(list(result.failed_chains), separators=(",", ":")),
    )


def latest_result(cursor: _Cursor) -> VerificationResult | None:
    """Read the latest content-free verification result for sections 6.3 and 6.8."""
    row = cursor.execute(
        "SELECT TOP (1) verified_at, passed, record_count, chain_count, "
        "failure_codes, failed_chains FROM log.verification_result "
        "ORDER BY verification_id DESC"
    ).fetchone()
    if row is None:
        return None
    try:
        failure_codes = _json_value(row[4])
        failed_chains = _json_value(row[5])
        if (
            not isinstance(failure_codes, list)
            or not all(isinstance(value, str) for value in failure_codes)
            or not isinstance(failed_chains, list)
            or not all(isinstance(value, str) for value in failed_chains)
        ):
            raise ValueError
        stored_time = row[0]
        if isinstance(stored_time, str):
            stored_time = datetime.fromisoformat(stored_time.replace("Z", "+00:00"))
        if not isinstance(stored_time, datetime):
            raise ValueError
        verified_at = utc_timestamp(stored_time)
        record_count = _optional_integer(row[2])
        chain_count = _optional_integer(row[3])
        if (
            not isinstance(verified_at, str)
            or not isinstance(row[1], bool | int)
            or row[1] not in (0, 1)
            or record_count is None
            or chain_count is None
        ):
            raise ValueError
        return VerificationResult(
            passed=bool(row[1]),
            record_count=record_count,
            chain_count=chain_count,
            failure_codes=tuple(failure_codes),
            failed_chains=tuple(failed_chains),
            verified_at=verified_at,
        )
    except (TypeError, ValueError):
        raise ValueError("Invalid stored verification result") from None
