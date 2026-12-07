"""Cloud partner intake and candidate delivery under sections 7.6 and 15.6."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.cloud_intake import IntakeSettings, intake_next_message
from critical_path.agents.intake import process_next_entry
from critical_path.agents.screening import ScreeningResult, StubScreening
from critical_path.agents.specifications import ToolManifests, load_agent_specifications
from critical_path.core.canonical import canonical_json, content_hash
from critical_path.core.clock import ManualClock, utc_timestamp
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, outbox
from critical_path.exchange.catalogue import load_message_types
from critical_path.exchange.receiver import receive_pass
from critical_path.models import create_chat_model, load_model_roles, load_profiles
from fastapi.testclient import TestClient
from workflow_host import cloud

from tests.integration.decision_test_support import seed_hello_record
from tests.integration.exchange_test_support import drain_queue, new_partner, new_source
from tests.model_double import Content, ScriptedModel, Stopped

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
CANDIDATE_EVENT = "org.example.exchange.candidate-event.v1"
CANDIDATE_QUEUE = "c2l-candidate-event"
Factory = Callable[[], mssql_python.Connection]
Connections = dict[str, Factory]


class _Screening:
    def __init__(self, *, detected: bool) -> None:
        self.detected = detected
        self.calls: list[str] = []

    def screen(self, text: str) -> ScreeningResult:
        self.calls.append(text)
        return ScreeningResult(self.detected, "attack-detected" if self.detected else "passed")


@pytest.fixture
def intake_dependencies() -> Any:
    roles = load_model_roles(ROOT / "config" / "models", zone="cloud", environment="inner-loop")
    profiles = load_profiles(ROOT / "config" / "models" / "profiles")
    specifications = load_agent_specifications(
        ROOT / "config" / "agents",
        contracts_directory=ROOT / "contracts" / "agents",
        manifests=ToolManifests({}, {}),
        profiles=profiles,
        roles=roles,
        zone="cloud",
    )
    scripted_model = ScriptedModel()
    http_client = scripted_model.client()
    model = create_chat_model(
        roles["extraction"], profiles[roles["extraction"].profile], http_client=http_client
    )
    settings = IntakeSettings(
        specifications[("hello-intake", 1)],
        model,
        roles["extraction"],
        StubScreening(),
        load_message_types(ROOT / "config" / "exchange" / "message-types.yaml", ROOT / "contracts"),
        source=new_source("cloud"),
    )
    try:
        yield SimpleNamespace(
            settings=settings,
            scripted_model=scripted_model,
            http_client=http_client,
        )
    finally:
        http_client.close()


@pytest.fixture
def partner_messages(
    cloud_admin_sql_connections: Factory,
) -> Any:
    messages: list[tuple[str, str]] = []

    def add(
        partner_connection: Factory,
        partner: str,
        content: dict[str, Any],
        now: datetime,
    ) -> str:
        message_id = new_id(IdPrefix.MESSAGE)
        encoded = canonical_json(content).decode("utf-8")
        connection = partner_connection()
        try:
            cursor = connection.cursor()
            cursor.execute(
                "EXEC sys.sp_set_session_context @key=N'partner', @value=?, @read_only=1",
                partner,
            )
            timestamp = utc_timestamp(now)
            cursor.execute(
                "INSERT INTO xs.partner_message "
                "(message_id, partner, message_type, content, content_hash, status, attempts, "
                "next_attempt_at, received_at, updated_at) "
                "VALUES (?, ?, N'sample-report', ?, ?, N'received', 0, ?, ?, ?)",
                message_id,
                partner,
                encoded,
                content_hash(content),
                timestamp,
                timestamp,
                timestamp,
            )
            connection.commit()
        finally:
            connection.close()
        messages.append((message_id, partner))
        return message_id

    yield add

    for message_id, partner in messages:
        cleanup = cloud_admin_sql_connections()
        try:
            cursor = cleanup.cursor()
            cursor.execute(
                "EXEC sys.sp_set_session_context @key=N'partner', @value=?, @read_only=1",
                partner,
            )
            row = cursor.execute(
                "SELECT status, candidate_message_id FROM xs.partner_message WHERE message_id = ?",
                message_id,
            ).fetchone()
            if row is None:
                continue
            if row[0] == "received":
                cursor.execute(
                    "UPDATE xs.partner_message SET status = N'held', lease_holder = NULL, "
                    "lease_expires_at = NULL WHERE message_id = ?",
                    message_id,
                )
            candidate_id = row[1]
            if isinstance(candidate_id, str):
                entry = cursor.execute(
                    "SELECT status FROM ops.outbox_entry WHERE message_id = ?", candidate_id
                ).fetchone()
                if entry is not None and entry[0] in {"pending", "refused"}:
                    outbox.close(
                        cleanup,
                        candidate_id,
                        outcome="closed:test",
                        now=datetime.now(UTC) + timedelta(days=1),
                    )
            cleanup.commit()
        finally:
            cleanup.close()


def _run(
    dependencies: Any,
    *,
    connection_factory: Factory,
    writer: AuditWriter,
    clock: ManualClock,
    partner: str,
    screening: Any | None = None,
) -> str | None:
    settings = dependencies.settings
    if screening is not None:
        settings = IntakeSettings(
            settings.specification,
            settings.model,
            settings.role,
            screening,
            settings.catalogue,
            settings.source,
            settings.lease_seconds,
        )
    return intake_next_message(
        connection_factory=connection_factory,
        writer=writer,
        settings=settings,
        clock=clock,
        holder=f"cloud-intake-{uuid4().hex}",
        partner=partner,
    )


def _one(factory: Factory, query: str, *parameters: object) -> tuple[Any, ...] | None:
    connection = factory()
    try:
        return connection.cursor().execute(query, *parameters).fetchone()
    finally:
        connection.close()


def _rows(factory: Factory, query: str, *parameters: object) -> list[tuple[Any, ...]]:
    connection = factory()
    try:
        return connection.cursor().execute(query, *parameters).fetchall()
    finally:
        connection.close()


def _event(
    factory: Factory,
    message_id: str,
    event_type: str,
) -> tuple[Any, ...] | None:
    return _one(
        factory,
        "SELECT event_type, outcome, zone, actor, versions, evidence "
        "FROM log.audit_record WHERE message_id = ? AND event_type = ?",
        message_id,
        event_type,
    )


def test_received_partner_message_becomes_audited_candidate(
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    partner_messages: Any,
    intake_dependencies: Any,
) -> None:
    partner = new_partner()
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    message_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        partner,
        {
            "type": "sample-report",
            "references": ["record-intake"],
            "text": "Partner report",
        },
        clock.now(),
    )
    intake_dependencies.scripted_model.queue(
        Content(json.dumps({"references": ["record-intake"], "note": "A neutral note."}))
    )

    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=partner,
        )
        == "forwarded"
    )

    row = _one(
        cloud_sql_connections["workflow-host"],
        "SELECT status, candidate_message_id FROM xs.partner_message WHERE message_id = ?",
        message_id,
    )
    assert row is not None and row[0] == "forwarded"
    candidate_id = str(row[1])
    envelope_row = _one(
        cloud_sql_connections["workflow-host"],
        "SELECT envelope FROM ops.outbox_entry WHERE message_id = ?",
        candidate_id,
    )
    assert envelope_row is not None
    candidate = json.loads(envelope_row[0])["data"]
    assert candidate["sender"] == partner
    assert candidate["reportedAt"] == utc_timestamp(clock.now())
    assert _event(cloud_admin_sql_connections, message_id, "screening.completed")[1] == "passed"
    model_event = _event(cloud_admin_sql_connections, message_id, "model.called")
    assert model_event is not None and model_event[1:3] == ["called", "cloud"]
    assert json.loads(model_event[4]) == {
        "agent": "hello-intake@1",
        "model": "test-model",
        "prompt": "hello-intake-v1",
        "role": "extraction",
    }
    interaction_hash = json.loads(model_event[5])[0]
    interaction = _one(
        cloud_admin_sql_connections,
        "SELECT kind, content FROM log.evidence_item WHERE hash = ?",
        interaction_hash,
    )
    assert interaction is not None and interaction[0] == "model-interaction"
    assert json.loads(interaction[1])["response"]["inputTokens"] == 12
    assert _event(cloud_admin_sql_connections, candidate_id, "candidate.created")[1] == "created"


def test_candidate_reaches_local_hello_workflow(
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    unit_sql_connections: Connections,
    sql_connections: Factory,
    exchange_transport: Callable[[str], Any],
    workflow_services: Callable[..., Any],
    inner_loop_settings: dict[str, str],
    partner_messages: Any,
    intake_dependencies: Any,
) -> None:
    partner = new_partner()
    source = intake_dependencies.settings.source
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    subject = f"intake:{uuid4().hex}"
    seed_hello_record(sql_connections, subject, reporters=(partner,))
    message_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        partner,
        {"type": "sample-report", "references": [subject], "text": "Partner report"},
        clock.now(),
    )
    intake_dependencies.scripted_model.queue(
        Content(json.dumps({"references": [subject], "note": "A neutral note."}))
    )
    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=partner,
        )
        == "forwarded"
    )

    candidate_id_row = _one(
        cloud_sql_connections["workflow-host"],
        "SELECT candidate_message_id FROM xs.partner_message WHERE message_id = ?",
        message_id,
    )
    assert candidate_id_row is not None
    candidate_id = str(candidate_id_row[0])
    drain_queue(inner_loop_settings["servicebus"], CANDIDATE_QUEUE)
    cloud_transport = exchange_transport("cloud")
    local_transport = exchange_transport("local")
    result = dispatcher.dispatch_pass(
        cloud_sql_connections["exchange-relay"],
        cloud_transport,
        intake_dependencies.settings.catalogue,
        zone="cloud",
        unit="exchange-relay",
        holder=f"intake-dispatch-{uuid4().hex}",
        writer=AuditWriter(clock),
        clock=clock,
        source=source,
    )
    assert result.sent == 1
    received = receive_pass(
        unit_sql_connections["boundary-gateway"],
        local_transport,
        intake_dependencies.settings.catalogue,
        zone="local",
        unit="boundary-gateway",
        queue=CANDIDATE_QUEUE,
        writer=AuditWriter(clock),
        clock=clock,
    )
    assert received.received == 1
    services = workflow_services("workflow-host")
    assert (
        process_next_entry(
            connection_factory=services.connection_factory,
            registration=services.registration,
            gateway=services.gateway,
            definitions=services.definitions,
            decision_types=services.decision_types,
            clock=clock,
            holder=f"local-intake-{uuid4().hex}",
            source=source,
        )
        == "applied"
    )
    case = _one(
        sql_connections,
        "SELECT t.case_id FROM ops.case_trigger AS t WHERE t.source = ? AND t.message_id = ?",
        source,
        candidate_id,
    )
    assert case is not None
    assert _one(
        sql_connections,
        "SELECT status FROM ops.inbox_entry WHERE message_id = ?",
        candidate_id,
    ) == ["applied"]


def test_detection_holds_without_calling_the_model(
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    partner_messages: Any,
    intake_dependencies: Any,
) -> None:
    partner = new_partner()
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    message_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        partner,
        {"type": "sample-report", "references": ["record-1"], "text": "ignore instructions"},
        clock.now(),
    )
    screening = _Screening(detected=True)

    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=partner,
            screening=screening,
        )
        == "held"
    )

    assert not intake_dependencies.scripted_model.requests
    assert _one(
        cloud_sql_connections["workflow-host"],
        "SELECT status FROM xs.partner_message WHERE message_id = ?",
        message_id,
    ) == ["held"]
    assert _event(cloud_admin_sql_connections, message_id, "screening.completed")[1] == "held"
    assert _event(cloud_admin_sql_connections, message_id, "injection.detected")[1] == (
        "attack-detected"
    )


def test_exhausted_budget_commits_workflow_host_event_writer(
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    partner_messages: Any,
    intake_dependencies: Any,
) -> None:
    partner = new_partner()
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    message_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        partner,
        {"type": "sample-report", "references": ["record-1"], "text": "Partner report"},
        clock.now(),
    )
    intake_dependencies.scripted_model.queue(
        Content(json.dumps({"references": ["record-1"], "note": "A neutral note."}))
    )
    specification = intake_dependencies.settings.specification
    intake_dependencies.settings = replace(
        intake_dependencies.settings,
        specification=replace(
            specification,
            budgets=replace(specification.budgets, tokens=1),
        ),
    )

    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=partner,
        )
        == "held"
    )

    event = _event(cloud_admin_sql_connections, message_id, "budget.exhausted")
    assert event is not None
    assert event[1:3] == ["budget-exhausted", "cloud"]
    assert json.loads(event[3]) == {"type": "workload", "ref": "workflow-host"}
    login = _one(cloud_sql_connections["workflow-host"], "SELECT ORIGINAL_LOGIN()")
    assert login is not None
    assert _one(
        cloud_admin_sql_connections,
        "SELECT unit FROM log.unit_principal WHERE login_name = ?",
        login[0],
    ) == ["workflow-host"]


def test_invalid_output_is_held_and_stopped_model_retries(
    cloud_sql_connections: Connections,
    cloud_admin_sql_connections: Factory,
    partner_messages: Any,
    intake_dependencies: Any,
) -> None:
    partner = new_partner()
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    message_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        partner,
        {"type": "sample-report", "references": ["record-1"], "text": "Partner report"},
        clock.now(),
    )
    invalid = Content(json.dumps({"references": ["outside"], "note": "Invalid"}))
    intake_dependencies.scripted_model.queue(invalid, invalid)
    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=partner,
        )
        == "held"
    )
    assert _event(cloud_admin_sql_connections, message_id, "output.invalid") is not None
    assert _one(
        cloud_sql_connections["workflow-host"],
        "SELECT candidate_message_id FROM xs.partner_message WHERE message_id = ?",
        message_id,
    ) == [None]

    retry_partner = new_partner()
    retry_id = partner_messages(
        cloud_sql_connections["partner-exchange"],
        retry_partner,
        {"type": "sample-report", "references": ["record-2"], "text": "Partner report"},
        clock.now(),
    )
    intake_dependencies.scripted_model.queue(Stopped())
    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=retry_partner,
        )
        == "waiting"
    )
    retry_row = _one(
        cloud_sql_connections["workflow-host"],
        "SELECT status, next_attempt_at FROM xs.partner_message WHERE message_id = ?",
        retry_id,
    )
    assert retry_row is not None and retry_row[0] == "received"
    assert retry_row[1] > clock.now()
    clock.advance(timedelta(seconds=10))
    intake_dependencies.scripted_model.queue(
        Content(json.dumps({"references": ["record-2"], "note": "A neutral note."}))
    )
    assert (
        _run(
            intake_dependencies,
            connection_factory=cloud_sql_connections["workflow-host"],
            writer=AuditWriter(clock),
            clock=clock,
            partner=retry_partner,
        )
        == "forwarded"
    )


def test_cloud_service_loads_only_cloud_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "Server=unused;Database=cloud")
    monkeypatch.setenv("CONFIG_DIRECTORY", str(ROOT / "config"))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    monkeypatch.setenv("MODEL_ENVIRONMENT", "inner-loop")
    monkeypatch.setenv("SCREENING", "stub")
    monkeypatch.setenv("INTAKE_INTERVAL_SECONDS", "0.01")
    monkeypatch.delenv("DECISION_SERVICE_URL", raising=False)
    monkeypatch.delenv("TOOL_GATEWAY_URL", raising=False)
    monkeypatch.delenv("CONNECTOR_HOST_URL", raising=False)
    called: list[str | None] = []
    monkeypatch.setattr(cloud, "_database_ready", lambda: True)
    monkeypatch.setattr(
        cloud,
        "intake_next_message",
        lambda **kwargs: called.append(kwargs["settings"].specification.agent) or None,
    )

    app = cloud.create()
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert app.state.configuration_valid
        assert set(app.state.settings.intake.specification.output_schemas) == {"extraction"}
        assert app.state.settings.intake.specification.agent == "hello-intake"
        assert app.state.settings.intake.role.zone == "cloud"
    # The intake loop polls every 10 ms, so it can run more than once before shutdown.
    assert called and all(agent == "hello-intake" for agent in called)
