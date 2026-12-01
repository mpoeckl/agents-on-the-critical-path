"""Content-free errors and RFC 9457 problem details for sections 6.7 and 10.1."""

import re
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType

from critical_path.core.ids import is_generated_id
from critical_path.core.outcomes import is_outcome_code

_IDENTIFIER_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


class ContentFreeError(Exception):
    """Carry only an outcome code and generated identifiers under section 6.7."""

    def __init__(
        self,
        code: str,
        identifiers: Mapping[str, str] | None = None,
    ) -> None:
        """Create a content-free error with validated identifiers under section 6.7."""
        if not is_outcome_code(code):
            raise ValueError("Invalid outcome code")
        safe_identifiers: dict[str, str] = {}
        for name, value in (identifiers or {}).items():
            if (
                not isinstance(name, str)
                or _IDENTIFIER_NAME_PATTERN.fullmatch(name) is None
                or not is_generated_id(value)
            ):
                raise ValueError("Invalid identifier")
            safe_identifiers[name] = value
        self.code = code
        self.identifiers = MappingProxyType(safe_identifiers)
        super().__init__(code, dict(safe_identifiers))

    def __str__(self) -> str:
        """Expose only the permitted code and identifiers under section 6.7."""
        return f"{self.code} {dict(self.identifiers)}"

    def __repr__(self) -> str:
        """Expose only the permitted code and identifiers under section 6.7."""
        return f"ContentFreeError(code={self.code!r}, identifiers={dict(self.identifiers)!r})"


class RecordedRefusal(ContentFreeError):  # noqa: N818
    """A refusal whose audit record must commit with it under sections 5.2 and 6.4."""


class ProblemType(StrEnum):
    """Stable problem types and statuses from section 10.3."""

    AUTHENTICATION_FAILED = "authentication-failed"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not-found"
    METHOD_NOT_ALLOWED = "method-not-allowed"
    LEGAL_HOLD = "legal-hold"
    INTERNAL_ERROR = "internal-error"
    NOT_READY = "not-ready"
    SUPERSEDED = "superseded"
    EXPIRED = "expired"
    HASH_MISMATCH = "hash-mismatch"
    STATE_CONFLICT = "state-conflict"
    PRECONDITION_REQUIRED = "precondition-required"
    IDEMPOTENCY_CONFLICT = "idempotency-conflict"
    REQUEST_IN_PROGRESS = "request-in-progress"
    CURSOR_EXPIRED = "cursor-expired"
    NOT_ELIGIBLE = "not-eligible"
    SELF_APPROVAL = "self-approval"
    EVIDENCE_NOT_VISIBLE = "evidence-not-visible"
    RULES_FAILED = "rules-failed"
    VALIDATION = "validation"

    @property
    def status_code(self) -> int:
        """Return the HTTP status prescribed for this type in section 10.3."""
        return _PROBLEM_TITLES_AND_STATUSES[self][1]


_PROBLEM_TITLES_AND_STATUSES: dict[ProblemType, tuple[str, int]] = {
    ProblemType.AUTHENTICATION_FAILED: ("Authentication failed", 401),
    ProblemType.FORBIDDEN: ("Forbidden", 403),
    ProblemType.NOT_FOUND: ("Not found", 404),
    ProblemType.METHOD_NOT_ALLOWED: ("Method not allowed", 405),
    ProblemType.LEGAL_HOLD: ("Legal hold", 409),
    ProblemType.INTERNAL_ERROR: ("Internal server error", 500),
    ProblemType.NOT_READY: ("Not ready", 503),
    ProblemType.SUPERSEDED: ("Superseded", 409),
    ProblemType.EXPIRED: ("Expired", 409),
    ProblemType.HASH_MISMATCH: ("Hash mismatch", 409),
    ProblemType.STATE_CONFLICT: ("State conflict", 412),
    ProblemType.PRECONDITION_REQUIRED: ("Precondition required", 428),
    ProblemType.IDEMPOTENCY_CONFLICT: ("Idempotency conflict", 422),
    ProblemType.REQUEST_IN_PROGRESS: ("Request in progress", 409),
    ProblemType.CURSOR_EXPIRED: ("Cursor expired", 410),
    ProblemType.NOT_ELIGIBLE: ("Not eligible", 403),
    ProblemType.SELF_APPROVAL: ("Self-approval", 403),
    ProblemType.EVIDENCE_NOT_VISIBLE: ("Evidence not visible", 403),
    ProblemType.RULES_FAILED: ("Rules failed", 422),
    ProblemType.VALIDATION: ("Validation", 400),
}


def problem_details(
    problem_type: ProblemType,
    *,
    base_uri: str = "urn:problem:",
) -> dict[str, object]:
    """Build content-free RFC 9457 details from section 10.3."""
    title, status = _PROBLEM_TITLES_AND_STATUSES[problem_type]
    return {"type": f"{base_uri}{problem_type.value}", "title": title, "status": status}
