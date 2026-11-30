"""HTTP application, health and content-free errors under sections 6.7 and 10.1."""

import os
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from http import HTTPStatus
from threading import Lock

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry._logs import SeverityNumber
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from critical_path.core.errors import ContentFreeError, ProblemType, problem_details
from critical_path.security.service_tokens import PermissionMatrix, ServiceTokenValidator
from critical_path.security.user_tokens import UserTokenValidator
from critical_path.telemetry import correlation, logging, setup

_lock = Lock()
_telemetry: setup.Telemetry | None = None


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


def _problem(code: str, title: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"type": f"urn:problem:{code}", "title": title, "status": status},
        status_code=status,
        media_type="application/problem+json",
    )


def _content_free(error: ContentFreeError) -> JSONResponse:
    try:
        kind = ProblemType(error.code)
    except ValueError:
        if error.code == "authentication-failed":
            return _problem("authentication-failed", "Unauthorised", 401)
        if error.code == "forbidden":
            return _problem("forbidden", "Forbidden", 403)
        return _problem(error.code, "Error", 500)
    return JSONResponse(
        problem_details(kind), status_code=kind.status_code, media_type="application/problem+json"
    )


class _RequestBoundary(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        token = correlation.accept_correlation(request.headers)
        try:
            trace.get_current_span().set_attribute(
                "cp.correlation_id", correlation.get_correlation() or ""
            )
            try:
                response = await call_next(request)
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
                response = _problem("internal-error", "Internal server error", 500)
            response.headers["X-Correlation-Id"] = correlation.get_correlation() or ""
            return response
        finally:
            correlation.reset_correlation(token)


def create_app(
    name: str,
    *,
    routers: Sequence[APIRouter],
    readiness_checks: Sequence[Callable[[], bool]],
    user_validator: UserTokenValidator | None = None,
    service_validator: ServiceTokenValidator | None = None,
    permissions: PermissionMatrix | None = None,
) -> FastAPI:
    """Build the shared service boundary required by sections 6.7 and 10.1."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        _configure(name)
        yield

    app = FastAPI(title=name, lifespan=lifespan)
    app.state.user_validator = user_validator
    app.state.service_validator = service_validator
    app.state.permissions = permissions
    app.add_middleware(_RequestBoundary)

    @app.exception_handler(ContentFreeError)
    async def content_free_handler(request: Request, error: ContentFreeError) -> JSONResponse:
        return _content_free(error)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, error: RequestValidationError) -> JSONResponse:
        return _content_free(ContentFreeError(ProblemType.VALIDATION))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, error: StarletteHTTPException) -> JSONResponse:
        try:
            title = HTTPStatus(error.status_code).phrase
        except ValueError:
            title = "HTTP error"
        response = _problem(f"http-{error.status_code}", title, error.status_code)
        if error.status_code == 405 and error.headers:
            allowed = error.headers.get("Allow", "")
            methods = [method.strip() for method in allowed.split(",")]
            if methods and all(
                method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
                for method in methods
            ):
                response.headers["Allow"] = ", ".join(methods)
        return response

    @app.get("/healthz")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", response_model=None)
    def ready() -> Response | dict[str, str]:
        try:
            if all(check() for check in readiness_checks):
                return {"status": "ok"}
        except Exception:
            return _problem("not-ready", "Not ready", 503)
        return _problem("not-ready", "Not ready", 503)

    for router in routers:
        app.include_router(router, prefix="/api/v1")
    FastAPIInstrumentor.instrument_app(app, exclude_spans=["receive", "send"])
    return app
