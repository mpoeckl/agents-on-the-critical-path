from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)


def _receive(
    connection_factory: Callable[[], mssql_python.Connection],
    *,
    source: str,
    message_id: str,
    now: datetime,
    session_id: str | None = None,
    data_class: str = "DC1",
    restrictions: tuple[str, ...] = (),
    message: dict[str, object] | None = None,
    message_type: str = "example.received",
) -> str:
    connection = connection_factory()
    try:
        result = inbox.receive(
            connection.cursor(),  # type: ignore[arg-type]
            source=source,
            message_id=message_id,
            message_hash=content_hash(message or {"value": message_id}),
            message_type=message_type,
            data_class=data_class,
            restrictions=restrictions,
            session_id=session_id,
            message=message or {"value": message_id},
            now=now,
        )
        connection.commit()
        return result
    except Exception:
        connection.rollback()
        raise


def _claim(
    connection_factory: Callable[[], mssql_python.Connection],
    *,
    holder: str,
    source: str,
    now: datetime,
    lease_seconds: int = 60,
    message_types: list[str] | None = None,
) -> inbox.InboxEntry | None:
    connection = connection_factory()
    return inbox.claim(
        connection,  # type: ignore[arg-type]
        holder=holder,
        now=now,
        lease_seconds=lease_seconds,
        source=source,
        message_types=message_types,
    )


def _complete(
    connection_factory: Callable[[], mssql_python.Connection],
    entry: inbox.InboxEntry,
    *,
    status: str = "applied",
    now: datetime = NOW,
) -> None:
    connection = connection_factory()
    try:
        inbox.complete(connection.cursor(), entry, status=status, now=now)  # type: ignore[arg-type]
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def test_filtered_claim_preserves_order_across_types(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    session = f"session-{uuid4().hex}"
    earlier_id, later_id, other_id = (new_id(IdPrefix.MESSAGE) for _ in range(3))
    for identifier, offset, message_type, session_id in (
        (earlier_id, 0, "earlier", session),
        (later_id, 1, "selected", session),
        (other_id, 2, "selected", session + "-other"),
    ):
        _receive(
            unit_sql_connections["boundary-gateway"],
            source=source,
            message_id=identifier,
            now=NOW + timedelta(seconds=offset),
            session_id=session_id,
            message_type=message_type,
        )
    workflow = unit_sql_connections["workflow-host"]
    later = NOW + timedelta(seconds=3)
    assert _claim(workflow, holder="processor", source=source, now=later, message_types=[]) is None
    assert (
        _claim(
            workflow,
            holder="processor",
            source=source,
            now=later,
            message_types=["selected' OR 1=1 --"],
        )
        is None
    )
    other = _claim(
        workflow, holder="processor", source=source, now=later, message_types=["selected"]
    )
    assert other is not None and other.message_id == other_id
    _complete(workflow, other, now=later)
    assert (
        _claim(workflow, holder="processor", source=source, now=later, message_types=["selected"])
        is None
    )
    earlier = _claim(
        workflow, holder="processor", source=source, now=later, message_types=["earlier"]
    )
    assert earlier is not None and earlier.message_id == earlier_id
    _complete(workflow, earlier, now=later)
    selected = _claim(
        workflow, holder="processor", source=source, now=later, message_types=["selected"]
    )
    assert selected is not None and selected.message_id == later_id
    _complete(workflow, selected, now=later)


@pytest.mark.parametrize(
    ("stored", "different"),
    [
        ("example.received", "EXAMPLE.RECEIVED"),
        ("example.received", "example.received "),
        ("example.received ", "example.received"),
        ("example.café", "example.cafe"),
    ],
)
def test_filtered_claim_requires_exact_message_type(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    stored: str,
    different: str,
) -> None:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=message_id,
        message_type=stored,
        now=NOW,
    )
    workflow = unit_sql_connections["workflow-host"]
    assert (
        _claim(workflow, holder="processor", source=source, now=NOW, message_types=[different])
        is None
    )
    entry = _claim(
        workflow, holder="processor", source=source, now=NOW, message_types=[different, stored]
    )
    assert entry is not None and entry.message_id == message_id
    _complete(workflow, entry)


