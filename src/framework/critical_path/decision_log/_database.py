"""Database cursor and content-free refusals for decision log operations."""

from __future__ import annotations

import re
from typing import Protocol

from critical_path.core.errors import ContentFreeError

from .writer import _Cursor

_ERROR_NUMBER = re.compile(r"\b(5101[0-5])\b")
_REFUSALS = {
    "51010": "refused:legal-hold",
    "51011": "refused:retention",
    "51012": "refused:transaction-required",
    "51013": "refused:invalid-arguments",
    "51014": "refused:invalid-arguments",
    "51015": "refused:invalid-arguments",
}


class Cursor(_Cursor, Protocol):
    def execute(self, operation: str, *parameters: object) -> Cursor: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def close(self) -> None: ...


class Connection(Protocol):
    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def database_error(error: Exception) -> ContentFreeError | None:
    """Translate known database refusals under section 6.7."""
    native = getattr(error, "native_error", None)
    match = _ERROR_NUMBER.search(str(error))
    number = str(native) if isinstance(native, int) else ""
    if not isinstance(native, int) and match is not None:
        number = match.group(1)
    code = _REFUSALS.get(number)
    return ContentFreeError(code) if code is not None else None
