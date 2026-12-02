"""Exercise gateway intake and workflow hand-over under sections 7.6 and 15.7."""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from boundary_gateway import app as gateway_app
from critical_path.agents.intake import process_next_entry
from critical_path.agents.outcomes import record_outcome
from critical_path.core.canonical import digest
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import envelope, inbox
from critical_path.exchange.dispatcher import DispatchResult
from critical_path.exchange.receiver import ReceiveResult, receive_pass
from critical_path.exchange.servicebus import ServiceBusTransport
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.exchange_config_support import ExchangeConfiguration, exchange_configuration
from tests.integration.exchange_test_support import drain_queue, new_partner, new_source
from tests.integration.workflow_test_support import WorkflowServices

pytestmark = pytest.mark.integration
Factory = Callable[[], mssql_python.Connection]
Connections = dict[str, Factory]
ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = "org.example.exchange.candidate-event.v1"
QUEUE = "c2l-candidate-event"


@dataclass
class GatewayCase:
    config: ExchangeConfiguration
    source: str
    subject: str
    holder: str
    clock: ManualClock
    local: ServiceBusTransport
    cloud: ServiceBusTransport
    message_ids: set[str] = field(default_factory=set)


def _rows(factory: Factory, query: str, *parameters: object) -> list[Any]:
    connection = factory()
    try:
        return connection.cursor().execute(query, *parameters).fetchall()
    finally:
        connection.close()


@pytest.fixture
def gateway_case(
    tmp_path: Path,
    inner_loop_settings: dict[str, str],
    exchange_transport: Callable[[str], ServiceBusTransport],
    unit_sql_connections: Connections,
) -> Iterator[GatewayCase]:
    """Finalise only this source's inbox entries under sections 7.6 and 15.7."""
    drain_queue(inner_loop_settings["servicebus"], QUEUE)
    case = GatewayCase(
        exchange_configuration(tmp_path, partner=new_partner()),
        new_source("cloud"),
        f"gateway:{uuid4().hex}",
        f"gateway-test-{uuid4().hex}",
        ManualClock(datetime.now(UTC).replace(microsecond=0)),
        exchange_transport("local"),
        exchange_transport("cloud"),
    )
    try:
        yield case
    finally:
        try:
            connection = unit_sql_connections["workflow-host"]()
            try:
                _finish_runs(connection, case)
                now = case.clock.now() + timedelta(days=1)
                while entry := inbox.claim(
                    connection, holder=case.holder, source=case.source, now=now
                ):
                    inbox.complete(connection.cursor(), entry, status="rejected", now=now)
                    connection.commit()
            finally:
                connection.close()
        finally:
            _cleanup_queue(inner_loop_settings["servicebus"], case.message_ids)


def _finish_runs(connection: mssql_python.Connection, case: GatewayCase) -> None:
    rows = (
        connection.cursor()
        .execute(
            "SELECT r.run_id, r.case_id FROM ops.run AS r "
            "JOIN ops.case_trigger AS t ON t.case_id = r.case_id "
            "WHERE t.source = ? AND NOT EXISTS "
            "(SELECT 1 FROM ops.run_outcome AS o WHERE o.run_id = r.run_id)",
            case.source,
        )
        .fetchall()
    )
    for run_id, case_id in rows:
        record_outcome(
            connection.cursor(),
            AuditWriter(case.clock),
            case.clock,
            run_id=str(run_id),
            case_id=str(case_id),
            decision_id=None,
            decision_type="hello-decision@1",
            workflow="hello-request@1",
            outcome="source-unavailable",
            input_snapshot_hash=None,
            trace=[],
        )
    connection.commit()


def _cleanup_queue(connection_string: str, message_ids: set[str]) -> None:
    with ServiceBusClient.from_connection_string(connection_string) as client:
        for subqueue in (None, ServiceBusSubQueue.DEAD_LETTER):
            with client.get_queue_receiver(QUEUE, sub_queue=subqueue, max_wait_time=1) as receiver:
                while messages := receiver.receive_messages(max_message_count=100, max_wait_time=1):
                    own = False
                    for message in messages:
                        if str(message.message_id) in message_ids:
                            receiver.complete_message(message)
                            own = True
                        else:
                            receiver.abandon_message(message)
                    if not own:
                        break


