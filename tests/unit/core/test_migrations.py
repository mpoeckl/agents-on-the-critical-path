from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import pytest
from critical_path.core.migrations import apply_migrations


class FakeConnection:
    def __init__(self) -> None:
        self.autocommit = False
        self.migrations: dict[int, tuple[str, str]] = {}
        self.statements: list[str] = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1


class FakeCursor:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection
        self.rows: list[tuple[object, ...]] = []

    def execute(self, operation: str, *parameters: object) -> FakeCursor:
        if operation.startswith("SELECT name, sha256"):
            version = int(parameters[0])
            row = self.connection.migrations.get(version)
            self.rows = [row] if row is not None else []
        elif operation.startswith("INSERT INTO dbo.schema_migration"):
            version, name, checksum = parameters
            self.connection.migrations[int(version)] = (str(name), str(checksum))
        else:
            self.connection.statements.append(operation)
        return self

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def close(self) -> None:
        pass


def test_apply_migrations_orders_splits_and_refuses_changed_files(tmp_path: Path) -> None:
    earlier = tmp_path / "0001_first.sql"
    later = tmp_path / "0002_second.sql"
    earlier.write_text("SELECT 1;\nGO\nSELECT 2;\n", encoding="utf-8")
    later.write_text("SELECT 3;\n", encoding="utf-8")
    original_checksum = sha256(earlier.read_bytes()).hexdigest()
    connection = FakeConnection()

    assert apply_migrations(connection, tmp_path) == ["0001_first.sql", "0002_second.sql"]
    assert [
        statement for statement in connection.statements if statement.startswith("SELECT ")
    ] == ["SELECT 1;", "SELECT 2;", "SELECT 3;"]
    assert apply_migrations(connection, tmp_path) == []

    earlier.write_text("SELECT 4;\nGO\nSELECT 2;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Recorded migration has changed"):
        apply_migrations(connection, tmp_path)
    assert connection.migrations[1] == ("first", original_checksum)


def test_apply_migrations_requires_non_autocommit_connection(tmp_path: Path) -> None:
    connection = FakeConnection()
    connection.autocommit = True

    with pytest.raises(ValueError, match="non-autocommit"):
        apply_migrations(connection, tmp_path)
