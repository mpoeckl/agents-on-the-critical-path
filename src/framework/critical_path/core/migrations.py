"""Forward-only SQL Server migrations for section 15.4."""

import re
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from typing import Protocol

_MIGRATION_NAME = re.compile(r"^(?P<version>\d{4})_(?P<name>[a-z0-9_]+)\.sql$")


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> object: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def close(self) -> None: ...


class _Connection(Protocol):
    def cursor(self) -> _Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def _batches(script: str) -> list[str]:
    batches: list[str] = []
    current: list[str] = []
    for line in script.splitlines():
        if line.strip() == "GO":
            batch = "\n".join(current).strip()
            if batch:
                batches.append(batch)
            current.clear()
        else:
            current.append(line)
    batch = "\n".join(current).strip()
    if batch:
        batches.append(batch)
    return batches


def apply_migrations(connection: _Connection, directory: Path) -> list[str]:
    """Apply ordered, immutable SQL scripts transactionally under section 15.4."""
    if getattr(connection, "autocommit", False):
        raise ValueError("Migrations require a non-autocommit connection")
    scripts: list[tuple[int, str, Path, str]] = []
    for path in directory.glob("*.sql"):
        match = _MIGRATION_NAME.fullmatch(path.name)
        if match is None:
            raise ValueError(f"Invalid migration filename: {path.name}")
        scripts.append(
            (
                int(match.group("version")),
                match.group("name"),
                path,
                sha256(path.read_bytes()).hexdigest(),
            )
        )
    scripts.sort(key=lambda item: item[0])
    versions = [version for version, _, _, _ in scripts]
    if len(versions) != len(set(versions)):
        raise ValueError("Duplicate migration version")

    with closing(connection.cursor()) as cursor:
        cursor.execute(
            "IF OBJECT_ID(N'dbo.schema_migration', N'U') IS NULL "
            "BEGIN "
            "CREATE TABLE dbo.schema_migration ("
            "version int NOT NULL PRIMARY KEY, "
            "name nvarchar(128) NOT NULL, "
            "sha256 char(64) NOT NULL, "
            "applied_at datetime2(7) NOT NULL CONSTRAINT DF_schema_migration_applied_at "
            "DEFAULT SYSUTCDATETIME()); "
            "END"
        )
    connection.commit()

    applied: list[str] = []
    for version, name, path, checksum in scripts:
        try:
            with closing(connection.cursor()) as cursor:
                cursor.execute(
                    "SELECT name, sha256 FROM dbo.schema_migration WHERE version = ?",
                    version,
                )
                recorded = cursor.fetchall()
                connection.commit()
                if recorded:
                    if recorded[0] != (name, checksum):
                        raise ValueError("Recorded migration has changed")
                    continue

                for batch in _batches(path.read_text(encoding="utf-8")):
                    cursor.execute(batch)
                cursor.execute(
                    "INSERT INTO dbo.schema_migration (version, name, sha256) VALUES (?, ?, ?)",
                    version,
                    name,
                    checksum,
                )
                connection.commit()
        except Exception:
            connection.rollback()
            raise
        applied.append(path.name)
    return applied