def _send(case: GatewayCase, *, references: Any = None) -> dict[str, Any]:
    message = envelope.build(
        case.config.catalogue.type(CANDIDATE),
        catalogue=case.config.catalogue,
        source=case.source,
        data={
            "references": [case.subject] if references is None else references,
            "sender": case.config.partner,
            "reportedAt": utc_timestamp(case.clock.now()),
        },
        correlation_id=new_id(IdPrefix.CORRELATION),
        time=case.clock.now(),
    )
    case.message_ids.add(message["id"])
    case.cloud.send(
        QUEUE,
        message_id=message["id"],
        body=envelope.encode(message),
        correlation_id=message["correlationid"],
    )
    return message


def _receive(case: GatewayCase, factory: Factory, transport: Any = None) -> ReceiveResult:
    return receive_pass(
        factory,
        transport or case.local,
        case.config.catalogue,
        zone="local",
        unit="boundary-gateway",
        queue=QUEUE,
        writer=AuditWriter(case.clock),
        clock=case.clock,
        on_security_event=gateway_app._security_event,
    )


def _process(case: GatewayCase, services: WorkflowServices, validation: Any = None) -> str | None:
    return process_next_entry(
        connection_factory=services.connection_factory,
        registration=services.registration,
        gateway=validation or services.gateway,
        definitions=services.definitions,
        decision_types=services.decision_types,
        clock=case.clock,
        holder=case.holder,
        source=case.source,
    )


def _assert_one_case(factory: Factory, case: GatewayCase, message: dict[str, Any]) -> str:
    rows = _rows(
        factory,
        "SELECT c.case_id, c.correlation_id, t.data_class, t.restrictions "
        "FROM ops.[case] AS c JOIN ops.case_trigger AS t ON t.case_id = c.case_id "
        "WHERE t.source = ? AND t.message_id = ?",
        case.source,
        message["id"],
    )
    assert len(rows) == 1
    case_id, correlation_id, data_class, restrictions = rows[0]
    assert correlation_id == message["correlationid"]
    assert data_class == case.config.catalogue.type(CANDIDATE).data_class
    assert json.loads(restrictions) == list(case.config.catalogue.type(CANDIDATE).restrictions)
    assert _rows(
        factory,
        "SELECT COUNT(*) FROM ops.run WHERE case_id = ?",
        case_id,
    ) == [[1]]
    assert _rows(
        factory,
        "SELECT o.outcome FROM ops.run_outcome AS o "
        "JOIN ops.run AS r ON r.run_id = o.run_id WHERE r.case_id = ?",
        case_id,
    ) == [["proposal"]]
    assert _rows(
        factory,
        "SELECT COUNT(*) FROM ops.workflow_checkpoint AS cp "
        "JOIN ops.run AS r ON r.run_id = cp.run_id WHERE r.case_id = ?",
        case_id,
    ) == [[0]]
    assert _rows(
        factory,
        "SELECT COUNT(*) FROM log.audit_record WHERE case_id = ? AND event_type = N'case.opened'",
        case_id,
    ) == [[1]]
    return str(case_id)


def test_candidate_receipt_hands_over_labelled_trigger_once(
    gateway_case: GatewayCase,
    workflow_services: Callable[..., WorkflowServices],
    rules_only_configuration: Path,
    unit_sql_connections: Connections,
    decision_log_writers: dict[str, tuple[str, str]],
    sql_connections: Factory,
) -> None:
    """Only a validated gateway receipt opens a case, sections 7.6 and 15.7."""
    case = gateway_case
    services = workflow_services("workflow-host", rules_only_configuration)
    seed_hello_record(sql_connections, case.subject, reporters=(case.config.partner,))
    message = _send(case)
    assert _receive(case, unit_sql_connections["boundary-gateway"]) == ReceiveResult(1, 0, 0, 0)
    stored = _rows(
        sql_connections,
        "SELECT received_by, status, data_class, restrictions, message "
        "FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        case.source,
        message["id"],
    )
    assert len(stored) == 1
    assert stored[0][:3] == [decision_log_writers["boundary-gateway"][0], "received", "DC2"]
    assert json.loads(stored[0][3]) == []
    assert json.loads(stored[0][4]) == message
    assert _rows(
        sql_connections,
        "SELECT zone, chain_id, outcome FROM log.audit_record "
        "WHERE message_id = ? AND event_type = N'exchange.received'",
        message["id"],
    ) == [["local", "unit:boundary-gateway", "received"]]
    assert _rows(
        sql_connections,
        "SELECT COUNT(*) FROM ops.case_trigger WHERE source = ?",
        case.source,
    ) == [[0]]
    assert _process(case, services) == "applied"
    _assert_one_case(sql_connections, case, message)
    assert _process(case, services) is None
    assert _rows(
        sql_connections,
        "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        case.source,
        message["id"],
    ) == [["applied"]]


