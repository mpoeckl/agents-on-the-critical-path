"""Tests for the decision service readiness check in section 15.5."""

import ast
import asyncio
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.security.labels import DataClass
from critical_path.security.run_tokens import LocalRunTokenKeys, RunTokenClaims, issue, verify
from critical_path.security.scope import AccessScope
from critical_path.security.service_tokens import ServiceIdentity
from critical_path.security.user_tokens import UserIdentity
from decision_service import app, routes
from fastapi.testclient import TestClient


def _configure_run_token_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "configured")
    monkeypatch.setattr(
        app.LocalRunTokenKeys,
        "from_pem",
        lambda environment, key_id, path: LocalRunTokenKeys.generate(environment, key_id),
    )


def _mark_configuration_ready(application: object) -> None:
    application.state.recorded_releases = app._configuration()[1]  # type: ignore[attr-defined]
    application.state.releases_ready = True  # type: ignore[attr-defined]


def test_readiness_without_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    connect = Mock()
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    client = TestClient(app.create())
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 503
    connect.assert_not_called()


def test_notifications_ready_with_deployed_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[3]
    deployed = tmp_path / "app"
    for folder in ("exchange", "release-contracts"):
        shutil.copytree(root / "config" / folder, deployed / "config" / folder)
    shutil.copytree(root / "contracts", deployed / "contracts")
    monkeypatch.chdir(deployed)
    monkeypatch.setenv("CONFIG_DIRECTORY", str(deployed / "config"))
    monkeypatch.delenv("CONTRACTS_DIRECTORY", raising=False)
    monkeypatch.setenv("NOTIFICATIONS_ENABLED", "true")
    monkeypatch.setattr(app, "_database_ready", lambda: True)
    monkeypatch.setattr(app, "_configuration_ready", lambda application: True)
    _configure_run_token_keys(monkeypatch)

    application = app.create()
    assert application.state.notifications is not None
    assert TestClient(application).get("/readyz").status_code == 200

    (deployed / "contracts/exchange/notification-request.schema.json").unlink()
    application = app.create()
    assert application.state.notifications is None
    assert TestClient(application).get("/readyz").status_code == 503


def test_invalid_run_token_lifetime_logs_configuration_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _configure_run_token_keys(monkeypatch)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("RUN_TOKEN_LIFETIME_SECONDS", "invalid")
    monkeypatch.setattr(app.mssql_python, "connect", Mock())
    caplog.set_level("ERROR", logger="decision_service")

    application = app.create()
    _mark_configuration_ready(application)

    assert TestClient(application).get("/readyz").status_code == 503
    assert "Configuration load failed: step=run-token-lifetime error=ValueError" in caplog.messages


def test_readiness_without_configuration_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    monkeypatch.setenv("DECISION_TYPES_DIRECTORY", "/missing/decision-types")

    client = TestClient(app.create())

    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 503


