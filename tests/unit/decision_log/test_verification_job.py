"""Tests for the scheduled ledger verification entry point."""

import json
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.clock import SystemClock
from critical_path.decision_log import verification_job
from critical_path.decision_log.digests import FileDigestStore
from critical_path.decision_log.verification_job import main, run


class Cursor:
    def __init__(self, digest: dict[str, Any] | None) -> None:
        self.digest = digest
        self.operation = ""
        self.operations: list[str] = []
        self.stored: tuple[Any, ...] | None = None

    def execute(self, operation: str, *parameters: Any) -> "Cursor":
        self.operation = operation
        self.operations.append(operation)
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

    def close(self) -> None:
        return None


def test_run_stores_digest_and_accepts_identical_duplicate(tmp_path: Path) -> None:
    cursor = Cursor({"block_id": 1, "hash": "abc"})
    store = FileDigestStore(tmp_path)
    for _ in range(2):
        result, count = run(cursor, store, SystemClock())
        assert result.passed
        assert count == 1
        assert cursor.stored is not None
        assert cursor.stored[1] is True
        assert "sp_getapplock" in cursor.operations[0]
        assert "sp_releaseapplock" in cursor.operations[-1]


def test_run_accepts_new_digest_time_without_replacing_file(tmp_path: Path) -> None:
    store = FileDigestStore(tmp_path)
    original = {"block_id": 1, "hash": "abc", "digest_time": "earlier"}
    path = Path(store.put(original))
    contents = path.read_bytes()
    result, count = run(Cursor({**original, "digest_time": "later"}), store, SystemClock())
    assert result.passed
    assert count == 1
    assert path.read_bytes() == contents


@pytest.mark.parametrize(
    "field", ["hash", "last_transaction_commit_time", "database_name", "extra"]
)
def test_run_rejects_other_digest_changes(tmp_path: Path, field: str) -> None:
    original = {
        "block_id": 1,
        "hash": "abc",
        "last_transaction_commit_time": "earlier",
        "database_name": "database",
        "extra": "original",
        "digest_time": "earlier",
    }
    store = FileDigestStore(tmp_path)
    path = Path(store.put(original))
    contents = path.read_bytes()
    cursor = Cursor({**original, field: "changed", "digest_time": "later"})
    result, count = run(cursor, store, SystemClock())
    assert not result.passed
    assert "ledger-digest-conflict" in result.failure_codes
    assert count == 1
    assert cursor.stored is not None
    assert "ledger-digest-conflict" in json.loads(cursor.stored[4])
    assert path.read_bytes() == contents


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


def test_run_refuses_unavailable_lock(tmp_path: Path) -> None:
    class LockedCursor(Cursor):
        def fetchone(self) -> tuple[Any, ...]:
            return (-1,)

    cursor = LockedCursor({"block_id": 1})
    with pytest.raises(RuntimeError, match="lock unavailable"):
        run(cursor, FileDigestStore(tmp_path), SystemClock())
    assert len(cursor.operations) == 1
    assert not list(tmp_path.iterdir())


def test_main_reports_unavailable_without_details(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    assert main() == 1
    assert capsys.readouterr().out == '{"verification":"ledger","error":"database-unavailable"}\n'


def test_main_prints_content_free_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Connection:
        def cursor(self) -> Cursor:
            return Cursor({"block_id": 1, "hash": "private digest"})

        def close(self) -> None:
            raise RuntimeError("private database detail")

    def connect(*args: Any, **kwargs: Any) -> Connection:
        assert kwargs["autocommit"] is True
        return Connection()

    monkeypatch.setattr(verification_job.mssql_python, "connect", connect)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "private connection")
    monkeypatch.setenv("DIGEST_STORE_DIRECTORY", str(tmp_path))
    assert main() == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == {
        "verification": "ledger",
        "passed": True,
        "records": 0,
        "chains": 0,
        "digests": 1,
        "failureCodes": [],
    }
