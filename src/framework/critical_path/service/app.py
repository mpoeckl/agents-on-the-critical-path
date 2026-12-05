"""HTTP application, health and content-free errors under sections 6.7 and 10.1."""

import logging as std_logging
import os
import re
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from threading import Lock

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry._logs import SeverityNumber
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from critical_path.core.errors import ContentFreeError, ProblemType, problem_details
from critical_path.core.outcomes import OutcomeCode
from critical_path.security.service_tokens import PermissionMatrix, ServiceTokenValidator
from critical_path.security.user_tokens import UserTokenValidator
from critical_path.telemetry import correlation, logging, setup

_lock = Lock()
_telemetry: setup.Telemetry | None = None
_LOGGER = std_logging.getLogger("critical_path.service")


def _configure(name: str) -> setup.Telemetry:
    global _telemetry
    with _lock:
        if _telemetry is None:
            _telemetry = setup.configure(
                service_name=name,
                environment=os.environ.get("DEPLOYMENT_ENVIRONMENT", "development"),
                zone=os.environ.get("DEPLOYMENT_ZONE", "local"),
                collector_endpoint=os.environ.get(
                    "OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318"
                ),
                allowlist_path=os.environ.get(
                    "TELEMETRY_ALLOWLIST_PATH", "config/telemetry/allowlist.yaml"
                ),
            )
        return _telemetry


def _problem(kind: ProblemType) -> JSONResponse:
    base_uri = os.environ.get("PROBLEM_BASE_URI")
    details = (
        problem_details(kind, base_uri=base_uri) if base_uri is not None else problem_details(kind)
    )
    return JSONResponse(
        details,
        status_code=kind.status_code,
        media_type="application/problem+json",
        headers={"WWW-Authenticate": "Bearer"} if kind.status_code == 401 else None,
    )


def _content_free(error: ContentFreeError) -> JSONResponse:
    try:
        kind = ProblemType(error.code)
    except ValueError:
        kind = ProblemType.INTERNAL_ERROR
    return _problem(kind)


class _RequestBoundary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        token = correlation.accept_correlation(Headers(scope=scope))
        started = False

        async def send_with_correlation(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Correlation-Id"] = (
                    correlation.get_correlation() or ""
                )
                started = True
            await send(message)

        try:
            trace.get_current_span().set_attribute(
                "cp.correlation_id", correlation.get_correlation() or ""
            )
            try:
                await self.app(scope, receive, send_with_correlation)
            except Exception as error:
                telemetry = _telemetry
                if telemetry is not None:
                    logging.log(
                        telemetry.logger_provider,
                        telemetry.filtering,
                        "cp.error",
                        {"error.type": type(error).__name__},
                        SeverityNumber.ERROR,
                    )
                if started:
                    raise
                await _problem(ProblemType.INTERNAL_ERROR)(scope, receive, send_with_correlation)
        finally:
            correlation.reset_correlation(token)


def create_app(
    name: str,
    *,
    routers: Sequence[APIRouter],
    readiness_checks: Sequence[tuple[str, Callable[[], bool]]],
    internal_routers: Sequence[APIRouter] = (),
    user_validator: UserTokenValidator | None = None,
    service_validator: ServiceTokenValidator | None = None,
    permissions: PermissionMatrix | None = None,
    lifespan_context: Callable[[FastAPI], AbstractAsyncContextManager[None]] | None = None,
) -> FastAPI:
    """Build the shared service boundary required by sections 6.7 and 10.1."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _configure(name)
        if lifespan_context is None:
            yield
        else:
            async with lifespan_context(app):
                yield

    app = FastAPI(title=name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.user_validator = user_validator
    app.state.service_validator = service_validator
    app.state.permissions = permissions
    app.add_middleware(_RequestBoundary)
    readiness_lock = Lock()
    previous_failures: frozenset[str] | None = None

    @app.exception_handler(ContentFreeError)
    async def content_free_handler(request: Request, error: ContentFreeError) -> JSONResponse:
        is_refusal = error.code.startswith("refused:")
        is_tool_outcome = error.code in {
            OutcomeCode.SOURCE_UNAVAILABLE,
            OutcomeCode.SOURCE_REFUSED,
            OutcomeCode.BUDGET_EXHAUSTED,
        }
        if request.url.path.startswith("/internal/v1/") and (is_refusal or is_tool_outcome):
            if error.code == "refused:invalid-arguments":
                return _problem(ProblemType.VALIDATION)
            if error.code == "refused:database-error":
                return _problem(ProblemType.INTERNAL_ERROR)
            return JSONResponse(
                {
                    "type": f"{os.environ.get('PROBLEM_BASE_URI', 'urn:problem:')}{error.code}",
                    "title": "Refused" if is_refusal else "Tool outcome",
                    "status": 409,
                },
                status_code=409,
                media_type="application/problem+json",
            )
        return _content_free(error)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError) -> JSONResponse:
        return _content_free(ContentFreeError(ProblemType.VALIDATION))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, error: StarletteHTTPException) -> JSONResponse:
        kind = {
            404: ProblemType.NOT_FOUND,
            405: ProblemType.METHOD_NOT_ALLOWED,
        }.get(error.status_code, ProblemType.INTERNAL_ERROR)
        response = _problem(kind)
        if error.status_code == 405 and error.headers:
            allowed = error.headers.get("Allow", "")
            methods = [method.strip() for method in allowed.split(",")]
            if methods and all(re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", m) for m in methods):
                response.headers["Allow"] = ", ".join(methods)
        return response

    @app.get("/healthz", name="liveness")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", name="readiness", response_model=None)
    def ready() -> Response | dict[str, str]:
        nonlocal previous_failures
        failures: list[str] = []
        for name, check in readiness_checks:
            try:
                if not check():
                    failures.append(name)
            except Exception as error:
                failures.append(f"{name} error={type(error).__name__}")

        failed_names = frozenset(item.partition(" ")[0] for item in failures)
        with readiness_lock:
            if failures:
                if previous_failures != failed_names:
                    _LOGGER.error("Readiness failed: %s", ", ".join(failures))
                previous_failures = failed_names
            else:
                previous_failures = frozenset()
        if failures:
            return _problem(ProblemType.NOT_READY)
        return {"status": "ok"}

    for router in routers:
        app.include_router(router, prefix="/api/v1")
    for router in internal_routers:
        app.include_router(router, prefix="/internal/v1")
    FastAPIInstrumentor.instrument_app(app, exclude_spans=["receive", "send"])
    return app
