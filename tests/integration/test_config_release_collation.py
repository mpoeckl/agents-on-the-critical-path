"""Verify case-sensitive configuration release identity under sections 5.2 and 13.4."""

from collections.abc import Callable
from datetime import UTC, datetime
from uuid import uuid4

import mssql_python
import pytest
from critical_path.actions import DecisionActionCancellations
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions.releases import Release, record_releases

pytestmark = pytest.mark.integration


def test_release_identity_is_case_sensitive(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Keep identifier and semantic version casing distinct under sections 5.2 and 13.4."""
    identifier = f"rules-{uuid4().hex}"
    pairs = [
        (identifier, "1.0.0-alpha"),
        (identifier.upper(), "1.0.0-alpha"),
        (identifier, "1.0.0-Alpha"),
        (identifier, "1.0.0+build"),
        (identifier, "1.0.0+Build"),
    ]
    items = [
        Release("rule-set", name, version, "new-proposals", f"sha256:{index:064x}")
        for index, (name, version) in enumerate(pairs, start=1)
    ]
    clock = ManualClock(datetime.now(UTC))
    writer = AuditWriter(clock)
    service = unit_sql_connections["decision-service"]()
    cancellations = DecisionActionCancellations(writer)
    assert record_releases(service, writer, clock, items, cancellations=cancellations) == len(items)
    assert record_releases(service, writer, clock, items, cancellations=cancellations) == 0

    admin = sql_connections()
    for item in items:
        rows = (
            admin.cursor()
            .execute(
                "SELECT identifier, version, content_hash FROM ops.config_release "
                "WHERE kind = ? AND identifier = ? AND version = ?",
                item.kind,
                item.identifier,
                item.version,
            )
            .fetchall()
        )
        assert [tuple(row) for row in rows] == [(item.identifier, item.version, item.content_hash)]
    admin.rollback()

    changed = Release(
        items[0].kind,
        items[0].identifier,
        items[0].version,
        items[0].applies_to,
        f"sha256:{99:064x}",
    )
    with pytest.raises(ContentFreeError) as error:
        record_releases(service, writer, clock, [changed], cancellations=cancellations)
    assert error.value.code == "refused:release-changed"
