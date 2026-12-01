"""Tests for the non-binding action state machine in section 5.5."""

import pytest
from critical_path.actions import FINAL_STATES, TRANSITIONS, State, transition_allowed
from critical_path.actions.retry import retry_delay_seconds


def test_transition_table_has_the_documented_states_and_transitions() -> None:
    """Keep persisted states and transitions aligned with section 5.5."""
    assert {state.value for state in State} == {
        "Requested",
        "Accepted",
        "Refused",
        "OutcomeUnknown",
        "CancellationPending",
        "Cancelled",
        "Expired",
        "Converted",
    }
    assert transition_allowed(None, State.REQUESTED)
    assert State.ACCEPTED in TRANSITIONS[State.REQUESTED]
    assert State.REQUESTED in TRANSITIONS[State.OUTCOME_UNKNOWN]
    assert State.CANCELLED in TRANSITIONS[State.CANCELLATION_PENDING]
    assert {
        State.REFUSED,
        State.CANCELLED,
        State.EXPIRED,
        State.CONVERTED,
    } == FINAL_STATES
    assert all(not TRANSITIONS[state] for state in FINAL_STATES)


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [(1, 1.0), (2, 2.0), (3, 4.0), (10, 300.0)],
)
def test_retry_delay_uses_capped_exponential_backoff(attempt: int, expected: float) -> None:
    """Retry delay doubles until the configured cap under section 5.7."""
    assert retry_delay_seconds(attempt, jitter=lambda low, high: (low + high) / 2) == expected


def test_retry_delay_rejects_invalid_attempt() -> None:
    """Retry attempts are positive one-based values under section 5.7."""
    with pytest.raises(ValueError):
        retry_delay_seconds(0)
