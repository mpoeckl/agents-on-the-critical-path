"""Signed, scoped decision-log exports for section 6.8."""

from __future__ import annotations

import base64
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id
from critical_path.decision_log.digests import DigestStore
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.verification import (
    VerificationResult,
    records_from_rows,
    verify_chain,
)


class Signer(Protocol):
    """Provide the export signing key for section 6.8."""

    @property
    def key_id(self) -> str:
        """Identify the key used to sign exports."""

    def sign(self, data: bytes) -> bytes:
        """Sign canonical export data."""


class Ed25519Signer:
    """Sign decision-log exports with Ed25519 for the inner loop."""

    def __init__(self, key_id: str, private_key: Ed25519PrivateKey) -> None:
        """Initialise the inner-loop signing key for section 6.8."""
        self.key_id = key_id
        self._private_key = private_key

    def sign(self, data: bytes) -> bytes:
        """Sign canonical export data with the inner-loop private key."""
        return self._private_key.sign(data)


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> _Cursor: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def fetchone(self) -> tuple[object, ...] | None: ...


_SCOPE_COLUMNS = {
    "caseId": "case_id",
    "decisionId": "decision_id",
    "actionId": "action_id",
    "correlationId": "correlation_id",
}

_SCOPE_PREFIXES = {
    "caseId": IdPrefix.CASE,
    "decisionId": IdPrefix.DECISION,
    "actionId": IdPrefix.ACTION,
    "correlationId": IdPrefix.CORRELATION,
}

_EXPORT_COLUMNS = """
    a.record_sequence, a.record_id, a.chain_id, a.recorded_at, a.occurred_at,
    a.late_entry, a.event_type, a.zone, a.correlation_id, a.case_id, a.run_id,
    a.decision_id, a.version, a.action_id, a.message_id, a.subject_ref,
    a.actor, a.from_state, a.to_state, a.versions, a.evidence, a.outcome,
    a.report_sequence, a.previous_hash, a.record_hash, t.block_id
"""


def _record_from_contract(value: Mapping[str, Any]) -> AuditRecord:
    return AuditRecord(
        chain_id=str(value["chainId"]),
        event_type=str(value["eventType"]),
        zone=str(value["zone"]),
        correlation_id=str(value["correlationId"]),
        actor=value["actor"],
        versions=value["versions"],
        evidence=tuple(value["evidence"]),
        outcome=str(value["outcome"]),
        record_id=value.get("recordId"),
        record_sequence=value.get("recordSequence"),
        recorded_at=value.get("recordedAt"),
        occurred_at=value.get("occurredAt"),
        late_entry=value.get("lateEntry"),
        case_id=value.get("caseId"),
        run_id=value.get("runId"),
        decision_id=value.get("decisionId"),
        version=value.get("version"),
        action_id=value.get("actionId"),
        message_id=value.get("messageId"),
        subject_ref=value.get("subjectRef"),
        from_state=value.get("fromState"),
        to_state=value.get("toState"),
        report_sequence=value.get("reportSequence"),
        previous_hash=value.get("previousHash"),
        record_hash=value.get("recordHash"),
    )


def _as_integer(value: object) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    raise ValueError("Invalid ledger block ID")


