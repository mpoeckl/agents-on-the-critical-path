"""Check untrusted validation answers under section 4.11."""

from typing import Any

import pytest
from critical_path.agents.intake import _validation_result
from critical_path.core.errors import ContentFreeError


@pytest.mark.parametrize(
    "answer",
    [
        None,
        {},
        {"valid": False, "outcome": "unknown"},
        {"valid": True, "objects": []},
        {
            "valid": True,
            "objects": [{"objectId": "wrong", "version": "1", "organisationalUnit": "u"}],
        },
        {"valid": True, "objects": [{"objectId": "a", "version": "", "organisationalUnit": "u"}]},
        {"valid": True, "objects": [{"objectId": "a", "version": "1", "organisationalUnit": ""}]},
        {"valid": 1, "objects": [{"objectId": "a", "version": "1", "organisationalUnit": "u"}]},
    ],
)
def test_invalid_gateway_answers_are_unavailable(answer: Any) -> None:
    with pytest.raises(ContentFreeError) as error:
        _validation_result(answer, ["a"])
    assert error.value.code == "validation-unavailable"


def test_gateway_answer_requires_one_organisational_unit() -> None:
    answer = {
        "valid": True,
        "objects": [
            {"objectId": "a", "version": "1", "organisationalUnit": "u"},
            {"objectId": "b", "version": "1", "organisationalUnit": "v"},
        ],
    }
    with pytest.raises(ContentFreeError) as error:
        _validation_result(answer, ["a", "b"])
    assert error.value.code == "validation-unavailable"
