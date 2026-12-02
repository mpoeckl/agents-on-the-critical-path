"""Verify partner requests and reconciliation under sections 5.5, 5.7 and 7.9."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import partner_exchange.app as partner_exchange_app
import pytest
import yaml
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from azure.servicebus.exceptions import OperationTimeoutError, SessionCannotBeLockedError
from critical_path.core.clock import ManualClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, inbox, outbox
from critical_path.exchange.receiver import ReceiveResult, receive_pass
from critical_path.exchange.reports import (
    PARTNER_REPORT_TYPE,
    PartnerRequest,
    process_next_report,
    request_partner,
)
from critical_path.exchange.servicebus import ServiceBusTransport
from exchange_relay.apply import apply_next_entry
from exchange_relay.reports import expire_requests, periodic_report
from fastapi.testclient import TestClient

from tests.integration.conftest import PartnerTokens
from tests.integration.exchange_config_support import ExchangeConfiguration, exchange_configuration
from tests.integration.exchange_test_support import new_partner, new_source

pytestmark = pytest.mark.integration
PARTNER_REQUEST_TYPE = "org.example.exchange.partner-request.v1"
Connections = dict[str, Callable[[], mssql_python.Connection]]
Factory = Callable[[], mssql_python.Connection]


@dataclass
class PartnerRequestFlow:
    config: ExchangeConfiguration
    partitions: tuple[str, str]
    applications: tuple[str, str]
    tokens: PartnerTokens
    local_source: str
    exchange_source: str
    holder: str
    clock: ManualClock
    local: ServiceBusTransport
    cloud: ServiceBusTransport
    client: TestClient
    local_connections: Connections
    cloud_connections: Connections
    cloud_admin: Factory
    sql_admin: Factory
    servicebus: str
    requests: dict[str, PartnerRequest] = field(default_factory=dict)
    queues: dict[tuple[str, str | None], set[str]] = field(default_factory=dict)

    def track(self, queue: str, message_id: str, session: str | None) -> None:
        self.queues.setdefault((queue, session), set()).add(message_id)


@pytest.fixture
def partner_request_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    inner_loop_settings: dict[str, str],
    exchange_transport: Callable[[str], ServiceBusTransport],
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    sql_connections: Factory,
    partner_tokens: PartnerTokens,
) -> Iterator[PartnerRequestFlow]:
    partitions = (new_partner(), new_partner())
    applications = (str(uuid4()), str(uuid4()))
    config = exchange_configuration(
        tmp_path / "exchange", partner=partitions[0], more_partners=(partitions[1],)
    )
    directory = tmp_path / "partners.yaml"
    directory.write_text(
        yaml.safe_dump(
            {
                "partners": [
                    {
                        "partition": partition,
                        "clientApplications": [application],
                        "groups": [f"{partition}-staff"],
                        "senderDomains": [f"{partition}.example.test"],
                    }
                    for partition, application in zip(partitions, applications, strict=True)
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("PARTNER_DIRECTORY_FILE", str(directory))
    monkeypatch.setenv("PARTNER_TOKEN_ISSUER", partner_tokens.issuer)
    monkeypatch.setenv("PARTNER_TOKEN_AUDIENCE", partner_tokens.audience)
    monkeypatch.setenv("PARTNER_JWKS_URL", "https://partner-test.example.test/jwks")
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "test-only")
    exchange_source = new_source("cloud")
    monkeypatch.setenv("EXCHANGE_SOURCE", exchange_source)
    monkeypatch.setattr(
        partner_exchange_app,
        "PartnerJwksKeySource",
        lambda _url: partner_tokens.key_source,
    )
    app = partner_exchange_app.create()
    app.state.database_connection = cloud_sql_connections["partner-exchange"]

    case = PartnerRequestFlow(
        config=config,
        partitions=partitions,
        applications=applications,
        tokens=partner_tokens,
        local_source=new_source("local"),
        exchange_source=exchange_source,
        holder=f"partner-requests-{uuid4()}",
        clock=ManualClock(datetime.now(UTC).replace(microsecond=0)),
        local=exchange_transport("local"),
        cloud=exchange_transport("cloud"),
        client=TestClient(app, base_url="https://partner-exchange"),
        local_connections=unit_sql_connections,
        cloud_connections=cloud_sql_connections,
        cloud_admin=cloud_admin_sql_connections,
        sql_admin=sql_connections,
        servicebus=inner_loop_settings["servicebus"],
    )
    try:
        with case.client:
            yield case
    finally:
        _cleanup(case)


def _token(case: PartnerRequestFlow, index: int) -> str:
    return case.tokens.token(
        case.applications[index],
        [f"Partner.{case.partitions[index]}"],
    )


def _create_request(
    case: PartnerRequestFlow,
    index: int,
    *,
    expiry: timedelta = timedelta(days=1),
) -> PartnerRequest:
    now = case.clock.now()
    connection = case.local_connections["workflow-host"]()
    try:
        result = request_partner(
            connection.cursor(),
            AuditWriter(case.clock),
            unit="workflow-host",
            catalogue=case.config.catalogue,
            contracts=case.config.contracts,
            case_id=new_id(IdPrefix.CASE),
            correlation_id=new_id(IdPrefix.CORRELATION),
            partner=case.partitions[index],
            code="C-12",
            quantity=2,
            due_date=(now + timedelta(days=1)).date().isoformat(),
            expires_at=now + expiry,
            source=case.local_source,
            clock=case.clock,
        )
        connection.commit()
        case.requests[case.partitions[index]] = result
        case.track(
            case.config.catalogue.queue(PARTNER_REQUEST_TYPE),
            result.message_id,
            case.partitions[index],
        )
        return result
    finally:
        connection.close()


def _handoff_requests(case: PartnerRequestFlow) -> None:
    queue = case.config.catalogue.queue(PARTNER_REQUEST_TYPE)
    result = dispatcher.dispatch_pass(
        case.local_connections["boundary-gateway"],
        case.local,
        case.config.catalogue,
        zone="local",
        unit="boundary-gateway",
        holder=case.holder,
        writer=AuditWriter(case.clock),
        clock=case.clock,
        contracts=case.config.contracts,
        source=case.local_source,
        limit=len(case.requests),
    )
    assert result.sent == len(case.requests)
    assert (result.expired, result.refused, result.failed) == (0, 0, 0)
    for partition in case.requests:
        received = receive_pass(
            case.cloud_connections["exchange-relay"],
            case.cloud,
            case.config.catalogue,
            zone="cloud",
            unit="exchange-relay",
            queue=queue,
            writer=AuditWriter(case.clock),
            clock=case.clock,
            session_id=partition,
        )
        assert received == ReceiveResult(1, 0, 0, 0)
    for _ in case.requests:
        assert (
            apply_next_entry(
                connection_factory=case.cloud_connections["exchange-relay"],
                writer=AuditWriter(case.clock),
                catalogue=case.config.catalogue,
                clock=case.clock,
                holder=case.holder,
                source=case.local_source,
            )
            == "applied"
        )


def _outbox_rows(case: PartnerRequestFlow, source: str) -> list[tuple[str, str, str]]:
    connection = case.cloud_admin()
    try:
        return [
            (str(row[0]), str(row[1]), str(row[2]))
            for row in connection.cursor()
            .execute(
                "SELECT message_id, envelope, status FROM ops.outbox_entry "
                "WHERE source = ? ORDER BY created_at",
                source,
            )
            .fetchall()
        ]
    finally:
        connection.close()


def _dispatch_report(case: PartnerRequestFlow, source: str, request_ref: str) -> str:
    case.clock.set(max(datetime.now(UTC), case.clock.now()) + timedelta(seconds=30))
    rows = _outbox_rows(case, source)
    matching = [row for row in rows if json.loads(row[1])["data"]["requestRef"] == request_ref]
    assert matching
    pending = [row for row in rows if row[2] == "pending"]
    if pending:
        result = dispatcher.dispatch_pass(
            case.cloud_connections["exchange-relay"],
            case.cloud,
            case.config.catalogue,
            zone="cloud",
            unit="exchange-relay",
            holder=case.holder,
            writer=AuditWriter(case.clock),
            clock=case.clock,
            source=source,
            limit=len(pending),
        )
        assert result.sent == len(pending)
        assert (result.expired, result.refused, result.failed) == (0, 0, 0)
        for message_id, encoded, _ in pending:
            data = json.loads(encoded)["data"]
            case.track(
                case.config.catalogue.queue(PARTNER_REPORT_TYPE),
                message_id,
                str(data["partner"]),
            )
    return matching[-1][0]


def _receive_report(case: PartnerRequestFlow, partition: str, source: str) -> None:
    result = receive_pass(
        case.local_connections["boundary-gateway"],
        case.local,
        case.config.catalogue,
        zone="local",
        unit="boundary-gateway",
        queue=case.config.catalogue.queue(PARTNER_REPORT_TYPE),
        writer=AuditWriter(case.clock),
        clock=case.clock,
        session_id=partition,
    )
    assert result == ReceiveResult(1, 0, 0, 0)
    assert (
        process_next_report(
            connection_factory=case.local_connections["boundary-gateway"],
            writer=AuditWriter(case.clock),
            catalogue=case.config.catalogue,
            clock=case.clock,
            holder=case.holder,
            source=source,
        )
        == "applied"
    )


def _local_request_state(case: PartnerRequestFlow, partner: str) -> str:
    connection = case.local_connections["workflow-host"]()
    try:
        row = (
            connection.cursor()
            .execute(
                "SELECT state FROM ops.partner_request WHERE action_id = ?",
                case.requests[partner].action_id,
            )
            .fetchone()
        )
        assert row is not None
        return str(row[0])
    finally:
        connection.close()


def _cloud_rows(
    case: PartnerRequestFlow,
    sql: str,
    *parameters: object,
    partner: str | None = None,
) -> list[tuple[Any, ...]]:
    connection = case.cloud_admin()
    try:
        cursor = connection.cursor()
        if partner is not None:
            cursor.execute(
                "EXEC sys.sp_set_session_context @key=N'partner', @value=?",
                partner,
            )
        return cursor.execute(sql, *parameters).fetchall()
    finally:
        connection.close()


def _request_correlation(case: PartnerRequestFlow, request_ref: str) -> str:
    partner = next(
        partition
        for partition, request in case.requests.items()
        if request.request_ref == request_ref
    )
    row = _cloud_rows(
        case,
        "SELECT correlation_id FROM xs.partner_request WHERE request_ref = ?",
        request_ref,
        partner=partner,
    )
    assert len(row) == 1
    return str(row[0][0])


def _lost_report(case: PartnerRequestFlow, message_id: str, partition: str) -> None:
    messages = case.local.receive(
        case.config.catalogue.queue(PARTNER_REPORT_TYPE),
        session_id=partition,
        max_messages=1,
    )
    assert len(messages) == 1
    assert messages[0].message_id == message_id
    case.local.complete(messages[0])


def _cleanup_queue(connection_string: str, queue: str, session: str | None, ids: set[str]) -> None:
    with ServiceBusClient.from_connection_string(connection_string) as client:
        for subqueue in (None, ServiceBusSubQueue.DEAD_LETTER):
            try:
                with client.get_queue_receiver(
                    queue,
                    session_id=session if subqueue is None else None,
                    sub_queue=subqueue,
                    max_wait_time=1,
                ) as receiver:
                    while messages := receiver.receive_messages(
                        max_message_count=100, max_wait_time=1
                    ):
                        own = False
                        for message in messages:
                            if str(message.message_id) in ids:
                                receiver.complete_message(message)
                                own = True
                            else:
                                receiver.abandon_message(message)
                        if not own:
                            break
            except (OperationTimeoutError, SessionCannotBeLockedError):
                pass


def _finish_inbox(factory: Factory, source: str, holder: str, now: datetime) -> None:
    connection = factory()
    try:
        while entry := inbox.claim(connection, holder=holder, now=now, source=source):
            inbox.complete(connection.cursor(), entry, status="rejected", now=now)
            connection.commit()
    finally:
        connection.close()


def _finish_outbox(admin: Factory, factory: Factory, source: str, now: datetime) -> None:
    connection = admin()
    try:
        rows = (
            connection.cursor()
            .execute(
                "SELECT message_id FROM ops.outbox_entry "
                "WHERE source = ? AND status IN (N'pending', N'refused')",
                source,
            )
            .fetchall()
        )
    finally:
        connection.close()
    for (message_id,) in rows:
        connection = factory()
        try:
            outbox.close(connection, str(message_id), outcome="closed:test", now=now)
        finally:
            connection.close()


def _cleanup(case: PartnerRequestFlow) -> None:
    case.local.close()
    case.cloud.close()
    sources = {case.local_source, case.exchange_source}
    with ExitStack() as cleanup:
        for (queue, session), ids in case.queues.items():
            cleanup.callback(_cleanup_queue, case.servicebus, queue, session, ids)
        for source in sources:
            if source == case.local_source:
                cleanup.callback(
                    _finish_outbox,
                    case.sql_admin,
                    case.local_connections["boundary-gateway"],
                    source,
                    case.clock.now() + timedelta(days=30),
                )
                cleanup.callback(
                    _finish_inbox,
                    case.cloud_connections["exchange-relay"],
                    source,
                    case.holder,
                    case.clock.now() + timedelta(days=30),
                )
            else:
                cleanup.callback(
                    _finish_outbox,
                    case.cloud_admin,
                    case.cloud_connections["exchange-relay"],
                    source,
                    case.clock.now() + timedelta(days=30),
                )
                cleanup.callback(
                    _finish_inbox,
                    case.local_connections["boundary-gateway"],
                    source,
                    case.holder,
                    case.clock.now() + timedelta(days=30),
                )
        cleanup.callback(
            dispatcher.release_lease, case.local_connections["boundary-gateway"], case.holder
        )
        cleanup.callback(
            dispatcher.release_lease, case.cloud_connections["exchange-relay"], case.holder
        )
        connection = case.cloud_admin()
        try:
            cursor = connection.cursor()
            for partner, request in case.requests.items():
                cursor.execute(
                    "EXEC sys.sp_set_session_context @key=N'partner', @value=?",
                    partner,
                )
                cursor.execute(
                    "DELETE FROM xs.partner_request_transition WHERE request_ref = ?",
                    request.request_ref,
                )
                cursor.execute(
                    "DELETE FROM xs.partner_request WHERE request_ref = ?",
                    request.request_ref,
                )
            connection.commit()
        finally:
            connection.close()


def test_partner_reads_and_answers_only_its_requests(
    partner_request_flow: PartnerRequestFlow,
) -> None:
    case = partner_request_flow
    for index in range(2):
        _create_request(case, index)
    _handoff_requests(case)

    headers = {"Authorization": "Bearer " + _token(case, 0)}
    response = case.client.get("/partner/v1/requests", headers=headers)
    assert response.status_code == 200
    assert [item["requestRef"] for item in response.json()] == [
        case.requests[case.partitions[0]].request_ref
    ]
    other_response = case.client.get(
        "/partner/v1/requests",
        headers={"Authorization": "Bearer " + _token(case, 1)},
    )
    assert other_response.status_code == 200
    assert [item["requestRef"] for item in other_response.json()] == [
        case.requests[case.partitions[1]].request_ref
    ]

    request = case.requests[case.partitions[0]]
    accepted = case.client.post(
        f"/partner/v1/requests/{request.request_ref}/responses",
        headers=headers,
        json={"answer": "accepted"},
    )
    assert accepted.status_code == 200
    assert accepted.json() == {"requestRef": request.request_ref, "state": "Accepted"}
    second_answer = case.client.post(
        f"/partner/v1/requests/{request.request_ref}/responses",
        headers=headers,
        json={"answer": "declined"},
    )
    assert second_answer.status_code == 409
    assert second_answer.json()["type"].endswith("refused:request-closed")
    foreign_answer = case.client.post(
        f"/partner/v1/requests/{request.request_ref}/responses",
        headers={"Authorization": "Bearer " + _token(case, 1)},
        json={"answer": "accepted"},
    )
    assert foreign_answer.status_code == 404

    declined_request = case.requests[case.partitions[1]]
    declined = case.client.post(
        f"/partner/v1/requests/{declined_request.request_ref}/responses",
        headers={"Authorization": "Bearer " + _token(case, 1)},
        json={"answer": "declined"},
    )
    assert declined.status_code == 200
    assert declined.json() == {
        "requestRef": declined_request.request_ref,
        "state": "Refused",
    }
    declined_audit = _cloud_rows(
        case,
        "SELECT event_type, actor, outcome FROM log.audit_record "
        "WHERE correlation_id = ? AND event_type = N'action.refused'",
        _request_correlation(case, declined_request.request_ref),
    )
    assert len(declined_audit) == 1
    assert declined_audit[0][0] == "action.refused"
    assert json.loads(declined_audit[0][1]) == {"type": "system", "ref": case.partitions[1]}
    assert declined_audit[0][2] == "refused"
    _dispatch_report(case, case.exchange_source, declined_request.request_ref)
    _receive_report(case, case.partitions[1], case.exchange_source)
    assert _local_request_state(case, case.partitions[1]) == "Refused"

    cloud_transitions = _cloud_rows(
        case,
        "SELECT report_sequence, to_state, actor, partner FROM xs.partner_request_transition "
        "WHERE request_ref = ?",
        request.request_ref,
        partner=case.partitions[0],
    )
    assert len(cloud_transitions) == 1
    assert tuple(cloud_transitions[0]) == (
        1,
        "Accepted",
        case.partitions[0],
        case.partitions[0],
    )
    audit = _cloud_rows(
        case,
        "SELECT chain_id, event_type, actor, occurred_at, to_state, report_sequence "
        "FROM log.audit_record WHERE correlation_id = ? AND event_type = N'action.accepted'",
        _request_correlation(case, request.request_ref),
    )
    assert len(audit) == 1
    assert audit[0][0] == "unit:partner-exchange"
    assert audit[0][1] == "action.accepted"
    assert json.loads(audit[0][2]) == {"type": "system", "ref": case.partitions[0]}
    assert tuple(audit[0][4:]) == ("Accepted", 1)

    _dispatch_report(case, case.exchange_source, request.request_ref)
    _receive_report(case, case.partitions[0], case.exchange_source)
    assert _local_request_state(case, case.partitions[0]) == "Accepted"


def test_lost_final_report_is_recovered_by_periodic_report(
    partner_request_flow: PartnerRequestFlow,
) -> None:
    case = partner_request_flow
    request = _create_request(case, 0)
    _handoff_requests(case)
    response = case.client.post(
        f"/partner/v1/requests/{request.request_ref}/responses",
        headers={"Authorization": "Bearer " + _token(case, 0)},
        json={"answer": "accepted"},
    )
    assert response.status_code == 200
    original = _cloud_rows(
        case,
        "SELECT occurred_at FROM log.audit_record WHERE correlation_id = ? "
        "AND event_type = N'action.accepted'",
        _request_correlation(case, request.request_ref),
    )[0][0]

    transition_id = _dispatch_report(case, case.exchange_source, request.request_ref)
    _lost_report(case, transition_id, case.partitions[0])
    assert _local_request_state(case, case.partitions[0]) == "Requested"

    assert (
        periodic_report(
            connection_factory=case.cloud_connections["exchange-relay"],
            catalogue=case.config.catalogue,
            clock=case.clock,
            partner=case.partitions[0],
            source=case.exchange_source,
        )
        == 1
    )
    _dispatch_report(case, case.exchange_source, request.request_ref)
    _receive_report(case, case.partitions[0], case.exchange_source)
    assert _local_request_state(case, case.partitions[0]) == "Accepted"
    connection = case.sql_admin()
    try:
        recovered = (
            connection.cursor()
            .execute(
                "SELECT occurred_at, late_entry, actor FROM log.audit_record "
                "WHERE action_id = ? AND event_type = N'action.accepted'",
                request.action_id,
            )
            .fetchall()
        )
    finally:
        connection.close()
    assert len(recovered) == 1
    assert recovered[0][0] == original
    assert recovered[0][1] is True
    assert json.loads(recovered[0][2]) == {"type": "system", "ref": case.partitions[0]}

    case.clock.advance(timedelta(seconds=1))
    assert (
        periodic_report(
            connection_factory=case.cloud_connections["exchange-relay"],
            catalogue=case.config.catalogue,
            clock=case.clock,
            partner=case.partitions[0],
            source=case.exchange_source,
        )
        == 1
    )
    _dispatch_report(case, case.exchange_source, request.request_ref)
    _receive_report(case, case.partitions[0], case.exchange_source)
    assert _local_request_state(case, case.partitions[0]) == "Accepted"
    connection = case.sql_admin()
    try:
        accepted = (
            connection.cursor()
            .execute(
                "SELECT occurred_at, late_entry, actor FROM log.audit_record "
                "WHERE action_id = ? AND event_type = N'action.accepted'",
                request.action_id,
            )
            .fetchall()
        )
    finally:
        connection.close()
    assert len(accepted) == 1
    assert tuple(accepted[0]) == tuple(recovered[0])


def test_expired_request_is_reported_and_cannot_be_answered(
    partner_request_flow: PartnerRequestFlow,
) -> None:
    case = partner_request_flow
    request = _create_request(case, 0, expiry=timedelta(seconds=5))
    _handoff_requests(case)
    case.clock.advance(timedelta(seconds=6))
    assert (
        expire_requests(
            connection_factory=case.cloud_connections["exchange-relay"],
            writer=AuditWriter(case.clock),
            catalogue=case.config.catalogue,
            clock=case.clock,
            partner=case.partitions[0],
            source=case.exchange_source,
        )
        == 1
    )
    assert (
        expire_requests(
            connection_factory=case.cloud_connections["exchange-relay"],
            writer=AuditWriter(case.clock),
            catalogue=case.config.catalogue,
            clock=case.clock,
            partner=case.partitions[0],
        )
        == 0
    )
    expiry_audit = _cloud_rows(
        case,
        "SELECT event_type, actor, outcome FROM log.audit_record "
        "WHERE correlation_id = ? AND event_type = N'action.expired'",
        _request_correlation(case, request.request_ref),
    )
    assert len(expiry_audit) == 1
    assert expiry_audit[0][0] == "action.expired"
    assert json.loads(expiry_audit[0][1]) == {"type": "workload", "ref": "exchange-relay"}
    assert expiry_audit[0][2] == "expired"
    _dispatch_report(case, case.exchange_source, request.request_ref)
    _receive_report(case, case.partitions[0], case.exchange_source)
    assert _local_request_state(case, case.partitions[0]) == "Expired"

    refused = case.client.post(
        f"/partner/v1/requests/{request.request_ref}/responses",
        headers={"Authorization": "Bearer " + _token(case, 0)},
        json={"answer": "accepted"},
    )
    assert refused.status_code == 409
    assert refused.json()["type"].endswith("refused:expired")
