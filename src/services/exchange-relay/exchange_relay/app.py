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
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.exchange.dispatcher import dispatch_pass, release_lease
from critical_path.exchange.receiver import receive_pass
from critical_path.exchange.servicebus import ServiceBusTransport, transport_from_environment
from critical_path.service import create_app
from fastapi import FastAPI

from exchange_relay.apply import apply_next_entry

_LOGGER = logging.getLogger("exchange_relay")
_UNIT = "exchange-relay"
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
)


@dataclass(frozen=True)
class _Settings:
    catalogue: MessageCatalogue
    queues: tuple[str, ...]
    receive_interval: float
    apply_interval: float
    dispatch_interval: float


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


def _interval(name: str) -> float:
    value = float(os.environ.get(name, "2"))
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
        return _Settings(
            catalogue,
            queues,
            _interval("RECEIVE_INTERVAL_SECONDS"),
            _interval("APPLY_INTERVAL_SECONDS"),
            _interval("DISPATCH_INTERVAL_SECONDS"),
        ), True
    except (ValueError, OSError):
        return None, False


def _log_failure(operation: str, error: Exception) -> None:
    _LOGGER.error("Exchange relay %s failed: %s", operation, type(error).__name__)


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
        return None


async def _pause(stop: asyncio.Event, interval: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=interval)


async def _receive_loop(
    settings: _Settings,
    transport: ServiceBusTransport,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
) -> None:
    while not stop.is_set():
        for queue in settings.queues:
            if stop.is_set():
                break
            await _run(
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
                ),
            )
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
            if result is None:
                break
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
        await _run(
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
        await _pause(stop, settings.dispatch_interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: _Settings | None = app.state.settings
    transports: list[ServiceBusTransport] = []
    tasks: list[asyncio.Task[None]] = []
    stop = asyncio.Event()
    holder = f"exchange-relay-{uuid4()}"
    try:
        if settings is not None:
            try:
                transports.append(transport_from_environment("cloud"))
                transports.append(transport_from_environment("cloud"))
                clock = SystemClock()
                writer = AuditWriter(clock)
                tasks = [
                    asyncio.create_task(
                        _receive_loop(settings, transports[0], stop, writer, clock)
                    ),
                    asyncio.create_task(_apply_loop(settings, stop, writer, clock, holder)),
                    asyncio.create_task(
                        _dispatch_loop(settings, transports[1], stop, writer, clock, holder)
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
                    await _run("transport close", transport.close)
        else:
            for transport in transports:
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
