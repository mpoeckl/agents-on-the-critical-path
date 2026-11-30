"""Decision service application skeleton from section 15.5."""

import os

import mssql_python
from critical_path.service import create_app
from fastapi import APIRouter, FastAPI


def _database_ready() -> bool:
    connection_string = os.environ.get("DATABASE_CONNECTION_STRING")
    if connection_string:
        connection = mssql_python.connect(connection_string)
        connection.close()
    return True


def create() -> FastAPI:
    """Create the Decision API skeleton and database readiness check (section 15.5)."""
    return create_app(
        "decision-service",
        routers=[APIRouter()],
        readiness_checks=[_database_ready],
    )
