"""Cloud exchange worker and health service from sections 7.2, 7.6 and 15.5."""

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
from critical_path.exchange.servicebus import ServiceBusTransport, transport_from_environment
from critical_path.service import create_app
from fastapi import FastAPI
from opentelemetry import _logs
from opentelemetry._logs import SeverityNumber

from exchange_relay.apply import apply_next_entry
from exchange_relay.reports import expire_requests, periodic_report

_LOGGER = logging.getLogger("exchange_relay")
_UNIT = "exchange-relay"
_FAILED = object()
_SETTINGS = (
    "DATABASE_CONNECTION_STRING",
    "DATABASE_LOGIN_TIMEOUT_SECONDS",
    "SERVICEBUS_CONNECTION_STRING",
    "SERVICEBUS_NAMESPACE",
    "EXCHANGE_CLIENT_ID",
    "CONFIG_DIRECTORY",
    "CONTRACTS_DIRECTORY",
    "RECEIVE_INTERVAL_SECONDS",
    "APPLY_INTERVAL_SECONDS",
    "DISPATCH_INTERVAL_SECONDS",
    "EXPIRY_INTERVAL_SECONDS",
    "PERIODIC_REPORT_INTERVAL_SECONDS",
    "RECONCILIATION_HORIZON_DAYS",
    "EXCHANGE_SOURCE",
)


@dataclass(frozen=True)
class _Settings:
    catalogue: MessageCatalogue
    queues: tuple[str, ...]
    receive_interval: float
    apply_interval: float
    dispatch_interval: float
    expiry_interval: float
    periodic_report_interval: float
    reconciliation_horizon_days: int
    exchange_source: str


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


def _interval(name: str, default: str = "2") -> float:
    value = float(os.environ.get(name, default))
    if not math.isfinite(value) or value <= 0:
        raise ValueError("Invalid worker interval")
    return value


def _configuration() -> tuple[_Settings | None, bool]:
    if not any(name in os.environ for name in _SETTINGS):
        return None, True
    try:
        if not os.environ.get("DATABASE_CONNECTION_STRING", "").strip():
            raise ValueError
        if int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5")) <= 0:
            raise ValueError
        connection_string = os.environ.get("SERVICEBUS_CONNECTION_STRING", "")
        if connection_string:
            if not any(
                part.strip().casefold() == "usedevelopmentemulator=true"
                for part in connection_string.split(";")
            ):
                raise ValueError
        elif not os.environ.get("SERVICEBUS_NAMESPACE", "").strip() or (
            "EXCHANGE_CLIENT_ID" not in os.environ
        ):
            raise ValueError
        catalogue = load_message_types(
            Path(os.environ.get("CONFIG_DIRECTORY", "config")) / "exchange" / "message-types.yaml",
            Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts")),
        )
        queues = tuple(
            sorted(
                {
                    catalogue.queue(item.type)
                    for item in catalogue.message_types()
                    if item.direction == "local-to-cloud"
                }
            )
        )
        reconciliation_horizon_days = int(os.environ.get("RECONCILIATION_HORIZON_DAYS", "14"))
        exchange_source = os.environ.get("EXCHANGE_SOURCE", "urn:zone:cloud:exchange-relay")
        if reconciliation_horizon_days < 0 or not exchange_source:
            raise ValueError
        return _Settings(
            catalogue,
            queues,
            _interval("RECEIVE_INTERVAL_SECONDS"),
            _interval("APPLY_INTERVAL_SECONDS"),
            _interval("DISPATCH_INTERVAL_SECONDS"),
            _interval("EXPIRY_INTERVAL_SECONDS", "60"),
            _interval("PERIODIC_REPORT_INTERVAL_SECONDS", "3600"),
            reconciliation_horizon_days,
            exchange_source,
        ), True
    except (ValueError, OSError):
        return None, False


def _log_failure(operation: str, error: Exception) -> None:
    _LOGGER.error("Exchange relay %s failed: %s", operation, type(error).__name__)


