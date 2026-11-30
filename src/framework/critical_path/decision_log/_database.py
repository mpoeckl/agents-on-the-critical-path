"""Database cursor and content-free refusals for decision log operations."""

from __future__ import annotations

import re
from typing import Protocol

from critical_path.core.errors import ContentFreeError

from .writer import _Cursor

_ERROR_NUMBER = re.compile(r"\b(51010|51011|51012|51013|51014)\b")
_REFUSALS = {
    "51010": "refused:legal-hold",
    "51011": "refused:retention",
    "51012": "refused:transaction-required",
    "51013": "invalid-arguments",
    "51014": "invalid-arguments",
}


class Cursor(_Cursor, Protocol):
    def execute(self, operation: str, *parameters: object) -> Cursor: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def database_error(error: Exception) -> ContentFreeError:
    """Translate database errors without exposing content under section 6.7."""
    native = getattr(error, "native_error", None)
    match = _ERROR_NUMBER.search(str(error))
    number = str(native) if isinstance(native, int) and str(native) in _REFUSALS else ""
    if not number and match is not None:
        number = match.group(1)
    return ContentFreeError(_REFUSALS.get(number, "refused:database-error"))
