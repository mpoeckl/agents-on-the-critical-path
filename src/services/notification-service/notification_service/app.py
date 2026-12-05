"""Notification worker and health endpoints under sections 8.3 and 15.5."""

import asyncio
import logging
import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import mssql_python
from critical_path.core.clock import SystemClock
from critical_path.service import create_app
from fastapi import FastAPI

from notification_service.channels import LogChannel
from notification_service.delivery import deliver_next

_LOGGER = logging.getLogger(__name__)
_SETTINGS = (
    "DATABASE_CONNECTION_STRING",
    "DATABASE_LOGIN_TIMEOUT_SECONDS",
    "NOTIFICATION_LINK_BASE",
    "NOTIFICATION_CHANNEL",
    "DELIVERY_INTERVAL_SECONDS",
)


@dataclass(frozen=True)
class _Settings:
    link_base: str
    interval: float


def _configuration() -> tuple[_Settings | None, bool]:
    if not any(name in os.environ for name in _SETTINGS):
        return None, True
    step = "database"
    try:
        if not os.environ.get("DATABASE_CONNECTION_STRING", "").strip():
            raise ValueError
        if int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5")) <= 0:
            raise ValueError
        if os.environ.get("NOTIFICATION_CHANNEL", "log") != "log":
            step = "notification-channel"
            raise ValueError
        step = "notification-link"
        link_base = os.environ.get("NOTIFICATION_LINK_BASE", "")
        url = urlsplit(link_base)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or any(character.isspace() or ord(character) < 32 for character in link_base)
            or any(character in link_base for character in ("?", "#", "\\"))
        ):
            raise ValueError
        if url.port is not None and url.port < 1:
            raise ValueError
        step = "runtime-settings"
        interval = float(os.environ.get("DELIVERY_INTERVAL_SECONDS", "2"))
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError
        return _Settings(link_base.rstrip("/"), interval), True
    except ValueError as error:
        _LOGGER.error("Configuration load failed: step=%s error=%s", step, type(error).__name__)
        return None, False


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


async def _delivery_loop(settings: _Settings, stop: asyncio.Event) -> None:
    channel = LogChannel()
    clock = SystemClock()
    while not stop.is_set():
        while not stop.is_set():
            try:
                result = await asyncio.to_thread(
                    deliver_next,
                    connection_factory=_database_connection,
                    channel=channel,
                    clock=clock,
                    link_base=settings.link_base,
                )
            except Exception:
                _LOGGER.error("notification.delivery-failed")
                break
            if result is None:
                break
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=settings.interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    stop = asyncio.Event()
    settings = app.state.settings
    task = asyncio.create_task(_delivery_loop(settings, stop)) if settings is not None else None
    try:
        yield
    finally:
        stop.set()
        if task is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise


def create() -> FastAPI:
    """Create a worker without business ingress under sections 8.3 and 15.5."""
    settings, valid = _configuration()
    app = create_app(
        "notification-service",
        routers=[],
        readiness_checks=[
            ("database", _database_ready),
            ("configuration", lambda: app.state.configuration_valid),
        ],
        lifespan_context=_lifespan,
    )
    app.state.settings = settings
    app.state.configuration_valid = valid
    return app


app = create()
