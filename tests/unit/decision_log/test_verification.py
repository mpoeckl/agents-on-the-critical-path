from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import datetime

import pytest
from critical_path.core.canonical import canonical_json
from critical_path.core.ids import new_id
from critical_path.decision_log.digests import FileDigestStore, generate_digest
from critical_path.decision_log.export import Ed25519Signer, export_bundle, verify_bundle
from critical_path.decision_log.records import AuditRecord, record_hash
from critical_path.decision_log.verification import (
    VerificationResult,
    latest_result,
    records_from_rows,
    store_result,
    verify_chain,
)
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def make_record(
    *,
    record_sequence: int,
    previous_hash: str | None,
    record_id: str | None = None,
    outcome: str = "approved",
    subject_ref: str | None = None,
) -> AuditRecord:
    record = AuditRecord(
        chain_id="case-00000000000000000000000000",
        event_type="case.opened",
        zone="local",
        correlation_id="cor-00000000000000000000000000",
        actor={"type": "workload", "ref": "workflow-host"},
        versions={"workflow": "hello@1"},
        evidence=("sha256:" + "1" * 64,),
        outcome=outcome,
        record_id=record_id or new_id("ar"),
        record_sequence=record_sequence,
        recorded_at="2026-11-30T09:41:07.412Z",
        occurred_at="2026-11-30T09:40:00.000Z",
        late_entry=False,
        case_id="case-00000000000000000000000000",
        run_id="run-00000000000000000000000000",
        decision_id="dec-00000000000000000000000000",
        version=2,
        action_id="act-00000000000000000000000000",
        message_id="msg-00000000000000000000000000",
        subject_ref=subject_ref,
        from_state="Pending",
        to_state="Approved",
        report_sequence=3,
        previous_hash=previous_hash,
    )
    return replace(record, record_hash=record_hash(record))


def make_chain() -> list[AuditRecord]:
    first = make_record(record_sequence=1, previous_hash=None)
    return [first, make_record(record_sequence=2, previous_hash=first.record_hash)]


def row_from_record(record: AuditRecord, block_id: int = 1) -> tuple[object, ...]:
    return (
        record.record_sequence,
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
        canonical_json(record.actor).decode(),
        record.from_state,
        record.to_state,
        canonical_json(record.versions).decode(),
        canonical_json(list(record.evidence)).decode(),
        record.outcome,
        record.report_sequence,
        record.previous_hash,
        record.record_hash,
        block_id,
    )


class FakeExportCursor:
    def __init__(self, rows: list[tuple[object, ...]], chain_id: str) -> None:
        self.rows = rows
        self.chain_id = chain_id
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> FakeExportCursor:
        self.operation = operation
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return [(self.chain_id,)] if "SELECT DISTINCT chain_id" in self.operation else self.rows

    def fetchone(self) -> tuple[object, ...] | None:
        return ("test-database",)


class FakeDigestStore:
    def __init__(self, digests: list[dict[str, object]]) -> None:
        self.digests = digests

    def put(self, digest: dict[str, object]) -> str:
        return "memory://digest"

    def all(self) -> list[dict[str, object]]:
        return self.digests


class FakeDigestCursor:
    def __init__(self, digest: str) -> None:
        self.digest = digest
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> FakeDigestCursor:
        self.operation = operation
        return self

    def fetchone(self) -> tuple[object, ...]:
        return (self.digest,)


class FakeResultCursor:
    def __init__(self) -> None:
        self.row: tuple[object, ...] | None = None
        self.parameters: tuple[object, ...] = ()
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> FakeResultCursor:
        self.operation = operation
        self.parameters = parameters
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


def test_verification_result_store_and_latest_read_only_metadata() -> None:
    cursor = FakeResultCursor()
    result = VerificationResult(
        False,
        12,
        3,
        ("changed-record",),
        ("case-00000000000000000000000000",),
        "2026-11-30T09:41:07.000Z",
    )

    store_result(cursor, result)

    assert "INSERT INTO log.verification_result" in cursor.operation
    assert cursor.parameters[1:4] == (False, 12, 3)
    assert cursor.parameters[4:] == (
        '["changed-record"]',
        '["case-00000000000000000000000000"]',
    )
    cursor.row = (
        "2026-11-30T09:41:07+00:00",
        False,
        12,
        3,
        '["changed-record"]',
        '["case-00000000000000000000000000"]',
    )

    assert latest_result(cursor) == result
    assert "ORDER BY verification_id DESC" in cursor.operation


def test_verify_chain_accepts_valid_chain_and_reports_mutation_gap_and_fork() -> None:
    first, second = make_chain()
    assert verify_chain([first, second]) == []
    assert "changed-record" in verify_chain([first, replace(second, outcome="refused")])
    missing = make_record(record_sequence=3, previous_hash="sha256:" + "2" * 64)
    assert "chain-gap" in verify_chain([first, missing])

    fork_one = make_record(record_sequence=2, previous_hash=first.record_hash)
    fork_two = make_record(record_sequence=3, previous_hash=first.record_hash)
    assert "chain-fork" in verify_chain([first, fork_one, fork_two])


def test_records_from_rows_maps_all_optional_fields_including_subject_ref() -> None:
    record = make_record(
        record_sequence=1,
        previous_hash=None,
        subject_ref="per-00000000000000000000000000",
    )

    mapped = records_from_rows([row_from_record(record)[:25]])[0]

    assert mapped == record
    assert mapped.subject_ref == record.subject_ref


