from uuid import UUID

import pytest
from critical_path.core.errors import ProblemType
from critical_path.core.idempotency import (
    IdempotencyOutcome,
    IdempotencyScope,
    StoredRequest,
    StoredRequestState,
    evaluate,
    is_valid_key,
    new_idempotency_key,
    request_hash,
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
