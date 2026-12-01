"""Health and readiness tests for workflow-host under section 15.5."""

from fastapi.testclient import TestClient
from workflow_host.app import create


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


def test_configured_database_is_required(monkeypatch) -> None:
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.delenv("CONFIG_DIRECTORY", raising=False)

    def unavailable() -> None:
        raise OSError

    monkeypatch.setattr("workflow_host.app._database_connection", unavailable)

    response = TestClient(create()).get("/readyz")

    assert response.status_code == 503
