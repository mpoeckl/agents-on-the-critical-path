"""Check the signed audit export contract for sections 6.8 and 15.7."""

import base64
import copy
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.canonical import canonical_json
from critical_path.decision_log.export import Ed25519Signer, export_bundle, verify_bundle
from critical_path.decision_log.records import AuditRecord, record_hash
from critical_path.decision_log.verification import VerificationResult
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).parents[2]
CASE = "case-00000000000000000000000000"
RECORD_ID = "ar-00000000000000000000000000"
TIME = "2026-11-30T09:41:07.412Z"


class FakeCursor:
    def __init__(self, rows: list[tuple[object, ...]]) -> None:
        self.rows = rows
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> "FakeCursor":
        self.operation = operation
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        if "SELECT DISTINCT chain_id" in self.operation:
            return [(CASE,)] if self.rows else []
        return self.rows

    def fetchone(self) -> tuple[object, ...]:
        return ("test-database",)


class FakeDigestStore:
    def __init__(self, digests: list[dict[str, Any]]) -> None:
        self.digests = digests

    def put(self, digest: dict[str, Any]) -> str:
        return "memory://digest"

    def all(self) -> list[dict[str, Any]]:
        return self.digests


def make_row(block_id: int | None) -> tuple[object, ...]:
    """Make a stored record with a valid hash, as required by section 6.3."""
    record = AuditRecord(
        chain_id=CASE,
        event_type="case.opened",
        zone="local",
        correlation_id="cor-00000000000000000000000000",
        actor={"type": "workload", "ref": "workflow-host"},
        versions={"workflow": "hello@1"},
        evidence=("sha256:" + "1" * 64,),
        outcome="accepted",
        record_id=RECORD_ID,
        record_sequence=1,
        recorded_at=TIME,
        case_id=CASE,
    )
    record = replace(record, record_hash=record_hash(record))
    return (
        record.record_sequence,
        record.record_id,
        record.chain_id,
        record.recorded_at,
        None,
        None,
        record.event_type,
        record.zone,
        record.correlation_id,
        record.case_id,
        None,
        None,
        None,
        None,
        None,
        None,
        canonical_json(record.actor).decode(),
        None,
        None,
        canonical_json(record.versions).decode(),
        canonical_json(list(record.evidence)).decode(),
        record.outcome,
        None,
        record.previous_hash,
        record.record_hash,
        block_id,
    )


def make_bundle(
    digests: list[dict[str, Any]],
    *,
    block_id: int | None = 1,
    empty: bool = False,
    failed: bool = False,
    scope: dict[str, str] | None = None,
) -> tuple[dict[str, Any], Ed25519PrivateKey]:
    """Exercise the actual exporter without a database for section 6.8."""
    key = Ed25519PrivateKey.generate()
    result = VerificationResult(
        not failed,
        0 if empty else 1,
        0 if empty else 1,
        ("invalid-writer",) if failed else (),
        (CASE,) if failed else (),
        TIME,
    )
    bundle = export_bundle(
        FakeCursor([] if empty else [make_row(block_id)]),
        scope or {"caseId": CASE},
        datetime(2026, 11, 30, 10, tzinfo=UTC),
        Ed25519Signer("inner-loop-key", key),
        FakeDigestStore(digests),
        result,
    )
    return bundle, key


@pytest.fixture(scope="module")
def validator() -> Draft202012Validator:
    """Resolve local schema IDs without network access."""
    schemas = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in (ROOT / "contracts").rglob("*.schema.json")
    ]
    registry = Registry().with_resources(
        (schema["$id"], Resource.from_contents(schema)) for schema in schemas
    )
    schema = next(schema for schema in schemas if schema["$id"] == "urn:schema:audit-export:1")
    return Draft202012Validator(schema, registry=registry)


