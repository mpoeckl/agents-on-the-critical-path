"""Local exchange workers and health service from sections 7.2, 7.6 and 15.5."""

import asyncio
import logging
import math
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.dispatcher import DispatchResult, dispatch_pass, release_lease
from critical_path.exchange.receiver import receive_pass
from critical_path.exchange.release import ReleaseContract, load_release_contracts
from critical_path.exchange.reports import mark_unmatched, process_next_report
from critical_path.exchange.servicebus import ServiceBusTransport, transport_from_environment
from critical_path.service import create_app
from critical_path.telemetry.logging import operations_alert, security_signal
from fastapi import FastAPI

_LOGGER = logging.getLogger("boundary_gateway")
_UNIT = "boundary-gateway"
_FAILED = object()
_SETTINGS = (
    "DATABASE_CONNECTION_STRING",
    "DATABASE_LOGIN_TIMEOUT_SECONDS",
    "SERVICEBUS_CONNECTION_STRING",
    "SERVICEBUS_NAMESPACE",
    "EXCHANGE_CREDENTIAL",
    "EXCHANGE_TENANT_ID",
    "EXCHANGE_CLIENT_ID",
    "EXCHANGE_CERTIFICATE_PATH",
    "AZURE_FEDERATED_TOKEN_FILE",
    "CONFIG_DIRECTORY",
    "CONTRACTS_DIRECTORY",
    "DISPATCH_INTERVAL_SECONDS",
    "RECEIVE_INTERVAL_SECONDS",
    "REPORT_INTERVAL_SECONDS",
    "FUTURE_TOLERANCE_SECONDS",
    "EXCHANGE_EVIDENCE_DAYS",
    "MAX_PROCESSING_ATTEMPTS",
    "UNMATCHED_HORIZON_DAYS",
)


@dataclass(frozen=True)
class _Settings:
    catalogue: MessageCatalogue
    contracts: dict[str, ReleaseContract]
    queues: tuple[str, ...]
    dispatch_interval: float
    receive_interval: float
    report_interval: float
    future_tolerance_seconds: int
    evidence_days: int
    max_attempts: int
    unmatched_horizon_days: int


def _database_connection() -> Any:
    connection_string = os.environ.get("DATABASE_CONNECTION_STRING")
    if not connection_string:
        raise RuntimeError("Database is not configured")
    timeout = int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5"))
    if timeout <= 0:
        raise RuntimeError("Database timeout is invalid")
    return mssql_python.connect(connection_string, timeout=timeout)


def _database_ready() -> bool:
    if not os.environ.get("DATABASE_CONNECTION_STRING"):
        return True
    try:
        connection = _database_connection()
        connection.close()
        return True
    except Exception:
        return False


