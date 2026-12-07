from uuid import UUID

import pytest
from critical_path.core.errors import ContentFreeError, ProblemType
from critical_path.core.idempotency import (
    IdempotencyOutcome,
    IdempotencyScope,
    StoredRequest,
    StoredRequestState,
    StoredResponse,
    caller_hash,
    claim,
    evaluate,
    is_valid_key,
    new_idempotency_key,
    release,
    request_hash,
    store_response,
)


def test_evaluate_returns_all_four_outcomes() -> None:
    request_digest = "sha256:" + "a" * 64

    assert evaluate(None, request_digest) is IdempotencyOutcome.PROCEED
    assert (
        evaluate(
            StoredRequest(request_digest, StoredRequestState.COMPLETED),
            request_digest,
        )
        is IdempotencyOutcome.REPLAY
    )
    in_progress = evaluate(
        StoredRequest(request_digest, StoredRequestState.IN_PROGRESS),
        request_digest,
    )
    assert in_progress is IdempotencyOutcome.IN_PROGRESS
    assert in_progress.problem_type is ProblemType.REQUEST_IN_PROGRESS
    conflict = evaluate(
        StoredRequest("sha256:" + "b" * 64, StoredRequestState.COMPLETED),
        request_digest,
    )
    assert conflict is IdempotencyOutcome.CONFLICT
    assert conflict.problem_type is ProblemType.IDEMPOTENCY_CONFLICT


@pytest.mark.parametrize("key", ["a1234567", "a" * 128, "1:abc_def"])
def test_valid_idempotency_keys(key: str) -> None:
    assert is_valid_key(key)


@pytest.mark.parametrize("key", ["", "short", "_1234567", "a" * 129, "invalid key"])
def test_invalid_idempotency_keys(key: str) -> None:
    assert not is_valid_key(key)


def test_idempotency_scope_and_generated_uuid_key() -> None:
    scope = IdempotencyScope("caller", "resource", "a1234567")
    key = new_idempotency_key()

    assert scope.key == "a1234567"
    assert UUID(key).version == 4
    assert is_valid_key(key)


def test_request_hash_ignores_body_mapping_order() -> None:
    assert request_hash("POST", "/cases/{caseId}", {"a": 1, "b": 2}) == request_hash(
        "POST",
        "/cases/{caseId}",
        {"b": 2, "a": 1},
    )


class _Cursor:
    def __init__(self, row: tuple[object, ...] | None = None) -> None:
        self.row = row
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    def execute(self, operation: str, *parameters: object) -> "_Cursor":
        self.calls.append((operation, parameters))
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        return self.row


def test_persistent_claim_creates_key_and_stores_response() -> None:
    scope = IdempotencyScope(caller_hash("person"), "/cases", "key-12345678")
    cursor = _Cursor()
    digest = request_hash("POST", "/cases", {"value": 1})

    assert claim(cursor, scope, digest) is None
    assert "SET LOCK_TIMEOUT 0" in cursor.calls[0][0]
    assert "WITH (UPDLOCK, ROWLOCK)" in cursor.calls[1][0]
    assert all("HOLDLOCK" not in statement for statement, _ in cursor.calls)
    assert "INSERT INTO ops.idempotency_key" in cursor.calls[2][0]
    assert cursor.calls[-1][0] == "SET LOCK_TIMEOUT -1"

    store_response(cursor, scope, StoredResponse(201, '"etag"', {"caseId": "case-id"}))
    assert "UPDATE ops.idempotency_key" in cursor.calls[-1][0]
    assert cursor.calls[-1][1][1:4] == (201, '"etag"', '{"caseId":"case-id"}')


def test_release_only_deletes_uncompleted_key() -> None:
    scope = IdempotencyScope(caller_hash("person"), "/decisions/one", "key-12345678")
    cursor = _Cursor()

    release(cursor, scope)

    statement, parameters = cursor.calls[-1]
    assert "DELETE FROM ops.idempotency_key" in statement
    assert "response_status IS NULL" in statement
    assert parameters == (scope.caller, scope.resource, scope.key)


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (("sha256:" + "a" * 64, 201, '"etag"', '{"caseId":"case-id"}'), "replay"),
        (("sha256:" + "a" * 64, None, None, None), "request-in-progress"),
        (("sha256:" + "b" * 64, 201, '"etag"', '{"caseId":"case-id"}'), "idempotency-conflict"),
    ],
)
def test_persistent_claim_handles_existing_key(row: tuple[object, ...], expected: str) -> None:
    scope = IdempotencyScope(caller_hash("service"), "/runs", "key-12345678")
    cursor = _Cursor(row)
    digest = "sha256:" + "a" * 64

    if expected == "replay":
        assert claim(cursor, scope, digest) == StoredResponse(201, '"etag"', {"caseId": "case-id"})
    else:
        with pytest.raises(ContentFreeError, match=expected):
            claim(cursor, scope, digest)
    assert cursor.calls[-1][0] == "SET LOCK_TIMEOUT -1"


@pytest.mark.parametrize(
    ("statement", "error"),
    [
        ("SELECT", "1222"),
        ("INSERT", "1222"),
        ("INSERT", "2601"),
        ("INSERT", "2627"),
        ("SELECT", "Timeout expired"),
    ],
)
def test_persistent_claim_maps_lock_and_duplicate_errors(statement: str, error: str) -> None:
    class FailingCursor(_Cursor):
        def execute(self, operation: str, *parameters: object) -> "_Cursor":
            result = super().execute(operation, *parameters)
            if operation.startswith(statement):
                raise RuntimeError(error)
            return result

    cursor = FailingCursor()
    scope = IdempotencyScope(caller_hash("service"), "/runs", "key-12345678")

    with pytest.raises(ContentFreeError, match="request-in-progress"):
        claim(cursor, scope, "sha256:" + "a" * 64)
    assert all("HOLDLOCK" not in sql for sql, _ in cursor.calls)
    assert cursor.calls[-1][0] == "SET LOCK_TIMEOUT -1"
