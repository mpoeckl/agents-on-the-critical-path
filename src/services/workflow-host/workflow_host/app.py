"""Health-only workflow host service from sections 9.3 and 15.5."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import mssql_python
from critical_path.service import create_app
from fastapi import FastAPI

_LOGGER = logging.getLogger("workflow_host")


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


def _configuration_ready() -> bool:
    directory = os.environ.get("CONFIG_DIRECTORY")
    return directory is None or bool(directory) and Path(directory).is_dir()


async def _worker_pass(app: FastAPI) -> None:
    for background_pass in app.state.background_passes:
        try:
            await asyncio.to_thread(background_pass)
        except Exception as error:
            _LOGGER.error("Workflow host pass failed: %s", type(error).__name__)


async def _worker_loop(app: FastAPI, interval: float) -> None:
    while True:
        await _worker_pass(app)
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    tasks: list[asyncio.Task[None]] = []
    if app.state.connection_factory is not None and app.state.background_passes:
        interval = float(os.environ.get("WORKFLOW_HOST_INTERVAL_SECONDS", "1"))
        if interval <= 0:
            raise RuntimeError("Workflow host interval is invalid")
        tasks.append(asyncio.create_task(_worker_loop(app, interval)))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def create() -> FastAPI:
    """Create health-only HTTP routes and the local workflow worker."""
    factory = _database_connection if os.environ.get("DATABASE_CONNECTION_STRING") else None
    app = create_app(
        "workflow-host",
        routers=[],
        readiness_checks=[_database_ready, _configuration_ready],
        lifespan_context=_lifespan,
    )
    app.state.connection_factory = factory
    app.state.background_passes = []
    return app


app = create()
