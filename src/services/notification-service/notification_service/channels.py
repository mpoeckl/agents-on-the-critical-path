"""Content-free notification channels under sections 6.7, 7.8 and 11.1."""

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from opentelemetry import _logs
from opentelemetry._logs import SeverityNumber

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Notification:
    """Carry routing and a cloud-composed link, never decision content (section 7.8)."""

    message_id: str
    recipient: str
    decision_id: str
    deadline: datetime
    link: str


class NotificationChannel(Protocol):
    """Send a link only; failures raise ContentFreeError('channel-unavailable') (11.1)."""

    def send(self, notification: Notification) -> None:
        """Send without reading decision content, under sections 9.3 and 11.1."""
        ...


class LogChannel:
    """Log identifiers only, without recipient or URL values, under section 6.7."""

    def send(self, notification: Notification) -> None:
        """Record a fixed message and the request identifiers under section 6.7."""
        _logs.get_logger(__name__).emit(
            severity_number=SeverityNumber.INFO,
            body="cp.event",
            attributes={
                "cp.message_id": notification.message_id,
                "cp.decision_id": notification.decision_id,
            },
        )
        _LOGGER.info(
            "notification.requested",
            extra={"message_id": notification.message_id, "decision_id": notification.decision_id},
        )