def test_boundary_receipt_preserves_label_and_refuses_changed_message(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    message = {"value": message_id}
    assert (
        _receive(
            unit_sql_connections["boundary-gateway"],
            source=source,
            message_id=message_id,
            now=NOW,
            data_class="DC2",
            restrictions=("partner:sample",),
            message=message,
        )
        == "received"
    )

    gateway = unit_sql_connections["boundary-gateway"]()
    try:
        assert (
            inbox.receive(
                gateway.cursor(),  # type: ignore[arg-type]
                source=source,
                message_id=message_id,
                message_hash=content_hash(message),
                message_type="example.received",
                data_class="DC4",
                restrictions=(),
                session_id=None,
                message=message,
                now=NOW,
            )
            == "duplicate"
        )
        with pytest.raises(ContentFreeError, match="refused:message-conflict"):
            inbox.receive(
                gateway.cursor(),  # type: ignore[arg-type]
                source=source,
                message_id=message_id,
                message_hash=content_hash({"value": "changed"}),
                message_type="example.received",
                data_class="DC2",
                restrictions=("partner:sample",),
                session_id=None,
                message={"value": "changed"},
                now=NOW,
            )
        gateway.rollback()
    finally:
        gateway.close()

    entry = _claim(
        unit_sql_connections["workflow-host"], holder="processor", source=source, now=NOW
    )
    assert entry is not None
    assert entry.data_class == "DC2"
    assert entry.restrictions == ("partner:sample",)
    assert entry.message == message
    _complete(unit_sql_connections["workflow-host"], entry)


def test_session_order_is_preserved_while_another_session_runs(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    first_id, second_id, other_id = (new_id(IdPrefix.MESSAGE) for _ in range(3))
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=first_id,
        now=NOW,
        session_id="session-a",
    )
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=second_id,
        now=NOW + timedelta(seconds=1),
        session_id="session-a",
    )
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=other_id,
        now=NOW + timedelta(seconds=2),
        session_id="session-b",
    )

    first = _claim(
        unit_sql_connections["workflow-host"], holder="processor-a", source=source, now=NOW
    )
    other = _claim(
        unit_sql_connections["workflow-host"],
        holder="processor-b",
        source=source,
        now=NOW + timedelta(seconds=2),
    )
    assert first is not None and first.message_id == first_id
    assert other is not None and other.message_id == other_id
    _complete(unit_sql_connections["workflow-host"], first, now=NOW + timedelta(seconds=2))
    _complete(unit_sql_connections["workflow-host"], other, now=NOW + timedelta(seconds=2))

    second = _claim(
        unit_sql_connections["workflow-host"],
        holder="processor-a",
        source=source,
        now=NOW + timedelta(seconds=3),
    )
    assert second is not None and second.message_id == second_id
    _complete(unit_sql_connections["workflow-host"], second, now=NOW + timedelta(seconds=3))


def test_effect_and_completion_fence_roll_back_the_losing_processor(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=message_id,
        now=NOW,
        session_id="session-fenced",
    )
    entry = _claim(
        unit_sql_connections["workflow-host"], holder="processor-1", source=source, now=NOW
    )
    assert entry is not None
    first_effect = f"effect:first:{uuid4().hex}"
    second_effect = f"effect:second:{uuid4().hex}"
    first = unit_sql_connections["workflow-host"]()
    try:
        first.cursor().execute(
            "INSERT INTO ops.inbox_lease (session_key, holder, expires_at) VALUES (?, ?, ?)",
            first_effect,
            "processor-1",
            NOW + timedelta(hours=1),
        )
        inbox.complete(first.cursor(), entry, status="applied", now=NOW)
        first.commit()
    except Exception:
        first.rollback()
        raise

    second = unit_sql_connections["workflow-host"]()
    try:
        second.cursor().execute(
            "INSERT INTO ops.inbox_lease (session_key, holder, expires_at) VALUES (?, ?, ?)",
            second_effect,
            "processor-2",
            NOW + timedelta(hours=1),
        )
        with pytest.raises(ContentFreeError, match="state-conflict"):
            inbox.complete(second.cursor(), entry, status="applied", now=NOW)
        second.rollback()
    finally:
        second.close()

    verify = unit_sql_connections["workflow-host"]()
    try:
        counts = (
            verify.cursor()
            .execute(
                "SELECT COUNT(*) FROM ops.inbox_lease WHERE session_key IN (?, ?)",
                first_effect,
                second_effect,
            )
            .fetchone()
        )
        assert counts is not None and counts[0] == 1
    finally:
        verify.close()


