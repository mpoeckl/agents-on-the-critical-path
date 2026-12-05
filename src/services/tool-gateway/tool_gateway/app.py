"""Tool gateway application and trusted configuration under sections 4.6 and 9.3."""

import asyncio
import json
import logging
import math
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import mssql_python
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.specifications import load_agent_specifications, load_tool_manifests
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.decisions.config import load_decision_types
from critical_path.models import (
    EmbeddingModel,
    create_embedding_model,
    load_profiles,
    model_settings_from_environment,
)
from critical_path.models.roles import load_model_roles
from critical_path.rules.releases import load_rule_sets
from critical_path.security.in_cluster import create_service_token_validator
from critical_path.security.run_tokens import PublicRunTokenKeys, RunTokenKeys
from critical_path.security.service_tokens import PermissionMatrix, ServiceTokenValidator
from critical_path.service import create_app
from fastapi import FastAPI

from tool_gateway.indexing import index_pass
from tool_gateway.invocations import router as tools_router
from tool_gateway.retrieval import make_search_guidance
from tool_gateway.rules import router
from tool_gateway.sample_rules import REGISTRY
from tool_gateway.sample_tools import REGISTRY as TOOL_REGISTRY
from tool_gateway.validation import router as validation_router

_PERMISSIONS = PermissionMatrix(
    {
        "workflow-host": ["rules.evaluate", "rules.rank", "tools.invoke", "validation.check"],
        "evaluation-runner": ["rules.evaluate", "rules.rank", "tools.invoke"],
        "decision-service": ["rules.evaluate"],
    }
)
_LOGGER = logging.getLogger("tool_gateway")


async def _worker_loop(app: FastAPI, interval: float) -> None:
    while True:
        try:
            await asyncio.to_thread(
                index_pass,
                app.state.connection_factory,
                app.state.connector_client,
                app.state.embedding_model,
                app.state.model_roles["embedding"],
                app.state.registration_client,
                now=SystemClock().now(),
            )
        except ContentFreeError as error:
            _LOGGER.error("Indexing pass failed: %s", error.code)
        except Exception:
            _LOGGER.error("Indexing pass failed: %s", "internal-error")
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    task = None
    if (
        app.state.configuration_valid
        and app.state.connection_factory is not None
        and app.state.connector_client is not None
        and app.state.registration_client is not None
        and app.state.embedding_model is not None
    ):
        interval = float(os.environ.get("INDEX_INTERVAL_SECONDS", "30"))
        if not math.isfinite(interval) or interval <= 0:
            raise RuntimeError("Index interval is invalid")
        task = asyncio.create_task(_worker_loop(app, interval))
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        for client in (app.state.registration_client, app.state.connector_client):
            if client is not None:
                client.close()


def _database_connection() -> Any:
    connection_string = os.environ.get("DATABASE_CONNECTION_STRING")
    if not connection_string:
        raise RuntimeError("Database is not configured")
    return mssql_python.connect(connection_string, timeout=5)


def _database_ready(app: FastAPI) -> bool:
    try:
        if app.state.connection_factory is None:
            return False
        connection = app.state.connection_factory()
        connection.close()
        return True
    except Exception:
        return False


def _validator() -> ServiceTokenValidator | None:
    audience = os.environ.get("SERVICE_TOKEN_AUDIENCE")
    accounts = os.environ.get("SERVICE_ACCOUNT_UNITS")
    if audience and accounts:
        try:
            mapping = json.loads(accounts)
            if isinstance(mapping, dict) and all(
                isinstance(key, str) and isinstance(value, str) for key, value in mapping.items()
            ):
                return create_service_token_validator(
                    audience=audience, service_account_units=mapping
                )
        except (OSError, ValueError):
            pass
    return None


