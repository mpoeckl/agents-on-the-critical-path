"""Cloud receipt telemetry under sections 6.7 and 7.6."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from exchange_relay import apply


@pytest.mark.parametrize("status", ["applied", "rejected"])
def test_receipt_telemetry_follows_committed_application(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    connection = Mock()
    cursor = Mock()
    connection.cursor.return_value = cursor
    entry = SimpleNamespace(
        message={"correlationid": "cor-0123456789ABCDEFGHJKMNPQRS"},
        message_id="msg-0123456789ABCDEFGHJKMNPQRS",
    )
    logger = Mock()
    monkeypatch.setattr(apply.inbox, "claim", lambda *args, **kwargs: entry)
    monkeypatch.setattr(apply, "_apply", lambda *args, **kwargs: status)
    monkeypatch.setattr(apply._logs, "get_logger", lambda *args: logger)

    def emit(**kwargs: Any) -> None:
        connection.commit.assert_called_once()
        assert kwargs["body"] == "cp.event"
        assert kwargs["attributes"] == {
            "cp.event_type": "exchange.received",
            "cp.correlation_id": entry.message["correlationid"],
            "cp.message_id": entry.message_id,
        }

    logger.emit.side_effect = emit
    assert (
        apply.apply_next_entry(
            connection_factory=lambda: connection,
            writer=Mock(),
            catalogue=Mock(),
            clock=Mock(),
            holder="relay",
        )
        == status
    )
    assert logger.emit.call_count == (1 if status == "applied" else 0)
