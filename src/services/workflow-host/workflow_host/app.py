"""Workflow host service and workers under sections 7.6 and 15.5."""

import asyncio
import logging
import math
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import WorkflowDefinition, load_workflow_definitions
from critical_path.agents.execution import AgentRuntimeConfiguration, process_run_requests
from critical_path.agents.gateway import ToolGatewayClient
from critical_path.agents.intake import process_next_entry, resume_unfinished
from critical_path.agents.prompts import declarations, load_tool_declarations
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.signals import poll_change_feed
from critical_path.agents.specifications import (
    AgentSpecification,
    load_agent_specifications,
    load_tool_manifests,
)
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.decisions.config import load_decision_types
from critical_path.models import (
    ChatModel,
    ModelRole,
    check_schema,
    create_chat_model,
    load_model_roles,
    load_profiles,
    model_settings_from_environment,
)
from critical_path.rules.releases import RuleSetRelease, load_rule_sets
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


def _load_configuration() -> tuple[
    dict[tuple[str, int], dict[str, Any]],
    dict[tuple[str, str], RuleSetRelease],
    dict[tuple[str, int], WorkflowDefinition],
    dict[tuple[str, int], AgentSpecification],
    dict[str, tuple[ChatModel, ModelRole]],
    dict[str, dict[str, Any]],
    bool,
]:
    root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
    contracts = Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
    model_clients: dict[str, tuple[ChatModel, ModelRole]] = {}
    step = "directories"
    try:
        if not all(
            (root / name).is_dir()
            for name in ("agents", "decision-types", "models", "rule-sets", "tools", "workflows")
        ):
            raise ValueError
        step = "model-roles"
        roles = load_model_roles(
            root / "models",
            zone="local",
            environment=os.environ.get("MODEL_ENVIRONMENT", "inner-loop"),
        )
        step = "profiles"
        profiles = load_profiles(root / "models" / "profiles")
        step = "tool-manifests"
        manifests = load_tool_manifests(root / "tools" / "manifests.yaml")
        step = "agents"
        agents = load_agent_specifications(
            root / "agents",
            contracts_directory=contracts / "agents",
            manifests=manifests,
            profiles=profiles,
            roles=roles,
        )
        step = "tool-declarations"
        tool_declarations = load_tool_declarations(root / "tools" / "declarations.yaml")
        if any(tool not in tool_declarations for agent in agents.values() for tool in agent.tools):
            raise ValueError
        step = "decision-types"
        decision_types = load_decision_types(root / "decision-types", contracts)
        step = "rule-sets"
        rule_sets = load_rule_sets(root / "rule-sets")
        step = "workflows"
        definitions = load_workflow_definitions(
            root / "workflows",
            decision_types=decision_types,
            rule_sets=rule_sets,
            tools=manifests.tools,
            agents=agents,
        )
        active: dict[str, WorkflowDefinition] = {}
        for definition in definitions.values():
            current = active.get(definition.workflow)
            if current is None or definition.version > current.version:
                active[definition.workflow] = definition
        for definition in active.values():
            if definition.agent is None:
                continue
            step = "model-clients"
            name, version = definition.agent.split("@")
            agent = agents[(name, int(version))]
            role = roles[agent.model_role]
            profile = profiles[role.profile]
            for declaration in declarations(agent, tool_declarations):
                check_schema(declaration["function"]["parameters"], profile)
            if role.name not in model_clients:
                model_clients[role.name] = (
                    create_chat_model(role, profile, **model_settings_from_environment()),
                    role,
                )
        configuration_valid = bool(decision_types and rule_sets and definitions)
        if not configuration_valid:
            step = (
                "decision-types"
                if not decision_types
                else "rule-sets"
                if not rule_sets
                else "workflows"
            )
            _LOGGER.error("Configuration load failed: step=%s error=ValueError", step)
        return (
            decision_types,
            rule_sets,
            definitions,
            agents,
            model_clients,
            tool_declarations,
            configuration_valid,
        )
    except (OSError, ValueError, KeyError) as error:
        for client, _ in model_clients.values():
            client.close()
        _LOGGER.error("Configuration load failed: step=%s error=%s", step, type(error).__name__)
        return {}, {}, {}, {}, {}, {}, False


def _configuration_ready(app: FastAPI) -> bool:
    return bool(app.state.configuration_valid)


def _run_requests_pass(app: FastAPI) -> None:
    process_run_requests(
        connection_factory=app.state.connection_factory,
        registration=app.state.registration_client,
        gateway=app.state.gateway_client,
        definitions=app.state.workflow_definitions,
        decision_types=app.state.decision_types,
        agent_runtime=app.state.agent_runtime,
        clock=SystemClock(),
        checkpoint_storage_factory=lambda run_id, workflow: SqlCheckpointStorage(
            app.state.connection_factory, run_id=run_id, workflow=workflow
        ),
    )


def _intake_pass(app: FastAPI) -> None:
    for _ in range(20):
        if (
            process_next_entry(
                connection_factory=app.state.connection_factory,
                registration=app.state.registration_client,
                gateway=app.state.gateway_client,
                definitions=app.state.workflow_definitions,
                decision_types=app.state.decision_types,
                clock=SystemClock(),
                holder=app.state.intake_holder,
                agent_runtime=app.state.agent_runtime,
                contracts_directory=os.environ.get("CONTRACTS_DIRECTORY", "contracts"),
            )
            is None
        ):
            break


