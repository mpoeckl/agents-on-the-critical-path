"""Partner exchange health service from sections 8.3 and 15.5."""

import os
from pathlib import Path
from typing import Any

import mssql_python
from critical_path.exchange.catalogue import MessageCatalogue, load_message_types
from critical_path.service import create_app
from fastapi import FastAPI

from partner_exchange.auth import PartnerJwksKeySource, PartnerTokenValidator
from partner_exchange.directory import PartnerDirectory, load_partner_directory
from partner_exchange.routes import router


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


def create() -> FastAPI:
    """Create the partitioned partner API from sections 9.5, 10.6 and 15.5."""
    directory_path = os.environ.get("PARTNER_DIRECTORY_FILE", "config/exchange/partners.yaml")
    directory: PartnerDirectory | None
    validator: PartnerTokenValidator | None
    catalogue: MessageCatalogue | None
    try:
        directory = load_partner_directory(Path(directory_path))
        catalogue = load_message_types(
            Path(os.environ.get("CONFIG_DIRECTORY", "config")) / "exchange" / "message-types.yaml",
            Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts")),
        )
        issuer = os.environ.get("PARTNER_TOKEN_ISSUER")
        audience = os.environ.get("PARTNER_TOKEN_AUDIENCE")
        jwks_url = os.environ.get("PARTNER_JWKS_URL")
        if (
            not os.environ.get("DATABASE_CONNECTION_STRING")
            or not issuer
            or not audience
            or not jwks_url
        ):
            validator = None
        else:
            validator = PartnerTokenValidator(
                issuer=issuer,
                audience=audience,
                key_source=PartnerJwksKeySource(jwks_url),
                directory=directory,
            )
    except (OSError, ValueError):
        directory = None
        validator = None
        catalogue = None

    app = create_app(
        "partner-exchange",
        routers=[],
        readiness_checks=[
            lambda: (
                directory is not None
                and validator is not None
                and catalogue is not None
                and _database_ready()
            )
        ],
    )
    app.state.partner_directory = directory
    app.state.partner_token_validator = validator
    app.state.message_catalogue = catalogue
    app.state.database_connection = _database_connection
    app.state.exchange_source = os.environ.get("EXCHANGE_SOURCE", "urn:zone:cloud:exchange-relay")
    app.include_router(router, prefix="/partner/v1")
    return app


app = create()
