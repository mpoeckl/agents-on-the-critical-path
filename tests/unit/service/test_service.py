"""Tests for the shared service boundary from sections 6.7 and 10.1."""

from typing import Annotated, cast

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.security.service_tokens import (
    PermissionMatrix,
    ServiceIdentity,
    ServiceTokenValidator,
)
from critical_path.security.user_tokens import UserIdentity, UserTokenValidator
from critical_path.service import create_app, require_roles, require_service
from critical_path.telemetry.correlation import get_correlation
from fastapi import APIRouter, Depends, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel


class UserValidator:
    def validate(self, token: str) -> UserIdentity:
        if token != "valid":  # noqa: S105
            raise ContentFreeError("authentication-failed")
        return UserIdentity("user", frozenset({"reader"}), {})


class ServiceValidator:
    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity("other-unit", "local", "service")


class Input(BaseModel):
    count: int


@pytest.fixture
def client() -> TestClient:
    router = APIRouter()

    @router.get("/correlation")
    def correlation() -> dict[str, str | None]:
        return {"correlation": get_correlation()}

    @router.get("/error")
    def error() -> None:
        raise ContentFreeError("state-conflict")

    @router.post("/validation")
    def validation(value: Input) -> Input:
        return value

    @router.get("/unexpected")
    def unexpected() -> None:
        raise RuntimeError("private canary")

    @router.get("/http-error")
    def http_error() -> None:
        raise HTTPException(status_code=404, detail="private canary")

    @router.get("/reader")
    def reader(user: Annotated[UserIdentity, Depends(require_roles("reader"))]) -> str:
        return "ok"

    @router.get("/writer")
    def writer(user: Annotated[UserIdentity, Depends(require_roles("writer"))]) -> str:
        return "ok"

    @router.get("/service")
    def service(
        identity: Annotated[ServiceIdentity, Depends(require_service("read"))],
    ) -> str:
        return "ok"

    return TestClient(
        create_app(
            "test",
            routers=[router],
            readiness_checks=[lambda: False],
            user_validator=cast(UserTokenValidator, UserValidator()),
            service_validator=cast(ServiceTokenValidator, ServiceValidator()),
            permissions=PermissionMatrix({"allowed-unit": ["read"]}),
        )
    )


def test_correlation(client: TestClient) -> None:
    supplied = new_id(IdPrefix.CORRELATION)
    response = client.get("/api/v1/correlation", headers={"X-Correlation-Id": supplied})
    assert response.headers["X-Correlation-Id"] == supplied
    assert response.json()["correlation"] == supplied
    response = client.get("/api/v1/correlation", headers={"X-Correlation-Id": "private canary"})
    assert is_generated_id(response.headers["X-Correlation-Id"], IdPrefix.CORRELATION)
    assert response.json()["correlation"] == response.headers["X-Correlation-Id"]


@pytest.mark.parametrize(
    ("method", "path", "body", "status", "kind"),
    [
        ("GET", "/api/v1/error", None, 412, "state-conflict"),
        ("POST", "/api/v1/validation", {"count": "private canary"}, 400, "validation"),
        ("GET", "/api/v1/unexpected", None, 500, "internal-error"),
        ("GET", "/api/v1/http-error", None, 404, "http-404"),
        ("GET", "/api/v1/missing", None, 404, "http-404"),
    ],
)
def test_errors_are_content_free(
    client: TestClient, method: str, path: str, body: object, status: int, kind: str
) -> None:
    response = client.request(method, path, json=body)
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["type"] == f"urn:problem:{kind}"
    assert "private canary" not in response.text
    assert "detail" not in response.json()
    assert is_generated_id(response.headers["X-Correlation-Id"], IdPrefix.CORRELATION)


def test_authentication_and_authorisation(client: TestClient) -> None:
    valid_header = {"Authorization": " ".join(("Bearer", "valid"))}
    invalid_header = {"Authorization": " ".join(("Bearer", "invalid"))}
    assert client.get("/api/v1/reader").status_code == 401
    assert client.get("/api/v1/reader?token=valid").status_code == 401
    assert client.get("/api/v1/reader", headers=invalid_header).status_code == 401
    assert client.get("/api/v1/writer", headers=valid_header).status_code == 403
    assert client.get("/api/v1/reader", headers=valid_header).status_code == 200
    response = client.get("/api/v1/service", headers=valid_header)
    assert response.status_code == 403
    assert response.headers["content-type"] == "application/problem+json"
    assert "detail" not in response.json()


def test_health_and_readiness(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 503
    response = client.post("/healthz")
    assert response.status_code == 405
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["allow"] == "GET"


def test_telemetry_configured_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from critical_path.service import app

    calls = []
    sentinel = object()
    monkeypatch.setattr(app, "_telemetry", None)
    monkeypatch.setattr(app.setup, "configure", lambda **kwargs: calls.append(kwargs) or sentinel)
    for _ in range(2):
        with TestClient(create_app("test", routers=[], readiness_checks=[])):
            pass
    assert len(calls) == 1
