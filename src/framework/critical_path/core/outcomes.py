"""Outcome codes shared across framework packages."""

import re
from enum import StrEnum

_OUTCOME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*(:[a-z][a-z0-9]*(-[a-z0-9]+)*)?$")


class OutcomeCode(StrEnum):
    """Shared outcome codes from section 11.4."""

    SOURCE_UNAVAILABLE = "source-unavailable"
    SOURCE_REFUSED = "source-refused"
    NOT_FOUND = "not-found"
    BUDGET_EXHAUSTED = "budget-exhausted"
    INVALID_ARGUMENTS = "invalid-arguments"


def is_outcome_code(value: object) -> bool:
    """Validate an outcome code under the shared code rule in section 11.4."""
    return isinstance(value, str) and _OUTCOME_PATTERN.fullmatch(value) is not None
