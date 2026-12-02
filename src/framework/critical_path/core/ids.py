"""Opaque generated identifiers from sections 5.1, 6.7 and 10.1."""

import re
import secrets
from enum import StrEnum

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ID_PATTERN = re.compile(r"^[a-z]{2,8}-[0-9A-HJKMNP-TV-Z]{26}$")


class IdPrefix(StrEnum):
    """Identifier prefixes defined in sections 5.1, 6.7 and 10.1."""

    CASE = "case"
    RUN = "run"
    DECISION = "dec"
    APPROVAL = "apr"
    HANDOFF = "ho"
    ACTION = "act"
    MESSAGE = "msg"
    CORRELATION = "cor"
    AUDIT_RECORD = "ar"
    ACTOR_REFERENCE = "per"
    LEGAL_HOLD = "lh"
    AUDIT_EXPORT = "exp"
    REFERENCE = "ref"


def _prefix_value(prefix: IdPrefix | str) -> str:
    try:
        return IdPrefix(prefix).value
    except ValueError:
        raise ValueError("Invalid identifier prefix") from None


def new_id(prefix: IdPrefix | str) -> str:
    """Generate an opaque identifier under sections 5.1, 6.7 and 10.1."""
    prefix_text = _prefix_value(prefix)
    random_value = int.from_bytes(secrets.token_bytes(16), "big")
    encoded = "".join(_ALPHABET[(random_value >> shift) & 31] for shift in range(125, -1, -5))
    return f"{prefix_text}-{encoded}"


def is_generated_id(value: object, prefix: IdPrefix | str | None = None) -> bool:
    """Check the opaque identifier format from sections 5.1, 6.7 and 10.1."""
    if not isinstance(value, str) or _ID_PATTERN.fullmatch(value) is None:
        return False
    if prefix is None:
        return True
    try:
        expected_prefix = _prefix_value(prefix)
    except ValueError:
        return False
    return value.startswith(f"{expected_prefix}-")


def accept_or_generate(value: object, prefix: IdPrefix | str) -> str:
    """Accept only a matching generated ID as required by sections 6.7 and 10.1."""
    prefix_text = _prefix_value(prefix)
    if isinstance(value, str) and is_generated_id(value, prefix_text):
        return value
    return new_id(prefix_text)
