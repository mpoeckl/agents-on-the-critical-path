from __future__ import annotations

from datetime import UTC, datetime

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter


class FakeCursor:
    def __init__(self, *, failure: Exception | None = None) -> None:
        self.failure = failure
        self.operation = ""
        self.parameters: tuple[object, ...] = ()

    def execute(self, operation: str, *parameters: object) -> FakeCursor:
        self.operation = operation
        self.parameters = parameters
        if "append_audit_record" in operation and self.failure is not None:
            raise self.failure
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if "chain_head" in self.operation:
            return ("sha256:" + "0" * 64,)
        return (12,)


def draft() -> AuditRecord:
    decision_id = new_id("dec")
    return AuditRecord(
        chain_id=decision_id,
        event_type="decision.approved",
        zone="local",
        correlation_id=new_id("cor"),
        decision_id=decision_id,
        actor={"type": "workload", "ref": "decision-service"},
        versions={},
        evidence=(),
        outcome="approved",
    )


def test_writer_uses_chain_head_and_returns_database_sequence() -> None:
    cursor = FakeCursor()
    writer = AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC)))

    stored = writer.append(cursor, draft())

    assert stored.record_id is not None
    assert stored.record_sequence == 12
    assert stored.recorded_at == "2026-11-30T00:00:00.000Z"
    assert stored.previous_hash == "sha256:" + "0" * 64
    assert stored.record_hash is not None
    assert "EXEC log.append_audit_record" in cursor.operation


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (RuntimeError("SQL error 51008 chain conflict with sensitive details"), "chain-conflict"),
        (RuntimeError("SQL error 51002 event type with sensitive details"), "refused:event-type"),
    ],
)
def test_writer_returns_only_fixed_refusal_codes(failure: Exception, code: str) -> None:
    writer = AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC)))

    with pytest.raises(ContentFreeError) as error:
        writer.append(FakeCursor(failure=failure), draft())

    assert error.value.code == code
    assert "sensitive details" not in str(error.value)


def test_writer_propagates_unknown_database_errors() -> None:
    failure = RuntimeError("deadlock")
    writer = AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC)))

    with pytest.raises(RuntimeError) as error:
        writer.append(FakeCursor(failure=failure), draft())

    assert error.value is failure
