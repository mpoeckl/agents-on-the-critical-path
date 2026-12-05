"""Health and readiness tests for workflow-host under section 15.5."""

import asyncio
import importlib
import logging

import pytest
from fastapi.testclient import TestClient
from workflow_host.app import create

workflow_host = importlib.import_module("workflow_host.app")


def test_health_and_readiness_without_database_or_configuration(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("CONFIG_DIRECTORY", raising=False)

    client = TestClient(create())

    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
    assert client.get("/api/v1/anything").status_code == 404


def test_configured_configuration_is_required(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path / "missing"))
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)

    response = TestClient(create()).get("/readyz")

    assert response.status_code == 503
    assert response.json()["type"] == "urn:problem:not-ready"


def test_configuration_must_load_released_workflows(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("CONFIG_DIRECTORY", str(tmp_path))
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)

    response = TestClient(create()).get("/readyz")

    assert response.status_code == 503
    assert response.json()["type"] == "urn:problem:not-ready"


def test_missing_model_role_endpoint_logs_failure_and_fails_readiness(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("MODEL_ENVIRONMENT", "tier-a")
    monkeypatch.delenv("MODEL_ENDPOINT_REASONING", raising=False)
    monkeypatch.delenv("MODEL_ENDPOINT_EMBEDDING", raising=False)
    caplog.set_level(logging.ERROR, logger="workflow_host")

    response = TestClient(create()).get("/readyz")

    assert response.status_code == 503
    assert [record.getMessage() for record in caplog.records if record.name == "workflow_host"] == [
        "Configuration load failed: step=model-roles error=ValueError"
    ]


def test_cloud_configuration_failure_logs_content_free_step_and_error(
    monkeypatch, caplog: pytest.LogCaptureFixture
) -> None:
    cloud_host = importlib.import_module("workflow_host.cloud")
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "do-not-log-this")
    monkeypatch.setenv("DATABASE_LOGIN_TIMEOUT_SECONDS", "sensitive-invalid-value")
    caplog.clear()

    with caplog.at_level(logging.ERROR, logger="workflow_host.cloud"):
        assert cloud_host._configuration() == (None, False)

    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert message == "Configuration load failed: step=database error=ValueError"


def test_configured_database_is_required(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.delenv("CONFIG_DIRECTORY", raising=False)

    def unavailable() -> None:
        raise OSError

    monkeypatch.setattr("workflow_host.app._database_connection", unavailable)

    response = TestClient(create()).get("/readyz")

    assert response.status_code == 503


@pytest.mark.parametrize(("results", "expected"), [([None], 1), (["applied"] * 20, 20)])
def test_intake_pass_stops_when_empty_or_at_limit(monkeypatch, results, expected) -> None:
    app = create()
    calls = []

    def process(**kwargs):
        calls.append(kwargs)
        return results[len(calls) - 1]

    monkeypatch.setattr(workflow_host, "process_next_entry", process)
    workflow_host._intake_pass(app)
    assert len(calls) == expected
    assert all(call["holder"] == app.state.intake_holder for call in calls)
    assert all(call["agent_runtime"] is app.state.agent_runtime for call in calls)


@pytest.mark.parametrize(
    "setting",
    [
        "RUN_REQUESTS_INTERVAL_SECONDS",
        "INTAKE_INTERVAL_SECONDS",
        "RESUME_INTERVAL_SECONDS",
        "CHANGE_FEED_INTERVAL_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["0", "nan", "inf", "-1"])
def test_worker_intervals_must_be_positive(monkeypatch, setting, value) -> None:
    app = create()
    app.state.configuration_valid = True
    app.state.connection_factory = lambda: None
    app.state.registration_client = object()
    app.state.gateway_client = object()
    monkeypatch.setenv(setting, value)

    async def start() -> None:
        async with workflow_host._lifespan(app):
            pass

    with pytest.raises(RuntimeError, match="Worker interval is invalid"):
        asyncio.run(start())


def test_resume_pass_uses_its_own_dependencies(monkeypatch) -> None:
    app = create()
    calls = []
    monkeypatch.setattr(workflow_host, "resume_unfinished", lambda **kwargs: calls.append(kwargs))
    workflow_host._resume_pass(app, 60)
    assert calls[0]["resume_after_seconds"] == 60
    assert calls[0]["definitions"] is app.state.workflow_definitions
    assert calls[0]["agent_runtime"] is app.state.agent_runtime


def test_run_requests_pass_uses_agent_runtime(monkeypatch) -> None:
    app = create()
    calls = []
    monkeypatch.setattr(
        workflow_host, "process_run_requests", lambda **kwargs: calls.append(kwargs)
    )
    workflow_host._run_requests_pass(app)
    assert calls[0]["agent_runtime"] is app.state.agent_runtime


def test_feed_pass_uses_connector_and_configured_feed(monkeypatch) -> None:
    app = create()
    app.state.connection_factory = object()
    app.state.connector_client = object()
    calls = []
    monkeypatch.setenv("CHANGE_FEED", "another-feed")
    monkeypatch.setattr(workflow_host, "poll_change_feed", lambda **kwargs: calls.append(kwargs))
    workflow_host._feed_pass(app)
    assert calls[0]["connection_factory"] is app.state.connection_factory
    assert calls[0]["connector"] is app.state.connector_client
    assert calls[0]["feed"] == "another-feed"
