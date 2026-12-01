"""Implement a qualified action adapter under section 11.7."""

from datetime import datetime

from critical_path.connectors import ActionOutcome, ActionParameters
from critical_path.connectors.interfaces import ActionAdapter


class TemplateActionAdapter(ActionAdapter):
    """Replace these operations with the qualified counterparty interface."""

    def request(
        self, key: str, parameters: ActionParameters, expires_at: datetime
    ) -> ActionOutcome:
        """Request one fixed-expiry action under section 5.5."""
        raise NotImplementedError

    def cancel(self, key: str) -> ActionOutcome:
        """Cancel an action by its original key under section 5.5."""
        raise NotImplementedError

    def status(self, key: str) -> ActionOutcome:
        """Query action status by its original key under section 5.5."""
        raise NotImplementedError