def _interval(name: str, default: str) -> float:
    value = float(os.environ.get(name, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid worker interval")
    return value


def _integer(name: str, default: str, *, minimum: int = 1) -> int:
    value = int(os.environ.get(name, default))
    if value < minimum:
        raise ValueError("Invalid exchange setting")
    return value


def _configuration() -> tuple[_Settings | None, bool]:
    if not any(name in os.environ for name in _SETTINGS):
        return None, True
    step = "credentials"
    try:
        if not os.environ.get("DATABASE_CONNECTION_STRING", "").strip():
            raise ValueError
        _integer("DATABASE_LOGIN_TIMEOUT_SECONDS", "5")
        mode = os.environ.get("EXCHANGE_CREDENTIAL", "certificate")
        if mode not in {"certificate", "workload-identity"}:
            raise ValueError
        connection_string = os.environ.get("SERVICEBUS_CONNECTION_STRING", "")
        if connection_string:
            if not any(
                part.strip().casefold() == "usedevelopmentemulator=true"
                for part in connection_string.split(";")
            ):
                raise ValueError
        else:
            credential_setting = (
                "EXCHANGE_CERTIFICATE_PATH"
                if mode == "certificate"
                else "AZURE_FEDERATED_TOKEN_FILE"
            )
            if not all(
                os.environ.get(name, "").strip()
                for name in (
                    "SERVICEBUS_NAMESPACE",
                    "EXCHANGE_TENANT_ID",
                    "EXCHANGE_CLIENT_ID",
                    credential_setting,
                )
            ):
                raise ValueError
        step = "message-types"
        root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
        catalogue = load_message_types(
            root / "exchange" / "message-types.yaml",
            Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts")),
        )
        step = "release-contracts"
        contracts = load_release_contracts(root / "release-contracts", catalogue)
        queues = tuple(
            sorted(
                {
                    catalogue.queue(item.type)
                    for item in catalogue.message_types()
                    if item.direction == "cloud-to-local"
                }
            )
        )
        step = "runtime-settings"
        return _Settings(
            catalogue,
            contracts,
            queues,
            _interval("DISPATCH_INTERVAL_SECONDS", "1"),
            _interval("RECEIVE_INTERVAL_SECONDS", "2"),
            _interval("REPORT_INTERVAL_SECONDS", "2"),
            _integer("FUTURE_TOLERANCE_SECONDS", "300", minimum=0),
            _integer("EXCHANGE_EVIDENCE_DAYS", "30", minimum=0),
            _integer("MAX_PROCESSING_ATTEMPTS", "5"),
            _integer("UNMATCHED_HORIZON_DAYS", "14", minimum=0),
        ), True
    except (ValueError, OSError) as error:
        _LOGGER.error("Configuration load failed: step=%s error=%s", step, type(error).__name__)
        return None, False


def _security_event(event_type: str, code: str) -> None:
    security_signal(event_type, code)


def _dead_letter_alert() -> None:
    operations_alert("exchange.dead-lettered")


def _log_failure(operation: str, error: Exception) -> None:
    _LOGGER.error("Boundary gateway %s failed: %s", operation, type(error).__name__)


async def _run(operation: str, function: Callable[[], Any]) -> Any:
    task = asyncio.create_task(asyncio.to_thread(function))
    try:
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            with suppress(Exception):
                await task
            raise
    except Exception as error:
        _log_failure(operation, error)
        return _FAILED


async def _pause(stop: asyncio.Event, interval: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=interval)


async def _receive_loop(
    app: FastAPI,
    settings: _Settings,
    transports: list[ServiceBusTransport | None],
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
) -> None:
    while not stop.is_set():
        transport = transports[0]
        if transport is None:
            replacement = await _run(
                "receive transport", lambda: transport_from_environment("local")
            )
            if replacement is _FAILED:
                await _pause(stop, settings.receive_interval)
                continue
            transport = replacement
            transports[0] = transport
        for queue in settings.queues:
            if stop.is_set():
                break
            result = await _run(
                "receive",
                partial(
                    receive_pass,
                    _database_connection,
                    transport,
                    settings.catalogue,
                    zone="local",
                    unit=_UNIT,
                    queue=queue,
                    writer=writer,
                    clock=clock,
                    future_tolerance_seconds=settings.future_tolerance_seconds,
                    evidence_days=settings.evidence_days,
                    on_security_event=_security_event,
                ),
            )
            if result is _FAILED:
                closed = await _run("receive transport close", transport.close)
                if closed is _FAILED:
                    app.state.configuration_valid = False
                    return
                transports[0] = None
                break
        await _pause(stop, settings.receive_interval)


async def _report_loop(
    settings: _Settings,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
    holder: str,
) -> None:
    while not stop.is_set():
        while not stop.is_set():
            result = await _run(
                "report",
                lambda: process_next_report(
                    connection_factory=_database_connection,
                    writer=writer,
                    catalogue=settings.catalogue,
                    clock=clock,
                    holder=holder,
                    max_attempts=settings.max_attempts,
                    on_security_event=_security_event,
                ),
            )
            if result is None or result is _FAILED:
                break
            if result == "dead-lettered":
                _dead_letter_alert()
        if not stop.is_set():
            await _run(
                "unmatched",
                lambda: mark_unmatched(
                    _database_connection,
                    writer,
                    now=clock.now(),
                    horizon_days=settings.unmatched_horizon_days,
                ),
            )
        await _pause(stop, settings.report_interval)


async def _dispatch_loop(
    app: FastAPI,
    settings: _Settings,
    transport: ServiceBusTransport,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
    holder: str,
) -> None:
    while not stop.is_set():
        result = await _run(
            "dispatch",
            lambda: dispatch_pass(
                _database_connection,
                transport,
                settings.catalogue,
                zone="local",
                unit=_UNIT,
                holder=holder,
                writer=writer,
                clock=clock,
                contracts=settings.contracts,
                on_security_event=_security_event,
            ),
        )
        if isinstance(result, DispatchResult):
            app.state.oldest_pending_seconds = result.oldest_pending_seconds
            if result.failed:
                _log_failure("dispatch", ContentFreeError("exchange-unavailable"))
        await _pause(stop, settings.dispatch_interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: _Settings | None = app.state.settings
    transports: list[ServiceBusTransport | None] = []
    tasks: list[asyncio.Task[None]] = []
    stop = asyncio.Event()
    holder = f"boundary-gateway-{uuid4()}"
    try:
        if settings is not None:
            try:
                transports.append(transport_from_environment("local"))
                dispatch_transport = transport_from_environment("local")
                transports.append(dispatch_transport)
                clock = SystemClock()
                writer = AuditWriter(clock)
                tasks = [
                    asyncio.create_task(
                        _receive_loop(app, settings, transports, stop, writer, clock)
                    ),
                    asyncio.create_task(_report_loop(settings, stop, writer, clock, holder)),
                    asyncio.create_task(
                        _dispatch_loop(
                            app, settings, dispatch_transport, stop, writer, clock, holder
                        )
                    ),
                ]
            except Exception as error:
                app.state.configuration_valid = False
                _log_failure("startup", error)
        yield
    finally:
        stop.set()
        if tasks:
            pending = asyncio.gather(*tasks, return_exceptions=True)
            try:
                await asyncio.shield(pending)
            except asyncio.CancelledError:
                await pending
                raise
            finally:
                await _run("lease release", lambda: release_lease(_database_connection, holder))
                for transport in transports:
                    if transport is not None:
                        await _run("transport close", transport.close)
        else:
            for transport in transports:
                if transport is not None:
                    await _run("transport close", transport.close)


def create() -> FastAPI:
    """Create local gateway workers and health routes under sections 7.6 and 15.5."""
    settings, valid = _configuration()
    app = create_app(
        _UNIT,
        routers=[],
        readiness_checks=[
            ("database", _database_ready),
            ("configuration", lambda: app.state.configuration_valid),
        ],
        lifespan_context=_lifespan,
    )
    app.state.settings = settings
    app.state.configuration_valid = valid
    app.state.oldest_pending_seconds = None
    return app


app = create()
