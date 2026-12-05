"""Worker-only action executor service from sections 9.3 and 15.5."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import mssql_python
from critical_path.decisions.config import load_decision_types
from critical_path.service import create_app
from fastapi import FastAPI

from action_executor.executor import ActionExecutor
from action_executor.sample_adapter import SqlSampleActionAdapter

_LOGGER = logging.getLogger("action_executor")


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


def _configuration() -> tuple[dict[tuple[str, int], dict[str, Any]], bool]:
    directory = Path(os.environ.get("DECISION_TYPES_DIRECTORY", "config/decision-types"))
    contracts = Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
    if not directory.is_dir():
        _LOGGER.error("Configuration load failed: step=decision-types error=ValueError")
        return {}, False
    try:
        return load_decision_types(directory, contracts), True
    except (OSError, ValueError) as error:
        _LOGGER.error(
            "Configuration load failed: step=decision-types error=%s", type(error).__name__
        )
        return {}, False


def _run_pass(app: FastAPI) -> None:
    app.state.executor.process_pending()


async def _worker_pass(app: FastAPI) -> None:
    try:
        await asyncio.to_thread(_run_pass, app)
    except Exception as error:
        _LOGGER.error("Action executor pass failed: %s", type(error).__name__)


async def _worker_loop(app: FastAPI, interval: float) -> None:
    while True:
        await _worker_pass(app)
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    tasks: list[asyncio.Task[None]] = []
    if app.state.connection_factory is not None:
        interval = float(os.environ.get("ACTION_EXECUTOR_INTERVAL_SECONDS", "1"))
        if interval <= 0:
            raise RuntimeError("Action executor interval is invalid")
        tasks.append(asyncio.create_task(_worker_loop(app, interval)))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def create() -> FastAPI:
    """Create health-only HTTP routes and the local action worker."""
    decision_types, configuration_valid = _configuration()
    factory = _database_connection if os.environ.get("DATABASE_CONNECTION_STRING") else None
    executor = (
        ActionExecutor(
            factory,
            SqlSampleActionAdapter(factory),
            decision_types,
        )
        if factory is not None
        else None
    )
    app = create_app(
        "action-executor",
        routers=[],
        readiness_checks=[
            ("database", _database_ready),
            ("configuration", lambda: configuration_valid),
        ],
        lifespan_context=_lifespan,
    )
    app.state.connection_factory = factory
    app.state.executor = executor
    app.state.decision_types = decision_types
    return app


app = create()
