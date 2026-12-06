"""Decision service routes and background work, sections 10.3, 10.5 and 15.5."""

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import mssql_python
from critical_path.actions import DecisionActionCancellations
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.agents.gateway import GatewayRuleEvaluator, ToolGatewayClient
from critical_path.agents.specifications import (
    load_agent_specifications,
    load_tool_manifests,
)
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.idempotency import purge as purge_idempotency
from critical_path.decision_log import evidence
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import config as decision_config
from critical_path.decisions import events, expiry, handoffs, readback, recheck, releases
from critical_path.decisions.notifications import NotificationSettings
from critical_path.exchange.catalogue import load_message_types
from critical_path.exchange.release import load_release_contracts
from critical_path.rules.releases import load_rule_sets
from critical_path.security.in_cluster import create_service_token_validator
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.service_tokens import PermissionMatrix
from critical_path.security.user_tokens import (
    FileJwksKeySource,
    TenantJwksKeySource,
    UserTokenClaims,
    UserTokenValidator,
)
from critical_path.service import create_app
from fastapi import FastAPI

from .routes import api_router, audit_export_pass, internal_router

_LOGGER = logging.getLogger("decision_service")


def _database_connection() -> Any:
    connection_string = os.environ.get("DATABASE_CONNECTION_STRING")
    if not connection_string:
        raise RuntimeError("Database is not configured")
    timeout = int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5"))
    if timeout <= 0:
        raise RuntimeError("Database timeout is invalid")
    return mssql_python.connect(connection_string, timeout=timeout)


def _database_ready() -> bool:
    try:
        connection = _database_connection()
        connection.close()
        return True
    except Exception:
        return False


def _run_background_pass(app: FastAPI, operation: str) -> None:
    if operation == "audit-export":
        audit_export_pass(app)
        return
    if operation in {"decision-recheck", "readback"} and not app.state.releases_ready:
        return
    connector_client = app.state.connector_client
    rule_evaluator = app.state.rule_evaluator
    if operation in {"decision-recheck", "readback"} and connector_client is None:
        return
    if operation == "decision-recheck" and rule_evaluator is None:
        return
    connection = app.state.connection_factory()
    try:
        writer = AuditWriter(SystemClock())
        cancellations = DecisionActionCancellations(writer)
        now = SystemClock().now()
        if operation == "sequence":
            events.assign_positions(connection)
        elif operation == "event-purge":
            days = int(os.environ.get("EVENT_RETENTION_DAYS", "90"))
            events.purge(connection, datetime.now(UTC) - timedelta(days=days))
        elif operation == "decision-expiry":
            expiry.expire_due(
                connection,
                writer,
                now,
                cancellations,
            )
        elif operation == "handoff-expiry":
            handoffs.invalidate_expired(connection, writer, now)
        elif operation == "decision-recheck":
            rows = (
                connection.cursor()
                .execute(
                    "SELECT TOP (100) d.decision_id FROM ops.decision AS d "
                    "WHERE d.state = 'Approved' "
                    "AND NOT EXISTS (SELECT 1 FROM ops.handoff AS h "
                    "WHERE h.decision_id = d.decision_id AND h.version = d.current_version "
                    "AND h.invalidated_at IS NULL AND h.valid_until > ?) "
                    "ORDER BY d.deadline, d.decision_id",
                    now,
                )
                .fetchall()
            )
            connection.rollback()
            for row in rows:
                try:
                    recheck.recheck_and_hand_off(
                        connection,
                        writer,
                        str(row[0]),
                        decision_types=app.state.decision_types,
                        connectors=connector_client,
                        rules=rule_evaluator,
                        cancellations=cancellations,
                        now=now,
                    )
                except Exception as error:
                    connection.rollback()
                    _LOGGER.error("Background operation failed: %s", type(error).__name__)
        elif operation == "readback":
            readback.poll_due(
                connection,
                writer,
                decision_types=app.state.decision_types,
                connectors=connector_client,
                now=now,
                cancellations=cancellations,
            )
        else:
            purge_idempotency(connection)
    finally:
        connection.close()


async def _background_pass(app: FastAPI, operation: str) -> None:
    try:
        await asyncio.to_thread(_run_background_pass, app, operation)
    except Exception as error:
        _LOGGER.error("Background operation failed: %s", type(error).__name__)


