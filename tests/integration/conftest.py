"""Provide isolated Tier 0 resources for integration tests (section 12.4)."""

import importlib.util
import json
import os
import secrets
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch
from uuid import uuid4

import jwt
import mssql_python
import pytest
from azure.servicebus import ServiceBusClient
from connector_host.app import create as create_connector_app
from connector_host.sample import SqlReadConnector
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.agents.gateway import ToolGatewayClient
from critical_path.agents.prompts import load_tool_declarations
from critical_path.agents.registration import RunRegistrationClient
from critical_path.connectors import ConnectorClient
from critical_path.core.migrations import apply_migrations
from critical_path.decisions.config import load_decision_types
from critical_path.exchange.servicebus import ServiceBusTransport, create_transport
from critical_path.models import (
    create_chat_model,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)
from critical_path.rules.releases import load_rule_sets
from critical_path.security.run_tokens import LocalRunTokenKeys
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import (
    RSAPrivateKey,
    generate_private_key,
)
from decision_service.app import create as create_decision_service_app
from fastapi.testclient import TestClient
from jwt import PyJWK
from tool_gateway.app import create as create_tool_gateway_app

from tests.integration.decision_test_support import ConnectorServiceValidator, UnitServiceValidator
from tests.integration.workflow_test_support import WorkflowServices
from tests.model_double import ScriptedModel

ENV_FILE = Path(__file__).resolve().parents[2] / "deploy" / "inner-loop" / ".env"
MIGRATION_DIRECTORY = Path(__file__).resolve().parents[2] / "db" / "local"
CLOUD_MIGRATION_DIRECTORY = Path(__file__).resolve().parents[2] / "db" / "cloud"
WRITING_UNITS = (
    "workflow-host",
    "tool-gateway",
    "decision-service",
    "action-executor",
    "boundary-gateway",
    "retention-job",
    "evaluation-runner",
)
CLOUD_WRITING_UNITS = (
    "exchange-relay",
    "partner-exchange",
    "workflow-host",
    "notification-service",
)
EMULATOR_CONNECTION = (
    "Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;"
    "SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
)


class _PartnerTokenKeySource:
    def __init__(self, key: PyJWK) -> None:
        self._key = key

    def get_key(self, key_id: str) -> PyJWK | None:
        return self._key if key_id == "partner-test-key" else None


@dataclass(frozen=True)
class PartnerTokens:
    """Provide app-only partner tokens for section 9.10 integration tests."""

    private_key: RSAPrivateKey
    issuer: str
    audience: str
    key_source: _PartnerTokenKeySource

    def token(self, client_application: str, roles: list[str], **claims: Any) -> str:
        """Sign a token with replaceable claims for the partner API tests."""
        now = int(datetime.now(UTC).timestamp())
        payload: dict[str, Any] = {
            "iss": self.issuer,
            "aud": self.audience,
            "exp": now + 300,
            "nbf": now - 1,
            "idtyp": "app",
            "azp": client_application,
            "roles": roles,
        }
        payload.update(claims)
        return jwt.encode(
            payload,
            self.private_key,
            algorithm="RS256",
            headers={"kid": "partner-test-key"},
        )


@pytest.fixture(scope="session")
def partner_tokens() -> PartnerTokens:
    """Create the session signing key and issuer for partner API tests."""
    private_key = generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": "partner-test-key", "use": "sig", "alg": "RS256"})
    return PartnerTokens(
        private_key=private_key,
        issuer="https://partner-test.example.test/issuer",
        audience="https://partner-test.example.test/api",
        key_source=_PartnerTokenKeySource(PyJWK.from_dict(public_jwk)),
    )


@pytest.fixture(scope="session")
def run_token_keys() -> LocalRunTokenKeys:
    """Provide one environment's signing keys for section 4.6 integration tests."""
    return LocalRunTokenKeys.generate("test", "test-key")


@pytest.fixture
def connector_client_for(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
    tmp_path: Path,
) -> Iterator[Callable[[str], ConnectorClient]]:
    """Bind a connector client to the caller's identity under section 9.3."""
    with ExitStack() as stack:

        def create(unit: str) -> ConnectorClient:
            token_file = tmp_path / f"connector-token-{uuid4().hex}"
            token_file.write_text(unit, encoding="utf-8")
            stack.callback(token_file.unlink, missing_ok=True)
            app = create_connector_app(
                connector=SqlReadConnector(connector_host_sql_connections),
                service_validator=UnitServiceValidator(),
            )
            client = stack.enter_context(TestClient(app, base_url="https://connector-host"))
            connector = ConnectorClient("https://connector-host", token_file, client=client)
            stack.callback(connector.close)
            return connector

        yield create


