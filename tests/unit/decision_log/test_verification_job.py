"""Tests for the scheduled ledger verification entry point."""

import json
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.clock import SystemClock
from critical_path.decision_log.digests import FileDigestStore
from critical_path.decision_log.verification_job import main, run


class Cursor:
    def __init__(self, digest: dict[str, Any] | None) -> None:
        self.digest = digest
        self.operation = ""
        self.stored: tuple[Any, ...] | None = None

    def execute(self, operation: str, *parameters: Any) -> "Cursor":
        self.operation = operation
        if "sp_generate_database_ledger_digest" in operation and self.digest is None:
            raise RuntimeError("private database detail")
        if operation.startswith("INSERT INTO log.verification_result"):
            self.stored = parameters
        return self

    def fetchone(self) -> tuple[Any, ...]:
        if "sp_generate_database_ledger_digest" in self.operation:
            return (json.dumps(self.digest),)
        return (1,)

    def fetchall(self) -> list[tuple[Any, ...]]:
        return []


def test_run_stores_digest_and_accepts_identical_duplicate(tmp_path: Path) -> None:
    cursor = Cursor({"block_id": 1, "hash": "abc"})
    store = FileDigestStore(tmp_path)
    for _ in range(2):
        result, count = run(cursor, store, SystemClock())
        assert result.passed
        assert count == 1
        assert cursor.stored is not None
        assert cursor.stored[1] is True


def test_run_records_conflict_and_generation_failure(tmp_path: Path) -> None:
    store = FileDigestStore(tmp_path)
    store.put({"block_id": 1, "hash": "abc"})
    for digest, code in [
        ({"block_id": 1, "hash": "different"}, "ledger-digest-conflict"),
        (None, "ledger-digest-generation-failed"),
    ]:
        cursor = Cursor(digest)
        result, count = run(cursor, store, SystemClock())
        assert not result.passed
        assert count == 1
        assert code in result.failure_codes
        assert cursor.stored is not None
        assert code in json.loads(cursor.stored[4])


def test_main_reports_unavailable_without_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    assert main() == 1
    assert capsys.readouterr().out == '{"verification":"ledger","error":"database-unavailable"}\n'