async def _background_loop(app: FastAPI, operation: str, interval: float) -> None:
    while True:
        await _background_pass(app, operation)
        await asyncio.sleep(interval)


async def _start_background_work(app: FastAPI) -> None:
    sequence_interval = float(os.environ.get("EVENT_SEQUENCE_INTERVAL_SECONDS", "1"))
    expiry_interval = float(os.environ.get("DECISION_EXPIRY_INTERVAL_SECONDS", "30"))
    handoff_expiry_interval = float(os.environ.get("HANDOFF_EXPIRY_INTERVAL_SECONDS", "30"))
    recheck_interval = float(os.environ.get("RECHECK_INTERVAL_SECONDS", "10"))
    readback_interval = float(os.environ.get("READBACK_INTERVAL_SECONDS", "30"))
    purge_interval = float(os.environ.get("PURGE_INTERVAL_SECONDS", "3600"))
    audit_export_interval = float(os.environ.get("AUDIT_EXPORT_INTERVAL_SECONDS", "5"))
    while not app.state.releases_ready:
        app.state.releases_ready = await asyncio.to_thread(_record_configuration, app)
        if not app.state.releases_ready:
            await asyncio.sleep(5)
    operations = [
        ("sequence", sequence_interval),
        ("decision-expiry", expiry_interval),
        ("handoff-expiry", handoff_expiry_interval),
        ("event-purge", purge_interval),
        ("idempotency-purge", purge_interval),
        ("audit-export", audit_export_interval),
    ]
    if app.state.connector_client is not None:
        operations.append(("readback", readback_interval))
        if app.state.rule_evaluator is not None:
            operations.append(("decision-recheck", recheck_interval))
    await asyncio.gather(
        *(_background_loop(app, operation, interval) for operation, interval in operations)
    )


@asynccontextmanager
async def _service_lifespan(app: FastAPI) -> AsyncIterator[None]:
    tasks: list[asyncio.Task[None]] = []
    if app.state.connection_factory is not None:
        tasks.append(asyncio.create_task(_start_background_work(app)))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        connector_client = app.state.connector_client
        if connector_client is not None:
            connector_client.close()
        gateway_client = app.state.tool_gateway_client
        if gateway_client is not None:
            gateway_client.close()


def _configuration(
    *, log_failure: bool = True
) -> tuple[
    dict[tuple[str, int], dict[str, Any]],
    list[releases.Release],
    bool,
    dict[tuple[str, int], Any],
    dict[tuple[str, int], Any],
]:
    root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
    directory = Path(os.environ.get("DECISION_TYPES_DIRECTORY", str(root / "decision-types")))
    if not all(
        path.is_dir()
        for path in (
            directory,
            root / "agents",
            root / "rule-sets",
            root / "workflows",
        )
    ):
        if log_failure:
            _LOGGER.error("Configuration load failed: step=directories error=ValueError")
        return {}, [], False, {}, {}
    step = "decision-types"
    try:
        contracts = Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
        types = decision_config.load_decision_types(directory, contracts)
        step = "tool-manifests"
        manifests = load_tool_manifests(root / "tools" / "manifests.yaml")
        step = "agents"
        agents = load_agent_specifications(
            root / "agents",
            contracts_directory=contracts / "agents",
            manifests=manifests,
        )
        step = "rule-sets"
        rule_sets = load_rule_sets(root / "rule-sets")
        step = "workflows"
        workflows = load_workflow_definitions(
            root / "workflows",
            decision_types=types,
            rule_sets=rule_sets,
            tools=manifests.tools,
            agents=agents,
        )
        return types, releases.releases_of(types, rule_sets, workflows), True, workflows, agents
    except (OSError, ValueError, ContentFreeError) as error:
        if log_failure:
            error_name = error.code if isinstance(error, ContentFreeError) else type(error).__name__
            _LOGGER.error("Configuration load failed: step=%s error=%s", step, error_name)
        return {}, [], False, {}, {}