def test_expired_lease_allows_a_different_holder_to_continue(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=message_id,
        now=NOW,
        session_id="session-expired",
    )
    assert (
        _claim(
            unit_sql_connections["workflow-host"],
            holder="first",
            source=source,
            now=NOW,
            lease_seconds=1,
        )
        is not None
    )
    later = NOW + timedelta(seconds=2)
    entry = _claim(
        unit_sql_connections["workflow-host"],
        holder="second",
        source=source,
        now=later,
    )
    assert entry is not None and entry.message_id == message_id
    _complete(unit_sql_connections["workflow-host"], entry, now=later)


def test_fifth_failure_dead_letters_once_and_does_not_block_another_session(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    dead_message_id = new_id(IdPrefix.MESSAGE)
    other_message_id = new_id(IdPrefix.MESSAGE)
    message = {"correlationid": new_id(IdPrefix.CORRELATION), "value": "poison"}
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=dead_message_id,
        now=NOW - timedelta(seconds=1),
        session_id="session-poison",
        message=message,
    )
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=other_message_id,
        now=NOW,
        session_id="session-other",
    )
    workflow = unit_sql_connections["workflow-host"]()
    clock = ManualClock(NOW)
    writer = AuditWriter(clock)
    first = inbox.claim(
        workflow,
        holder="processor",
        now=NOW,
        source=source,  # type: ignore[arg-type]
    )
    assert first is not None and first.message_id == dead_message_id
    assert (
        inbox.fail(
            workflow,
            first,
            writer=writer,
            unit="workflow-host",
            now=NOW,
        )
        == "received"
    )

    other = _claim(
        unit_sql_connections["workflow-host"],
        holder="other-processor",
        source=source,
        now=NOW + timedelta(milliseconds=100),
    )
    assert other is not None and other.message_id == other_message_id
    _complete(
        unit_sql_connections["workflow-host"],
        other,
        now=NOW + timedelta(milliseconds=100),
    )

    for attempt in range(2, 6):
        now = NOW + timedelta(days=attempt)
        clock.set(now)
        entry = _claim(
            unit_sql_connections["workflow-host"],
            holder="processor",
            source=source,
            now=now,
        )
        assert entry is not None and entry.message_id == dead_message_id
        outcome = inbox.fail(workflow, entry, writer=writer, unit="workflow-host", now=now)
    assert outcome == "dead-lettered"

    audit = unit_sql_connections["decision-service"]()
    try:
        count = (
            audit.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record "
                "WHERE event_type = N'exchange.dead-lettered' AND message_id = ?",
                dead_message_id,
            )
            .fetchone()
        )
        assert count is not None and count[0] == 1
    finally:
        audit.close()


def test_workflow_host_cannot_change_message_hash_label_or_delete_entry(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    source = f"urn:test:{uuid4().hex}"
    message_id = new_id(IdPrefix.MESSAGE)
    _receive(
        unit_sql_connections["boundary-gateway"],
        source=source,
        message_id=message_id,
        now=NOW,
        data_class="DC2",
        restrictions=("partner:sample",),
    )
    workflow = unit_sql_connections["workflow-host"]()
    try:
        for operation, parameters in (
            (
                "UPDATE ops.inbox_entry SET message = N'{}' WHERE source = ? AND message_id = ?",
                (source, message_id),
            ),
            (
                "UPDATE ops.inbox_entry SET message_hash = ? WHERE source = ? AND message_id = ?",
                ("sha256:" + "b" * 64, source, message_id),
            ),
            (
                "UPDATE ops.inbox_entry SET data_class = N'DC3' "
                "WHERE source = ? AND message_id = ?",
                (source, message_id),
            ),
            (
                "UPDATE ops.inbox_entry SET restrictions = N'[]' "
                "WHERE source = ? AND message_id = ?",
                (source, message_id),
            ),
            (
                "DELETE FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                (source, message_id),
            ),
        ):
            with pytest.raises(mssql_python.Error):
                workflow.cursor().execute(operation, *parameters)
            workflow.rollback()
    finally:
        workflow.close()

    gateway = unit_sql_connections["boundary-gateway"]()
    try:
        row = (
            gateway.cursor()
            .execute(
                "SELECT message_hash, data_class, restrictions, message "
                "FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                source,
                message_id,
            )
            .fetchone()
        )
        assert row is not None
        assert row[0] == content_hash({"value": message_id})
        assert row[1] == "DC2"
        assert row[2] == '["partner:sample"]'
        assert row[3] == f'{{"value":"{message_id}"}}'
    finally:
        gateway.close()
    entry = _claim(
        unit_sql_connections["workflow-host"], holder="processor", source=source, now=NOW
    )
    assert entry is not None
    _complete(unit_sql_connections["workflow-host"], entry)
