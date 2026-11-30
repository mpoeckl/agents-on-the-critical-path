"""Correlation identifiers accepted under section 6.7."""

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
