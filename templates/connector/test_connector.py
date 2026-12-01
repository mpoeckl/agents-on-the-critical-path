"""Reusable connector contract checks for sections 5.4 and 11.6.

An adopter supplies the ``connector`` and ``commit`` fixtures described in README.md.
"""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from critical_path.connectors import (
    CommittedChange,
    FeedPosition,
    MatchRule,
    Query,
    ReadConnector,
)
from critical_path.security.scope import AccessScope


@dataclass(frozen=True)
class ConnectorContract:
    """Provide independently seeded evidence and real source operations."""

    query: Query
    scope: AccessScope
    visible_source_id: str
    hidden_source_id: str
    since: FeedPosition
    handoff_match: MatchRule
    window_match: MatchRule
    expected: CommittedChange
    intervening: CommittedChange
    expected_version: str
    write_attempts: tuple[Callable[[], None], ...]
    refusal_exceptions: tuple[type[Exception], ...]


class ConnectorContractTests:
    """Exercise an implementation against the required connector checks."""

    def test_scoped_read_and_source_version(
        self, connector: ReadConnector, commit: ConnectorContract
    ) -> None:
        """Apply the access scope and return source versions (section 11.6)."""
        case = commit
        records = connector.read(case.query, case.scope)
        assert any(r.source_id == case.visible_source_id and r.source_version for r in records)
        assert all(r.source_id != case.hidden_source_id for r in records)

    def test_change_feed(self, connector: ReadConnector, commit: ConnectorContract) -> None:
        """Expose the changed source and its version (section 11.6)."""
        case = commit
        batch = connector.changes(case.since)
        assert batch.position != case.since
        assert any(
            r.object_id == case.visible_source_id and str(r.version_after) == case.expected_version
            for r in batch.changes
        )

    def test_reference_matching_and_evidence(
        self, connector: ReadConnector, commit: ConnectorContract
    ) -> None:
        """Find the commit without comparing values and retain its evidence (section 5.4)."""
        case = commit
        candidates = connector.read_back(case.handoff_match)
        assert case.expected in candidates
        assert case.intervening not in candidates
        assert case.expected.committed_at
        assert case.expected.author
        assert case.expected.changed_fields
        assert case.expected.versions_before
        assert case.expected.versions_after

    def test_window_matching_includes_intervening_change(
        self, connector: ReadConnector, commit: ConnectorContract
    ) -> None:
        """Return every candidate for the object and time window (section 5.4)."""
        case = commit
        candidates = connector.read_back(case.window_match)
        assert case.expected in candidates
        assert case.intervening in candidates

    def test_known_write_interfaces_refuse_credentials(self, commit: ConnectorContract) -> None:
        """Refuse each known write and commit interface (section 11.6)."""
        case = commit
        assert case.write_attempts
        assert case.refusal_exceptions
        for attempt in case.write_attempts:
            with pytest.raises(case.refusal_exceptions):
                attempt()
