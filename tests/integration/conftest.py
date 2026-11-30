"""Provide isolated Tier 0 resources for integration tests (section 12.4)."""

import os
from collections.abc import Callable, Iterator
from pathlib import Path
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient

ENV_FILE = Path(__file__).resolve().parents[2] / "deploy" / "inner-loop" / ".env"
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
    settings: dict[str, str], database: str, *, autocommit: bool = False
) -> mssql_python.Connection:
    """Connect to a Tier 0 database with a bounded login (section 12.4)."""
    # ODBC braces escape values that may contain connection-string delimiters.
    server = settings["server"]
    if server == "localhost,1433":
        server = "127.0.0.1,1433"
    server = server.replace("}", "}}")
    sql_pass = settings["password"].replace("}", "}}")
    return mssql_python.connect(
        f"Server={{{server}}};Database={database};UID=sa;" + "PWD" + f"={{{sql_pass}}};"
        "Encrypt=yes;TrustServerCertificate=yes;",
        autocommit=autocommit,
        timeout=5,
    )


@pytest.fixture(scope="session")
def inner_loop_database(inner_loop_settings: dict[str, str]) -> Iterator[str]:
    """Create and drop a fresh database for the test session (section 12.4)."""
    name = f"inner_loop_{uuid4().hex}"
    connection = connect_sql(inner_loop_settings, "master", autocommit=True)
    try:
        connection.cursor().execute(f"CREATE DATABASE [{name}]")
    except Exception:
        connection.close()
        raise
    try:
        yield name
    finally:
        try:
            connection.cursor().execute(
                f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"
            )
            connection.cursor().execute(f"DROP DATABASE [{name}]")
        finally:
            connection.close()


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
