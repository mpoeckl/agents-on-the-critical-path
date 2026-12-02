"""Verify partner requests and cloud reports under sections 5.5, 6.2 and 7.6."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mssql_python
import pytest
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import envelope, inbox, outbox
from critical_path.exchange.reports import (
    PARTNER_REPORT_TYPE,
    PartnerRequest,
    mark_unmatched,
    process_next_report,
    request_partner,
)

from tests.integration.exchange_config_support import ExchangeConfiguration, exchange_configuration
from tests.integration.exchange_test_support import new_partner, new_source

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
PARTNER_REQUEST_TYPE = "org.example.exchange.partner-request.v1"
Connections = dict[str, Callable[[], mssql_python.Connection]]


@pytest.fixture
def report_case(
    tmp_path: Path,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[dict[str, Any]]:
    partner = new_partner()
    configuration = exchange_configuration(tmp_path, partner=partner)
    case = {
        "configuration": configuration,
        "partner": partner,
        "local_source": new_source("local"),
        "cloud_source": new_source("cloud"),
        "case_id": new_id(IdPrefix.CASE),
        "correlation_id": new_id(IdPrefix.CORRELATION),
        "unit_sql_connections": unit_sql_connections,
        "sql_connections": sql_connections,
    }
    yield case

    admin = sql_connections()
    rows = (
        admin.cursor()
        .execute(
            "SELECT message_id FROM ops.outbox_entry "
            "WHERE source = ? AND status IN (N'pending', N'refused')",
            case["local_source"],
        )
        .fetchall()
    )
    admin.rollback()
    admin.close()
    for (message_id,) in rows:
        connection = unit_sql_connections["boundary-gateway"]()
        try:
            outbox.close(connection, message_id, outcome="closed:test", now=NOW)
        finally:
            connection.close()

    boundary = unit_sql_connections["boundary-gateway"]()
    try:
        while entry := inbox.claim(
            boundary,
            holder="report-test-cleanup",
            now=NOW + timedelta(days=30),
            source=case["cloud_source"],
            message_types=[PARTNER_REPORT_TYPE],
        ):
            inbox.complete(
                boundary.cursor(), entry, status="rejected", now=NOW + timedelta(days=30)
            )
            boundary.commit()
    finally:
        boundary.close()


def _request(case: dict[str, Any], *, expires_at: datetime | None = None) -> PartnerRequest:
    config: ExchangeConfiguration = case["configuration"]
    connection = case["unit_sql_connections"]["workflow-host"]()
    try:
        result = request_partner(
            connection.cursor(),
            AuditWriter(ManualClock(NOW)),
            unit="workflow-host",
            catalogue=config.catalogue,
            contracts=config.contracts,
            case_id=case["case_id"],
            correlation_id=case["correlation_id"],
            partner=case["partner"],
            code="C-12",
            quantity=2,
            due_date="2026-12-02",
            expires_at=expires_at or NOW + timedelta(days=1),
            source=case["local_source"],
            clock=ManualClock(NOW),
        )
        connection.commit()
        return result
    finally:
        connection.close()


def _report(
    case: dict[str, Any],
    request: PartnerRequest,
    *,
    kind: str = "transition",
    state: str = "Accepted",
    transitions: list[dict[str, object]] | None = None,
    partner: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    config: ExchangeConfiguration = case["configuration"]
    return envelope.build(
        config.catalogue.type(PARTNER_REPORT_TYPE),
        catalogue=config.catalogue,
        source=case["cloud_source"],
        data={
            "requestRef": request.request_ref,
            "partner": partner or case["partner"],
            "kind": kind,
            "state": state,
            "transitions": transitions or [],
        },
        correlation_id=case["correlation_id"],
        time=NOW,
        idempotency_key=idempotency_key or request.idempotency_key,
    )


def _receive(
    case: dict[str, Any],
    message: dict[str, Any],
    *,
    session_id: str | None = None,
) -> None:
    config: ExchangeConfiguration = case["configuration"]
    message_type = config.catalogue.type(PARTNER_REPORT_TYPE)
    connection = case["unit_sql_connections"]["boundary-gateway"]()
    try:
        inbox.receive(
            connection.cursor(),
            source=case["cloud_source"],
            message_id=message["id"],
            message_hash=content_hash(message),
            message_type=PARTNER_REPORT_TYPE,
            data_class=message_type.data_class,
            restrictions=message_type.restrictions,
            session_id=session_id if session_id is not None else case["partner"],
            message=message,
            now=NOW,
        )
        connection.commit()
    finally:
        connection.close()


def _process(
    case: dict[str, Any],
    *,
    clock: ManualClock | None = None,
    on_security_event: Callable[[str, str], None] | None = None,
    max_attempts: int = 5,
) -> str | None:
    config: ExchangeConfiguration = case["configuration"]
    return process_next_report(
        connection_factory=case["unit_sql_connections"]["boundary-gateway"],
        writer=AuditWriter(clock or ManualClock(NOW)),
        catalogue=config.catalogue,
        clock=clock or ManualClock(NOW),
        holder="report-test",
        source=case["cloud_source"],
        max_attempts=max_attempts,
        on_security_event=on_security_event,
    )


def _audit_rows(
    case: dict[str, Any], action_id: str, event_types: tuple[str, ...] | None = None
) -> list[tuple[Any, ...]]:
    admin = case["sql_connections"]()
    try:
        rows = (
            admin.cursor()
            .execute(
                "SELECT event_type, zone, occurred_at, late_entry, report_sequence, actor, "
                "message_id, outcome, from_state, to_state FROM log.audit_record "
                "WHERE action_id = ? ORDER BY record_sequence",
                action_id,
            )
            .fetchall()
        )
        selected = rows if event_types is None else [row for row in rows if row[0] in event_types]
        return [tuple(row) for row in selected]
    finally:
        admin.close()


def _transition(partner: str, *, sequence: int = 1, state: str = "Accepted") -> dict[str, object]:
    return {
        "reportSequence": sequence,
        "toState": state,
        "occurredAt": "2026-12-01T10:00:00Z",
        "actor": partner,
    }


def test_request_partner_writes_request_audit_outbox_and_released_reference(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case)
    admin = report_case["sql_connections"]()
    try:
        row = (
            admin.cursor()
            .execute(
                "SELECT state, action_id, request_ref, idempotency_key, partner, code, quantity, "
                "due_date, message_id FROM ops.partner_request WHERE action_id = ?",
                request.action_id,
            )
            .fetchone()
        )
        assert row is not None
        assert tuple(row[:8]) == (
            "Requested",
            request.action_id,
            request.request_ref,
            request.idempotency_key,
            report_case["partner"],
            "C-12",
            2,
            datetime(2026, 12, 2).date(),
        )
        assert row[8] == request.message_id
        outbox_row = (
            admin.cursor()
            .execute(
                "SELECT message_type, envelope FROM ops.outbox_entry WHERE message_id = ?",
                request.message_id,
            )
            .fetchone()
        )
        assert outbox_row is not None
        assert outbox_row[0] == PARTNER_REQUEST_TYPE
        assert json.loads(outbox_row[1])["data"] == {
            "requestRef": request.request_ref,
            "partner": report_case["partner"],
            "code": "C-12",
            "value": 2,
            "dueDate": "2026-12-02",
        }
        released = (
            admin.cursor()
            .execute(
                "SELECT local_object, recipient, message_type FROM ops.released_reference "
                "WHERE reference = ?",
                request.request_ref,
            )
            .fetchone()
        )
        assert tuple(released) == (
            request.action_id,
            report_case["partner"],
            PARTNER_REQUEST_TYPE,
        )
        audit = _audit_rows(report_case, request.action_id)[0]
        assert audit[0:2] == ("action.requested", "local")
        assert audit[7] == "requested"
        assert audit[6] == request.message_id
        assert json.loads(audit[5]) == {"type": "workload", "ref": "workflow-host"}
    finally:
        admin.close()


def test_request_partner_rolls_back_all_side_effects(report_case: dict[str, Any]) -> None:
    config: ExchangeConfiguration = report_case["configuration"]
    connection = report_case["unit_sql_connections"]["workflow-host"]()
    try:
        request = request_partner(
            connection.cursor(),
            AuditWriter(ManualClock(NOW)),
            unit="workflow-host",
            catalogue=config.catalogue,
            contracts=config.contracts,
            case_id=report_case["case_id"],
            correlation_id=report_case["correlation_id"],
            partner=report_case["partner"],
            code="C-12",
            quantity=2,
            due_date="2026-12-02",
            expires_at=NOW + timedelta(days=1),
            source=report_case["local_source"],
            clock=ManualClock(NOW),
        )
        connection.rollback()
    finally:
        connection.close()

    admin = report_case["sql_connections"]()
    try:
        for query, value in (
            ("SELECT COUNT(*) FROM ops.partner_request WHERE action_id = ?", request.action_id),
            ("SELECT COUNT(*) FROM ops.outbox_entry WHERE message_id = ?", request.message_id),
            (
                "SELECT COUNT(*) FROM ops.released_reference WHERE reference = ?",
                request.request_ref,
            ),
            (
                "SELECT COUNT(*) FROM log.audit_record WHERE action_id = ? "
                "AND event_type = N'action.requested'",
                request.action_id,
            ),
        ):
            row = admin.cursor().execute(query, value).fetchone()
            assert tuple(row) == (0,)
    finally:
        admin.close()


def test_transition_report_is_appended_once_per_idempotency_key_and_sequence(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case)
    report = _report(
        report_case,
        request,
        transitions=[_transition(report_case["partner"])],
    )
    _receive(report_case, report)
    assert _process(report_case) == "applied"

    duplicate = _report(
        report_case,
        request,
        transitions=[_transition(report_case["partner"])],
    )
    _receive(report_case, duplicate)
    assert duplicate["id"] != report["id"]
    assert _process(report_case) == "applied"

    records = _audit_rows(report_case, request.action_id, ("action.accepted",))
    assert len(records) == 1
    assert records[0][1:5] == (
        "cloud",
        "2026-12-01T10:00:00Z",
        False,
        1,
    )
    assert json.loads(records[0][5]) == {"type": "system", "ref": report_case["partner"]}
    assert records[0][6] == report["id"]
    assert records[0][7:10] == ("accepted", "Requested", "Accepted")
    admin = report_case["sql_connections"]()
    try:
        state = (
            admin.cursor()
            .execute(
                "SELECT state, last_sequence FROM ops.partner_request WHERE action_id = ?",
                request.action_id,
            )
            .fetchone()
        )
        assert tuple(state) == ("Accepted", 1)
    finally:
        admin.close()


def test_periodic_report_appends_new_transition_as_late_and_skips_known_transition(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case)
    report = _report(
        report_case,
        request,
        kind="periodic",
        transitions=[_transition(report_case["partner"])],
    )
    _receive(report_case, report)
    assert _process(report_case) == "applied"
    records = _audit_rows(report_case, request.action_id, ("action.accepted",))
    assert len(records) == 1
    assert records[0][2:5] == ("2026-12-01T10:00:00Z", True, 1)

    repeated = _report(
        report_case,
        request,
        kind="periodic",
        transitions=[_transition(report_case["partner"])],
    )
    _receive(report_case, repeated)
    assert _process(report_case) == "applied"
    assert len(_audit_rows(report_case, request.action_id, ("action.accepted",))) == 1

    no_transitions = _report(
        report_case,
        request,
        kind="periodic",
        transitions=[],
    )
    _receive(report_case, no_transitions)
    assert _process(report_case) == "applied"
    assert len(_audit_rows(report_case, request.action_id, ("action.accepted",))) == 1


@pytest.mark.parametrize(
    ("reported_partner", "session_id", "idempotency_key"),
    [
        ("other", "other", None),
        (None, "other", None),
        (None, None, "request:wrong-action"),
    ],
)
def test_unmatched_report_is_refused_and_signalled(
    report_case: dict[str, Any],
    reported_partner: str | None,
    session_id: str | None,
    idempotency_key: str | None,
) -> None:
    request = _request(report_case)
    other_partner = new_partner()
    if reported_partner == "other":
        reported_partner = other_partner
    if session_id == "other":
        session_id = other_partner
    report = _report(
        report_case,
        request,
        partner=reported_partner,
        idempotency_key=idempotency_key or request.idempotency_key,
    )
    _receive(report_case, report, session_id=session_id)
    security_events: list[tuple[str, str]] = []
    assert (
        _process(report_case, on_security_event=lambda *event: security_events.append(event))
        == "rejected"
    )
    assert security_events == [("exchange.refused", "refused:unknown-request")]
    assert len(_audit_rows(report_case, request.action_id)) == 1
    admin = report_case["sql_connections"]()
    try:
        refused = (
            admin.cursor()
            .execute(
                "SELECT event_type, outcome, message_id, actor FROM log.audit_record "
                "WHERE event_type = N'exchange.refused' AND message_id = ?",
                report["id"],
            )
            .fetchone()
        )
        assert tuple(refused[:3]) == (
            "exchange.refused",
            "refused:unknown-request",
            report["id"],
        )
        assert json.loads(refused[3]) == {"type": "workload", "ref": "boundary-gateway"}
        status = (
            admin.cursor()
            .execute(
                "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                report_case["cloud_source"],
                report["id"],
            )
            .fetchone()
        )
        assert tuple(status) == ("rejected",)
    finally:
        admin.close()


def test_periodic_state_without_transition_marks_action_unknown(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case)
    report = _report(report_case, request, kind="periodic", transitions=[])
    _receive(report_case, report)
    security_events: list[tuple[str, str]] = []
    assert (
        _process(report_case, on_security_event=lambda *event: security_events.append(event))
        == "applied"
    )
    assert security_events == []
    records = _audit_rows(report_case, request.action_id)
    assert [row[0] for row in records] == ["action.requested", "action.unknown"]
    unknown = records[-1]
    assert unknown[7:10] == ("unmatched", "Requested", "OutcomeUnknown")
    assert unknown[6] == report["id"]
    assert json.loads(unknown[5]) == {"type": "workload", "ref": "boundary-gateway"}


def test_database_limits_cloud_report_event_types(report_case: dict[str, Any]) -> None:
    request = _request(report_case)
    connection = report_case["unit_sql_connections"]["boundary-gateway"]()
    try:
        with pytest.raises(ContentFreeError, match="refused:event-type"):
            AuditWriter(ManualClock(NOW)).append(
                connection.cursor(),
                AuditRecord(
                    chain_id=request.action_id,
                    event_type="decision.approved",
                    zone="cloud",
                    correlation_id=report_case["correlation_id"],
                    case_id=report_case["case_id"],
                    action_id=request.action_id,
                    actor={"type": "system", "ref": "partner"},
                    versions={},
                    evidence=(),
                    outcome="approved",
                ),
            )
        connection.rollback()

        report = _report(
            report_case,
            request,
            transitions=[_transition(report_case["partner"])],
        )
        _receive(report_case, report)
        assert _process(report_case) == "applied"
        assert len(_audit_rows(report_case, request.action_id, ("action.accepted",))) == 1
    finally:
        connection.close()


def test_invalid_report_is_retried_and_dead_lettered(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case)
    report = _report(report_case, request)
    del report["data"]["transitions"]
    _receive(report_case, report)
    clock = ManualClock(NOW)
    status = ""
    for _ in range(5):
        status = _process(report_case, clock=clock)
        admin = report_case["sql_connections"]()
        try:
            next_attempt = (
                admin.cursor()
                .execute(
                    "SELECT next_attempt_at FROM ops.inbox_entry "
                    "WHERE source = ? AND message_id = ?",
                    report_case["cloud_source"],
                    report["id"],
                )
                .fetchone()[0]
            )
        finally:
            admin.close()
        clock.set(next_attempt + timedelta(seconds=1))
    assert status == "dead-lettered"
    admin = report_case["sql_connections"]()
    try:
        row = (
            admin.cursor()
            .execute(
                "SELECT status, attempts FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
                report_case["cloud_source"],
                report["id"],
            )
            .fetchone()
        )
        assert tuple(row) == ("dead-lettered", 5)
        dead_letter = (
            admin.cursor()
            .execute(
                "SELECT event_type, outcome, message_id FROM log.audit_record "
                "WHERE event_type = N'exchange.dead-lettered' AND message_id = ?",
                report["id"],
            )
            .fetchone()
        )
        assert tuple(dead_letter) == (
            "exchange.dead-lettered",
            "dead-lettered",
            report["id"],
        )
    finally:
        admin.close()


def test_mark_unmatched_uses_configured_reconciliation_horizon(
    report_case: dict[str, Any],
) -> None:
    request = _request(report_case, expires_at=NOW + timedelta(hours=1))
    connection_factory = report_case["unit_sql_connections"]["boundary-gateway"]
    assert mark_unmatched(connection_factory, AuditWriter(ManualClock(NOW)), now=NOW) == 0
    horizon = NOW + timedelta(days=14, hours=2)
    assert (
        mark_unmatched(
            connection_factory,
            AuditWriter(ManualClock(horizon)),
            now=horizon,
        )
        == 1
    )
    admin = report_case["sql_connections"]()
    try:
        state = (
            admin.cursor()
            .execute(
                "SELECT state FROM ops.partner_request WHERE action_id = ?",
                request.action_id,
            )
            .fetchone()
        )
        assert state[0] == "OutcomeUnknown"
    finally:
        admin.close()
    row = _audit_rows(report_case, request.action_id)[-1]
    assert row[0] == "action.unknown"
    assert row[6] is None
    assert row[7] == "unmatched"
