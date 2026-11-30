import pytest
from critical_path.core.outcomes import OutcomeCode, is_outcome_code


@pytest.mark.parametrize(
    "value",
    [
        "approved",
        "refused:manifest",
        "committed-with-deviation",
        *(code.value for code in OutcomeCode),
    ],
)
def test_valid_outcome_codes(value: str) -> None:
    assert is_outcome_code(value)


@pytest.mark.parametrize(
    "value",
    ["", "Approved", "bad--code", "bad:", ":manifest", "bad:two:parts", "bad code"],
)
def test_invalid_outcome_codes(value: str) -> None:
    assert not is_outcome_code(value)
