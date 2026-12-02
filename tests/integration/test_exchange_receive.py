from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
import yaml
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from critical_path.core.canonical import digest
from critical_path.core.clock import ManualClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.access import evidence_visible
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.envelope import build, check, encode
from critical_path.exchange.receiver import ReceiveResult, receive_pass
from critical_path.exchange.servicebus import ServiceBusTransport
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope

from tests.integration.exchange_test_support import (
    drain_queue,
    new_partner,
    new_source,
)

pytestmark = pytest.mark.integration
ROOT = Path(__file__).parents[2]
CATALOGUE = load_message_types(ROOT / "config/exchange/message-types.yaml", ROOT / "contracts")
CANDIDATE_QUEUE = "c2l-candidate-event"
REPORT_QUEUE = "c2l-partner-report"


def _candidate(
    source: str,
    now: datetime,
    *,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return build(
        CATALOGUE.type("org.example.exchange.candidate-event.v1"),
        catalogue=CATALOGUE,
        source=source,
        data=data
        or {
            "references": ["ref-00000000000000000000000000"],
            "sender": "partner-017",
            "reportedAt": now.isoformat().replace("+00:00", "Z"),
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=now,
    )


def _partner_report(source: str, now: datetime) -> dict[str, Any]:
    return build(
        CATALOGUE.type("org.example.exchange.partner-report.v1"),
        catalogue=CATALOGUE,
        source=source,
        data={
            "requestRef": "ref-00000000000000000000000000",
            "partner": "partner-017",
            "kind": "periodic",
            "state": "Accepted",
            "transitions": [],
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=now,
    )


def _send(
    transport: ServiceBusTransport,
    queue: str,
    envelope: dict[str, Any],
    *,
    message_id: str | None = None,
    session_id: str | None = None,
) -> str:
    service_bus_id = message_id or f"resubmitted-{uuid4().hex}"
    transport.send(
        queue,
        message_id=service_bus_id,
        body=encode(envelope),
        session_id=session_id,
        correlation_id=envelope["correlationid"],
    )
    return service_bus_id


def _pass(
    transport: ServiceBusTransport,
    connection_factory: Callable[[], mssql_python.Connection],
    *,
    queue: str,
    now: datetime,
    catalogue: MessageCatalogue = CATALOGUE,
    session_id: str | None = None,
    on_security_event: Callable[[str, str], None] | None = None,
) -> ReceiveResult:
    return receive_pass(
        connection_factory,  # type: ignore[arg-type]
        transport,
        catalogue,
        zone="local",
        unit="boundary-gateway",
        queue=queue,
        writer=AuditWriter(ManualClock(now)),
        clock=ManualClock(now),
        session_id=session_id,
        on_security_event=on_security_event,
    )


def _rows(
    connection_factory: Callable[[], mssql_python.Connection],
    statement: str,
    *parameters: object,
) -> list[tuple[object, ...]]:
    connection = connection_factory()
    try:
        return connection.cursor().execute(statement, *parameters).fetchall()
    finally:
        connection.close()


def _one(
    connection_factory: Callable[[], mssql_python.Connection],
    statement: str,
    *parameters: object,
) -> tuple[object, ...] | None:
    connection = connection_factory()
    try:
        return connection.cursor().execute(statement, *parameters).fetchone()
    finally:
        connection.close()


def _finish_inbox(
    connection_factory: Callable[[], mssql_python.Connection],
    source: str,
    now: datetime,
) -> list[inbox.InboxEntry]:
    entries = []
    holder = f"receiver-test-{uuid4().hex}"
    while True:
        connection = connection_factory()
        try:
            entry = inbox.claim(
                connection,  # type: ignore[arg-type]
                holder=holder,
                now=now,
                source=source,
            )
            if entry is None:
                return entries
            entries.append(entry)
            inbox.complete(
                connection.cursor(),  # type: ignore[arg-type]
                entry,
                status="rejected",
                now=now,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()


def _settle_dead_letters(
    connection_string: str,
    queue: str,
    expected: dict[str, str],
) -> dict[str, str]:
    reasons: dict[str, str] = {}
    pending = set(expected)
    deadline = monotonic() + 15
    with ServiceBusClient.from_connection_string(connection_string) as client:
        while pending and monotonic() < deadline:
            with client.get_queue_receiver(
                queue,
                sub_queue=ServiceBusSubQueue.DEAD_LETTER,
                max_wait_time=1,
            ) as receiver:
                messages = receiver.receive_messages(max_message_count=100, max_wait_time=1)
                for message in messages:
                    if message.message_id in pending:
                        reasons[str(message.message_id)] = str(message.dead_letter_reason)
                        receiver.complete_message(message)
                        pending.remove(str(message.message_id))
                    else:
                        receiver.abandon_message(message)
    assert not pending
    assert reasons == expected
    return reasons


def test_candidate_receipt_duplicate_conflict_and_redelivery(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    now = datetime.now(UTC)
    source = new_source("cloud")
    connection_string = inner_loop_settings["servicebus"]
    drain_queue(connection_string, CANDIDATE_QUEUE)
    cloud = exchange_transport("cloud")
    local = exchange_transport("local")
    gateway = unit_sql_connections["boundary-gateway"]
    workflow = unit_sql_connections["workflow-host"]
    expected_dead_letters: dict[str, str] = {}

    try:
        envelope = _candidate(source, now)
        body = encode(envelope)
        _send(cloud, CANDIDATE_QUEUE, envelope, message_id=envelope["id"])
        assert _pass(local, gateway, queue=CANDIDATE_QUEUE, now=now) == ReceiveResult(1, 0, 0, 0)

        checked = check(body, queue=CANDIDATE_QUEUE, catalogue=CATALOGUE, now=now)
        inbox_entries = _finish_inbox(workflow, source, now)
        assert len(inbox_entries) == 1
        entry = inbox_entries[0]
        assert (entry.source, entry.message_id, entry.message_hash, entry.message_type) == (
            source,
            envelope["id"],
            checked.hash,
            envelope["type"],
        )
        assert entry.data_class == "DC2"
        assert entry.restrictions == ()
        received_row = _one(
            sql_connections,
            "SELECT evidence FROM log.audit_record "
            "WHERE message_id = ? AND event_type = N'exchange.received'",
            envelope["id"],
        )
        assert received_row is not None
        evidence_hash = json.loads(str(received_row[0]))[0]
        evidence_connection = sql_connections()
        try:
            item = evidence.get(evidence_connection.cursor(), evidence_hash)
        finally:
            evidence_connection.close()
        assert item is not None
        assert item.kind == "exchange-message"
        assert item.data_class == "DC2"
        assert item.access_attributes == {"restrictions": []}
        assert evidence_visible(
            AccessScope(frozenset(), DataClass.DC2, frozenset()),
            item,
        )
        assert item.content == envelope

        _send(cloud, CANDIDATE_QUEUE, envelope)
        assert _pass(local, gateway, queue=CANDIDATE_QUEUE, now=now) == ReceiveResult(0, 1, 0, 0)
        duplicate = _one(
            sql_connections,
            "SELECT COUNT(*) FROM log.audit_record "
            "WHERE message_id = ? AND event_type = N'exchange.duplicate'",
            envelope["id"],
        )
        assert duplicate is not None and duplicate[0] == 1
        stored = _one(
            sql_connections,
            "SELECT message_hash, message FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
            source,
            envelope["id"],
        )
        assert stored is not None
        assert stored[0] == checked.hash
        assert json.loads(str(stored[1])) == envelope

        changed = dict(envelope)
        changed["data"] = {**envelope["data"], "sender": "different-partner"}
        conflict_service_bus_id = _send(cloud, CANDIDATE_QUEUE, changed)
        expected_dead_letters[conflict_service_bus_id] = "refused:message-conflict"
        security_events: list[tuple[str, str]] = []
        assert _pass(
            local,
            gateway,
            queue=CANDIDATE_QUEUE,
            now=now,
            on_security_event=lambda event, code: security_events.append((event, code)),
        ) == ReceiveResult(0, 0, 1, 0)
        assert security_events == [("exchange.refused", "refused:message-conflict")]
        conflict = _one(
            sql_connections,
            "SELECT outcome FROM log.audit_record "
            "WHERE message_id = ? AND event_type = N'exchange.refused'",
            envelope["id"],
        )
        assert conflict is not None and conflict[0] == "refused:message-conflict"
        unchanged = _one(
            sql_connections,
            "SELECT message_hash, message FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
            source,
            envelope["id"],
        )
        assert (
            unchanged is not None
            and stored is not None
            and unchanged[0] == stored[0]
            and unchanged[1] == stored[1]
        )
        _settle_dead_letters(connection_string, CANDIDATE_QUEUE, expected_dead_letters)
        expected_dead_letters.clear()

        report_session = new_partner()
        report = _partner_report(source, now)
        _send(cloud, REPORT_QUEUE, report, message_id=report["id"], session_id=report_session)
        assert _pass(
            local,
            gateway,
            queue=REPORT_QUEUE,
            now=now,
            session_id=report_session,
        ) == ReceiveResult(1, 0, 0, 0)
        reports = _finish_inbox(workflow, source, now)
        assert len(reports) == 1
        assert reports[0].session_id == report_session
        assert reports[0].message_id == report["id"]

        abandoned = _candidate(source, now)
        abandoned_id = _send(cloud, CANDIDATE_QUEUE, abandoned, message_id=abandoned["id"])

        class AbandonAfterReceipt:
            def receive(self, queue: str, **kwargs: object) -> list[Any]:
                return local.receive(queue, **kwargs)

            def complete(self, message: Any) -> None:
                local.abandon(message)

            def abandon(self, message: Any) -> None:
                local.abandon(message)

            def dead_letter(self, message: Any, *, reason: str) -> None:
                local.dead_letter(message, reason=reason)

        assert _pass(
            AbandonAfterReceipt(),  # type: ignore[arg-type]
            gateway,
            queue=CANDIDATE_QUEUE,
            now=now,
        ) == ReceiveResult(1, 0, 0, 0)
        assert _pass(local, gateway, queue=CANDIDATE_QUEUE, now=now) == ReceiveResult(0, 1, 0, 0)
        stored_count = _one(
            sql_connections,
            "SELECT COUNT(*) FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
            source,
            abandoned_id,
        )
        assert stored_count is not None and stored_count[0] == 1
        redelivery_duplicate = _one(
            sql_connections,
            "SELECT COUNT(*) FROM log.audit_record WHERE message_id = ? "
            "AND event_type = N'exchange.duplicate'",
            abandoned_id,
        )
        assert redelivery_duplicate is not None and redelivery_duplicate[0] == 1
    finally:
        _finish_inbox(workflow, source, now)
        if expected_dead_letters:
            _settle_dead_letters(connection_string, CANDIDATE_QUEUE, expected_dead_letters)


def test_envelope_and_schema_refusals_are_content_free(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    now = datetime.now(UTC)
    source = new_source("cloud")
    connection_string = inner_loop_settings["servicebus"]
    drain_queue(connection_string, CANDIDATE_QUEUE)
    cloud = exchange_transport("cloud")
    local = exchange_transport("local")
    gateway = unit_sql_connections["boundary-gateway"]
    marker = f"private-marker-{uuid4().hex}"
    security_events: list[tuple[str, str]] = []
    refused: list[tuple[dict[str, Any], bytes, str, str]] = []
    expected_dead_letters: dict[str, str] = {}
    schema_refused: dict[str, Any] = _candidate(
        source,
        now,
        data={
            "references": ["ref-00000000000000000000000000"],
            "reportedAt": now.isoformat().replace("+00:00", "Z"),
            "note": marker,
        },
    )
    cases = [
        (schema_refused, "refused:schema"),
        (
            {**_candidate(source, now), "type": "org.example.exchange.candidate-event.v2"},
            "refused:unknown-type",
        ),
        (_partner_report(source, now), "refused:queue-type"),
    ]
    future = _candidate(source, now)
    future["time"] = (now + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    cases.append((future, "refused:future-time"))
    unknown_attribute = _candidate(source, now)
    unknown_attribute["unexpected"] = "value"
    cases.append((unknown_attribute, "refused:envelope"))

    try:
        for envelope, code in cases:
            body = encode(envelope)
            service_bus_id = _send(cloud, CANDIDATE_QUEUE, envelope)
            expected_dead_letters[service_bus_id] = code
            refused.append((envelope, body, service_bus_id, code))
            result = _pass(
                local,
                gateway,
                queue=CANDIDATE_QUEUE,
                now=now,
                on_security_event=lambda event, outcome: security_events.append((event, outcome)),
            )
            assert result == ReceiveResult(0, 0, 1, 0)

        assert security_events == [("exchange.refused", code) for _, _, _, code in refused]
        for envelope, body, _, code in refused:
            rows = _rows(
                sql_connections,
                "SELECT event_type, outcome, evidence FROM log.audit_record "
                "WHERE message_id = ? AND event_type = N'exchange.refused'",
                envelope["id"],
            )
            assert len(rows) == 1
            assert rows[0][0] == "exchange.refused"
            assert rows[0][1] == code
            if code == "refused:schema":
                assert json.loads(str(rows[0][2])) == [digest(body)]
        no_inbox = _one(
            sql_connections,
            "SELECT COUNT(*) FROM ops.inbox_entry WHERE source = ?",
            source,
        )
        assert no_inbox is not None and no_inbox[0] == 0
        audit_content = _rows(
            sql_connections,
            "SELECT actor, versions, evidence, outcome FROM log.audit_record "
            "WHERE message_id IN (?, ?, ?, ?, ?)",
            *(envelope["id"] for envelope, _, _, _ in refused),
        )
        assert marker not in repr(audit_content)
        evidence_content = _one(
            sql_connections,
            "SELECT COUNT(*) FROM log.evidence_item WHERE content LIKE ?",
            f"%{marker}%",
        )
        assert evidence_content is not None and evidence_content[0] == 0
        _settle_dead_letters(connection_string, CANDIDATE_QUEUE, expected_dead_letters)
        expected_dead_letters.clear()
    finally:
        if expected_dead_letters:
            _settle_dead_letters(connection_string, CANDIDATE_QUEUE, expected_dead_letters)


def test_expired_request_is_completed_without_inbox_or_security_event(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    source = new_source("cloud")
    connection_string = inner_loop_settings["servicebus"]
    drain_queue(connection_string, CANDIDATE_QUEUE)
    cloud = exchange_transport("cloud")
    local = exchange_transport("local")
    gateway = unit_sql_connections["boundary-gateway"]
    catalogue_config = yaml.safe_load(
        (ROOT / "config/exchange/message-types.yaml").read_text(encoding="utf-8")
    )
    candidate_type = next(
        item for item in catalogue_config["messageTypes"] if item["name"] == "candidate-event"
    )
    candidate_type["request"] = True
    del candidate_type["timeToLiveSeconds"]
    config_path = tmp_path / "message-types.yaml"
    config_path.write_text(yaml.safe_dump(catalogue_config), encoding="utf-8")
    contracts = tmp_path / "contracts"
    shutil.copytree(ROOT / "contracts", contracts)
    catalogue = load_message_types(config_path, contracts)
    envelope = build(
        catalogue.type("org.example.exchange.candidate-event.v1"),
        catalogue=catalogue,
        source=source,
        data={
            "references": ["ref-00000000000000000000000000"],
            "sender": "partner-017",
            "reportedAt": now.isoformat().replace("+00:00", "Z"),
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=now,
        expires_at=now - timedelta(seconds=1),
    )
    _send(cloud, CANDIDATE_QUEUE, envelope, message_id=envelope["id"])
    security_events: list[tuple[str, str]] = []
    result = _pass(
        local,
        gateway,
        queue=CANDIDATE_QUEUE,
        now=now,
        catalogue=catalogue,
        on_security_event=lambda event, code: security_events.append((event, code)),
    )

    assert result == ReceiveResult(0, 0, 0, 1)
    assert not security_events
    expired = _one(
        sql_connections,
        "SELECT outcome FROM log.audit_record WHERE message_id = ? "
        "AND event_type = N'exchange.expired'",
        envelope["id"],
    )
    assert expired is not None and expired[0] == "expired"
    no_inbox = _one(
        sql_connections,
        "SELECT COUNT(*) FROM ops.inbox_entry WHERE source = ?",
        source,
    )
    assert no_inbox is not None and no_inbox[0] == 0