@pytest.fixture
def decision_types() -> dict[tuple[str, int], dict[str, Any]]:
    """Load released decision types for integration tests."""
    root = Path(__file__).resolve().parents[2]
    return load_decision_types(root / "config" / "decision-types", root / "contracts")


@pytest.fixture(scope="session")
def rules_only_configuration(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Keep the M3 workflow as the default configuration for section 15.7."""
    root = Path(__file__).resolve().parents[2]
    config = tmp_path_factory.mktemp("rules-only-config") / "config"
    shutil.copytree(root / "config", config)
    (config / "workflows" / "hello-request-2.yaml").unlink()
    (config / "workflows" / "hello-request-3.yaml").unlink()
    (config / "workflows" / "hello-request-4.yaml").unlink()
    (config / "workflows" / "hello-request-5.yaml").unlink()
    (config / "workflows" / "hello-request-6.yaml").unlink()
    return config


@pytest.fixture
def workflow_services(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    connector_client_for: Callable[[str], ConnectorClient],
    run_token_keys: LocalRunTokenKeys,
    tmp_path: Path,
    rules_only_configuration: Path,
) -> Iterator[Callable[..., WorkflowServices]]:
    """Build the registered services and clients for an identity and config root."""
    root = Path(__file__).resolve().parents[2]
    contracts = root / "contracts"
    with ExitStack() as stack:

        def create(
            unit: str,
            configuration_directory: Path | None = None,
            model: ScriptedModel | Literal["inner-loop"] | None = None,
            *,
            trace_path: Path | None = None,
        ) -> WorkflowServices:
            config_root = configuration_directory or rules_only_configuration
            key_id, private_key = run_token_keys.signing_key()
            key_file = tmp_path / f"run-key-{uuid4().hex}.pem"
            descriptor = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(
                    private_key.private_bytes(
                        serialization.Encoding.PEM,
                        serialization.PrivateFormat.PKCS8,
                        serialization.NoEncryption(),
                    )
                )
            stack.callback(key_file.unlink, missing_ok=True)
            environment = {
                "CONFIG_DIRECTORY": str(config_root),
                "DECISION_TYPES_DIRECTORY": str(config_root / "decision-types"),
                "CONTRACTS_DIRECTORY": str(contracts),
                "RUN_TOKEN_PRIVATE_KEY_FILE": str(key_file),
                "RUN_TOKEN_ENVIRONMENT": run_token_keys.environment,
                "RUN_TOKEN_KEY_ID": key_id,
            }
            with patch.dict(os.environ, environment):
                decision_types = load_decision_types(config_root / "decision-types", contracts)
                rule_sets = load_rule_sets(config_root / "rule-sets")
                kwargs: dict[str, Any] = {}
                model_clients = {}
                if model is not None:
                    models_directory = config_root / "models"
                    roles = load_model_roles(
                        models_directory, zone="local", environment="inner-loop"
                    )
                    role = roles["embedding"]
                    profiles = load_profiles(models_directory / "profiles")
                    if model == "inner-loop":
                        embedding_client = create_embedding_model(role, profiles[role.profile])
                        stack.callback(embedding_client.close)
                        kwargs["embedding_model"] = embedding_client
                        role = roles["reasoning"]
                        if trace_path is not None:
                            from tests.integration.model_trace import (
                                current_run_label,
                                traced_http_client,
                            )

                            traced_client = traced_http_client(trace_path, current_run_label)
                            stack.callback(traced_client.close)
                            chat_client = create_chat_model(
                                role, profiles[role.profile], http_client=traced_client
                            )
                        else:
                            chat_client = create_chat_model(role, profiles[role.profile])
                        stack.callback(chat_client.close)
                        model_clients["reasoning"] = (
                            chat_client,
                            role,
                        )
                    else:
                        http_client = model.client()
                        if trace_path is not None:
                            from tests.integration.model_trace import (
                                current_run_label,
                                trace_response,
                            )

                            http_client.event_hooks["response"].append(
                                trace_response(trace_path, current_run_label)
                            )
                        stack.callback(http_client.close)
                        kwargs["embedding_model"] = create_embedding_model(
                            role, profiles[role.profile], http_client=http_client
                        )
                        role = roles["reasoning"]
                        model_clients["reasoning"] = (
                            create_chat_model(
                                role, profiles[role.profile], http_client=http_client
                            ),
                            role,
                        )
                gateway_app = create_tool_gateway_app(
                    service_validator=UnitServiceValidator(), run_keys=run_token_keys, **kwargs
                )
                gateway_app.state.connection_factory = unit_sql_connections["tool-gateway"]
                gateway_app.state.connector_client = connector_client_for("tool-gateway")
                agents = gateway_app.state.agents
                definitions = load_workflow_definitions(
                    config_root / "workflows",
                    decision_types=decision_types,
                    rule_sets=rule_sets,
                    tools=gateway_app.state.tools,
                    agents=agents,
                )
                gateway_test_client = TestClient(gateway_app, base_url="https://tool-gateway")
                stack.callback(gateway_test_client.close)

                decision_app = create_decision_service_app()
                assert decision_app.state.run_token_keys is not None
                decision_app.state.connection_factory = unit_sql_connections["decision-service"]
                decision_app.state.service_validator = UnitServiceValidator()
                decision_app.state.decision_types = decision_types
                decision_app.state.workflows = definitions
                decision_app.state.agents = agents
                decision_app.state.contracts_dir = contracts
                decision_test_client = TestClient(decision_app, base_url="https://decision-service")
                stack.callback(decision_test_client.close)

            token_file = tmp_path / f"workflow-services-{unit}-{uuid4().hex}"
            token_file.write_text(unit, encoding="utf-8")
            stack.callback(token_file.unlink, missing_ok=True)
            registration = RunRegistrationClient(
                "https://decision-service", token_file, client=decision_test_client
            )
            gateway = ToolGatewayClient(
                "https://tool-gateway", token_file, client=gateway_test_client
            )
            stack.callback(registration.close)
            stack.callback(gateway.close)
            return WorkflowServices(
                registration=registration,
                gateway=gateway,
                decision_types=decision_types,
                rule_sets=rule_sets,
                definitions=definitions,
                connection_factory=unit_sql_connections[unit],
                agents=agents,
                model_clients=model_clients,
                tool_declarations=load_tool_declarations(
                    config_root / "tools" / "declarations.yaml"
                ),
            )

        yield create


@pytest.fixture
def tool_gateway_sql_connections(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> Callable[[], mssql_python.Connection]:
    """Provide connections under the tool gateway identity (section 4.13)."""
    return unit_sql_connections["tool-gateway"]


@pytest.fixture
def evaluation_runner_sql_connections(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
) -> Callable[[], mssql_python.Connection]:
    """Provide connections under the evaluation runner identity (section 9.3)."""
    return unit_sql_connections["evaluation-runner"]


@pytest.fixture
def protocol_connectors(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
    tmp_path: Path,
) -> Iterator[ConnectorClient]:
    """Provide the sample protocol connector for hand-off integration tests."""
    token_file = tmp_path / "connector-token"
    token_file.write_text("service-token", encoding="utf-8")
    app = create_connector_app(
        connector=SqlReadConnector(connector_host_sql_connections),
        service_validator=ConnectorServiceValidator(),
    )
    with TestClient(app, base_url="https://connector-host") as client:
        connector_client = ConnectorClient("https://connector-host", token_file, client=client)
        try:
            yield connector_client
        finally:
            connector_client.close()


@pytest.fixture(scope="session")
def inner_loop_settings() -> dict[str, str]:
    """Require the local SQL Server and emulator for Tier 0 (section 12.4)."""
    values = {}
    if ENV_FILE.is_file():
        for line in ENV_FILE.read_text().splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key] = value
    settings = {
        "server": os.environ.get(
            "INNER_LOOP_SQL_SERVER", values.get("INNER_LOOP_SQL_SERVER", "localhost,1433")
        ),
        "password": os.environ.get(
            "INNER_LOOP_SQL_PASSWORD",
            values.get("INNER_LOOP_SQL_PASSWORD", values.get("MSSQL_SA_PASSWORD", "")),
        ),
        "servicebus": os.environ.get(
            "INNER_LOOP_SERVICEBUS_CONNECTION",
            values.get("INNER_LOOP_SERVICEBUS_CONNECTION", EMULATOR_CONNECTION),
        ),
    }
    try:
        if not settings["password"]:
            raise ValueError("SQL password not configured")
        connection = connect_sql(settings, "master", autocommit=True)
        connection.close()
        with (
            ServiceBusClient.from_connection_string(
                settings["servicebus"], socket_timeout=3
            ) as client,
            client.get_queue_receiver("l2c-inner-loop-check", max_wait_time=3) as receiver,
        ):
            receiver.peek_messages(max_message_count=1)
    except Exception:
        reason = "Inner loop is not available; run bash scripts/inner-loop.sh up."
        if os.environ.get("INNER_LOOP_REQUIRED") == "1":
            pytest.fail(reason, pytrace=False)
        pytest.skip(reason)
    return settings


@pytest.fixture
def exchange_transport(
    inner_loop_settings: dict[str, str],
) -> Iterator[Callable[[str], ServiceBusTransport]]:
    """Create emulator transports and close each one after the test (section 12.4)."""
    transports: list[ServiceBusTransport] = []

    def create(zone: str) -> ServiceBusTransport:
        transport = create_transport(
            zone=zone,
            connection_string=inner_loop_settings["servicebus"],
        )
        transports.append(transport)
        return transport

    yield create
    for transport in transports:
        transport.close()


def connect_sql(
    settings: dict[str, str],
    database: str,
    autocommit: bool = False,
    login: str = "sa",
    password: str | None = None,
) -> mssql_python.Connection:
    """Connect to a Tier 0 database with a bounded login (section 12.4)."""
    # ODBC braces escape values that may contain connection-string delimiters.
    server = settings["server"]
    if server == "localhost,1433":
        server = "127.0.0.1,1433"
    server = server.replace("}", "}}")
    sql_login = login.replace("}", "}}")
    sql_pass = (password or settings["password"]).replace("}", "}}")
    return mssql_python.connect(
        f"Server={{{server}}};Database={database};UID={{{sql_login}}};"
        + "PWD"
        + f"={{{sql_pass}}};"
        "Encrypt=yes;TrustServerCertificate=yes;",
        autocommit=autocommit,
        timeout=5,
    )


@pytest.fixture(scope="session")
def inner_loop_database(inner_loop_settings: dict[str, str]) -> Iterator[str]:
    """Create an isolated database with ledger verification enabled for sections 6.3 and 12.4."""
    name = f"inner_loop_{uuid4().hex}"
    connection = connect_sql(inner_loop_settings, "master", autocommit=True)
    try:
        connection.cursor().execute(f"CREATE DATABASE [{name}]")
        connection.cursor().execute(f"ALTER DATABASE [{name}] SET ALLOW_SNAPSHOT_ISOLATION ON")
    except Exception:
        connection.close()
        raise
    try:
        migration_connection = connect_sql(inner_loop_settings, name)
        try:
            apply_migrations(migration_connection, MIGRATION_DIRECTORY)  # type: ignore[arg-type]
        finally:
            migration_connection.close()
        yield name
    finally:
        try:
            connection.cursor().execute(
                f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"
            )
            connection.cursor().execute(f"DROP DATABASE [{name}]")
        finally:
            connection.close()


@pytest.fixture(scope="session")
def decision_log_writers(
    inner_loop_settings: dict[str, str], inner_loop_database: str
) -> Iterator[dict[str, tuple[str, str]]]:
    """Create one isolated SQL login for each local audit-writing unit."""
    credentials = {
        unit: (f"cp_{uuid4().hex[:12]}_{unit.replace('-', '_')}", secrets.token_urlsafe(32))
        for unit in WRITING_UNITS
    }
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    database = connect_sql(inner_loop_settings, inner_loop_database, autocommit=True)
    created_logins: list[str] = []
    created_users: list[str] = []
    try:
        for unit, (login, password) in credentials.items():
            escaped_password = password.replace("'", "''")
            server.cursor().execute(
                f"CREATE LOGIN [{login}] WITH PASSWORD = '{escaped_password}', CHECK_POLICY = OFF"
            )
            created_logins.append(login)
            database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
            created_users.append(login)
            database.cursor().execute(f"ALTER ROLE [{unit}] ADD MEMBER [{login}]")
            database.cursor().execute(
                "INSERT INTO log.unit_principal (login_name, unit) VALUES (?, ?)",
                login,
                unit,
            )
        yield credentials
    finally:
        for login in created_users:
            database.cursor().execute(f"DROP USER [{login}]")
        for login in created_logins:
            for attempt in range(20):
                sessions = (
                    server.cursor()
                    .execute(
                        "SELECT session_id FROM sys.dm_exec_sessions "
                        "WHERE login_name = ? AND session_id <> @@SPID",
                        login,
                    )
                    .fetchall()
                )
                for (session_id,) in sessions:
                    server.cursor().execute(f"KILL {int(session_id)}")
                try:
                    server.cursor().execute(f"DROP LOGIN [{login}]")
                    break
                except mssql_python.Error as error:
                    if "currently logged in" not in str(error) or attempt == 19:
                        raise
                    time.sleep(0.1)
        database.close()
        server.close()


@pytest.fixture(scope="session")
def cloud_database(inner_loop_settings: dict[str, str]) -> Iterator[str]:
    """Create an isolated cloud database for sections 3.2 and 6.2."""
    name = f"inner_loop_cloud_{uuid4().hex}"
    connection = connect_sql(inner_loop_settings, "master", autocommit=True)
    try:
        connection.cursor().execute(f"CREATE DATABASE [{name}]")
        connection.cursor().execute(f"ALTER DATABASE [{name}] SET ALLOW_SNAPSHOT_ISOLATION ON")
    except Exception:
        connection.close()
        raise
    try:
        migration_connection = connect_sql(inner_loop_settings, name)
        try:
            apply_migrations(migration_connection, CLOUD_MIGRATION_DIRECTORY)  # type: ignore[arg-type]
        finally:
            migration_connection.close()
        yield name
    finally:
        try:
            connection.cursor().execute(
                f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"
            )
            connection.cursor().execute(f"DROP DATABASE [{name}]")
        finally:
            connection.close()


@pytest.fixture(scope="session")
def cloud_unit_logins(
    inner_loop_settings: dict[str, str], cloud_database: str
) -> Iterator[dict[str, tuple[str, str]]]:
    """Create one isolated SQL login for each cloud audit-writing unit."""
    credentials = {
        unit: (f"cp_{uuid4().hex[:12]}_cloud_{unit}", secrets.token_urlsafe(32))
        for unit in CLOUD_WRITING_UNITS
    }
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    database = connect_sql(inner_loop_settings, cloud_database, autocommit=True)
    created_logins: list[str] = []
    created_users: list[str] = []
    try:
        for unit, (login, password) in credentials.items():
            escaped_password = password.replace("'", "''")
            server.cursor().execute(
                f"CREATE LOGIN [{login}] WITH PASSWORD = '{escaped_password}', CHECK_POLICY = OFF"
            )
            created_logins.append(login)
            database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
            created_users.append(login)
            database.cursor().execute(f"ALTER ROLE [{unit}] ADD MEMBER [{login}]")
            database.cursor().execute(
                "INSERT INTO log.unit_principal (login_name, unit) VALUES (?, ?)",
                login,
                unit,
            )
        yield credentials
    finally:
        for login in created_users:
            database.cursor().execute(f"DROP USER [{login}]")
        for login in created_logins:
            for attempt in range(20):
                sessions = (
                    server.cursor()
                    .execute(
                        "SELECT session_id FROM sys.dm_exec_sessions "
                        "WHERE login_name = ? AND session_id <> @@SPID",
                        login,
                    )
                    .fetchall()
                )
                for (session_id,) in sessions:
                    server.cursor().execute(f"KILL {int(session_id)}")
                try:
                    server.cursor().execute(f"DROP LOGIN [{login}]")
                    break
                except mssql_python.Error as error:
                    if "currently logged in" not in str(error) or attempt == 19:
                        raise
                    time.sleep(0.1)
        database.close()
        server.close()


@pytest.fixture
def decision_service_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_writers: dict[str, tuple[str, str]],
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide connections under the least-privilege decision-service login."""
    connections: list[mssql_python.Connection] = []
    login, password = decision_log_writers["decision-service"]

    def create() -> mssql_python.Connection:
        connection = connect_sql(
            inner_loop_settings,
            inner_loop_database,
            False,
            login,
            password,
        )
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def workflow_host_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_writers: dict[str, tuple[str, str]],
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide case-opening connections under the workflow-host identity."""
    connections: list[mssql_python.Connection] = []
    login, password = decision_log_writers["workflow-host"]

    def create() -> mssql_python.Connection:
        connection = connect_sql(
            inner_loop_settings,
            inner_loop_database,
            False,
            login,
            password,
        )
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def action_executor_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_writers: dict[str, tuple[str, str]],
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide fresh connections under the action-executor identity."""
    connections: list[mssql_python.Connection] = []
    login, password = decision_log_writers["action-executor"]

    def create() -> mssql_python.Connection:
        connection = connect_sql(
            inner_loop_settings,
            inner_loop_database,
            False,
            login,
            password,
        )
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture(scope="session")
def decision_log_verifier(
    inner_loop_settings: dict[str, str], inner_loop_database: str
) -> Iterator[tuple[str, str]]:
    """Create the isolated login that verifies the decision log."""
    login = f"cp_{uuid4().hex[:12]}_log_verifier"
    password = secrets.token_urlsafe(32)
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    database = connect_sql(inner_loop_settings, inner_loop_database, autocommit=True)
    try:
        escaped_password = password.replace("'", "''")
        server.cursor().execute(
            f"CREATE LOGIN [{login}] WITH PASSWORD = '{escaped_password}', CHECK_POLICY = OFF"
        )
        database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
        database.cursor().execute(f"ALTER ROLE [log-verifier] ADD MEMBER [{login}]")
        yield login, password
    finally:
        database.cursor().execute(f"DROP USER [{login}]")
        # A killed session can remain briefly; retry like the other login fixtures.
        for attempt in range(20):
            sessions = (
                server.cursor()
                .execute(
                    "SELECT session_id FROM sys.dm_exec_sessions "
                    "WHERE login_name = ? AND session_id <> @@SPID",
                    login,
                )
                .fetchall()
            )
            for (session_id,) in sessions:
                server.cursor().execute(f"KILL {int(session_id)}")
            try:
                server.cursor().execute(f"DROP LOGIN [{login}]")
                break
            except mssql_python.Error as error:
                if "currently logged in" not in str(error) or attempt == 19:
                    raise
                time.sleep(0.1)
        database.close()
        server.close()


@pytest.fixture(scope="session")
def connector_host_login(
    inner_loop_settings: dict[str, str], inner_loop_database: str
) -> Iterator[tuple[str, str]]:
    """Create an isolated read-only connector-host login (sections 9.2 and 11.6)."""
    login = f"cp_{uuid4().hex[:12]}_connector_host"
    password = secrets.token_urlsafe(32)
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    database = connect_sql(inner_loop_settings, inner_loop_database, autocommit=True)
    login_created = False
    user_created = False
    try:
        escaped_password = password.replace("'", "''")
        server.cursor().execute(
            f"CREATE LOGIN [{login}] WITH PASSWORD = '{escaped_password}', CHECK_POLICY = OFF"
        )
        login_created = True
        database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
        user_created = True
        database.cursor().execute(f"ALTER ROLE [connector-host] ADD MEMBER [{login}]")
        yield login, password
    finally:
        if user_created:
            database.cursor().execute(f"DROP USER [{login}]")
        if login_created:
            for attempt in range(20):
                sessions = (
                    server.cursor()
                    .execute(
                        "SELECT session_id FROM sys.dm_exec_sessions "
                        "WHERE login_name = ? AND session_id <> @@SPID",
                        login,
                    )
                    .fetchall()
                )
                for (session_id,) in sessions:
                    server.cursor().execute(f"KILL {int(session_id)}")
                try:
                    server.cursor().execute(f"DROP LOGIN [{login}]")
                    break
                except mssql_python.Error as error:
                    if "currently logged in" not in str(error) or attempt == 19:
                        raise
                    time.sleep(0.1)
        database.close()
        server.close()


@pytest.fixture
def connector_host_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    connector_host_login: tuple[str, str],
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide connector-host connections and close them after each test (section 11.6)."""
    connections: list[mssql_python.Connection] = []
    login, password = connector_host_login

    def create() -> mssql_python.Connection:
        connection = connect_sql(inner_loop_settings, inner_loop_database, False, login, password)
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def sample_committer_login(
    inner_loop_settings: dict[str, str], inner_loop_database: str
) -> Iterator[tuple[str, str]]:
    """Create a person-operated sample committer login (section 15.5)."""
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    database = connect_sql(inner_loop_settings, inner_loop_database, autocommit=True)
    login = f"cp_{uuid4().hex[:12]}_committer"
    password = secrets.token_urlsafe(32)
    login_created = False
    user_created = False
    try:
        escaped_password = password.replace("'", "''")
        server.cursor().execute(
            f"CREATE LOGIN [{login}] WITH PASSWORD = '{escaped_password}', CHECK_POLICY = OFF"
        )
        login_created = True
        database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
        user_created = True
        database.cursor().execute(f"ALTER ROLE [sample-committer] ADD MEMBER [{login}]")
        yield login, password
    finally:
        if user_created:
            database.cursor().execute(f"DROP USER [{login}]")
        if login_created:
            for attempt in range(20):
                sessions = (
                    server.cursor()
                    .execute(
                        "SELECT session_id FROM sys.dm_exec_sessions "
                        "WHERE login_name = ? AND session_id <> @@SPID",
                        login,
                    )
                    .fetchall()
                )
                for (session_id,) in sessions:
                    server.cursor().execute(f"KILL {int(session_id)}")
                try:
                    server.cursor().execute(f"DROP LOGIN [{login}]")
                    break
                except mssql_python.Error as error:
                    if "currently logged in" not in str(error) or attempt == 19:
                        raise
                    time.sleep(0.1)
        database.close()
        server.close()


@pytest.fixture
def sample_committer_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    sample_committer_login: tuple[str, str],
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide connections under the sample committer identity (section 15.5)."""
    connections: list[mssql_python.Connection] = []
    login, password = sample_committer_login

    def create() -> mssql_python.Connection:
        connection = connect_sql(inner_loop_settings, inner_loop_database, False, login, password)
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def sample_connector_scenario(
    sql_connections: Callable[[], mssql_python.Connection],
    sample_committer_login: tuple[str, str],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> dict[str, Any]:
    """Create distinct records and two commits for connector tests (sections 5.4 and 11.6)."""
    script = Path(__file__).resolve().parents[2] / "samples/hello-world/commit_sample_change.py"
    spec = importlib.util.spec_from_file_location("sample_committer", script)
    if spec is None or spec.loader is None:
        raise RuntimeError("Sample committer unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    suffix = uuid4().hex
    visible, other, hidden = (f"test:{name}:{suffix}" for name in ("visible", "other", "hidden"))
    handoff = f"handoff:{suffix}"
    admin = sql_connections()
    for object_id, unit in ((visible, "sample"), (other, "sample"), (hidden, "restricted")):
        admin.cursor().execute(
            "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
            "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
            "VALUES (?, 'sample-record', ?, 1, '[]', 1, 5, NULL, 'seed', "
            "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), '{\"plannedEffort\":5}')",
            object_id,
            unit,
        )
    admin.commit()
    start = datetime.now(UTC) - timedelta(seconds=5)
    since_row = (
        admin.cursor().execute("SELECT COALESCE(MAX(position), 0) FROM sample.change").fetchone()
    )
    assert since_row is not None
    since = str(since_row[0])
    author = sample_committer_login[0]
    other_author = admin.cursor().execute("SELECT ORIGINAL_LOGIN()").fetchone()[0]
    expected_ref = module.commit_sample_change(
        sample_committer_sql_connections(),
        changes={visible: {"plannedEffort": 7}, other: {"plannedEffort": 9}},
        handoff_id=handoff,
    )
    intervening_ref = module.commit_sample_change(
        sql_connections(), changes={visible: {"plannedEffort": 11}}
    )
    rows = (
        admin.cursor()
        .execute(
            "SELECT commit_ref, committed_at FROM sample.change "
            "WHERE commit_ref IN (?, ?) GROUP BY commit_ref, committed_at",
            expected_ref,
            intervening_ref,
        )
        .fetchall()
    )
    times = {row[0]: row[1] for row in rows}
    return {
        "visible": visible,
        "other": other,
        "hidden": hidden,
        "handoff": handoff,
        "start": start,
        "end": datetime.now(UTC) + timedelta(seconds=5),
        "since": since,
        "expected_ref": expected_ref,
        "intervening_ref": intervening_ref,
        "author": author,
        "other_author": other_author,
        "times": times,
    }


@pytest.fixture
def sql_connections(
    inner_loop_settings: dict[str, str], inner_loop_database: str
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide non-autocommit connections and close them after each test (section 12.4)."""
    connections: list[mssql_python.Connection] = []

    def create() -> mssql_python.Connection:
        connection = connect_sql(inner_loop_settings, inner_loop_database)
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def cloud_admin_sql_connections(
    inner_loop_settings: dict[str, str], cloud_database: str
) -> Iterator[Callable[[], mssql_python.Connection]]:
    """Provide administrative connections for cloud ledger assertions."""
    connections: list[mssql_python.Connection] = []

    def create() -> mssql_python.Connection:
        connection = connect_sql(inner_loop_settings, cloud_database)
        connections.append(connection)
        return connection

    yield create
    for connection in connections:
        connection.close()


@pytest.fixture
def verifier_sql_connection(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_verifier: tuple[str, str],
) -> Iterator[mssql_python.Connection]:
    """Connect as the least-privilege verifier for decision-log tests."""
    login, password = decision_log_verifier
    connection = connect_sql(
        inner_loop_settings,
        inner_loop_database,
        True,
        login,
        password,
    )
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def verifier_connection_without_snapshot(
    inner_loop_settings: dict[str, str],
    decision_log_verifier: tuple[str, str],
) -> Iterator[mssql_python.Connection]:
    """Provide a migrated database without snapshot isolation for verification tests."""
    name = f"inner_loop_no_snapshot_{uuid4().hex}"
    login, password = decision_log_verifier
    server = connect_sql(inner_loop_settings, "master", autocommit=True)
    server.cursor().execute(f"CREATE DATABASE [{name}]")
    try:
        migration = connect_sql(inner_loop_settings, name)
        try:
            apply_migrations(migration, MIGRATION_DIRECTORY)  # type: ignore[arg-type]
        finally:
            migration.close()
        database = connect_sql(inner_loop_settings, name, autocommit=True)
        database.cursor().execute(f"CREATE USER [{login}] FOR LOGIN [{login}]")
        database.cursor().execute(f"ALTER ROLE [log-verifier] ADD MEMBER [{login}]")
        database.close()
        verifier = connect_sql(inner_loop_settings, name, True, login, password)
        try:
            yield verifier
        finally:
            verifier.close()
    finally:
        server.cursor().execute(f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        server.cursor().execute(f"DROP DATABASE [{name}]")
        server.close()


@pytest.fixture
def unit_sql_connections(
    inner_loop_settings: dict[str, str],
    inner_loop_database: str,
    decision_log_writers: dict[str, tuple[str, str]],
) -> Iterator[dict[str, Callable[[], mssql_python.Connection]]]:
    """Provide transaction-scoped connection factories for each writing unit."""
    connections: list[mssql_python.Connection] = []

    def factory(login: str, password: str) -> Callable[[], mssql_python.Connection]:
        def create() -> mssql_python.Connection:
            connection = connect_sql(
                inner_loop_settings,
                inner_loop_database,
                False,
                login,
                password,
            )
            connections.append(connection)
            return connection

        return create

    factories = {
        unit: factory(login, password) for unit, (login, password) in decision_log_writers.items()
    }
    yield factories
    for connection in connections:
        connection.close()


@pytest.fixture
def cloud_sql_connections(
    inner_loop_settings: dict[str, str],
    cloud_database: str,
    cloud_unit_logins: dict[str, tuple[str, str]],
) -> Iterator[dict[str, Callable[[], mssql_python.Connection]]]:
    """Provide transaction-scoped connection factories for each cloud unit."""
    connections: list[mssql_python.Connection] = []

    def factory(login: str, password: str) -> Callable[[], mssql_python.Connection]:
        def create() -> mssql_python.Connection:
            connection = connect_sql(
                inner_loop_settings,
                cloud_database,
                False,
                login,
                password,
            )
            connections.append(connection)
            return connection

        return create

    factories = {
        unit: factory(login, password) for unit, (login, password) in cloud_unit_logins.items()
    }
    yield factories
    for connection in connections:
        connection.close()