def test_readiness_opens_and_closes_database(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_run_token_keys(monkeypatch)
    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    application = app.create()
    _mark_configuration_ready(application)
    client = TestClient(application)
    assert client.get("/readyz").status_code == 200
    connect.assert_called_once_with("configured", timeout=5)
    connection.close.assert_called_once()


def test_readiness_uses_configured_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_run_token_keys(monkeypatch)
    connect = Mock()
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("DATABASE_LOGIN_TIMEOUT_SECONDS", "3")
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    application = app.create()
    _mark_configuration_ready(application)
    assert TestClient(application).get("/readyz").status_code == 200
    connect.assert_called_once_with("configured", timeout=3)


def test_readiness_waits_for_release_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_run_token_keys(monkeypatch)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(app.mssql_python, "connect", Mock())
    application = app.create()

    assert TestClient(application).get("/readyz").status_code == 503
    _mark_configuration_ready(application)
    assert TestClient(application).get("/readyz").status_code == 200


def test_release_refusal_keeps_service_unready_and_logs_only_code(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    connection = Mock()
    application = app.create()
    application.state.connection_factory = Mock(return_value=connection)
    record = Mock(side_effect=ContentFreeError("refused:release-changed"))
    monkeypatch.setattr(app, "_retained_rule_sets", Mock(return_value=True))
    monkeypatch.setattr(app.releases, "record_releases", record)

    assert not app._record_configuration(application)
    assert not application.state.releases_ready
    assert caplog.messages == [
        "Configuration load failed: step=run-keys error=ValueError",
        "refused:release-changed",
    ]
    connection.close.assert_called_once()


def test_release_pass_records_all_loaded_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    application = app.create()
    application.state.connection_factory = Mock(return_value=connection)
    record = Mock()
    monkeypatch.setattr(app, "_retained_rule_sets", Mock(return_value=True))
    monkeypatch.setattr(app.releases, "record_releases", record)

    assert app._record_configuration(application)
    assert {item.reference for item in record.call_args.args[3]} == {
        "hello-decision@1",
        "hello-limits@1.2.0",
        "hello-request@1",
        "hello-request@2",
        "hello-request@3",
        "hello-request@4",
        "hello-request@5",
        "hello-request@6",
    }
    connection.close.assert_called_once()


def test_open_decisions_require_recorded_rule_sets(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    connection.cursor.return_value.execute.return_value.fetchall.return_value = [("hash",)]
    item = SimpleNamespace(content={"versions": {"ruleSets": ["hello-limits@1.2.0"]}})
    monkeypatch.setattr(app.evidence, "get", Mock(return_value=item))
    available = app._configuration()[1]
    assert app._retained_rule_sets(connection, available)
    assert not app._retained_rule_sets(connection, [])


def test_readiness_rechecks_configuration_after_recording(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "config"
    shutil.copytree("config", root)
    monkeypatch.setenv("CONFIG_DIRECTORY", str(root))
    monkeypatch.delenv("DECISION_TYPES_DIRECTORY", raising=False)
    application = app.create()
    _mark_configuration_ready(application)
    assert app._configuration_ready(application)
    rule = root / "rule-sets" / "hello-limits-1.2.0.yaml"
    rule.write_text(
        rule.read_text(encoding="utf-8").replace("upper: 10", "upper: 11"), encoding="utf-8"
    )
    assert not app._configuration_ready(application)
    rule.unlink()
    assert not app._configuration_ready(application)


def test_background_passes_wait_for_release_recording(monkeypatch: pytest.MonkeyPatch) -> None:
    application = app.create()
    steps: list[str] = []

    def record(_application: object) -> bool:
        steps.append("record")
        return steps.count("record") == 2

    async def sleep(_seconds: float) -> None:
        steps.append("retry")

    async def loop(_application: object, operation: str, _interval: float) -> None:
        steps.append(operation)

    monkeypatch.setattr(app, "_record_configuration", record)
    monkeypatch.setattr(app.asyncio, "sleep", sleep)
    monkeypatch.setattr(app, "_background_loop", loop)
    asyncio.run(app._start_background_work(application))

    assert steps[:3] == ["record", "retry", "record"]
    assert "sequence" in steps[3:]
    assert application.state.releases_ready


def test_missing_workflows_prevents_configuration_loading(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "decision-types").mkdir()
    (tmp_path / "rule-sets").mkdir()
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path))
    assert app._configuration()[2] is False


def test_readiness_requires_run_token_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RUN_TOKEN_PRIVATE_KEY_FILE", raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(app.mssql_python, "connect", Mock(return_value=Mock()))

    response = TestClient(app.create()).get("/readyz")

    assert response.status_code == 503
    assert response.json()["type"] == "urn:problem:not-ready"


def test_readiness_rejects_unreadable_run_token_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "/missing/private-key.pem")
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(
        app.LocalRunTokenKeys,
        "from_pem",
        Mock(side_effect=OSError("unreadable")),
    )
    monkeypatch.setattr(app.mssql_python, "connect", Mock(return_value=Mock()))

    response = TestClient(app.create()).get("/readyz")

    assert response.status_code == 503
    assert response.json()["type"] == "urn:problem:not-ready"


@pytest.mark.parametrize("timeout", ["0", "-1", "invalid"])
def test_readiness_rejects_invalid_timeout(monkeypatch: pytest.MonkeyPatch, timeout: str) -> None:
    connect = Mock()
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("DATABASE_LOGIN_TIMEOUT_SECONDS", timeout)
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    response = TestClient(app.create()).get("/readyz")
    assert response.status_code == 503
    assert response.json()["type"] == "urn:problem:not-ready"
    connect.assert_not_called()


def test_readiness_hides_database_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(app.mssql_python, "connect", Mock(side_effect=RuntimeError("canary")))
    response = TestClient(app.create()).get("/readyz")
    assert response.status_code == 503
    assert "canary" not in response.text


def test_decision_expiry_runs_as_a_background_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    application = app.create()
    application.state.connection_factory = Mock(return_value=connection)
    expire_due = Mock()
    monkeypatch.setattr(app.expiry, "expire_due", expire_due)

    app._run_background_pass(application, "decision-expiry")

    expire_due.assert_called_once()
    assert expire_due.call_args.args[0] is connection
    connection.close.assert_called_once()


def test_decision_recheck_pass_selects_at_most_100_ordered_decisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Mock()
    rows = [(f"decision-{index}",) for index in range(100)]
    connection.cursor.return_value.execute.return_value.fetchall.return_value = rows
    application = app.create()
    application.state.connection_factory = Mock(return_value=connection)
    application.state.connector_client = Mock()
    application.state.rule_evaluator = Mock()
    recheck = Mock()
    monkeypatch.setattr(app.recheck, "recheck_and_hand_off", recheck)

    app._run_background_pass(application, "decision-recheck")

    query = connection.cursor.return_value.execute.call_args.args[0]
    assert "SELECT TOP (100)" in query
    assert "ORDER BY d.deadline, d.decision_id" in query
    assert recheck.call_count == 100
    assert recheck.call_args.kwargs["decision_types"] is application.state.decision_types
    connection.close.assert_called_once()


def test_readback_pass_receives_loaded_decision_types(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    application = app.create()
    application.state.connection_factory = Mock(return_value=connection)
    application.state.connector_client = Mock()
    poll_due = Mock()
    monkeypatch.setattr(app.readback, "poll_due", poll_due)

    app._run_background_pass(application, "readback")

    assert poll_due.call_args.kwargs["decision_types"] is application.state.decision_types
    connection.close.assert_called_once()


def test_source_modules_do_not_derive_config_or_contract_paths_from_file_location() -> None:
    source = Path(__file__).resolve().parents[3] / "src"
    for module in source.rglob("*.py"):
        tree = ast.parse(module.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Div):
                continue
            uses_file_path = any(
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "Path"
                and child.args
                and isinstance(child.args[0], ast.Name)
                and child.args[0].id == "__file__"
                for child in ast.walk(node)
            )
            path_parts = {
                child.value
                for child in ast.walk(node)
                if isinstance(child, ast.Constant) and child.value in {"config", "contracts"}
            }
            assert not (uses_file_path and path_parts), (
                f"{module} derives a configuration path from __file__"
            )


def test_internal_registration_requires_service_authorisation() -> None:
    client = TestClient(app.create())

    missing = client.post("/internal/v1/runs", json={})
    assert missing.status_code == 401

    class ToolGatewayValidator:
        def validate(self, token: str) -> ServiceIdentity:
            return ServiceIdentity("tool-gateway", "local", "tool-gateway")

    client.app.state.service_validator = ToolGatewayValidator()
    refused = client.post(
        "/internal/v1/runs",
        headers={"Authorization": "Bearer " + "test-token"},
        json={},
    )
    assert refused.status_code == 403


def test_internal_run_registration_idempotency_and_refusal_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class LockTimeoutError(Exception):
        native_error = 1222

    class IdempotencyDatabase:
        def __init__(self) -> None:
            self.records: dict[tuple[str, str, str], tuple[object, ...]] = {}
            self.locked = False

        def connect(self) -> "IdempotencyConnection":
            return IdempotencyConnection(self)

    class IdempotencyCursor:
        def __init__(self, connection: "IdempotencyConnection") -> None:
            self.connection = connection
            self.row: tuple[object, ...] | None = None

        def execute(self, query: str, *parameters: object) -> "IdempotencyCursor":
            if query.startswith("SELECT request_hash"):
                if self.connection.database.locked:
                    raise LockTimeoutError
                key = (str(parameters[0]), str(parameters[1]), str(parameters[2]))
                self.row = self.connection.pending or self.connection.database.records.get(key)
            elif query.startswith("INSERT INTO ops.idempotency_key"):
                key = (str(parameters[0]), str(parameters[1]), str(parameters[2]))
                self.connection.key = key
                self.connection.pending = (parameters[3], None, None, None)
            elif query.startswith("UPDATE ops.idempotency_key SET"):
                prior = self.connection.pending
                if prior is None and self.connection.key is not None:
                    prior = self.connection.database.records.get(self.connection.key)
                assert prior is not None
                self.connection.pending = (
                    prior[0],
                    parameters[1],
                    parameters[2],
                    parameters[3],
                )
            return self

        def fetchone(self) -> tuple[object, ...] | None:
            return self.row

        def close(self) -> None:
            return None

    class IdempotencyConnection:
        def __init__(self, database: IdempotencyDatabase) -> None:
            self.database = database
            self.pending: tuple[object, ...] | None = None
            self.key: tuple[str, str, str] | None = None

        def cursor(self) -> IdempotencyCursor:
            return IdempotencyCursor(self)

        def commit(self) -> None:
            if self.pending is not None and self.key is not None:
                self.database.records[self.key] = self.pending

        def rollback(self) -> None:
            self.pending = None

        def close(self) -> None:
            return None

    class WorkflowHostValidator:
        def validate(self, token: str) -> ServiceIdentity:
            return ServiceIdentity("workflow-host", "local", "workflow-host")

    database = IdempotencyDatabase()
    run_keys = LocalRunTokenKeys.generate("local", "test")
    client = TestClient(app.create())
    client.app.state.connection_factory = database.connect
    client.app.state.service_validator = WorkflowHostValidator()
    client.app.state.run_token_keys = run_keys
    case_id = new_id(IdPrefix.CASE)
    body = {
        "caseId": case_id,
        "decisionType": "hello-decision@1",
        "workflow": "hello-request@1",
    }

    def open_run(
        cursor: object,
        writer: object,
        clock: object,
        keys: LocalRunTokenKeys,
        requested_case: str,
        config: dict[str, object],
        workflow: str,
        agent: None,
        budgets: dict[str, object],
        actor: dict[str, str],
        *,
        decision_types: dict[tuple[str, int], dict[str, object]],
        request_id: str | None = None,
        lifetime: timedelta = timedelta(minutes=10),
    ) -> tuple[str, str]:
        run_id = new_id(IdPrefix.RUN)
        token = issue(
            RunTokenClaims(
                run_id,
                requested_case,
                "hello-decision@1",
                workflow,
                None,
                AccessScope(frozenset({"unit-a"}), DataClass.DC1, frozenset()),
            ),
            keys,
        )
        return run_id, token

    monkeypatch.setattr(routes.runs, "open_run", open_run)
    headers = {
        "Authorization": "Bearer " + "test-token",
        "Idempotency-Key": "key-12345678",
    }
    original = client.post("/internal/v1/runs", headers=headers, json=body)
    assert original.status_code == 201
    claims = verify(original.json()["runToken"], run_keys, now=datetime.now(UTC))

    replay = client.post("/internal/v1/runs", headers=headers, json=body)
    assert replay.status_code == 201
    assert replay.json() == original.json()
    replay_claims = verify(replay.json()["runToken"], run_keys, now=datetime.now(UTC))
    assert replay_claims.run_id == claims.run_id

    forged_label = client.post(
        "/internal/v1/runs",
        headers={"Authorization": headers["Authorization"], "Idempotency-Key": "key-label-12345"},
        json={**body, "inputLabel": {"dataClass": "DC1", "restrictions": []}},
    )
    assert forged_label.status_code == 400
    assert forged_label.json()["type"] == "urn:problem:validation"

    invalid_conflict = client.post(
        "/internal/v1/runs",
        headers=headers,
        json={**body, "agent": "hello-agent@1"},
    )
    assert invalid_conflict.status_code == 422
    assert invalid_conflict.json()["type"] == "urn:problem:idempotency-conflict"

    conflict = client.post(
        "/internal/v1/runs",
        headers=headers,
        json={**body, "workflow": "other-workflow@1"},
    )
    assert conflict.status_code == 422
    assert conflict.json()["type"] == "urn:problem:idempotency-conflict"
    assert claims.case_id == case_id

    database.locked = True
    in_progress = client.post("/internal/v1/runs", headers=headers, json=body)
    database.locked = False
    assert in_progress.status_code == 409
    assert in_progress.json()["type"] == "urn:problem:request-in-progress"

    refused_key = {"Authorization": headers["Authorization"], "Idempotency-Key": "key-87654321"}
    monkeypatch.setattr(
        routes.runs,
        "open_run",
        Mock(side_effect=ContentFreeError("refused:suspended")),
    )
    refused = client.post("/internal/v1/runs", headers=refused_key, json=body)
    assert refused.status_code == 409
    assert refused.json()["type"] == "urn:problem:refused:suspended"

    monkeypatch.setattr(routes.runs, "open_run", open_run)
    retried = client.post("/internal/v1/runs", headers=refused_key, json=body)
    assert retried.status_code == 201


def _client_for_roles(roles: frozenset[str]) -> TestClient:
    class FakeUserValidator:
        def validate(self, token: str) -> UserIdentity:
            return UserIdentity(
                "person-id",
                roles,
                {"unit": ("unit-a",), "clearance": "DC4"},
                datetime.now(UTC) + timedelta(minutes=2),
            )

    client = TestClient(app.create())
    client.app.state.user_validator = FakeUserValidator()
    return client


def test_committer_role_does_not_authorise_audit_record_listing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _client_for_roles(frozenset({"HelloCommitter"}))
    for config in client.app.state.decision_types.values():
        config["committerRole"] = "HelloCommitter"
    connection = Mock()
    client.app.state.connection_factory = Mock(return_value=connection)
    access_denied = Mock()
    monkeypatch.setattr(routes, "_access_denied", access_denied)

    response = client.get(
        "/api/v1/log/records",
        headers={"Authorization": "Bearer " + "test-token"},
    )

    assert response.status_code == 403
    assert response.json()["type"] == "urn:problem:forbidden"
    access_denied.assert_called_once()
    connection.commit.assert_called_once()


def test_actor_erasure_rejects_an_invalid_rule_before_database_access() -> None:
    client = _client_for_roles(frozenset({"RecordsManager"}))
    connection_factory = Mock()
    client.app.state.connection_factory = connection_factory
    actor_ref = new_id(IdPrefix.ACTOR_REFERENCE)

    response = client.delete(
        f"/api/v1/log/actor-references/{actor_ref}",
        headers={"Authorization": "Bearer " + "test-token"},
        params={"rule": "INVALID"},
    )

    assert response.status_code == 400
    assert response.json()["type"] == "urn:problem:validation"
    connection_factory.assert_not_called()


def test_audit_record_page_bounds_examined_rows_and_returns_continuation() -> None:
    class BatchCursor:
        def __init__(self) -> None:
            self.batches = [
                [_audit_row(sequence) for sequence in range(start, start + 200)]
                for start in range(1, 1001, 200)
            ]
            self.calls: list[tuple[str, tuple[object, ...]]] = []
            self.closed = False

        def execute(self, query: str, *parameters: object) -> "BatchCursor":
            self.calls.append((query, parameters))
            return self

        def fetchall(self) -> list[tuple[object, ...]]:
            return self.batches.pop(0)

        def close(self) -> None:
            self.closed = True

    class BatchConnection:
        def __init__(self) -> None:
            self.db_cursor = BatchCursor()

        def cursor(self) -> BatchCursor:
            return self.db_cursor

        def close(self) -> None:
            return None

    client = _client_for_roles(frozenset({"HelloApprover"}))
    connection = BatchConnection()
    client.app.state.connection_factory = lambda: connection

    response = client.get(
        "/api/v1/log/records",
        headers={"Authorization": "Bearer " + "test-token"},
        params={"limit": 50},
    )

    assert response.status_code == 200
    assert connection.db_cursor.closed
    assert response.json()["items"] == []
    assert len(connection.db_cursor.calls) == 5
    assert all("SELECT TOP (?)" in query for query, _ in connection.db_cursor.calls)
    assert all(
        parameters[0] == routes._AUDIT_RECORD_BATCH_SIZE
        for _, parameters in connection.db_cursor.calls
    )
    assert [parameters[1] for _, parameters in connection.db_cursor.calls] == [
        0,
        200,
        400,
        600,
        800,
    ]
    continuation = parse_qs(urlsplit(response.json()["next"]).query)["cursor"][0]
    filters = {
        "correlationId": None,
        "caseId": None,
        "decisionId": None,
        "actionId": None,
        "eventType": None,
    }
    assert (
        routes.decode_cursor(continuation, routes.filter_digest(filters, "record_sequence"))
        == "1000"
    )


def _audit_row(sequence: int) -> tuple[object, ...]:
    return (
        sequence,
        f"ar-{sequence:026d}",
        "unit:decision-service",
        "2026-11-30T00:00:00.000Z",
        None,
        None,
        "test.event",
        "local",
        "cor-test",
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        '{"type":"system","ref":"system"}',
        None,
        None,
        "{}",
        "[]",
        "recorded",
        None,
        None,
        None,
    )