def _record_configuration(app: FastAPI) -> bool:
    types, configuration_releases, valid, workflows, agents = _configuration(log_failure=False)
    if not valid or app.state.connection_factory is None:
        return False
    connection = None
    try:
        connection = app.state.connection_factory()
        clock = SystemClock()
        writer = AuditWriter(clock)
        if not _retained_rule_sets(connection, configuration_releases):
            connection.rollback()
            return False
        connection.rollback()
        releases.record_releases(
            connection,
            writer,
            clock,
            configuration_releases,
            cancellations=DecisionActionCancellations(writer),
        )
    except ContentFreeError as error:
        _LOGGER.error("%s", error.code)
        return False
    except Exception as error:
        _LOGGER.error("Configuration release failed: %s", type(error).__name__)
        return False
    finally:
        if connection is not None:
            connection.close()
    app.state.decision_types = types
    app.state.workflows = workflows
    app.state.agents = agents
    app.state.recorded_releases = configuration_releases
    return True


def _retained_rule_sets(connection: Any, configuration_releases: list[releases.Release]) -> bool:
    available = {item.reference for item in configuration_releases if item.kind == "rule-set"}
    cursor = connection.cursor()
    rows = cursor.execute(
        "SELECT p.evidence_hash FROM ops.decision AS d "
        "JOIN ops.proposal_version AS p ON p.decision_id = d.decision_id "
        "AND p.version = d.current_version AND p.status = 'current' "
        "WHERE d.state IN ('Proposed', 'AwaitingDecision', 'Approved', 'HandedOff')"
    ).fetchall()
    for (hash_value,) in rows:
        item = evidence.get(cursor, str(hash_value))
        if not item or not isinstance(item.content, dict):
            return False
        versions = item.content.get("versions")
        if not isinstance(versions, dict) or not isinstance(versions.get("ruleSets"), list):
            return False
        if any(reference not in available for reference in versions["ruleSets"]):
            return False
    return True


def _configuration_ready(app: FastAPI) -> bool:
    if not app.state.releases_ready:
        return False
    _, current, valid, _, _ = _configuration(log_failure=False)
    return valid and current == app.state.recorded_releases


def _user_validator(environ: Mapping[str, str]) -> UserTokenValidator | None:
    """Select one user signing key source under sections 9.2 and 12.5."""
    file_configured = "USER_TOKEN_JWKS_FILE" in environ
    if file_configured and (
        environ.get("DEPLOYMENT_ENVIRONMENT") != "tier-a" or "ENTRA_TENANT_ID" in environ
    ):
        _LOGGER.warning("Invalid USER_TOKEN_JWKS_FILE configuration")
        raise ValueError("Invalid USER_TOKEN_JWKS_FILE configuration")
    issuer = environ.get("USER_TOKEN_ISSUER")
    audience = environ.get("USER_TOKEN_AUDIENCE")
    tenant_id = environ.get("ENTRA_TENANT_ID")
    if not issuer or not audience or not (file_configured or tenant_id):
        return None
    key_source = (
        FileJwksKeySource(Path(environ["USER_TOKEN_JWKS_FILE"]))
        if file_configured
        else TenantJwksKeySource(tenant_id or "")
    )
    return UserTokenValidator(
        issuer=issuer,
        audience=audience,
        key_source=key_source,
        claims=UserTokenClaims(
            scope_attributes={
                "unit": environ.get("USER_UNIT_CLAIM", "unit"),
                "clearance": environ.get("USER_CLEARANCE_CLAIM", "clearance"),
                "restrictions": environ.get("USER_RESTRICTIONS_CLAIM", "restrictions"),
            }
        ),
    )


