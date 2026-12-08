"""Idempotency primitives for section 10.1 and the Idempotency keys note."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import uuid
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.errors import ContentFreeError, ProblemType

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


@dataclass(frozen=True, slots=True)
class StoredResponse:
    """The replayable response stored with an accepted change under section 10.1."""

    status: int
    etag: str | None
    body: object


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> _Cursor: ...

    def fetchone(self) -> tuple[object, ...] | None: ...

    def close(self) -> None: ...


class _Connection(Protocol):
    def cursor(self) -> _Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


def caller_hash(caller: str) -> str:
    """Pseudonymise a person or service caller under section 10.1."""
    if not isinstance(caller, str) or not caller:
        raise ContentFreeError("validation")
    return hashlib.sha256(caller.encode("utf-8")).hexdigest()


def claim(
    cursor: _Cursor,
    scope: IdempotencyScope,
    digest: str,
) -> StoredResponse | None:
    """Claim a key without waiting, or return its completed response under section 10.1."""
    if (
        not is_valid_key(scope.key)
        or re.fullmatch(r"[a-f0-9]{64}", scope.caller) is None
        or not scope.resource
        or re.fullmatch(r"sha256:[a-f0-9]{64}", digest) is None
    ):
        raise ContentFreeError("validation")
    try:
        cursor.execute("SET LOCK_TIMEOUT 0")
        row = cursor.execute(
            "SELECT request_hash, response_status, response_etag, response_body "
            "FROM ops.idempotency_key WITH (UPDLOCK, ROWLOCK) "
            "WHERE caller_hash = ? AND resource = ? AND idempotency_key = ?",
            scope.caller,
            scope.resource,
            scope.key,
        ).fetchone()
        if row is not None:
            if str(row[0]) != digest:
                raise ContentFreeError("idempotency-conflict")
            if row[1] is None or row[3] is None:
                raise ContentFreeError("request-in-progress")
            if not isinstance(row[1], int):
                raise ContentFreeError("refused:database-error")
            return StoredResponse(
                row[1],
                str(row[2]) if row[2] is not None else None,
                json.loads(str(row[3])),
            )
        cursor.execute(
            "INSERT INTO ops.idempotency_key "
            "(caller_hash, resource, idempotency_key, request_hash, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            scope.caller,
            scope.resource,
            scope.key,
            digest,
            datetime.now(UTC),
        )
        return None
    except ContentFreeError:
        raise
    except Exception as error:
        native_error = getattr(error, "native_error", None)
        message = str(error).lower()
        if native_error == 1222 or "1222" in message or "timeout expired" in message:
            raise ContentFreeError("request-in-progress") from None
        if native_error in {2601, 2627} or any(code in message for code in ("2601", "2627")):
            raise ContentFreeError("request-in-progress") from None
        raise
    finally:
        with contextlib.suppress(Exception):
            cursor.execute("SET LOCK_TIMEOUT -1")


def store_response(
    cursor: _Cursor,
    scope: IdempotencyScope,
    response: StoredResponse,
    *,
    case_id: str | None = None,
) -> None:
    """Complete an accepted key in its state-change transaction, section 10.1."""
    if not 200 <= response.status < 300 or (case_id is not None and not isinstance(case_id, str)):
        raise ContentFreeError("validation")
    cursor.execute(
        "UPDATE ops.idempotency_key SET case_id = ?, response_status = ?, response_etag = ?, "
        "response_body = ? WHERE caller_hash = ? AND resource = ? AND idempotency_key = ?",
        case_id,
        response.status,
        response.etag,
        canonical_json(response.body).decode("utf-8"),
        scope.caller,
        scope.resource,
        scope.key,
    )


def release(cursor: _Cursor, scope: IdempotencyScope) -> None:
    """Release a refused request key so the request may be retried under section 10.1."""
    cursor.execute(
        "DELETE FROM ops.idempotency_key WHERE caller_hash = ? AND resource = ? "
        "AND idempotency_key = ? AND response_status IS NULL",
        scope.caller,
        scope.resource,
        scope.key,
    )


def purge(connection: _Connection, *, now: datetime | None = None) -> int:
    """Purge unlinked or closed-case keys after 24 hours under section 15.4."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ContentFreeError("validation")
    cutoff = current.astimezone(UTC) - timedelta(hours=24)
    try:
        with closing(connection.cursor()) as cursor:
            result = cursor.execute(
                "DELETE FROM ops.idempotency_key WHERE "
                "(case_id IS NULL AND created_at < ?) OR "
                "(case_id IS NOT NULL AND EXISTS (SELECT 1 FROM ops.[case] c "
                "WHERE c.case_id = ops.idempotency_key.case_id AND c.state = N'Closed' "
                "AND c.updated_at < ?))",
                cutoff,
                cutoff,
            )
        count = getattr(result, "rowcount", 0)
        connection.commit()
        return int(count) if isinstance(count, int) and count >= 0 else 0
    except Exception:
        connection.rollback()
        raise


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
