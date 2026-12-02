"""Verify decision notification requests under sections 5.2, 7.5 and 7.8."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mssql_python
import pytest
import yaml
from critical_path.core.clock import SystemClock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import proposals
from critical_path.decisions.notifications import NotificationSettings, request_notification
from critical_path.exchange import outbox
from critical_path.exchange.release import load_release_contracts
from critical_path.telemetry.allowlist import Allowlist
from decision_service import app as decision_service_app
from fastapi.testclient import TestClient
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from tests.integration.decision_test_support import record_run_label
from tests.integration.exchange_config_support import exchange_configuration
from tests.integration.exchange_test_support import new_partner, new_source
from tests.integration.test_decision_service_protocol import _client, _FakeServices
from tests.integration.test_operational_decisions import (
    _ensure_citation_evidence,
    _new_case,
    _open_run,
    _proposal,
)

pytestmark = pytest.mark.integration
Connections = dict[str, Callable[[], mssql_python.Connection]]
MESSAGE_TYPE = "org.example.exchange.notification-request.v1"


@pytest.fixture
def notification_settings(
    tmp_path: Path,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[NotificationSettings]:
    """Isolate each producer and close its outbox entries under section 7.10."""
    config = exchange_configuration(tmp_path, partner=new_partner())
    settings = NotificationSettings(config.catalogue, config.contracts, new_source("local"))
    yield settings
    admin = sql_connections()
    try:
        rows = (
            admin.cursor()
            .execute(
                "SELECT message_id FROM ops.outbox_entry "
                "WHERE source = ? AND status IN ('pending', 'refused')",
                settings.source,
            )
            .fetchall()
        )
        admin.rollback()
    finally:
        admin.close()
    for row in rows:
        connection = unit_sql_connections["boundary-gateway"]()
        try:
            outbox.close(connection, str(row[0]), outcome="closed:test", now=datetime.now(UTC))
        finally:
            connection.close()


def _submit(
    units: Connections,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    settings: NotificationSettings | None,
    *,
    feasible: bool = True,
    expected_status: int = 200,
) -> tuple[str, str, str]:
    now = datetime.now(UTC)
    case_id = _new_case(units, now=now)
    connection = units["decision-service"]()
    try:
        run_id = _open_run(connection, case_id, decision_types[("hello-decision", 1)], now=now)
        record_run_label(units["tool-gateway"], run_id)
        submission = _proposal()
        if not feasible:
            submission["options"] = [submission["options"][1]]
        _ensure_citation_evidence(connection, run_id, submission)
        connection.commit()
    finally:
        connection.close()
    client = _client(units["decision-service"], decision_types)
    client.app.state.notifications = settings
    client.app.state.service_validator = _FakeServices()
    response = client.post(
        f"/internal/v1/runs/{run_id}/proposals",
        headers={"Authorization": "Bearer " + "workflow-host"},
        json=submission,
    )
    assert response.status_code == expected_status, response.text
    if expected_status != 200:
        return case_id, run_id, ""
    replay = client.post(
        f"/internal/v1/runs/{run_id}/proposals",
        headers={"Authorization": "Bearer " + "workflow-host"},
        json=submission,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json() == response.json()
    return case_id, run_id, response.json()["decisionId"]


def test_queued_decision_releases_notification(
    notification_settings: NotificationSettings,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    _, _, decision_id = _submit(unit_sql_connections, decision_types, notification_settings)
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        decision = cursor.execute(
            "SELECT state, deadline FROM ops.decision WHERE decision_id = ?", decision_id
        ).fetchone()
        assert decision[0] == "AwaitingDecision"
        deadline = decision[1].replace(tzinfo=UTC)
        rows = cursor.execute(
            "SELECT recipient, status, envelope, expires_at FROM ops.outbox_entry WHERE source = ?",
            notification_settings.source,
        ).fetchall()
        assert len(rows) == 1
        recipient, status, raw_envelope, expires_at = rows[0]
        assert (recipient, status) == ("notification-service", "pending")
        envelope = json.loads(raw_envelope)
        assert envelope["type"] == MESSAGE_TYPE
        assert envelope["data"] == {
            "recipient": "HelloApprover",
            "decisionId": decision_id,
            "deadline": utc_timestamp(deadline),
        }
        assert datetime.fromisoformat(envelope["expiresat"].replace("Z", "+00:00")) == deadline
        assert expires_at.replace(tzinfo=UTC) == deadline
        reference = cursor.execute(
            "SELECT local_object, recipient, message_type FROM ops.released_reference "
            "WHERE reference = ?",
            decision_id,
        ).fetchone()
        assert tuple(reference) == (decision_id, "notification-service", MESSAGE_TYPE)
    finally:
        connection.close()


@pytest.mark.parametrize("enabled,feasible", [(True, False), (False, True)])
def test_no_request_for_escalation_or_disabled_setting(
    notification_settings: NotificationSettings,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    enabled: bool,
    feasible: bool,
) -> None:
    _, _, decision_id = _submit(
        unit_sql_connections,
        decision_types,
        notification_settings if enabled else None,
        feasible=feasible,
    )
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        state = cursor.execute(
            "SELECT state FROM ops.decision WHERE decision_id = ?", decision_id
        ).fetchone()[0]
        assert state == ("AwaitingDecision" if feasible else "Escalated")
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.outbox_entry WHERE source = ?",
                notification_settings.source,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.outbox_entry "
                "WHERE JSON_VALUE(envelope, '$.data.decisionId') = ?",
                decision_id,
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.released_reference WHERE reference = ?", decision_id
            ).fetchone()[0]
            == 0
        )
    finally:
        connection.close()


def test_refused_request_keeps_decision_queued(
    tmp_path: Path,
    notification_settings: NotificationSettings,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lists_path = tmp_path / "release-contracts" / "code-lists.yaml"
    lists = yaml.safe_load(lists_path.read_text(encoding="utf-8"))
    lists["codeLists"]["notification-recipients"] = ["AnotherApprover"]
    lists_path.write_text(yaml.safe_dump(lists), encoding="utf-8")
    settings = NotificationSettings(
        notification_settings.catalogue,
        load_release_contracts(lists_path.parent, notification_settings.catalogue),
        notification_settings.source,
    )
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    monkeypatch.setattr(proposals._logs, "get_logger", lambda *args: provider.get_logger("test"))
    try:
        _, _, decision_id = _submit(unit_sql_connections, decision_types, settings)
    finally:
        provider.shutdown()
    connection = sql_connections()
    try:
        cursor = connection.cursor()
        state, correlation_id = cursor.execute(
            "SELECT d.state, c.correlation_id FROM ops.decision d "
            "JOIN ops.[case] c ON c.case_id = d.case_id WHERE d.decision_id = ?",
            decision_id,
        ).fetchone()
        assert state == "AwaitingDecision"
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.outbox_entry WHERE source = ?", settings.source
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.released_reference WHERE reference = ?", decision_id
            ).fetchone()[0]
            == 0
        )
        row = cursor.execute(
            "SELECT chain_id, actor, outcome FROM log.audit_record "
            "WHERE event_type = 'release.refused' AND correlation_id = ?",
            correlation_id,
        ).fetchone()
        assert row[0] == "unit:decision-service"
        assert json.loads(row[1]) == {"type": "workload", "ref": "decision-service"}
        assert row[2] == "refused:release-value"
        logs = exporter.get_finished_logs()
        assert len(logs) == 1
        signal = logs[0].log_record
        assert signal.body == "cp.event"
        assert dict(signal.attributes or {}) == {
            "cp.event_type": "release.refused",
            "cp.correlation_id": correlation_id,
        }
        policy = Allowlist(Path(__file__).resolve().parents[2] / "config/telemetry/allowlist.yaml")
        assert signal.body in policy.log_bodies
        assert all(policy.allows(name, value) for name, value in (signal.attributes or {}).items())
    finally:
        connection.close()


def test_rolled_back_refusal_emits_no_signal(
    tmp_path: Path,
    notification_settings: NotificationSettings,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lists_path = tmp_path / "release-contracts" / "code-lists.yaml"
    lists = yaml.safe_load(lists_path.read_text(encoding="utf-8"))
    lists["codeLists"]["notification-recipients"] = ["AnotherApprover"]
    lists_path.write_text(yaml.safe_dump(lists), encoding="utf-8")
    settings = NotificationSettings(
        notification_settings.catalogue,
        load_release_contracts(lists_path.parent, notification_settings.catalogue),
        notification_settings.source,
    )
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    monkeypatch.setattr(proposals._logs, "get_logger", lambda *args: provider.get_logger("test"))
    original_submit = proposals._submit
    correlations: list[str] = []

    def fail_after_refusal(*args: Any, **kwargs: Any) -> Any:
        result = original_submit(*args, **kwargs)
        correlations.extend(args[-1])
        assert result
        raise RuntimeError("Simulated failure")

    monkeypatch.setattr(proposals, "_submit", fail_after_refusal)
    try:
        case_id, _, _ = _submit(unit_sql_connections, decision_types, settings, expected_status=500)
        assert len(correlations) == 1
        assert exporter.get_finished_logs() == ()
        connection = sql_connections()
        try:
            assert (
                connection.cursor()
                .execute(
                    "SELECT COUNT(*) FROM log.audit_record "
                    "WHERE event_type = 'release.refused' AND correlation_id = ?",
                    correlations[0],
                )
                .fetchone()[0]
                == 0
            )
            assert (
                connection.cursor()
                .execute("SELECT COUNT(*) FROM ops.decision WHERE case_id = ?", case_id)
                .fetchone()[0]
                == 0
            )
        finally:
            connection.close()
    finally:
        provider.shutdown()


def test_enabled_configuration_controls_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange_configuration(tmp_path, partner=new_partner())
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.setenv(
        "CONTRACTS_DIRECTORY", str(Path(__file__).resolve().parents[2] / "contracts")
    )
    monkeypatch.setenv("NOTIFICATIONS_ENABLED", "true")
    monkeypatch.setattr(decision_service_app, "_database_ready", lambda: True)
    monkeypatch.setattr(decision_service_app, "_configuration_ready", lambda app: True)
    monkeypatch.setattr(decision_service_app.LocalRunTokenKeys, "from_pem", lambda *args: object())
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "unused")
    app = decision_service_app.create()
    assert app.state.notifications is not None
    assert app.state.notifications.source == "urn:zone:local:boundary-gateway"
    assert TestClient(app).get("/readyz").status_code == 200
    (tmp_path / "release-contracts" / "code-lists.yaml").unlink()
    app = decision_service_app.create()
    assert app.state.notifications is None
    assert TestClient(app).get("/readyz").status_code == 503
    app.state.service_validator = _FakeServices()
    response = TestClient(app).post(
        "/internal/v1/runs/run-00000000000000000000000001/proposals",
        headers={"Authorization": "Bearer " + "workflow-host"},
        json={},
    )
    assert response.status_code == 503


def test_missing_notification_type_is_not_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange_configuration(tmp_path, partner=new_partner())
    catalogue_path = tmp_path / "exchange" / "message-types.yaml"
    catalogue = yaml.safe_load(catalogue_path.read_text(encoding="utf-8"))
    catalogue["messageTypes"] = [
        item for item in catalogue["messageTypes"] if item["type"] != MESSAGE_TYPE
    ]
    catalogue_path.write_text(yaml.safe_dump(catalogue), encoding="utf-8")
    (tmp_path / "release-contracts" / "notification-request-1.yaml").unlink()
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.setenv(
        "CONTRACTS_DIRECTORY", str(Path(__file__).resolve().parents[2] / "contracts")
    )
    monkeypatch.setenv("NOTIFICATIONS_ENABLED", "true")
    app = decision_service_app.create()
    assert app.state.notifications is None


def test_database_failure_does_not_become_release_refusal(
    notification_settings: NotificationSettings,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise ContentFreeError("refused:database-error")

    monkeypatch.setattr(outbox, "produce", fail)
    correlation_id = new_id("cor")
    connection = unit_sql_connections["decision-service"]()
    try:
        now = datetime.now(UTC)
        with pytest.raises(ContentFreeError, match="refused:database-error"):
            request_notification(
                connection.cursor(),
                AuditWriter(SystemClock()),
                settings=notification_settings,
                decision_id=new_id("dec"),
                decision_type=decision_types[("hello-decision", 1)],
                deadline=now + timedelta(days=1),
                correlation_id=correlation_id,
                now=now,
            )
        connection.rollback()
    finally:
        connection.close()
    admin = sql_connections()
    try:
        assert (
            admin.cursor()
            .execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE correlation_id = ? "
                "AND event_type = 'release.refused'",
                correlation_id,
            )
            .fetchone()[0]
            == 0
        )
    finally:
        admin.close()