@pytest.mark.parametrize(
    ("digests", "block_id", "empty", "failed", "covered"),
    [
        (
            [
                {
                    "database_name": "test-database",
                    "block_id": 1,
                    "hash": "0x" + "a" * 64,
                    "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                    "digest_time": "2026-11-30T09:41:00Z",
                    "location": "file:///digests/1.json",
                }
            ],
            1,
            False,
            False,
            True,
        ),
        (
            [
                {
                    "database_name": "test-database",
                    "block_id": "1",
                    "hash": "0x" + "a" * 64,
                    "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                    "digest_time": "2026-11-30T09:41:00Z",
                }
            ],
            2,
            False,
            True,
            False,
        ),
        (
            [],
            None,
            False,
            False,
            False,
        ),
        ([], None, False, False, False),
        ([], None, True, False, False),
    ],
)
def test_actual_export_validates(
    validator: Draft202012Validator,
    digests: list[dict[str, Any]],
    block_id: int | None,
    empty: bool,
    failed: bool,
    covered: bool,
) -> None:
    bundle, key = make_bundle(digests, block_id=block_id, empty=empty, failed=failed)

    validator.validate(bundle)
    assert verify_bundle(bundle, key.public_key()) == []
    assert bundle["ledgerAnchor"]["notYetCovered"] == ([] if covered or empty else [RECORD_ID])
    assert bundle["verification"]["passed"] is not failed
    if not digests:
        assert bundle["ledgerAnchor"]["digest"] is None
        assert bundle["ledgerAnchor"]["blockId"] is None
        assert bundle["ledgerAnchor"]["location"] is None
    elif "location" not in digests[0]:
        assert bundle["ledgerAnchor"]["location"] is None


@pytest.mark.parametrize(
    ("field", "prefix"),
    [("caseId", "case"), ("decisionId", "dec"), ("actionId", "act"), ("correlationId", "cor")],
)
def test_export_scopes_validate(validator: Draft202012Validator, field: str, prefix: str) -> None:
    bundle, _ = make_bundle([], empty=True, scope={field: f"{prefix}-{'0' * 26}"})
    validator.validate(bundle)


def test_export_rejects_malformed_contracts(validator: Draft202012Validator) -> None:
    bundle, _ = make_bundle([])
    malformed = []
    for path, value in [
        (("scope",), {"caseId": "dec-" + "0" * 26}),
        (("scope",), {"caseId": CASE, "actionId": "act-" + "0" * 26}),
        (("signature",), "not-base64"),
        (("ledgerAnchor", "notYetCovered"), ["invalid"]),
        (("records", 0, "evidence"), ["content"]),
        (("chains", 0, "headHash"), "bad-hash"),
    ]:
        changed = copy.deepcopy(bundle)
        target = changed
        for part in path[:-1]:
            target = target[part]
        target[path[-1]] = value
        malformed.append(changed)
    malformed.append({**bundle, "content": "not permitted"})
    assert all(not validator.is_valid(value) for value in malformed)


def test_export_truncated_chain_fails_verification(validator: Draft202012Validator) -> None:
    bundle, key = make_bundle([])
    bundle["records"] = []
    del bundle["signature"]
    bundle["signature"] = base64.b64encode(key.sign(canonical_json(bundle))).decode()

    validator.validate(bundle)
    assert "incomplete-chain" in verify_bundle(bundle, key.public_key())


def test_export_uses_latest_digest_of_its_database(validator: Draft202012Validator) -> None:
    bundle, _ = make_bundle(
        [
            {
                "database_name": "test-database",
                "block_id": 1,
                "hash": "0x" + "a" * 64,
                "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                "digest_time": "2026-11-30T09:41:00Z",
            },
            {
                "database_name": "another-database",
                "block_id": 10,
                "hash": "0x" + "b" * 64,
                "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                "digest_time": "2026-11-30T09:41:00Z",
            },
            {
                "database_name": "test-database",
                "block_id": 2,
                "hash": "0x" + "c" * 64,
                "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                "digest_time": "2026-11-30T09:41:00Z",
                "location": "memory://2",
            },
        ],
        block_id=2,
    )

    validator.validate(bundle)
    assert bundle["ledgerAnchor"]["blockId"] == 2
    assert bundle["ledgerAnchor"]["location"] == "memory://2"
    assert bundle["ledgerAnchor"]["notYetCovered"] == []


def test_export_allows_digest_extensions_and_requires_every_ledger_field(
    validator: Draft202012Validator,
) -> None:
    bundle, _ = make_bundle(
        [
            {
                "database_name": "test-database",
                "block_id": 1,
                "hash": "0x" + "A" * 64,
                "last_transaction_commit_time": "2026-11-30T09:40:00Z",
                "digest_time": "2026-11-30T09:41:00Z",
                "future_field": "ledger-defined",
            }
        ]
    )
    validator.validate(bundle)
    missing_hash, _ = make_bundle(
        [{"database_name": "test-database", "block_id": 1, "unexpected": "not permitted"}]
    )
    assert not validator.is_valid(missing_hash)