def test_crash_after_receipt_redelivers_duplicate_with_one_case(
    gateway_case: GatewayCase,
    workflow_services: Callable[..., WorkflowServices],
    rules_only_configuration: Path,
    unit_sql_connections: Connections,
    sql_connections: Factory,
) -> None:
    """A lost queue completion cannot repeat the effect, sections 7.6 and 15.7."""
    case = gateway_case
    services = workflow_services("workflow-host", rules_only_configuration)
    seed_hello_record(sql_connections, case.subject, reporters=(case.config.partner,))
    message = _send(case)

    class FailCompletionOnce:
        failed = False

        def receive(self, queue: str, **kwargs: Any) -> list[Any]:
            return case.local.receive(queue, **kwargs)

        def complete(self, received: Any) -> None:
            if not self.failed:
                self.failed = True
                case.local.abandon(received)
                raise ContentFreeError("exchange-unavailable")
            case.local.complete(received)

    transport = FailCompletionOnce()
    with pytest.raises(ContentFreeError, match="exchange-unavailable"):
        _receive(case, unit_sql_connections["boundary-gateway"], transport)
    assert transport.failed
    assert _rows(
        sql_connections,
        "SELECT status FROM ops.inbox_entry WHERE source = ? AND message_id = ?",
        case.source,
        message["id"],
    ) == [["received"]]
    assert _process(case, services) == "applied"
    assert _receive(case, unit_sql_connections["boundary-gateway"], transport) == ReceiveResult(
        0, 1, 0, 0
    )
    assert _process(case, services) is None
    _assert_one_case(sql_connections, case, message)
    assert _rows(
        sql_connections,
        "SELECT event_type, COUNT(*) FROM log.audit_record WHERE message_id = ? "
        "AND event_type IN (N'exchange.received', N'exchange.duplicate') GROUP BY event_type "
        "ORDER BY event_type",
        message["id"],
    ) == [["exchange.duplicate", 1], ["exchange.received", 1]]


def test_validation_unavailable_dead_letters_after_five_attempts(
    gateway_case: GatewayCase,
    workflow_services: Callable[..., WorkflowServices],
    rules_only_configuration: Path,
    unit_sql_connections: Connections,
    sql_connections: Factory,
) -> None:
    """Validation retries happen after queue settlement, sections 7.6 and 15.7."""
    case = gateway_case
    services = workflow_services("workflow-host", rules_only_configuration)
    message = _send(case)
    assert _receive(case, unit_sql_connections["boundary-gateway"]) == ReceiveResult(1, 0, 0, 0)

    class Unavailable:
        calls = 0

        def validate(self, *_args: Any) -> Any:
            self.calls += 1
            raise ContentFreeError("validation-unavailable")

    unavailable = Unavailable()
    for attempt in range(1, 6):
        expected = "dead-lettered" if attempt == 5 else "received"
        assert _process(case, services, unavailable) == expected
        rows = _rows(
            sql_connections,
            "SELECT status, attempts, next_attempt_at FROM ops.inbox_entry "
            "WHERE source = ? AND message_id = ?",
            case.source,
            message["id"],
        )
        assert len(rows) == 1
        assert rows[0][:2] == [expected, attempt]
        if attempt < 5:
            assert _process(case, services, unavailable) is None
            due = rows[0][2]
            assert due > case.clock.now()
            case.clock.advance(due - case.clock.now())
    assert unavailable.calls == 5
    assert _process(case, services, unavailable) is None
    assert _rows(
        sql_connections,
        "SELECT chain_id, outcome FROM log.audit_record WHERE message_id = ? "
        "AND event_type = N'exchange.dead-lettered'",
        message["id"],
    ) == [["unit:workflow-host", "dead-lettered"]]
    assert _rows(
        sql_connections,
        "SELECT COUNT(*) FROM ops.case_trigger WHERE source = ?",
        case.source,
    ) == [[0]]


