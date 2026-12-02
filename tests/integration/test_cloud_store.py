"""Verify cloud-zone ledger rights and storage boundaries under sections 6.2 and 7.1."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log.evidence import put
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from tests.integration.conftest import connect_sql

pytestmark = pytest.mark.integration


def new_record(
    *,
    event_type: str,
    unit: str,
    actor: dict[str, str] | None = None,
    zone: str = "cloud",
    case_id: str | None = None,
    chain_id: str | None = None,
    subject_ref: str | None = None,
) -> AuditRecord:
    """Create an isolated cloud audit record for an integration test."""
    record_case_id = case_id or new_id("case")
    return AuditRecord(
        chain_id=chain_id or record_case_id,
        event_type=event_type,
        zone=zone,
        correlation_id=new_id("cor"),
        case_id=record_case_id,
        subject_ref=subject_ref,
        actor=actor or {"type": "workload", "ref": unit},
        versions={},
        evidence=(),
        outcome="accepted",
    )


def make_writer() -> AuditWriter:
    return AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC)))


def test_cloud_logins_cannot_open_the_other_zone_database(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_writers: dict[str, tuple[str, str]],
    cloud_database: str,
    cloud_unit_logins: dict[str, tuple[str, str]],
) -> None:
    for login, password in cloud_unit_logins.values():
        with pytest.raises(mssql_python.Error):
            connection = connect_sql(
                inner_loop_settings, inner_loop_database, False, login, password
            )
            connection.close()

    for login, password in decision_log_writers.values():
        with pytest.raises(mssql_python.Error):
            connect_sql(inner_loop_settings, cloud_database, False, login, password)


def test_cloud_audit_append_rights_are_scoped_by_unit_and_zone(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    writer = make_writer()
    relay = cloud_sql_connections["exchange-relay"]()
    received = writer.append(
        relay.cursor(),
        new_record(event_type="exchange.received", unit="exchange-relay"),
    )
    relay.commit()

    for record, reason in (
        (
            new_record(event_type="screening.completed", unit="exchange-relay"),
            "refused:event-type",
        ),
        (
            new_record(event_type="exchange.received", unit="exchange-relay", zone="local"),
            "refused:invalid-record",
        ),
        (
            new_record(
                event_type="exchange.received",
                unit="exchange-relay",
                actor={"type": "person", "ref": new_id("per")},
            ),
            "refused:person-actor",
        ),
        (
            new_record(
                event_type="exchange.received",
                unit="exchange-relay",
                actor={"type": "workload", "ref": "partner-exchange"},
            ),
            "refused:workload-actor",
        ),
        (
            new_record(
                event_type="exchange.received",
                unit="exchange-relay",
                actor={"type": "system", "ref": f"partner-{uuid4().hex}"},
            ),
            "refused:workload-actor",
        ),
        (
            new_record(
                event_type="exchange.received",
                unit="exchange-relay",
                chain_id="case-wrong-chain",
            ),
            "refused:chain-id",
        ),
    ):
        with pytest.raises(ContentFreeError, match=reason):
            writer.append(relay.cursor(), record)
        relay.rollback()

    partner = cloud_sql_connections["partner-exchange"]()
    accepted = writer.append(
        partner.cursor(),
        new_record(
            event_type="action.accepted",
            unit="partner-exchange",
            actor={"type": "system", "ref": f"partner-{uuid4().hex}"},
        ),
    )
    partner.commit()

    admin = cloud_admin_sql_connections()
    rows = (
        admin.cursor()
        .execute(
            "SELECT record_id, zone FROM log.audit_record WHERE record_id IN (?, ?)",
            received.record_id,
            accepted.record_id,
        )
        .fetchall()
    )
    assert {(row[0], row[1]) for row in rows} == {
        (received.record_id, "cloud"),
        (accepted.record_id, "cloud"),
    }

    notification = cloud_sql_connections["notification-service"]()
    permission = (
        notification.cursor()
        .execute("SELECT HAS_PERMS_BY_NAME(N'log.append_audit_record', N'OBJECT', N'EXECUTE')")
        .fetchone()
    )
    assert permission is not None
    assert permission[0] == 0


def test_cloud_audit_chain_refuses_a_second_successor(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = cloud_sql_connections["exchange-relay"]()
    writer = make_writer()
    first = writer.append(
        connection.cursor(),
        new_record(event_type="exchange.received", unit="exchange-relay"),
    )
    connection.commit()
    second = writer.append(
        connection.cursor(),
        new_record(
            event_type="exchange.received",
            unit="exchange-relay",
            case_id=first.case_id,
        ),
    )
    connection.commit()

    class StaleHeadCursor:
        def __init__(self, cursor: Any) -> None:
            self.cursor = cursor
            self.stale = False

        def execute(self, operation: str, *parameters: object) -> StaleHeadCursor:
            if "log.chain_head" in operation:
                self.stale = True
                return self
            self.stale = False
            self.cursor.execute(operation, *parameters)
            return self

        def fetchone(self) -> tuple[object, ...] | None:
            return (first.record_hash,) if self.stale else self.cursor.fetchone()

    with pytest.raises(ContentFreeError, match="chain-conflict"):
        writer.append(
            StaleHeadCursor(connection.cursor()),
            new_record(
                event_type="exchange.received",
                unit="exchange-relay",
                case_id=first.case_id,
            ),
        )
    connection.rollback()

    admin = cloud_admin_sql_connections()
    rows = (
        admin.cursor()
        .execute(
            "SELECT record_id FROM log.audit_record WHERE chain_id = ?",
            first.chain_id,
        )
        .fetchall()
    )
    assert {row[0] for row in rows} == {first.record_id, second.record_id}


def test_cloud_audit_records_cannot_be_updated_or_deleted(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    relay = cloud_sql_connections["exchange-relay"]()
    record = make_writer().append(
        relay.cursor(),
        new_record(event_type="exchange.received", unit="exchange-relay"),
    )
    relay.commit()

    connections = [factory() for factory in cloud_sql_connections.values()]
    connections.append(cloud_admin_sql_connections())
    for connection in connections:
        for statement in (
            "UPDATE log.audit_record SET outcome = N'changed' WHERE record_id = ?",
            "DELETE FROM log.audit_record WHERE record_id = ?",
        ):
            with pytest.raises(mssql_python.Error):
                connection.cursor().execute(statement, record.record_id)
            connection.rollback()


def test_cloud_evidence_store_rights(
    cloud_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    cloud_admin_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    connection = cloud_sql_connections["workflow-host"]()
    evidence_hash = put(
        connection.cursor(),
        content={"result": "screened"},
        kind="model-interaction",
        data_class="DC2",
        access_attributes={},
        case_id=None,
        decision_type=None,
        retention_rule="integration-retention",
        retain_until=datetime.now(UTC) + timedelta(days=1),
    )
    connection.commit()

    stored = (
        cloud_admin_sql_connections()
        .cursor()
        .execute(
            "SELECT kind FROM log.evidence_item WHERE hash = ?",
            evidence_hash,
        )
        .fetchone()
    )
    assert stored is not None
    assert stored[0] == "model-interaction"

    retain_until = datetime.now(UTC) + timedelta(days=1)
    for unit in ("notification-service", "partner-exchange"):
        denied = cloud_sql_connections[unit]()
        with pytest.raises(mssql_python.Error):
            denied.cursor().execute(
                "EXEC log.store_evidence ?, ?, ?, ?, ?, ?, ?, ?, ?, ?",
                "sha256:" + "0" * 64,
                bytes(16),
                "model-interaction",
                "DC2",
                "{}",
                "{}",
                None,
                None,
                "integration-retention",
                retain_until,
            )
        denied.rollback()
