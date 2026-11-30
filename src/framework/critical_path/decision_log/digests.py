"""Ledger digest generation and storage for section 6.3."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Protocol

from critical_path.core.canonical import canonical_json


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> _Cursor: ...

    def fetchone(self) -> tuple[object, ...] | None: ...


class DigestStore(Protocol):
    """Store database ledger digests outside the database for section 6.3."""

    def put(self, digest: dict[str, Any]) -> str:
        """Store a digest once and return its location."""

    def all(self) -> list[dict[str, Any]]:
        """Return stored digests, including a ``location`` field for each digest."""


class FileDigestStore:
    """Store ledger digests in exclusive, block-ID-named files for section 6.3."""

    def __init__(self, directory: Path) -> None:
        """Set the local write-once directory for section 6.3 digests."""
        self.directory = directory

    @staticmethod
    def _block_id(digest: dict[str, Any]) -> str:
        block_id = digest.get("block_id")
        if isinstance(block_id, bool):
            raise ValueError("Invalid ledger block ID")
        if isinstance(block_id, int) and block_id >= 0:
            return str(block_id)
        if isinstance(block_id, str) and re.fullmatch(r"0|[1-9][0-9]*", block_id):
            return block_id
        raise ValueError("Invalid ledger block ID")

    def put(self, digest: dict[str, Any]) -> str:
        """Create a block-ID-named digest file without replacing an existing digest."""
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{self._block_id(digest)}.json"
        payload = {key: value for key, value in digest.items() if key != "location"}
        created = False
        try:
            with path.open("x", encoding="utf-8") as digest_file:
                created = True
                digest_file.write(canonical_json(payload).decode("utf-8"))
        except BaseException:
            if created:
                path.unlink(missing_ok=True)
            raise
        return str(path)

    def all(self) -> list[dict[str, Any]]:
        """Read the stored digests and include each file's location."""
        digests = []
        for path in sorted(self.directory.glob("*.json"), key=lambda item: int(item.stem)):
            digest = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(digest, dict) or self._block_id(digest) != path.stem:
                raise ValueError("Invalid stored ledger digest")
            digests.append({**digest, "location": str(path)})
        return digests


def generate_digest(cursor: _Cursor) -> dict[str, Any]:
    """Generate a database ledger digest through SQL Server for section 6.3."""
    row = cursor.execute("EXEC sys.sp_generate_database_ledger_digest").fetchone()
    if row is None or not row:
        raise RuntimeError("Ledger digest generation returned no digest")
    value = row[0]
    digest = json.loads(value) if isinstance(value, (str, bytes, bytearray)) else value
    if not isinstance(digest, dict) or "block_id" not in digest:
        raise RuntimeError("Ledger digest generation returned an invalid digest")
    return digest
