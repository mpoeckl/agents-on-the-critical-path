"""Cloud partner-message intake service under sections 3.7 and 15.5."""

import asyncio
import logging
import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
from critical_path.agents.cloud_intake import IntakeSettings, intake_next_message
from critical_path.agents.screening import screening_from_environment
from critical_path.agents.specifications import (
    ToolManifests,
    load_agent_specifications,
)
from critical_path.core.clock import SystemClock
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange.catalogue import load_message_types
from critical_path.models import (
    ChatModel,
    ModelRole,
    create_chat_model,
    load_model_roles,
    load_profiles,
    model_settings_from_environment,
)
from critical_path.service import create_app
from fastapi import FastAPI

_LOGGER = logging.getLogger("workflow_host.cloud")
_UNIT = "workflow-host"


@dataclass(frozen=True, slots=True)
class _Settings:
    intake: IntakeSettings
    interval: float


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
        return False
    try:
        connection = _database_connection()
        connection.close()
        return True
    except Exception:
        return False


def _configuration() -> tuple[_Settings | None, bool]:
    model: ChatModel | None = None
    step = "database"
    try:
        if not os.environ.get("DATABASE_CONNECTION_STRING", "").strip():
            raise ValueError
        if int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5")) <= 0:
            raise ValueError
        config_root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
        contracts = Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
        environment = os.environ.get("MODEL_ENVIRONMENT", "inner-loop")
        step = "model-roles"
        roles: dict[str, ModelRole] = load_model_roles(
            config_root / "models", zone="cloud", environment=environment
        )
        step = "profiles"
        profiles = load_profiles(config_root / "models" / "profiles")
        step = "agents"
        specifications = load_agent_specifications(
            config_root / "agents",
            contracts_directory=contracts / "agents",
            manifests=ToolManifests({}, {}),
            profiles=profiles,
            roles=roles,
            zone="cloud",
        )
        if set(specifications) != {("hello-intake", 1)}:
            raise ValueError
        specification = specifications[("hello-intake", 1)]
        if set(roles) != {"extraction"} or specification.model_role != "extraction":
            raise ValueError
        role = roles["extraction"]
        step = "model-clients"
        model = create_chat_model(
            role,
            profiles[role.profile],
            **model_settings_from_environment(),
        )
        step = "message-types"
        catalogue = load_message_types(config_root / "exchange" / "message-types.yaml", contracts)
        step = "screening"
        screening = screening_from_environment()
        step = "runtime-settings"
        interval = float(os.environ.get("INTAKE_INTERVAL_SECONDS", "2"))
        source = os.environ.get("EXCHANGE_SOURCE", "urn:zone:cloud:exchange-relay")
        if (
            not math.isfinite(interval)
            or interval <= 0
            or not source.startswith("urn:zone:cloud:")
            or len(source) > 255
        ):
            raise ValueError
        return (
            _Settings(
                IntakeSettings(
                    specification=specification,
                    model=model,
                    role=role,
                    screening=screening,
                    catalogue=catalogue,
                    source=source,
                ),
                interval,
            ),
            True,
        )
    except Exception as error:
        _LOGGER.error("Configuration load failed: step=%s error=%s", step, type(error).__name__)
        if model is not None:
            model.close()
        return None, False


async def _pause(stop: asyncio.Event, interval: float) -> None:
    with suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=interval)


async def _intake_loop(
    settings: _Settings,
    stop: asyncio.Event,
    writer: AuditWriter,
    clock: SystemClock,
    holder: str,
) -> None:
    while not stop.is_set():
        try:
            while not stop.is_set():
                outcome = await asyncio.to_thread(
                    intake_next_message,
                    connection_factory=_database_connection,
                    writer=writer,
                    settings=settings.intake,
                    clock=clock,
                    holder=holder,
                )
                if outcome is None:
                    break
        except Exception as error:
            _LOGGER.error("Cloud intake failed: %s", type(error).__name__)
        await _pause(stop, settings.interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: _Settings | None = app.state.settings
    stop = asyncio.Event()
    task: asyncio.Task[None] | None = None
    if settings is not None:
        clock = SystemClock()
        task = asyncio.create_task(
            _intake_loop(settings, stop, AuditWriter(clock), clock, f"{_UNIT}-{uuid4()}")
        )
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
        if settings is not None:
            settings.intake.model.close()


def create() -> FastAPI:
    """Create the cloud intake host and its readiness checks under section 15.5."""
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
    return app


app = create()
