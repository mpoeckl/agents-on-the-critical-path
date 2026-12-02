"""Notification service health endpoint from sections 8.3 and 15.5."""

import os
from typing import Any

import mssql_python
from critical_path.service import create_app
from fastapi import FastAPI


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


def create() -> FastAPI:
    """Create health-only routes for notification service."""
    return create_app("notification-service", routers=[], readiness_checks=[_database_ready])


app = create()