def test_inbound_refusal_security_log_has_no_message_content(
    gateway_case: GatewayCase,
    unit_sql_connections: Connections,
    sql_connections: Factory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Refusals log only event and code, never inbound content, section 7.6."""
    case = gateway_case
    marker = f"untrusted-content-{uuid4().hex}"
    message = _send(case, references=marker)
    body = envelope.encode(message)
    with caplog.at_level(logging.WARNING):
        assert _receive(case, unit_sql_connections["boundary-gateway"]) == ReceiveResult(0, 0, 1, 0)
    records = [record for record in caplog.records if "exchange.refused" in record.getMessage()]
    assert len(records) == 1
    assert marker not in caplog.text
    assert message["id"] not in caplog.text
    assert case.source not in caplog.text
    audit = _rows(
        sql_connections,
        "SELECT outcome, evidence FROM log.audit_record "
        "WHERE message_id = ? AND event_type = N'exchange.refused'",
        message["id"],
    )
    assert len(audit) == 1
    assert records[0].getMessage().split() == ["exchange.refused", audit[0][0]]
    assert json.loads(audit[0][1]) == [digest(body)]
    assert _rows(
        sql_connections,
        "SELECT COUNT(*) FROM ops.inbox_entry WHERE source = ?",
        case.source,
    ) == [[0]]


def test_create_without_settings_is_health_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """No configuration means health routes and no workers, section 15.5."""
    for name in gateway_app._SETTINGS:
        monkeypatch.delenv(name, raising=False)

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("A health-only gateway must not start workers or load configuration")

    for name in (
        "transport_from_environment",
        "_database_connection",
        "load_message_types",
        "load_release_contracts",
        "_receive_loop",
        "_dispatch_loop",
        "_report_loop",
    ):
        monkeypatch.setattr(gateway_app, name, unexpected)
    app = gateway_app.create()
    assert app.state.settings is None
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200


def test_inner_loop_configuration_loads_release_contracts_and_is_ready(
    monkeypatch: pytest.MonkeyPatch,
    inner_loop_settings: dict[str, str],
    unit_sql_connections: Connections,
    exchange_transport: Callable[[str], ServiceBusTransport],
) -> None:
    """Released catalogue and contracts make the local gateway ready, section 15.5."""
    for name in gateway_app._SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "fixture-managed")
    monkeypatch.setenv("SERVICEBUS_CONNECTION_STRING", inner_loop_settings["servicebus"])
    monkeypatch.setenv("CONFIG_DIRECTORY", str(ROOT / "config"))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    monkeypatch.setattr(
        gateway_app, "_database_connection", unit_sql_connections["boundary-gateway"]
    )
    monkeypatch.setattr(
        gateway_app, "transport_from_environment", lambda zone: exchange_transport(zone)
    )

    async def idle(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(gateway_app, "_receive_loop", idle)
    monkeypatch.setattr(gateway_app, "_dispatch_loop", idle)
    monkeypatch.setattr(gateway_app, "_report_loop", idle)
    settings, valid = gateway_app._configuration()
    assert valid and settings is not None
    assert settings.catalogue.type(CANDIDATE).direction == "cloud-to-local"
    assert set(settings.contracts) == {"partner-request@1", "notification-request@1"}
    app = gateway_app.create()
    assert app.state.settings is not None
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 200


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("DISPATCH_INTERVAL_SECONDS", "nan"),
        ("DISPATCH_INTERVAL_SECONDS", "0"),
        ("RECEIVE_INTERVAL_SECONDS", "nan"),
        ("RECEIVE_INTERVAL_SECONDS", "0"),
        ("REPORT_INTERVAL_SECONDS", "nan"),
        ("REPORT_INTERVAL_SECONDS", "0"),
        ("DATABASE_LOGIN_TIMEOUT_SECONDS", "-1"),
        ("DATABASE_LOGIN_TIMEOUT_SECONDS", "0"),
        ("FUTURE_TOLERANCE_SECONDS", "-1"),
        ("EXCHANGE_EVIDENCE_DAYS", "-1"),
        ("MAX_PROCESSING_ATTEMPTS", "-1"),
        ("MAX_PROCESSING_ATTEMPTS", "0"),
        ("UNMATCHED_HORIZON_DAYS", "-1"),
        ("EXCHANGE_CREDENTIAL", "unknown"),
        ("SERVICEBUS_CONNECTION_STRING", ""),
        ("CONFIG_DIRECTORY", "malformed-release"),
    ],
)
def test_invalid_configuration_prevents_readiness(
    monkeypatch: pytest.MonkeyPatch,
    inner_loop_settings: dict[str, str],
    tmp_path: Path,
    name: str,
    value: str,
) -> None:
    """Partial or invalid settings cannot start gateway workers, section 15.5."""
    for setting in gateway_app._SETTINGS:
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "fixture-managed")
    monkeypatch.setenv("SERVICEBUS_CONNECTION_STRING", inner_loop_settings["servicebus"])
    monkeypatch.setenv("CONFIG_DIRECTORY", str(ROOT / "config"))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    if value == "malformed-release":
        config = tmp_path / "config"
        shutil.copytree(ROOT / "config" / "exchange", config / "exchange")
        shutil.copytree(ROOT / "config" / "release-contracts", config / "release-contracts")
        (config / "release-contracts" / "partner-request-1.yaml").write_text(
            "invalid: true\n", encoding="utf-8"
        )
        value = str(config)
    monkeypatch.setenv(name, value)
    assert gateway_app._configuration() == (None, False)

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("Invalid configuration must not start workers or open resources")

    monkeypatch.setattr(gateway_app, "transport_from_environment", unexpected)
    monkeypatch.setattr(gateway_app, "_receive_loop", unexpected)
    monkeypatch.setattr(gateway_app, "_dispatch_loop", unexpected)
    monkeypatch.setattr(gateway_app, "_report_loop", unexpected)
    monkeypatch.setattr(gateway_app, "_database_ready", lambda: True)
    app = gateway_app.create()
    assert app.state.settings is None
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503


def test_worker_lifecycle_wires_passes_and_closes_after_work(
    monkeypatch: pytest.MonkeyPatch,
    inner_loop_settings: dict[str, str],
) -> None:
    """Workers share settings, drain reports and stop before closing, section 7.6."""
    for setting in gateway_app._SETTINGS:
        monkeypatch.delenv(setting, raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "fixture-managed")
    monkeypatch.setenv("SERVICEBUS_CONNECTION_STRING", inner_loop_settings["servicebus"])
    monkeypatch.setenv("CONFIG_DIRECTORY", str(ROOT / "config"))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    for name in (
        "DISPATCH_INTERVAL_SECONDS",
        "RECEIVE_INTERVAL_SECONDS",
        "REPORT_INTERVAL_SECONDS",
    ):
        monkeypatch.setenv(name, "60")
    settings, valid = gateway_app._configuration()
    assert valid and settings is not None
    app = gateway_app.create()
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
    security_events: list[tuple[str, str]] = []
    dead_letter_alerts: list[None] = []
    report_results = iter(("applied", "dead-lettered", None))

    class Transport:
        def __init__(self, name: str) -> None:
            self.name = name
            self.closed = False

        def close(self) -> None:
            self.closed = True
            calls.append((f"close:{self.name}", (), {}))

    receiver = Transport("receive")
    dispatcher = Transport("dispatch")
    transports = iter((receiver, dispatcher))

    def transport(zone: str) -> Transport:
        assert zone == "local"
        return next(transports)

    def dispatch(*args: Any, **kwargs: Any) -> DispatchResult:
        calls.append(("dispatch", args, kwargs))
        return DispatchResult(1, 0, 0, 0, 17.0)

    def receive(*args: Any, **kwargs: Any) -> ReceiveResult:
        calls.append(("receive", args, kwargs))
        return ReceiveResult(0, 0, 0, 0)

    def report(**kwargs: Any) -> str | None:
        calls.append(("report", (), kwargs))
        return next(report_results)

    def unmatched(*args: Any, **kwargs: Any) -> int:
        calls.append(("unmatched", args, kwargs))
        return 0

    def release(*args: Any, **kwargs: Any) -> None:
        calls.append(("release", args, kwargs))

    def security_event(event: str, code: str) -> None:
        security_events.append((event, code))

    def dead_letter_alert() -> None:
        dead_letter_alerts.append(None)

    monkeypatch.setattr(gateway_app, "transport_from_environment", transport)
    monkeypatch.setattr(gateway_app, "dispatch_pass", dispatch)
    monkeypatch.setattr(gateway_app, "receive_pass", receive)
    monkeypatch.setattr(gateway_app, "process_next_report", report)
    monkeypatch.setattr(gateway_app, "mark_unmatched", unmatched)
    monkeypatch.setattr(gateway_app, "release_lease", release)
    monkeypatch.setattr(gateway_app, "_security_event", security_event)
    monkeypatch.setattr(gateway_app, "_dead_letter_alert", dead_letter_alert)

    async def exercise() -> None:
        completed = asyncio.Event()

        async def wait_for_passes() -> None:
            while not (
                app.state.oldest_pending_seconds == 17.0
                and len([call for call in calls if call[0] == "receive"]) == len(settings.queues)
                and any(call[0] == "unmatched" for call in calls)
            ):
                await asyncio.sleep(0.01)
            completed.set()

        async with gateway_app._lifespan(app):
            await asyncio.wait_for(wait_for_passes(), timeout=5)
            assert completed.is_set()
            assert not receiver.closed and not dispatcher.closed
        assert receiver.closed and dispatcher.closed

    asyncio.run(exercise())
    dispatch_calls = [call for call in calls if call[0] == "dispatch"]
    assert len(dispatch_calls) == 1
    _, args, kwargs = dispatch_calls[0]
    assert args[:2] == (gateway_app._database_connection, dispatcher)
    assert args[2].message_types() == settings.catalogue.message_types()
    assert kwargs["contracts"] == settings.contracts
    assert (kwargs["zone"], kwargs["unit"]) == ("local", "boundary-gateway")
    assert kwargs["on_security_event"] is security_event
    holder = kwargs["holder"]
    receive_calls = [call for call in calls if call[0] == "receive"]
    assert {call[2]["queue"] for call in receive_calls} == set(settings.queues)
    for _, args, kwargs in receive_calls:
        assert args[:2] == (gateway_app._database_connection, receiver)
        assert (kwargs["zone"], kwargs["unit"]) == ("local", "boundary-gateway")
        assert kwargs["on_security_event"] is security_event
        assert kwargs["future_tolerance_seconds"] == settings.future_tolerance_seconds
        assert kwargs["evidence_days"] == settings.evidence_days
    report_calls = [call for call in calls if call[0] == "report"]
    assert len(report_calls) == 3
    for _, _, kwargs in report_calls:
        assert kwargs["connection_factory"] is gateway_app._database_connection
        assert kwargs["holder"] == holder
        assert kwargs["max_attempts"] == settings.max_attempts
        assert kwargs["on_security_event"] is security_event
    assert security_events == []
    assert dead_letter_alerts == [None]
    unmatched_calls = [call for call in calls if call[0] == "unmatched"]
    assert len(unmatched_calls) == 1
    assert unmatched_calls[0][1][0] is gateway_app._database_connection
    assert unmatched_calls[0][2]["horizon_days"] == settings.unmatched_horizon_days
    operations = [call[0] for call in calls]
    assert operations.index("unmatched") > max(
        index for index, name in enumerate(operations) if name == "report"
    )
    assert operations[-3:] == ["release", "close:receive", "close:dispatch"]
    assert calls[-3][1] == (gateway_app._database_connection, holder)