def create() -> FastAPI:
    """Create routes and readiness checks while allowing a database-free startup."""
    app_configuration, _, _, workflow_definitions, agent_specifications = _configuration()
    try:
        run_token_lifetime_seconds = int(os.environ.get("RUN_TOKEN_LIFETIME_SECONDS", "600"))
        if not 1 <= run_token_lifetime_seconds <= 600:
            raise ValueError
    except ValueError as error:
        _LOGGER.error(
            "Configuration load failed: step=run-token-lifetime error=%s",
            type(error).__name__,
        )
        run_token_lifetime_seconds = None
    try:
        key_file = os.environ.get("RUN_TOKEN_PRIVATE_KEY_FILE")
        run_keys = (
            LocalRunTokenKeys.from_pem(
                os.environ.get("RUN_TOKEN_ENVIRONMENT", "local"),
                os.environ.get("RUN_TOKEN_KEY_ID", "local"),
                key_file,
            )
            if key_file
            else None
        )
        if run_keys is None:
            _LOGGER.error("Configuration load failed: step=run-keys error=ValueError")
    except (OSError, ValueError) as error:
        _LOGGER.error("Configuration load failed: step=run-keys error=%s", type(error).__name__)
        run_keys = None
    user_validator = _user_validator(os.environ)
    service_validator = None
    service_accounts = os.environ.get("SERVICE_ACCOUNT_UNITS")
    service_audience = os.environ.get("SERVICE_TOKEN_AUDIENCE")
    if service_accounts and service_audience:
        try:
            mapping = json.loads(service_accounts)
            if isinstance(mapping, dict) and all(
                isinstance(key, str) and isinstance(value, str) for key, value in mapping.items()
            ):
                service_validator = create_service_token_validator(
                    audience=service_audience,
                    service_account_units=mapping,
                )
        except (OSError, ValueError):
            service_validator = None
    app = create_app(
        "decision-service",
        routers=[api_router],
        internal_routers=[internal_router],
        readiness_checks=[
            ("database", _database_ready),
            ("configuration", lambda: _configuration_ready(app)),
            (
                "notifications",
                lambda: not notifications_enabled or app.state.notifications is not None,
            ),
            ("run-keys", lambda: run_keys is not None),
            ("run-token-lifetime", lambda: run_token_lifetime_seconds is not None),
        ],
        permissions=PermissionMatrix(
            {
                "workflow-host": {
                    "run.open",
                    "run.renew",
                    "run.submit",
                    "run.requests",
                    "objects.report",
                },
                "tool-gateway": {"sources.report"},
                "evaluation-runner": {"run.open", "run.renew", "run.submit"},
            }
        ),
        user_validator=user_validator,
        service_validator=service_validator,
        lifespan_context=_service_lifespan,
    )
    app.state.connection_factory = (
        _database_connection if os.environ.get("DATABASE_CONNECTION_STRING") else None
    )
    app.state.decision_types = app_configuration
    app.state.workflows = workflow_definitions
    app.state.agents = agent_specifications
    app.state.releases_ready = False
    app.state.recorded_releases = []
    app.state.run_token_keys = run_keys
    app.state.run_token_lifetime_seconds = run_token_lifetime_seconds
    app.state.config_root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
    app.state.contracts_dir = Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
    notifications_enabled = os.environ.get("NOTIFICATIONS_ENABLED", "").lower() == "true"
    app.state.notifications_enabled = notifications_enabled
    app.state.notifications = None
    if notifications_enabled:
        try:
            catalogue = load_message_types(
                app.state.config_root / "exchange" / "message-types.yaml",
                app.state.contracts_dir,
            )
            contracts = load_release_contracts(
                app.state.config_root / "release-contracts", catalogue
            )
            item = catalogue.type("org.example.exchange.notification-request.v1")
            if (
                item.direction != "local-to-cloud"
                or not item.request
                or item.release_contract not in contracts
            ):
                raise ValueError
            app.state.notifications = NotificationSettings(
                catalogue, contracts, "urn:zone:local:boundary-gateway"
            )
        except (OSError, ValueError, KeyError):
            pass
    connector_url = os.environ.get("CONNECTOR_HOST_URL")
    connector_token_file = os.environ.get("CONNECTOR_HOST_TOKEN_FILE")
    app.state.connector_client = (
        ConnectorClient(
            connector_url,
            connector_token_file,
            ca_path=os.environ.get("CONNECTOR_HOST_CA_FILE"),
        )
        if connector_url and connector_token_file
        else None
    )
    gateway_url = os.environ.get("TOOL_GATEWAY_URL")
    gateway_token_file = os.environ.get("TOOL_GATEWAY_TOKEN_FILE")
    app.state.tool_gateway_client = (
        ToolGatewayClient(
            gateway_url,
            gateway_token_file,
            ca_path=os.environ.get("TOOL_GATEWAY_CA_FILE"),
        )
        if gateway_url and gateway_token_file
        else None
    )
    app.state.rule_evaluator = (
        GatewayRuleEvaluator(app.state.tool_gateway_client)
        if app.state.tool_gateway_client is not None
        else None
    )
    return app
