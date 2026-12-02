"""Verify cloud exchange storage under sections 5.7, 7.6 and 9.5."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import mssql_python
import pytest
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox, outbox
from critical_path.exchange.catalogue import load_message_types

from tests.integration.exchange_test_support import new_partner, new_source

pytestmark = pytest.mark.integration
ROOT = Path(__file__).parents[2]
CATALOGUE = load_message_types(ROOT / "config/exchange/message-types.yaml", ROOT / "contracts")
NOW = datetime(2026, 12, 2, 12, tzinfo=UTC)
CANDIDATE = "org.example.exchange.candidate-event.v1"
REPORT = "org.example.exchange.partner-report.v1"
REQUEST = "org.example.exchange.partner-request.v1"


def _partition(connection: mssql_python.Connection, partner: str | None) -> None:
    connection.cursor().execute(
        "EXEC sys.sp_set_session_context @key=N'partner', @value=?", partner
    )


def _message(connection: mssql_python.Connection, partner: str, message_id: str) -> None:
    connection.cursor().execute(
        "INSERT INTO xs.partner_message (message_id, partner, message_type, content, "
        "content_hash, status, attempts, next_attempt_at, received_at, updated_at) "
        "VALUES (?, ?, N'sample', N'{}', ?, N'received', 0, ?, ?, ?)",
        message_id,
        partner,
        content_hash({}),
        NOW.isoformat(),
        NOW.isoformat(),
        NOW.isoformat(),
    )


def test_partner_partition_and_block_predicates(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    partner_a, partner_b = new_partner(), new_partner()
    id_a, id_b = new_id("msg"), new_id("msg")
    partner = cloud_sql_connections["partner-exchange"]()
    admin = cloud_admin_sql_connections()
    _partition(partner, partner_a)
    _partition(admin, partner_b)
    _message(partner, partner_a, id_a)
    partner.commit()
    _message(admin, partner_b, id_b)
    admin.commit()

    def visible(connection: mssql_python.Connection) -> set[str]:
        rows = (
            connection.cursor()
            .execute(
                "SELECT message_id FROM xs.partner_message WHERE message_id IN (?, ?)", id_a, id_b
            )
            .fetchall()
        )
        return {row[0] for row in rows}

    assert visible(partner) == {id_a}
    assert visible(cloud_sql_connections["workflow-host"]()) == {id_a, id_b}
    with pytest.raises(mssql_python.Error):
        _message(partner, partner_b, new_id("msg"))
    partner.rollback()
    with pytest.raises(mssql_python.Error):
        partner.cursor().execute(
            "UPDATE xs.partner_message SET partner = ? WHERE message_id = ?", partner_b, id_a
        )
    partner.rollback()
    _partition(admin, partner_a)
    with pytest.raises(mssql_python.Error):
        admin.cursor().execute(
            "UPDATE xs.partner_message SET partner = ? WHERE message_id = ?", partner_b, id_a
        )
    admin.rollback()
    _partition(partner, None)
    assert visible(partner) == set()
    with pytest.raises(mssql_python.Error):
        _message(partner, partner_a, new_id("msg"))
    partner.rollback()


def test_cloud_store_permissions(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    for unit, statement in (
        ("notification-service", "SELECT * FROM xs.partner_message"),
        ("notification-service", "SELECT * FROM xs.partner_request"),
        ("notification-service", "SELECT * FROM xs.partner_request_transition"),
        ("workflow-host", "INSERT INTO xs.partner_request DEFAULT VALUES"),
        ("partner-exchange", "SELECT * FROM xs.notification_request"),
        ("partner-exchange", "SELECT * FROM ops.outbox_entry"),
        ("exchange-relay", "SELECT * FROM xs.partner_message"),
        ("partner-exchange", "UPDATE ops.outbox_entry SET status = N'closed' WHERE 1 = 0"),
    ):
        connection = cloud_sql_connections[unit]()
        with pytest.raises(mssql_python.Error):
            connection.cursor().execute(statement)
        connection.rollback()
    for factory in cloud_sql_connections.values():
        connection = factory()
        for statement in (
            "DELETE FROM xs.partner_message WHERE 1 = 0",
            "DELETE FROM xs.partner_request WHERE 1 = 0",
            "DELETE FROM xs.partner_request_transition WHERE 1 = 0",
            "DELETE FROM xs.notification_request WHERE 1 = 0",
            "DELETE FROM ops.inbox_entry WHERE 1 = 0",
            "DELETE FROM ops.outbox_entry WHERE 1 = 0",
        ):
            with pytest.raises(mssql_python.Error):
                connection.cursor().execute(statement)
            connection.rollback()


def test_request_and_transition_partitions(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    partner_a, partner_b = new_partner(), new_partner()
    ref_a, ref_b = new_id("ref"), new_id("ref")
    relay = cloud_sql_connections["exchange-relay"]()
    for partner, request_ref in ((partner_a, ref_a), (partner_b, ref_b)):
        relay.cursor().execute(
            "INSERT INTO xs.partner_request "
            "(request_ref, partner, idempotency_key, code, value, due_date, expires_at, state, "
            "last_sequence, correlation_id, message_id, received_at, updated_at) "
            "VALUES (?, ?, ?, N'A', 1, '2026-12-03', ?, N'Requested', 0, ?, ?, ?, ?)",
            request_ref,
            partner,
            new_id("msg"),
            NOW.isoformat(),
            new_id("cor"),
            new_id("msg"),
            NOW.isoformat(),
            NOW.isoformat(),
        )
        relay.cursor().execute(
            "INSERT INTO xs.partner_request_transition "
            "(request_ref, report_sequence, to_state, occurred_at, actor, partner) "
            "VALUES (?, 1, N'Accepted', ?, N'exchange-relay', ?)",
            request_ref,
            NOW.isoformat(),
            partner,
        )
    relay.commit()
    rows = (
        relay.cursor()
        .execute(
            "SELECT request_ref FROM xs.partner_request WHERE request_ref IN (?, ?)", ref_a, ref_b
        )
        .fetchall()
    )
    assert {row[0] for row in rows} == {ref_a, ref_b}
    relay.commit()
    connection = cloud_sql_connections["partner-exchange"]()
    _partition(connection, partner_a)
    for statement in (
        "SELECT request_ref FROM xs.partner_request WHERE request_ref IN (?, ?)",
        "SELECT request_ref FROM xs.partner_request_transition WHERE request_ref IN (?, ?)",
    ):
        rows = connection.cursor().execute(statement, ref_a, ref_b).fetchall()
        assert {row[0] for row in rows} == {ref_a}
    connection.cursor().execute(
        "UPDATE xs.partner_request SET state = N'Accepted', last_sequence = 1, updated_at = ? "
        "WHERE request_ref = ?",
        NOW.isoformat(),
        ref_a,
    )
    connection.commit()
    with pytest.raises(mssql_python.Error):
        connection.cursor().execute(
            "INSERT INTO xs.partner_request_transition "
            "(request_ref, report_sequence, to_state, occurred_at, actor, partner) "
            "VALUES (?, 2, N'Accepted', ?, N'partner-exchange', ?)",
            ref_b,
            NOW.isoformat(),
            partner_a,
        )
    connection.rollback()
    _partition(connection, partner_a + " ")
    assert (
        connection.cursor()
        .execute("SELECT request_ref FROM xs.partner_request WHERE request_ref = ?", ref_a)
        .fetchone()
        is None
    )
    _partition(connection, None)
    assert (
        connection.cursor()
        .execute(
            "SELECT request_ref FROM xs.partner_request_transition WHERE request_ref = ?", ref_a
        )
        .fetchone()
        is None
    )


def test_cloud_inbox_completion_and_dead_letter(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
    cloud_unit_logins: dict[str, tuple[str, str]],
) -> None:
    relay = cloud_sql_connections["exchange-relay"]()
    source = new_source("cloud")
    ids = [new_id("msg"), new_id("msg")]
    for message_id in ids:
        message = {"correlationid": new_id("cor")}
        assert (
            inbox.receive(
                relay.cursor(),  # type: ignore[arg-type]
                source=source,
                message_id=message_id,
                message_hash=content_hash(message),
                message_type="example.received",
                data_class="DC2",
                restrictions=(),
                session_id=None,
                message=message,
                now=NOW,
            )
            == "received"
        )
        relay.commit()

    entry = inbox.claim(relay, holder="processor", source=source, now=NOW)  # type: ignore[arg-type]
    assert entry is not None
    inbox.complete(relay.cursor(), entry, status="applied", now=NOW)  # type: ignore[arg-type]
    relay.commit()
    entry = inbox.claim(relay, holder="processor", source=source, now=NOW)  # type: ignore[arg-type]
    assert entry is not None
    assert (
        inbox.fail(
            relay,  # type: ignore[arg-type]
            entry,
            writer=AuditWriter(ManualClock(NOW)),
            unit="exchange-relay",
            now=NOW,
            max_attempts=1,
            zone="cloud",
        )
        == "dead-lettered"
    )
    admin = cloud_admin_sql_connections()
    rows = (
        admin.cursor()
        .execute("SELECT received_by, status FROM ops.inbox_entry WHERE source = ?", source)
        .fetchall()
    )
    assert {(row[0], row[1]) for row in rows} == {
        (cloud_unit_logins["exchange-relay"][0], "applied"),
        (cloud_unit_logins["exchange-relay"][0], "dead-lettered"),
    }
    record = (
        admin.cursor()
        .execute(
            "SELECT zone, actor FROM log.audit_record WHERE event_type = N'exchange.dead-lettered' "
            "AND message_id = ?",
            entry.message_id,
        )
        .fetchone()
    )
    assert record is not None and record[0] == "cloud"
    assert '"workload"' in record[1] and '"exchange-relay"' in record[1]


def test_cloud_enqueue(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_unit_logins: dict[str, tuple[str, str]],
) -> None:
    source = new_source("cloud")
    partner = new_partner()
    candidate = {"references": ["sample"], "sender": partner, "reportedAt": "2026-12-02T12:00:00Z"}
    report = {
        "requestRef": new_id("ref"),
        "partner": partner,
        "kind": "periodic",
        "state": "Requested",
        "transitions": [],
    }
    relay = cloud_sql_connections["exchange-relay"]()
    for unit, message_type, data, session in (
        ("workflow-host", CANDIDATE, candidate, None),
        ("partner-exchange", REPORT, report, partner),
    ):
        connection = cloud_sql_connections[unit]()
        if unit == "partner-exchange":
            _partition(connection, partner)
        entry = outbox.enqueue(
            connection.cursor(),  # type: ignore[arg-type]
            catalogue=CATALOGUE,
            message_type=message_type,
            data=data,
            source=source,
            correlation_id=new_id("cor"),
            now=NOW,
            session_id=session,
        )
        connection.commit()
        assert entry.recipient == "local" and entry.status == "pending"
        assert entry.produced_by == cloud_unit_logins[unit][0]
        assert entry.envelope["data"] == data
        assert entry.message_hash == content_hash(entry.envelope)
        outbox.close(relay, entry.message_id, outcome="closed", now=NOW)  # type: ignore[arg-type]

    connection = cloud_sql_connections["workflow-host"]()
    for message_type, data, session, reason in (
        (REQUEST, {}, None, "refused:invalid-arguments"),
        (CANDIDATE, {}, None, "refused:schema"),
        (
            CANDIDATE,
            {**candidate, "references": ["x" * 65536]},
            None,
            "refused:envelope",
        ),
        (REPORT, report, None, "refused:invalid-arguments"),
        (CANDIDATE, candidate, partner, "refused:invalid-arguments"),
    ):
        with pytest.raises(ContentFreeError, match=reason):
            outbox.enqueue(
                connection.cursor(),  # type: ignore[arg-type]
                catalogue=CATALOGUE,
                message_type=message_type,
                data=data,
                source=source,
                correlation_id=new_id("cor"),
                now=NOW,
                session_id=session,
            )
        connection.rollback()


def test_enqueue_requires_session_to_match_connection_partition(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> None:
    partner = new_partner()
    source = new_source("cloud")
    report = {
        "requestRef": new_id("ref"),
        "partner": partner,
        "kind": "periodic",
        "state": "Requested",
        "transitions": [],
    }
    connection = cloud_sql_connections["partner-exchange"]()
    relay = cloud_sql_connections["exchange-relay"]()
    _partition(connection, partner)
    for session in (new_partner(), partner.upper(), partner + " "):
        with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
            outbox.enqueue(
                connection.cursor(),  # type: ignore[arg-type]
                catalogue=CATALOGUE,
                message_type=REPORT,
                data=report,
                source=source,
                correlation_id=new_id("cor"),
                now=NOW,
                session_id=session,
            )
        connection.rollback()
    assert (
        relay.cursor()
        .execute("SELECT COUNT(*) FROM ops.outbox_entry WHERE source = ?", source)
        .fetchone()[0]
        == 0
    )
    relay.commit()

    workflow = cloud_sql_connections["workflow-host"]()
    entry = outbox.enqueue(
        workflow.cursor(),  # type: ignore[arg-type]
        catalogue=CATALOGUE,
        message_type=REPORT,
        data=report,
        source=source,
        correlation_id=new_id("cor"),
        now=NOW,
        session_id=partner,
    )
    workflow.commit()
    outbox.close(relay, entry.message_id, outcome="closed", now=NOW)  # type: ignore[arg-type]
