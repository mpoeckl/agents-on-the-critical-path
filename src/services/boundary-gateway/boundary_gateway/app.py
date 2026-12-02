"""Boundary gateway health service from sections 7.2 and 15.5."""

import os
from typing import Any

import mssql_python
from critical_path.service import create_app
from fastapi import FastAPI


def _database_ready() -> bool:
    if not os.environ.get("DATABASE_CONNECTION_STRING"):
        return True
    try:
        connection: Any = mssql_python.connect(os.environ["DATABASE_CONNECTION_STRING"])
        connection.close()
        return True
    except Exception:
        return False


def create() -> FastAPI:
    """Create health-only routes for the boundary gateway."""
    return create_app("boundary-gateway", routers=[], readiness_checks=[_database_ready])


app = create()