def export_bundle(
    cursor: _Cursor,
    scope: Mapping[str, str],
    as_of: datetime,
    signer: Signer,
    digest_store: DigestStore,
    verification: VerificationResult,
) -> dict[str, Any]:
    """Export all scoped chains as of a time and sign the canonical bundle for section 6.8."""
    if len(scope) != 1 or next(iter(scope), None) not in _SCOPE_COLUMNS:
        raise ValueError("Scope must contain exactly one supported identifier")
    scope_name, scope_value = next(iter(scope.items()))
    if not is_generated_id(scope_value, _SCOPE_PREFIXES[scope_name]):
        raise ValueError("Scope identifier must be a generated ID with the matching prefix")
    as_of_text = utc_timestamp(as_of)
    scope_column = _SCOPE_COLUMNS[scope_name]
    # Identifiers come from this allowlist; values remain bound SQL parameters.
    chain_rows = cursor.execute(  # noqa: S608
        f"SELECT DISTINCT chain_id FROM log.audit_record "  # noqa: S608
        f"WHERE {scope_column} = ? AND recorded_at <= ?",
        scope_value,
        as_of_text,
    ).fetchall()
    chain_ids = [str(row[0]) for row in chain_rows]
    rows: list[tuple[object, ...]] = []
    if chain_ids:
        placeholders = ", ".join("?" for _ in chain_ids)
        # Only the placeholder count is dynamic; all values are bound parameters.
        rows = cursor.execute(  # noqa: S608
            f"SELECT {_EXPORT_COLUMNS} "  # noqa: S608
            "FROM log.audit_record AS a "
            "LEFT JOIN sys.database_ledger_transactions AS t "
            "ON t.transaction_id = a.ledger_start_transaction_id "
            f"WHERE a.chain_id IN ({placeholders}) "
            "ORDER BY a.record_sequence",
            *chain_ids,
        ).fetchall()
    all_records = records_from_rows(rows)
    records_by_chain: dict[str, list[AuditRecord]] = defaultdict(list)
    stopped_chains: set[str] = set()
    records: list[AuditRecord] = []
    record_rows: list[tuple[object, ...]] = []
    for record, row in zip(all_records, rows, strict=True):
        if record.chain_id in stopped_chains:
            continue
        chain_records = records_by_chain[record.chain_id]
        if record.recorded_at is not None and record.recorded_at > as_of_text:
            stopped_chains.add(record.chain_id)
            continue
        chain_records.append(record)
        records.append(record)
        record_rows.append(row)

    chains = []
    for chain_id in sorted(records_by_chain):
        chain_records = sorted(
            records_by_chain[chain_id],
            key=lambda record: record.record_sequence if record.record_sequence is not None else -1,
        )
        first_record = chain_records[0]
        last_record = chain_records[-1]
        chains.append(
            {
                "chainId": chain_id,
                "firstRecord": first_record.record_id,
                "lastRecord": last_record.record_id,
                "count": len(chain_records),
                "headHash": last_record.record_hash,
            }
        )

    database_row = cursor.execute("SELECT DB_NAME()").fetchone()
    database_name = str(database_row[0]) if database_row else ""
    digests = [
        digest for digest in digest_store.all() if digest.get("database_name") == database_name
    ]
    if digests:
        latest_digest = max(digests, key=lambda digest: _as_integer(digest["block_id"]))
        anchor_block_id = _as_integer(latest_digest["block_id"])
        anchor = {
            "databaseName": database_name,
            "blockId": anchor_block_id,
            "digest": {key: value for key, value in latest_digest.items() if key != "location"},
            "location": latest_digest.get("location"),
            "notYetCovered": [
                record.record_id
                for record, row in zip(records, record_rows, strict=True)
                if row[25] is None or _as_integer(row[25]) > anchor_block_id
            ],
        }
    else:
        anchor = {
            "databaseName": database_name,
            "blockId": None,
            "digest": None,
            "location": None,
            "notYetCovered": [record.record_id for record in records],
        }

    bundle: dict[str, Any] = {
        "scope": dict(scope),
        "asOf": as_of_text,
        "records": [record.to_contract() for record in records],
        "chains": chains,
        "ledgerAnchor": anchor,
        "verification": {
            "passed": verification.passed,
            "recordCount": verification.record_count,
            "chainCount": verification.chain_count,
            "failureCodes": list(verification.failure_codes),
            "failedChains": list(verification.failed_chains),
            "verifiedAt": verification.verified_at,
        },
        "keyId": signer.key_id,
    }
    bundle["signature"] = base64.b64encode(signer.sign(canonical_json(bundle))).decode("ascii")
    return bundle


def verify_bundle(bundle: Mapping[str, Any], public_key: Ed25519PublicKey) -> list[str]:
    """Verify an export signature and its complete chain heads for section 6.8."""
    failures: list[str] = []
    try:
        if not isinstance(bundle.get("keyId"), str) or not bundle["keyId"]:
            raise ValueError
        unsigned = {key: value for key, value in bundle.items() if key != "signature"}
        signature = base64.b64decode(bundle["signature"], validate=True)
        public_key.verify(signature, canonical_json(unsigned))
    except (ContentFreeError, InvalidSignature, KeyError, TypeError, ValueError):
        failures.append("invalid-signature")

    try:
        record_values = bundle["records"]
        chain_values = bundle["chains"]
        if not isinstance(record_values, Sequence) or isinstance(record_values, (str, bytes)):
            raise ValueError
        if not isinstance(chain_values, Sequence) or isinstance(chain_values, (str, bytes)):
            raise ValueError
        records = [
            _record_from_contract(value) for value in record_values if isinstance(value, Mapping)
        ]
        if len(records) != len(record_values):
            raise ValueError
        records_by_chain: dict[str, list[AuditRecord]] = defaultdict(list)
        for record in records:
            records_by_chain[record.chain_id].append(record)
        declared_chains = {}
        for chain in chain_values:
            if not isinstance(chain, Mapping):
                raise ValueError
            chain_id = str(chain["chainId"])
            if chain_id in declared_chains:
                raise ValueError
            declared_chains[chain_id] = chain

        if set(records_by_chain) != set(declared_chains):
            raise ValueError
        for chain_id, chain_records in records_by_chain.items():
            declared = declared_chains[chain_id]
            ordered = sorted(
                chain_records,
                key=lambda record: (
                    record.record_sequence if record.record_sequence is not None else -1
                ),
            )
            if (
                verify_chain(ordered)
                or declared.get("count") != len(ordered)
                or declared.get("firstRecord") != ordered[0].record_id
                or declared.get("lastRecord") != ordered[-1].record_id
                or declared.get("headHash") != ordered[-1].record_hash
            ):
                failures.append("incomplete-chain")
                break
        sequence_values = [record.record_sequence for record in records]
        if any(sequence is None for sequence in sequence_values) or sequence_values != sorted(
            sequence_values, key=lambda sequence: sequence if sequence is not None else -1
        ):
            failures.append("incomplete-chain")
    except (KeyError, TypeError, ValueError):
        failures.append("incomplete-chain")

    return list(dict.fromkeys(failures))