def create(
    *,
    service_validator: ServiceTokenValidator | None = None,
    run_keys: RunTokenKeys | None = None,
    embedding_model: EmbeddingModel | None = None,
) -> FastAPI:
    """Create the gateway and fail readiness when trusted configuration is missing."""
    root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
    valid = False
    releases = {}
    definitions = {}
    decision_types = {}
    implementations = {}
    agents = {}
    model_roles = {}
    manifests = None
    tools = dict(TOOL_REGISTRY)
    step = "directories"
    try:
        if not all(
            (root / name).is_dir()
            for name in ("agents", "decision-types", "models", "rule-sets", "workflows")
        ):
            raise ValueError
        step = "model-roles"
        model_roles = load_model_roles(
            root / "models",
            zone="local",
            environment=os.environ.get("MODEL_ENVIRONMENT", "inner-loop"),
        )
        role = model_roles["embedding"]
        if role.dimensions != 384:
            raise ValueError
        step = "profiles"
        if embedding_model is None:
            profiles = load_profiles(root / "models" / "profiles")
            step = "model-clients"
            embedding_model = create_embedding_model(
                role, profiles[role.profile], **model_settings_from_environment()
            )
        tools["search_guidance"] = make_search_guidance(
            lambda: app.state.connection_factory(), embedding_model, role
        )
        step = "tool-manifests"
        manifests = load_tool_manifests(root / "tools" / "manifests.yaml")
        if any(
            manifests.tools.get(name) != implementation.category
            or (
                implementation.argument_model_role is not None
                and implementation.argument_model_role not in model_roles
            )
            for name, implementation in tools.items()
        ):
            raise ValueError
        step = "agents"
        agents = load_agent_specifications(
            root / "agents",
            contracts_directory=Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts")) / "agents",
            manifests=manifests,
            roles=model_roles,
        )
        step = "decision-types"
        decision_types = load_decision_types(
            root / "decision-types", Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
        )
        step = "rule-sets"
        releases = load_rule_sets(root / "rule-sets")
        step = "workflows"
        definitions = load_workflow_definitions(
            root / "workflows",
            decision_types=decision_types,
            rule_sets=releases,
            tools=tools,
            agents=agents,
        )
        implementations = {
            key: REGISTRY[release.identifier](release) for key, release in releases.items()
        }
        valid = bool(decision_types and releases and definitions)
        if not valid:
            step = (
                "decision-types"
                if not decision_types
                else "rule-sets"
                if not releases
                else "workflows"
            )
            _LOGGER.error("Configuration load failed: step=%s error=ValueError", step)
    except (OSError, ValueError, KeyError) as error:
        _LOGGER.error("Configuration load failed: step=%s error=%s", step, type(error).__name__)
    if run_keys is None:
        try:
            key_file = os.environ.get("RUN_TOKEN_PUBLIC_KEY_FILE")
            if key_file:
                run_keys = PublicRunTokenKeys.from_pem(
                    os.environ.get("RUN_TOKEN_ENVIRONMENT", "local"),
                    os.environ.get("RUN_TOKEN_KEY_ID", "local"),
                    key_file,
                )
            else:
                _LOGGER.error("Configuration load failed: step=run-keys error=ValueError")
        except (OSError, ValueError) as error:
            _LOGGER.error("Configuration load failed: step=run-keys error=%s", type(error).__name__)
    app = create_app(
        "tool-gateway",
        routers=[],
        internal_routers=[router, tools_router, validation_router],
        readiness_checks=[
            ("configuration", lambda: valid),
            ("run-keys", lambda: run_keys is not None),
            ("connector-client", lambda: app.state.connector_client is not None),
            ("database", lambda: _database_ready(app)),
        ],
        service_validator=service_validator if service_validator is not None else _validator(),
        permissions=_PERMISSIONS,
        lifespan_context=_lifespan,
    )
    app.state.rule_sets = releases
    app.state.workflows = definitions
    app.state.decision_types = decision_types
    app.state.implementations = implementations
    app.state.tools = tools
    app.state.agents = agents
    app.state.model_roles = model_roles
    app.state.embedding_model = embedding_model
    app.state.configuration_valid = valid
    app.state.run_keys = run_keys
    app.state.connection_factory = (
        _database_connection if os.environ.get("DATABASE_CONNECTION_STRING") else None
    )
    connector_url = os.environ.get("CONNECTOR_HOST_URL")
    connector_token_file = os.environ.get("CONNECTOR_HOST_TOKEN_FILE")
    app.state.connector_client = None
    if connector_url and connector_token_file:
        with suppress(OSError, ValueError):
            app.state.connector_client = ConnectorClient(
                connector_url,
                connector_token_file,
                ca_path=os.environ.get("CONNECTOR_HOST_CA_FILE"),
            )
    app.state.registration_client = None
    registration_url = os.environ.get("DECISION_SERVICE_URL")
    registration_token_file = os.environ.get("DECISION_SERVICE_TOKEN_FILE")
    if registration_url and registration_token_file:
        with suppress(OSError, ValueError):
            app.state.registration_client = RunRegistrationClient(
                registration_url,
                registration_token_file,
                ca_path=os.environ.get("DECISION_SERVICE_CA_FILE"),
            )
    return app
