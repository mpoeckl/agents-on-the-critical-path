"""Optional Graph notification extension under sections 8.3, 11.1 and 15.7."""

from critical_path.core.errors import ContentFreeError
from notification_service.channels import Notification


class GraphChannel:
    """Fail closed until an adopter qualifies a link-only Graph adapter (11.1)."""

    def send(self, notification: Notification) -> None:
        """Refuse delivery until Graph permissions and transport are approved (8.3)."""
        raise ContentFreeError("channel-unavailable")
