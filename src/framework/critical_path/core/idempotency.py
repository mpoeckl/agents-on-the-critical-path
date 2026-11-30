"""Idempotency primitives for section 10.1 and the Idempotency keys note."""

import re
import uuid
from dataclasses import dataclass
from enum import StrEnum

from critical_path.core.canonical import content_hash
from critical_path.core.errors import ProblemType

_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")


@dataclass(frozen=True, slots=True)
class IdempotencyScope:
    """Identify a key by caller and target resource under section 10.1."""

    caller: str
    resource: str
    key: str


class StoredRequestState(StrEnum):
    """States retained for a request in the change transaction."""

    IN_PROGRESS = "in-progress"
    COMPLETED = "completed"


@dataclass(frozen=True, slots=True)
class StoredRequest:
    """Represent the hash and state stored with a change under section 10.1."""

    request_hash: str
    state: StoredRequestState


class IdempotencyOutcome(StrEnum):
    """Outcomes of evaluating a scoped request under section 10.1."""

    PROCEED = "proceed"
    REPLAY = "replay"
    IN_PROGRESS = "in-progress"
    CONFLICT = "conflict"

    @property
    def problem_type(self) -> ProblemType | None:
        """Return the problem type prescribed for an idempotency refusal."""
        if self is IdempotencyOutcome.IN_PROGRESS:
            return ProblemType.REQUEST_IN_PROGRESS
        if self is IdempotencyOutcome.CONFLICT:
            return ProblemType.IDEMPOTENCY_CONFLICT
        return None


def is_valid_key(key: object) -> bool:
    """Validate the key format required by the Idempotency keys note."""
    return isinstance(key, str) and _KEY_PATTERN.fullmatch(key) is not None


def request_hash(method: str, route_template: str, body: object) -> str:
    """Hash a request's method, route and body under section 10.1."""
    return content_hash({"method": method, "route": route_template, "body": body})


def evaluate(
    stored: StoredRequest | None,
    request_hash: str,
) -> IdempotencyOutcome:
    """Choose replay, refusal or processing under section 10.1."""
    if stored is None:
        return IdempotencyOutcome.PROCEED
    if stored.request_hash != request_hash:
        return IdempotencyOutcome.CONFLICT
    if stored.state == StoredRequestState.COMPLETED:
        return IdempotencyOutcome.REPLAY
    return IdempotencyOutcome.IN_PROGRESS


def new_idempotency_key() -> str:
    """Generate a version 4 UUID key for non-binding actions under section 10.1."""
    return str(uuid.uuid4())