def test_file_digest_store_creates_exclusive_block_file(tmp_path) -> None:
    store = FileDigestStore(tmp_path)
    digest = {"database_name": "test", "block_id": 12, "hash": "a" * 64}

    location = store.put(digest)

    assert location.endswith("/12.json")
    assert store.all() == [{**digest, "location": location}]
    with pytest.raises(FileExistsError):
        store.put(digest)


def test_generate_digest_uses_sql_server_procedure() -> None:
    cursor = FakeDigestCursor(
        json.dumps(
            {
                "database_name": "test",
                "block_id": 1,
                "hash": "a" * 64,
                "digest_time": "2026-11-30T09:41:07Z",
            }
        )
    )

    digest = generate_digest(cursor)

    assert "sys.sp_generate_database_ledger_digest" in cursor.operation
    assert digest["block_id"] == 1


def test_export_bundle_and_verification_detect_chain_truncation_and_mutation() -> None:
    chain = make_chain()
    cursor = FakeExportCursor([row_from_record(record) for record in chain], chain[0].chain_id)
    digest_store = FakeDigestStore(
        [
            {
                "database_name": "test-database",
                "block_id": 1,
                "hash": "a" * 64,
                "location": "file:///digests/1.json",
            }
        ]
    )
    private_key = Ed25519PrivateKey.generate()
    signer = Ed25519Signer("inner-loop-key", private_key)
    verification = VerificationResult(True, 2, 1, (), (), "2026-11-30T09:41:07.412Z")

    bundle = export_bundle(
        cursor,
        {"caseId": chain[0].case_id or ""},
        datetime.fromisoformat("2026-11-30T09:50:00+00:00"),
        signer,
        digest_store,
        verification,
    )

    assert bundle["ledgerAnchor"]["location"] == "file:///digests/1.json"
    assert verify_bundle(bundle, private_key.public_key()) == []

    shortened = dict(bundle)
    shortened["records"] = bundle["records"][:-1]
    shortened.pop("signature")
    shortened["signature"] = base64.b64encode(private_key.sign(canonical_json(shortened))).decode(
        "ascii"
    )
    assert "incomplete-chain" in verify_bundle(shortened, private_key.public_key())

    changed = dict(bundle)
    changed["asOf"] = "2026-11-30T09:55:00.000Z"
    assert "invalid-signature" in verify_bundle(changed, private_key.public_key())


def test_export_stops_at_first_record_after_as_of_for_each_chain() -> None:
    first, second = make_chain()
    later_second = replace(
        second,
        recorded_at="2026-11-30T09:45:00.000Z",
        record_hash=None,
    )
    later_second = replace(later_second, record_hash=record_hash(later_second))
    third = make_record(record_sequence=3, previous_hash=later_second.record_hash)
    chain = [first, later_second, third]
    cursor = FakeExportCursor([row_from_record(record) for record in chain], first.chain_id)
    private_key = Ed25519PrivateKey.generate()
    signer = Ed25519Signer("inner-loop-key", private_key)

    bundle = export_bundle(
        cursor,
        {"caseId": first.case_id or ""},
        datetime.fromisoformat("2026-11-30T09:42:00+00:00"),
        signer,
        FakeDigestStore(
            [
                {
                    "database_name": "test-database",
                    "block_id": 1,
                    "hash": "a" * 64,
                    "location": "file:///digests/1.json",
                }
            ]
        ),
        VerificationResult(True, 3, 1, (), (), "2026-11-30T09:41:07.412Z"),
    )

    assert [record["recordSequence"] for record in bundle["records"]] == [1]
    assert bundle["chains"][0]["count"] == 1
    assert verify_bundle(bundle, private_key.public_key()) == []


def test_export_omits_chain_when_first_record_is_after_as_of() -> None:
    first, second = make_chain()
    first = replace(
        first,
        recorded_at="2026-11-30T09:45:00.000Z",
        record_hash=None,
    )
    first = replace(first, record_hash=record_hash(first))
    second = replace(
        second,
        previous_hash=first.record_hash,
        recorded_at="2026-11-30T09:40:00.000Z",
        record_hash=None,
    )
    second = replace(second, record_hash=record_hash(second))
    cursor = FakeExportCursor(
        [row_from_record(first), row_from_record(second)],
        first.chain_id,
    )
    private_key = Ed25519PrivateKey.generate()
    bundle = export_bundle(
        cursor,
        {"caseId": second.case_id or ""},
        datetime.fromisoformat("2026-11-30T09:42:00+00:00"),
        Ed25519Signer("inner-loop-key", private_key),
        FakeDigestStore([]),
        VerificationResult(True, 2, 1, (), (), "2026-11-30T09:41:07.412Z"),
    )

    assert bundle["records"] == []
    assert bundle["chains"] == []
    assert verify_bundle(bundle, private_key.public_key()) == []


def test_export_rejects_a_scope_value_with_the_wrong_identifier_prefix() -> None:
    private_key = Ed25519PrivateKey.generate()

    with pytest.raises(ValueError, match="matching prefix"):
        export_bundle(
            FakeExportCursor([], "case-00000000000000000000000000"),
            {"caseId": "dec-00000000000000000000000000"},
            datetime.fromisoformat("2026-11-30T09:42:00+00:00"),
            Ed25519Signer("inner-loop-key", private_key),
            FakeDigestStore([]),
            VerificationResult(True, 0, 0, (), (), "2026-11-30T09:41:07.412Z"),
        )
