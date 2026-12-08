"""Change-feed indexing under sections 4.6 and 11.6."""

from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import datetime
from typing import Any, Protocol

from critical_path.connectors import FeedPosition
from critical_path.connectors.interfaces import ReadConnector
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.models import EmbeddingModel, ModelRole

from tool_gateway.retrieval import index_documents

_FEED = "connector-host:sample"
_LOCK = "guidance-index-pass"


class SourceRegistration(Protocol):
    """Report source versions to decision-service under section 10.7."""

    def report_source_changes(self, sources: dict[str, str | None]) -> int: ...


def index_pass(
    connection_factory: Callable[[], Any],
    connector: ReadConnector,
    embeddings: EmbeddingModel,
    role: ModelRole,
    registration: SourceRegistration,
    *,
    now: datetime,
) -> int:
    """Apply one entire batch before advancing its position under sections 4.6 and 11.6."""
    timestamp = utc_timestamp(now)
    connection = connection_factory()
    cursor_stack = ExitStack()
    locked = False
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        row = cursor.execute(
            "DECLARE @result int; EXEC @result = sys.sp_getapplock @Resource = ?, "
            "@LockMode = 'Exclusive', @LockOwner = 'Session', @LockTimeout = 60000; "
            "SELECT @result",
            _LOCK,
        ).fetchone()
        if row is None or row[0] < 0:
            raise ContentFreeError("source-unavailable")
        locked = True
        connection.commit()
        row = cursor.execute(
            "SELECT position FROM retrieval.feed_position WHERE feed = ?", _FEED
        ).fetchone()
        position = FeedPosition(value=str(row[0]) if row is not None else "0")
        connection.commit()

        batch = connector.changes(position)
        reports: dict[str, str | None] = {}
        applied = 0
        for change in batch.changes:
            if change.source_system != "sample-guidance":
                continue
            result = index_documents(
                connection_factory,
                connector,
                embeddings,
                [(change.object_id, change.organisational_unit, change.label.restrictions)],
                role=role,
            )
            reports[change.object_id] = result.get(change.object_id)
            applied += 1
        if reports:
            registration.report_source_changes(reports)

        cursor.execute(
            "UPDATE retrieval.feed_position SET position = ?, updated_at = ? WHERE feed = ?",
            batch.position.value,
            timestamp,
            _FEED,
        )
        if cursor.rowcount == 0:
            cursor.execute(
                "INSERT INTO retrieval.feed_position (feed, position, updated_at) VALUES (?, ?, ?)",
                _FEED,
                batch.position.value,
                timestamp,
            )
        connection.commit()
        return applied
    except Exception:
        connection.rollback()
        raise
    finally:
        try:
            if locked:
                cursor_stack.enter_context(closing(connection.cursor())).execute(
                    "EXEC sys.sp_releaseapplock @Resource = ?, @LockOwner = 'Session'", _LOCK
                )
        finally:
            cursor_stack.close()
            connection.close()
