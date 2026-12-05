"""Tests for the shared service boundary from sections 6.7 and 10.1."""

import asyncio
from collections.abc import AsyncIterator
from typing import Annotated, cast

import pytest
from action_executor.app import _configuration as load_action_configuration
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.security.service_tokens import (
    PermissionMatrix,
    ServiceIdentity,
    ServiceTokenValidator,
)
from critical_path.security.user_tokens import UserIdentity, UserTokenValidator
from critical_path.service import create_app, require_roles, require_service
from critical_path.service.app import _RequestBoundary
from critical_path.telemetry.correlation import get_correlation
from fastapi import APIRouter, Depends, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send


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

    @router.get("/other-http-error")
    def other_http_error() -> None:
        raise HTTPException(status_code=418, detail="private canary")

    @router.get("/custom-method-error")
    def custom_method_error() -> None:
        raise HTTPException(status_code=405, headers={"Allow": "GET, TRACE"})

    @router.get("/unknown-error")
    def unknown_error() -> None:
        raise ContentFreeError("private-canary")

    @router.get("/stream")
    async def stream() -> StreamingResponse:
        async def chunks() -> AsyncIterator[bytes]:
            yield b"first"
            yield b"second"

        return StreamingResponse(chunks(), media_type="text/event-stream")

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
            readiness_checks=[("configuration", lambda: False)],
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
        ("GET", "/api/v1/http-error", None, 404, "not-found"),
        ("GET", "/api/v1/missing", None, 404, "not-found"),
        ("GET", "/api/v1/other-http-error", None, 500, "internal-error"),
        ("GET", "/api/v1/unknown-error", None, 500, "internal-error"),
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
    assert "private-canary" not in response.text
    assert "detail" not in response.json()
    assert is_generated_id(response.headers["X-Correlation-Id"], IdPrefix.CORRELATION)


def test_authentication_and_authorisation(client: TestClient) -> None:
    valid_header = {"Authorization": " ".join(("Bearer", "valid"))}
    invalid_header = {"Authorization": " ".join(("Bearer", "invalid"))}
    for response in (
        client.get("/api/v1/reader"),
        client.get("/api/v1/reader?token=valid"),
        client.get("/api/v1/reader", headers=invalid_header),
    ):
        assert response.status_code == 401
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert response.json()["type"] == "urn:problem:authentication-failed"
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
    assert response.json()["type"] == "urn:problem:method-not-allowed"
    response = client.get("/api/v1/custom-method-error")
    assert response.headers["allow"] == "GET, TRACE"


def test_readiness_logs_only_changed_failures(caplog: pytest.LogCaptureFixture) -> None:
    state = {"database": False, "connector": False, "raise": True}

    def database_ready() -> bool:
        return state["database"]

    def connector_ready() -> bool:
        if state["raise"]:
            raise RuntimeError("private canary")
        return state["connector"]

    client = TestClient(
        create_app(
            "test",
            routers=[],
            readiness_checks=[
                ("database", database_ready),
                ("connector-client", connector_ready),
            ],
        )
    )
    with caplog.at_level("ERROR", logger="critical_path.service"):
        assert client.get("/readyz").status_code == 503
        assert client.get("/readyz").status_code == 503
        state["database"] = True
        state["raise"] = False
        assert client.get("/readyz").status_code == 503
        state["connector"] = True
        assert client.get("/readyz").status_code == 200
        state["database"] = False
        assert client.get("/readyz").status_code == 503

    messages = [record.getMessage() for record in caplog.records]
    assert messages == [
        "Readiness failed: database, connector-client error=RuntimeError",
        "Readiness failed: connector-client",
        "Readiness failed: database",
    ]
    assert all("private canary" not in message for message in messages)


def test_missing_action_configuration_directory_logs_its_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("DECISION_TYPES_DIRECTORY", str(tmp_path / "missing"))
    caplog.set_level("ERROR", logger="action_executor")

    assert load_action_configuration() == ({}, False)
    assert [
        record.getMessage() for record in caplog.records if record.name == "action_executor"
    ] == ["Configuration load failed: step=decision-types error=ValueError"]


def test_internal_routers_have_separate_prefix() -> None:
    router = APIRouter()

    @router.get("/connector")
    def connector() -> str:
        return "ok"

    client = TestClient(
        create_app("test", routers=[], internal_routers=[router], readiness_checks=[])
    )
    assert client.get("/internal/v1/connector").json() == "ok"
    assert client.get("/api/v1/connector").status_code == 404


@pytest.mark.parametrize("code", ["source-unavailable", "source-refused", "budget-exhausted"])
def test_internal_tool_outcomes_use_code_as_problem_type(
    code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    router = APIRouter()

    @router.get("/tool")
    def tool() -> None:
        raise ContentFreeError(code)

    monkeypatch.setenv("PROBLEM_BASE_URI", "https://example.test/problems/")
    client = TestClient(
        create_app("test", routers=[router], internal_routers=[router], readiness_checks=[])
    )
    response = client.get("/internal/v1/tool")
    assert response.status_code == 409
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json() == {
        "type": f"https://example.test/problems/{code}",
        "title": "Tool outcome",
        "status": 409,
    }
    external = client.get("/api/v1/tool")
    assert external.status_code == 500
    assert external.json()["type"] == "https://example.test/problems/internal-error"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_generated_documentation_is_disabled(client: TestClient, path: str) -> None:
    response = client.get(path)
    assert response.status_code == 404
    assert response.json()["type"] == "urn:problem:not-found"


def test_streaming_response_preserves_correlation(client: TestClient) -> None:
    identifier = new_id(IdPrefix.CORRELATION)
    with client.stream(
        "GET", "/api/v1/stream", headers={"X-Correlation-Id": identifier}
    ) as response:
        assert response.status_code == 200
        assert response.headers["X-Correlation-Id"] == identifier
        assert b"".join(response.iter_bytes()) == b"firstsecond"


def test_boundary_forwards_stream_and_disconnect_without_buffering() -> None:
    async def exercise() -> None:
        identifier = new_id(IdPrefix.CORRELATION)
        messages: list[Message] = []
        seen: list[str] = []

        async def downstream(scope: Scope, receive: Receive, send: Send) -> None:
            assert get_correlation() == identifier
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"first", "more_body": True})
            assert messages[-1]["body"] == b"first"
            seen.append((await receive())["type"])
            await send({"type": "http.response.body", "body": b"second", "more_body": False})

        async def receive() -> Message:
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            messages.append(message)

        scope: Scope = {
            "type": "http",
            "headers": [(b"x-correlation-id", identifier.encode())],
        }
        await _RequestBoundary(downstream)(scope, receive, send)
        assert seen == ["http.disconnect"]
        assert messages[0]["headers"] == [(b"x-correlation-id", identifier.encode())]
        assert [message["body"] for message in messages[1:]] == [b"first", b"second"]
        assert get_correlation() is None

    asyncio.run(exercise())


def test_problem_base_uri(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROBLEM_BASE_URI", "https://example.test/problems/")
    response = client.get("/api/v1/missing")
    assert response.json()["type"] == "https://example.test/problems/not-found"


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
