"""Copy and implement the read connector contract in section 11.6."""

from critical_path.connectors import (
    ChangeBatch,
    CommittedChange,
    FeedPosition,
    MatchRule,
    Query,
    ReadConnector,
    SourceRecord,
)
from critical_path.security.scope import AccessScope


class Connector(ReadConnector):
    """Implement only the read capabilities supported by the source."""

    def read(self, query: Query, scope: AccessScope) -> list[SourceRecord]:
        """Return scoped source records and their versions (section 11.6)."""
        raise NotImplementedError

    def changes(self, since: FeedPosition) -> ChangeBatch:
        """Return changes after the supplied position (section 11.6)."""
        raise NotImplementedError

    def read_back(self, match: MatchRule) -> list[CommittedChange]:
        """Find all candidates by reference or object and time, never values (section 5.4)."""
        raise NotImplementedError
