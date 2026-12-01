"""Extension interfaces for connectors and action adapters from section 11."""

from datetime import datetime
from typing import Protocol

from critical_path.connectors.types import (
    ActionOutcome,
    ActionParameters,
    ChangeBatch,
    CommittedChange,
    FeedPosition,
    MatchRule,
    Query,
    ReferenceCheck,
    SourceRecord,
)
from critical_path.security.scope import AccessScope


class ReadConnector(Protocol):
    """Read-only connector capabilities defined in section 11.6."""

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
        """Read typed parameters within the caller's scope."""
        ...

    def changes(self, since: FeedPosition) -> ChangeBatch:
        """Return source-versioned changes since a position."""
        ...

    def read_back(self, match: MatchRule) -> list[CommittedChange]:
        """Return all commits found by reference or object and time."""
        ...


class ReferenceValidator(Protocol):
    """Validate candidate references without access scope or record content, section 11.6."""

    def validate(self, object_ids: list[str], sender: str) -> list[ReferenceCheck]:
        """Return the existence, provenance and sender permission checks."""
        ...


class ActionAdapter(Protocol):
    """Qualified non-binding action interface defined in section 11.7."""

    def request(
        self, key: str, parameters: ActionParameters, expires_at: datetime
    ) -> ActionOutcome:
        """Request an action under a deduplicated key and fixed expiry."""
        ...

    def cancel(self, key: str) -> ActionOutcome:
        """Cancel an action by its key."""
        ...

    def status(self, key: str) -> ActionOutcome:
        """Query the counterparty's status by the same key."""
        ...
