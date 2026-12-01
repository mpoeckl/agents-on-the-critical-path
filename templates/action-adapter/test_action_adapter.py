"""Reusable qualification checks for a non-binding action adapter."""

import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from critical_path.connectors import ActionAdapter, ActionParameters, ActionState


@pytest.fixture
def key() -> str:
    """Give each test an independent idempotency key."""
    return str(uuid4())


@pytest.fixture
def parameters() -> ActionParameters:
    """Provide harmless structured action parameters."""
    return ActionParameters(values={"quantity": 1})


class TestActionAdapterContract:
    """Reusable actions tests for section 11.7."""

    def test_status_query_after_lost_request_response(
        self, adapter: ActionAdapter, key: str, parameters: ActionParameters
    ) -> None:
        """Status by the original key resolves a request whose response was lost."""
        expiry = datetime.now(UTC) + timedelta(seconds=5)
        with suppress(Exception):
            adapter.request(key, parameters, expiry)
        assert adapter.status(key).state is ActionState.ACCEPTED

    def test_deduplication_by_key(
        self, adapter: ActionAdapter, key: str, parameters: ActionParameters
    ) -> None:
        """Equal requests deduplicate while changed parameters are refused."""
        expiry = datetime.now(UTC) + timedelta(seconds=5)
        first = adapter.request(key, parameters, expiry)
        repeated = adapter.request(key, parameters, expiry + timedelta(seconds=5))
        changed = adapter.request(key, ActionParameters(values={"quantity": 2}), expiry)
        assert first.state is ActionState.ACCEPTED
        assert repeated.state is ActionState.ACCEPTED
        assert changed.state is ActionState.REFUSED

    def test_fixed_expiry_time(
        self, adapter: ActionAdapter, key: str, parameters: ActionParameters
    ) -> None:
        """A repeated request cannot extend the original expiry time."""
        expiry = datetime.now(UTC) + timedelta(milliseconds=200)
        assert adapter.request(key, parameters, expiry).state is ActionState.ACCEPTED
        adapter.request(key, parameters, expiry + timedelta(seconds=10))
        time.sleep(0.25)
        assert adapter.status(key).state is ActionState.EXPIRED

    def test_cancellation_after_lost_response(
        self, adapter: ActionAdapter, key: str, parameters: ActionParameters
    ) -> None:
        """Status by the same key resolves a cancellation whose response was lost."""
        expiry = datetime.now(UTC) + timedelta(seconds=5)
        adapter.request(key, parameters, expiry)
        with suppress(Exception):
            adapter.cancel(key)
        assert adapter.status(key).state is ActionState.CANCELLED

    def test_expiry(self, adapter: ActionAdapter, key: str, parameters: ActionParameters) -> None:
        """An action request received after expiry is refused."""
        expiry = datetime.now(UTC) - timedelta(seconds=1)
        assert adapter.request(key, parameters, expiry).state is ActionState.REFUSED
