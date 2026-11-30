"""Provide isolated Tier 0 resources for integration tests (section 12.4)."""

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient
from critical_path.core.migrations import apply_migrations

ENV_FILE = Path(__file__).resolve().parents[2] / "deploy" / "inner-loop" / ".env"
MIGRATION_DIRECTORY = Path(__file__).resolve().parents[2] / "db" / "local"
WRITING_UNITS = (
    "workflow-host",
    "tool-gateway",
    "decision-service",
    "action-executor",
    "boundary-gateway",
    "retention-job",
)
EMULATOR_CONNECTION = (
    "Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;"
    "SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"
)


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
            apply_migrations(migration_connection, MIGRATION_DIRECTORY)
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
            server.cursor().execute(f"DROP LOGIN [{login}]")
        database.close()
        server.close()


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
        server.cursor().execute(f"DROP LOGIN [{login}]")
        database.close()
        server.close()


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
            apply_migrations(migration, MIGRATION_DIRECTORY)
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