def _security_event(event_type: str, code: str) -> None:
    _logs.get_logger("critical_path").emit(
        severity_number=SeverityNumber.WARN,
        body="cp.event",
        attributes={"cp.event_type": event_type, "cp.outcome": code},
    )


def _dead_letter_alert() -> None:
    _logs.get_logger("critical_path").emit(
        severity_number=SeverityNumber.WARN,
        body="cp.event",
        attributes={"cp.event_type": "exchange.dead-lettered"},
    )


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
                "receive transport", lambda: transport_from_environment("cloud")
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
                    zone="cloud",
                    unit=_UNIT,
                    queue=queue,
                    writer=writer,
                    clock=clock,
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


async def _apply_loop(
    settings: _Settings,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
    holder: str,
) -> None:
    while not stop.is_set():
        while not stop.is_set():
            result = await _run(
                "apply",
                lambda: apply_next_entry(
                    connection_factory=_database_connection,
                    writer=writer,
                    catalogue=settings.catalogue,
                    clock=clock,
                    holder=holder,
                ),
            )
            if result is None or result is _FAILED:
                break
            if result == "dead-lettered":
                await _run("dead-letter alert", _dead_letter_alert)
        await _pause(stop, settings.apply_interval)


async def _dispatch_loop(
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
                zone="cloud",
                unit=_UNIT,
                holder=holder,
                writer=writer,
                clock=clock,
                contracts=None,
            ),
        )
        if isinstance(result, DispatchResult) and result.failed:
            _log_failure("dispatch", ContentFreeError("exchange-unavailable"))
        await _pause(stop, settings.dispatch_interval)


async def _expiry_loop(
    settings: _Settings,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
) -> None:
    while not stop.is_set():
        await _run(
            "request expiry",
            lambda: expire_requests(
                connection_factory=_database_connection,
                writer=writer,
                catalogue=settings.catalogue,
                clock=clock,
                source=settings.exchange_source,
            ),
        )
        await _pause(stop, settings.expiry_interval)


async def _periodic_report_loop(
    settings: _Settings,
    stop: asyncio.Event,
    clock: SystemClock,
) -> None:
    while not stop.is_set():
        await _run(
            "periodic report",
            lambda: periodic_report(
                connection_factory=_database_connection,
                catalogue=settings.catalogue,
                clock=clock,
                horizon_days=settings.reconciliation_horizon_days,
                source=settings.exchange_source,
            ),
        )
        await _pause(stop, settings.periodic_report_interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: _Settings | None = app.state.settings
    transports: list[ServiceBusTransport | None] = []
    tasks: list[asyncio.Task[None]] = []
    stop = asyncio.Event()
    holder = f"exchange-relay-{uuid4()}"
    try:
        if settings is not None:
            try:
                transports.append(transport_from_environment("cloud"))
                dispatch_transport = transport_from_environment("cloud")
                transports.append(dispatch_transport)
                clock = SystemClock()
                writer = AuditWriter(clock)
                tasks = [
                    asyncio.create_task(
                        _receive_loop(app, settings, transports, stop, writer, clock)
                    ),
                    asyncio.create_task(_apply_loop(settings, stop, writer, clock, holder)),
                    asyncio.create_task(
                        _dispatch_loop(settings, dispatch_transport, stop, writer, clock, holder)
                    ),
                    asyncio.create_task(_expiry_loop(settings, stop, writer, clock)),
                    asyncio.create_task(_periodic_report_loop(settings, stop, clock)),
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
    """Create cloud relay workers and health-only routes under sections 7.6 and 15.5."""
    settings, valid = _configuration()
    app = create_app(
        _UNIT,
        routers=[],
        readiness_checks=[_database_ready, lambda: app.state.configuration_valid],
        lifespan_context=_lifespan,
    )
    app.state.settings = settings
    app.state.configuration_valid = valid
    return app


app = create()
