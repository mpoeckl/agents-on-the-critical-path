"""Proposal submission under section 5.2."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from decision_service import routes


def test_submission_route_delegates_without_configuration_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Mock()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                connection_factory=lambda: connection,
                decision_types={},
                contracts_dir="contracts",
            )
        )
    )
    submit = Mock(return_value={"version": 1})
    monkeypatch.setattr(routes.proposals, "submit", submit)
    assert routes.submit_proposal("run", request, {}, identity=Mock()) == {"version": 1}
    connection.cursor.assert_not_called()
    submit.assert_called_once()
    connection.close.assert_called_once()
