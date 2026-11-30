from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from critical_path.core.canonical import canonical_json, digest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log import actors, evidence, holds
from critical_path.decision_log.records import AuditRecord


class Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.results: dict[str, Any] = {}
        self.operation = ""

    def execute(self, operation: str, *parameters: object) -> Cursor:
        self.operation = operation
        self.calls.append((operation, parameters))
        return self

    def fetchone(self) -> Any:
        for name, result in self.results.items():
            if name in self.operation:
                return result
        return None

    def fetchall(self) -> Any:
        return self.fetchone()


class Writer:
    def __init__(self, *, failure: bool = False) -> None:
        self.records: list[AuditRecord] = []
        self.failure = failure

    def append(self, cursor: Any, record: AuditRecord) -> AuditRecord:
        if self.failure:
            raise ContentFreeError("refused:database-error")
        self.records.append(record)
        return record


class Connection:
    def __init__(self, cursor: Cursor) -> None:
        self.value = cursor
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> Cursor:
        return self.value

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


def stored_row(content: str = '{"hello":"world"}') -> tuple[object, ...]:
    salt = b"a" * 16
    hash_value = digest(salt + canonical_json({"hello": "world"}))
    return (
        hash_value,
        salt,
        "snapshot",
        "internal",
        "{}",
        content,
        None,
        None,
        "period",
        "expiry",
        "storage",
    )


def test_salted_hash_and_precise_retention_timestamp() -> None:
    cursor = Cursor()
    expiry = datetime(2026, 11, 30, 0, 0, 0, 123999, tzinfo=UTC)
    kwargs = {
        "content": {"hello": "world"},
        "kind": "snapshot",
        "data_class": "internal",
        "access_attributes": {},
        "case_id": None,
        "decision_type": None,
        "retention_rule": "period",
        "retain_until": expiry,
    }
    first = evidence.put(cursor, **kwargs)
    second = evidence.put(cursor, **kwargs)
    assert first != second
    for _, values in cursor.calls:
        assert values[0] == digest(values[1] + canonical_json(kwargs["content"]))
        assert values[-1] == "2026-11-30T00:00:00.123999+00:00"
        assert json.loads(values[4]) == {}


@pytest.mark.parametrize(
    ("retention_rule", "decision_type"), [("invalid rule", None), ("period", "name@1")]
)
def test_put_rejects_invalid_retention_metadata(
    retention_rule: str, decision_type: str | None
) -> None:
    cursor = Cursor()
    with pytest.raises(ContentFreeError, match="invalid-arguments"):
        evidence.put(
            cursor,
            content={},
            kind="snapshot",
            data_class="internal",
            access_attributes={},
            case_id=None,
            decision_type=decision_type,
            retention_rule=retention_rule,
            retain_until=datetime(2026, 11, 30, tzinfo=UTC),
        )
    assert not cursor.calls


@pytest.mark.parametrize("content", ['{"hello":"different"}', "{bad", "NaN"])
def test_get_refuses_bad_or_malformed_content(content: str) -> None:
    cursor = Cursor()
    row = stored_row(content)
    cursor.results["read_evidence"] = row
    with pytest.raises(ContentFreeError, match="evidence-corrupt"):
        evidence.get(cursor, row[0])


def test_get_checks_and_returns_evidence() -> None:
    cursor = Cursor()
    row = stored_row()
    cursor.results["read_evidence"] = row
    item = evidence.get(cursor, row[0])
    assert item is not None
    assert item.content == {"hello": "world"}


@pytest.mark.parametrize("attributes", ["{bad", "NaN"])
def test_get_refuses_malformed_access_attributes(attributes: str) -> None:
    cursor = Cursor()
    row = list(stored_row())
    row[4] = attributes
    cursor.results["read_evidence"] = tuple(row)
    with pytest.raises(ContentFreeError, match="evidence-corrupt"):
        evidence.get(cursor, row[0])


def test_deletion_rolls_back_if_audit_fails_and_preserves_now_precision() -> None:
    cursor = Cursor()
    hash_value = "sha256:" + "0" * 64
    cursor.results["list_due_evidence"] = [(hash_value, "period")]
    cursor.results["delete_evidence"] = (hash_value, "period")
    connection = Connection(cursor)
    now = datetime(2026, 11, 30, 0, 0, 0, 123000, tzinfo=UTC)
    with pytest.raises(ContentFreeError):
        evidence.delete_due(connection, Writer(failure=True), now, 5)
    assert connection.commits == 0
    assert connection.rollbacks == 2
    assert cursor.calls[0][1] == ("2026-11-30T00:00:00.123000+00:00", 5)
    assert cursor.calls[1][1] == (hash_value, "2026-11-30T00:00:00.123000+00:00")


def test_erasure_and_holds_use_caller_transaction_and_expected_records() -> None:
    cursor = Cursor()
    writer = Writer()
    actor = {"type": "system", "ref": "decision-service"}
    cursor.results["erase_actor_reference"] = ("per-reference",)
    record = actors.erase(cursor, writer, "per-reference", "period", actor, "cor-id")
    assert record.subject_ref == "per-reference"
    assert record.outcome == "erased:period"
    case_id = new_id("case")
    hold_id, record = holds.set_hold(cursor, writer, "case", case_id, actor, "cor-id")
    assert record.chain_id == record.case_id == case_id
    cursor.results["release_legal_hold"] = (hold_id, "case", case_id)
    record = holds.release_hold(cursor, writer, hold_id, actor, "cor-id")
    assert record.case_id == case_id
    assert record.outcome == "released"


@pytest.mark.parametrize(
    ("scope_type", "scope_value"),
    [("case", "bad"), ("decision-type", ""), ("decision-type", "x@1")],
)
def test_invalid_hold_scope_is_refused_before_mutation(scope_type: str, scope_value: str) -> None:
    cursor = Cursor()
    with pytest.raises(ContentFreeError, match="invalid-arguments"):
        holds.set_hold(
            cursor,
            Writer(),
            scope_type,
            scope_value,
            {"type": "system", "ref": "decision-service"},
            "cor-id",
        )
    assert not cursor.calls
