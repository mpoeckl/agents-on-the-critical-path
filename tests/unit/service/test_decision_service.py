"""Tests for the decision service readiness check in section 15.5."""

from unittest.mock import Mock

import pytest
from decision_service import app
from fastapi.testclient import TestClient


def test_readiness_without_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_CONNECTION_STRING", raising=False)
    connect = Mock()
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    client = TestClient(app.create())
    assert client.get("/readyz").status_code == 200
    connect.assert_not_called()


def test_readiness_opens_and_closes_database(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    client = TestClient(app.create())
    assert client.get("/readyz").status_code == 200
    connect.assert_called_once_with("configured", timeout=5)
    connection.close.assert_called_once()


def test_readiness_uses_configured_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    connect = Mock()
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("DATABASE_LOGIN_TIMEOUT_SECONDS", "3")
    monkeypatch.setattr(app.mssql_python, "connect", connect)
    assert TestClient(app.create()).get("/readyz").status_code == 200
    connect.assert_called_once_with("configured", timeout=3)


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
