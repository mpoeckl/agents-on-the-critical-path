"""Reusable notification channel qualification checks under section 11.1."""

from datetime import UTC, datetime, timedelta
from typing import Protocol

from notification_service.channels import Notification, NotificationChannel

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class ChannelHarness(Protocol):
    """Capture real adapter effects and drive the delivery worker (11.1)."""

    adapter: NotificationChannel
    payloads: list[dict[str, str]]
    attempts: list[Notification]
    log_only: bool
    fail_next: bool

    def deliver(self, notification: Notification, *, now: datetime) -> str | None:
        """Run deliver_next with controlled storage and time under section 15.7."""
        ...


def notification(*, deadline: datetime = NOW + timedelta(minutes=5)) -> Notification:
    """Create synthetic routing and a cloud-composed link under section 8.3."""
    return Notification(
        message_id="00000000-0000-4000-8000-000000000001",
        recipient="synthetic-recipient",
        decision_id="00000000-0000-4000-8000-000000000002",
        deadline=deadline,
        link="https://notifications.example.test/decisions/00000000-0000-4000-8000-000000000002",
    )


class TestNotificationChannelContract:
    """Qualify observable payloads, expiry and retry through the worker (11.1)."""

    def test_link_only_with_fixed_text(self, channel: ChannelHarness) -> None:
        """The real channel emits fixed text and a link, never decision content (8.3)."""
        request = notification()
        channel.adapter.send(request)
        assert channel.attempts == [request]
        if channel.log_only:
            assert channel.payloads == [
                {
                    "text": "notification.requested",
                    "message_id": request.message_id,
                    "decision_id": request.decision_id,
                }
            ]
        else:
            assert channel.payloads == [{"text": "notification.requested", "link": request.link}]

    def test_expired_request_is_not_sent(self, channel: ChannelHarness) -> None:
        """The worker refuses a request at its deadline without calling send (11.1)."""
        assert channel.deliver(notification(deadline=NOW), now=NOW) == "expired"
        assert channel.attempts == []
        assert channel.payloads == []

    def test_channel_failure_is_retried(self, channel: ChannelHarness) -> None:
        """A failed send waits, then retries the same request under section 15.7."""
        request = notification()
        channel.fail_next = True
        assert channel.deliver(request, now=NOW) == "waiting"
        assert channel.attempts == [request]
        assert channel.payloads == []
        assert channel.deliver(request, now=NOW + timedelta(seconds=59)) is None
        assert channel.attempts == [request]
        assert channel.deliver(request, now=NOW + timedelta(seconds=60)) == "delivered"
        assert channel.attempts == [request, request]
        assert len(channel.payloads) == 1

    def test_retry_does_not_extend_expiry(self, channel: ChannelHarness) -> None:
        """A failed channel cannot send a retry once the fixed deadline passes (11.1)."""
        request = notification(deadline=NOW + timedelta(seconds=30))
        channel.fail_next = True
        assert channel.deliver(request, now=NOW) == "waiting"
        assert channel.deliver(request, now=NOW + timedelta(seconds=60)) == "expired"
        assert channel.attempts == [request]
        assert channel.payloads == []