def _resume_pass(app: FastAPI, resume_after_seconds: float) -> None:
    resume_unfinished(
        connection_factory=app.state.connection_factory,
        registration=app.state.registration_client,
        gateway=app.state.gateway_client,
        definitions=app.state.workflow_definitions,
        decision_types=app.state.decision_types,
        clock=SystemClock(),
        agent_runtime=app.state.agent_runtime,
        resume_after_seconds=resume_after_seconds,
    )


def _feed_pass(app: FastAPI) -> None:
    poll_change_feed(
        connection_factory=app.state.connection_factory,
        connector=app.state.connector_client,
        feed=os.environ.get("CHANGE_FEED", "sample-record"),
        now=SystemClock().now(),
    )


async def _worker_loop(background_pass: Callable[[], None], interval: float) -> None:
    while True:
        try:
            await asyncio.to_thread(background_pass)
        except Exception as error:
            _LOGGER.error("Workflow host pass failed: %s", type(error).__name__)
        await asyncio.sleep(interval)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    tasks: list[asyncio.Task[None]] = []
    if (
        app.state.configuration_valid
        and app.state.connection_factory is not None
        and app.state.registration_client is not None
        and app.state.gateway_client is not None
    ):
        run_interval = float(os.environ.get("RUN_REQUESTS_INTERVAL_SECONDS", "10"))
        intake_interval = float(os.environ.get("INTAKE_INTERVAL_SECONDS", "2"))
        resume_interval = float(os.environ.get("RESUME_INTERVAL_SECONDS", "30"))
        feed_interval = float(os.environ.get("CHANGE_FEED_INTERVAL_SECONDS", "5"))
        resume_after = float(os.environ.get("RESUME_AFTER_SECONDS", "60"))
        if (
            not all(
                math.isfinite(value) and value > 0
                for value in (run_interval, intake_interval, resume_interval, feed_interval)
            )
            or not math.isfinite(resume_after)
            or resume_after < 0
        ):
            raise RuntimeError("Worker interval is invalid")
        tasks.append(
            asyncio.create_task(_worker_loop(lambda: _run_requests_pass(app), run_interval))
        )
        tasks.append(asyncio.create_task(_worker_loop(lambda: _intake_pass(app), intake_interval)))
        if app.state.connector_client is not None:
            tasks.append(asyncio.create_task(_worker_loop(lambda: _feed_pass(app), feed_interval)))
        tasks.append(
            asyncio.create_task(
                _worker_loop(lambda: _resume_pass(app, resume_after), resume_interval)
            )
        )
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for client in (
            app.state.registration_client,
            app.state.gateway_client,
            app.state.connector_client,
        ):
            if client is not None:
                client.close()
        for client, _ in app.state.model_clients.values():
            client.close()


def create() -> FastAPI:
    """Create the workflow host and its workers under sections 7.6 and 15.5."""
    (
        decision_types,
        rule_sets,
        definitions,
        agents,
        model_clients,
        tool_declarations,
        configuration_valid,
    ) = _load_configuration()
    factory = _database_connection if os.environ.get("DATABASE_CONNECTION_STRING") else None
    registration = None
    if os.environ.get("DECISION_SERVICE_URL") and os.environ.get("DECISION_SERVICE_TOKEN_FILE"):
        registration = RunRegistrationClient(
            os.environ["DECISION_SERVICE_URL"],
            os.environ["DECISION_SERVICE_TOKEN_FILE"],
            ca_path=os.environ.get("DECISION_SERVICE_CA_FILE"),
        )
    gateway = None
    if os.environ.get("TOOL_GATEWAY_URL") and os.environ.get("TOOL_GATEWAY_TOKEN_FILE"):
        gateway = ToolGatewayClient(
            os.environ["TOOL_GATEWAY_URL"],
            os.environ["TOOL_GATEWAY_TOKEN_FILE"],
            ca_path=os.environ.get("TOOL_GATEWAY_CA_FILE"),
        )
    connector = None
    if os.environ.get("CONNECTOR_HOST_URL") and os.environ.get("CONNECTOR_HOST_TOKEN_FILE"):
        connector = ConnectorClient(
            os.environ["CONNECTOR_HOST_URL"],
            os.environ["CONNECTOR_HOST_TOKEN_FILE"],
            ca_path=os.environ.get("CONNECTOR_HOST_CA_FILE"),
        )
    app = create_app(
        "workflow-host",
        routers=[],
        readiness_checks=[
            ("database", _database_ready),
            ("configuration", lambda: _configuration_ready(app)),
        ],
        lifespan_context=_lifespan,
    )
    app.state.connection_factory = factory
    app.state.decision_types = decision_types
    app.state.rule_sets = rule_sets
    app.state.workflow_definitions = definitions
    app.state.agents = agents
    app.state.model_clients = model_clients
    app.state.tool_declarations = tool_declarations
    app.state.agent_runtime = AgentRuntimeConfiguration(
        agents=agents, model_clients=model_clients, tool_declarations=tool_declarations
    )
    app.state.configuration_valid = configuration_valid
    app.state.registration_client = registration
    app.state.gateway_client = gateway
    app.state.connector_client = connector
    app.state.intake_holder = f"workflow-host-{uuid4().hex}"
    return app


app = create()
