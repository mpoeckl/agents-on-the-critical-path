import pytest
from critical_path.core.errors import (
    ContentFreeError,
    ProblemType,
    RecordedRefusal,
    problem_details,
)
from critical_path.core.ids import IdPrefix, new_id
from critical_path.core.outcomes import OutcomeCode


def test_content_free_error_contains_only_code_and_identifiers() -> None:
    identifier = new_id(IdPrefix.CASE)
    error = ContentFreeError(OutcomeCode.NOT_FOUND, {"caseId": identifier})

    assert str(error) == f"not-found {{'caseId': '{identifier}'}}"
    assert "secret content" not in repr(error)


def test_content_free_error_refuses_non_generated_identifier() -> None:
    with pytest.raises(ValueError, match="Invalid identifier"):
        ContentFreeError(OutcomeCode.NOT_FOUND, {"caseId": "untrusted"})


def test_recorded_refusal_is_a_content_free_error() -> None:
    refusal = RecordedRefusal("self-approval")

    assert isinstance(refusal, ContentFreeError)
    assert refusal.code == "self-approval"
    assert str(refusal) == "self-approval {}"


@pytest.mark.parametrize(
    ("problem_type", "status"),
    [
        (ProblemType.AUTHENTICATION_FAILED, 401),
        (ProblemType.FORBIDDEN, 403),
        (ProblemType.NOT_FOUND, 404),
        (ProblemType.METHOD_NOT_ALLOWED, 405),
        (ProblemType.LEGAL_HOLD, 409),
        (ProblemType.INTERNAL_ERROR, 500),
        (ProblemType.NOT_READY, 503),
        (ProblemType.SUPERSEDED, 409),
        (ProblemType.EXPIRED, 409),
        (ProblemType.HASH_MISMATCH, 409),
        (ProblemType.STATE_CONFLICT, 412),
        (ProblemType.PRECONDITION_REQUIRED, 428),
        (ProblemType.IDEMPOTENCY_CONFLICT, 422),
        (ProblemType.REQUEST_IN_PROGRESS, 409),
        (ProblemType.CURSOR_EXPIRED, 410),
        (ProblemType.NOT_ELIGIBLE, 403),
        (ProblemType.SELF_APPROVAL, 403),
        (ProblemType.EVIDENCE_NOT_VISIBLE, 403),
        (ProblemType.RULES_FAILED, 422),
        (ProblemType.VALIDATION, 400),
    ],
)
def test_problem_details_are_fixed_and_content_free(
    problem_type: ProblemType,
    status: int,
) -> None:
    details = problem_details(problem_type)

    assert details["type"] == f"urn:problem:{problem_type.value}"
    assert isinstance(details["title"], str) and details["title"]
    assert details["status"] == status
    assert problem_type.status_code == status
    assert "detail" not in details
    assert problem_details(problem_type, base_uri="https://example.test/problems/")["type"] == (
        f"https://example.test/problems/{problem_type.value}"
    )
