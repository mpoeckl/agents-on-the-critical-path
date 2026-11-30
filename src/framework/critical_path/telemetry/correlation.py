"""Correlation identifiers accepted under section 6.7."""

from collections.abc import Mapping, MutableMapping
from contextvars import ContextVar, Token

from critical_path.core.ids import IdPrefix, accept_or_generate

_correlation: ContextVar[str | None] = ContextVar("cp_correlation", default=None)


def set_correlation(value: object) -> Token[str | None]:
    """Accept a generated-format correlation identifier or replace it (section 6.7)."""
    return _correlation.set(accept_or_generate(value, IdPrefix.CORRELATION))


def reset_correlation(token: Token[str | None]) -> None:
    """Restore the preceding correlation context (section 6.7)."""
    _correlation.reset(token)


def get_correlation() -> str | None:
    """Return the current correlation identifier (section 6.7)."""
    return _correlation.get()


def accept_correlation(carrier: Mapping[str, str]) -> Token[str | None]:
    """Accept an incoming correlation header or generate an identifier (section 6.7)."""
    return set_correlation(carrier.get("x-correlation-id"))


def inject_correlation(carrier: MutableMapping[str, str]) -> None:
    """Add the current correlation identifier to an outbound carrier (section 6.7)."""
    correlation = get_correlation()
    if correlation:
        carrier["x-correlation-id"] = correlation
