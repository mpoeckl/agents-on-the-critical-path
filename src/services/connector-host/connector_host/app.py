"""Authenticated internal connector routes from sections 9.3 and 10.7."""

import json
import os
from typing import Annotated, cast

import mssql_python
from critical_path.connectors import (
    ChangeBatch,
    FeedPosition,
    MatchRule,
    Query,
    ReferenceCheck,
    SourceRecord,
)
from critical_path.connectors.interfaces import ReadConnector, ReferenceValidator
from critical_path.core.errors import ContentFreeError
from critical_path.security.in_cluster import create_service_token_validator
from critical_path.security.scope import AccessScope
from critical_path.security.service_tokens import (
    PermissionMatrix,
    ServiceIdentity,
    ServiceTokenValidator,
)
from critical_path.service import create_app, require_service
from fastapi import APIRouter, Depends, FastAPI
from pydantic import BaseModel, ConfigDict, Field, model_validator

from connector_host.sample import SqlReadConnector

_PERMISSIONS = PermissionMatrix(
    {
        "decision-service": ["connector.read", "connector.changes", "connector.read_back"],
        "tool-gateway": ["connector.read", "connector.changes", "connector.validate"],
        "workflow-host": ["connector.changes"],
    }
)


class _ReadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: Query
    scope: AccessScope


class _ChangesRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    since: FeedPosition


class _ReadBackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match: MatchRule


class _ValidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_ids: list[str] = Field(alias="objectIds", min_length=1, max_length=10)
    sender: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_inputs(self) -> "_ValidateRequest":
        """Require non-empty references and a non-blank sender under section 11.6."""
        if any(not item for item in self.object_ids) or not self.sender.strip():
            raise ValueError("Invalid validation request")
        return self


def _validator() -> ServiceTokenValidator | None:
    audience = os.environ.get("CONNECTOR_AUDIENCE")
    mapping = os.environ.get("CONNECTOR_SERVICE_ACCOUNTS")
    if not audience and not mapping:
        return None
    if not audience or not mapping:
        raise ValueError("Both connector audience and service account mapping are required")
    accounts = json.loads(mapping)
    if not isinstance(accounts, dict) or not all(
        isinstance(k, str)
        and k.startswith("system:serviceaccount:")
        and len(k.split(":")) == 4
        and all(k.split(":")[2:])
        and isinstance(v, str)
        and bool(v)
        for k, v in accounts.items()
    ):
        raise ValueError("Invalid service account mapping")
    return create_service_token_validator(
        audience=audience,
        service_account_units=accounts,
        token_path=os.environ.get(
            "KUBERNETES_API_TOKEN_PATH", "/var/run/secrets/kubernetes.io/serviceaccount/token"
        ),
        ca_path=os.environ.get(
            "KUBERNETES_CA_PATH", "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
        ),
    )


def _connect() -> mssql_python.Connection:
    connection_string = os.environ.get("DATABASE_CONNECTION_STRING")
    if not connection_string:
        raise RuntimeError("Database is not configured")
    timeout = int(os.environ.get("DATABASE_LOGIN_TIMEOUT_SECONDS", "5"))
    if timeout <= 0:
        raise ValueError("Invalid database login timeout")
    return mssql_python.connect(connection_string, timeout=timeout)


def _database_ready() -> bool:
    if os.environ.get("DATABASE_CONNECTION_STRING"):
        connection = _connect()
        connection.close()
    return True


def create(
    *,
    connector: ReadConnector | None = None,
    reference_validator: ReferenceValidator | None = None,
    service_validator: ServiceTokenValidator | None = None,
) -> FastAPI:
    """Create the internal connector host with the least-privilege matrix of section 9.3."""
    reader = connector if connector is not None else SqlReadConnector(_connect)
    validator = reference_validator
    if validator is None and callable(getattr(reader, "validate", None)):
        validator = cast(ReferenceValidator, reader)
    router = APIRouter(prefix="/connectors")

    @router.post("/read")
    def read(
        body: _ReadRequest,
        identity: Annotated[ServiceIdentity, Depends(require_service("connector.read"))],
    ) -> list[SourceRecord]:
        return reader.read(body.query, body.scope)

    @router.post("/changes")
    def changes(
        body: _ChangesRequest,
        identity: Annotated[ServiceIdentity, Depends(require_service("connector.changes"))],
    ) -> ChangeBatch:
        return reader.changes(body.since)

    @router.post("/read-back")
    def read_back(
        body: _ReadBackRequest,
        identity: Annotated[ServiceIdentity, Depends(require_service("connector.read_back"))],
    ) -> list[dict[str, object]]:
        return [change.to_contract() for change in reader.read_back(body.match)]

    @router.post("/validate")
    def validate(
        body: _ValidateRequest,
        identity: Annotated[ServiceIdentity, Depends(require_service("connector.validate"))],
    ) -> list[ReferenceCheck]:
        if validator is None:
            raise ContentFreeError("not-ready")
        return validator.validate(body.object_ids, body.sender)

    return create_app(
        "connector-host",
        routers=[],
        internal_routers=[router],
        readiness_checks=[("database", _database_ready)],
        service_validator=service_validator if service_validator is not None else _validator(),
        permissions=_PERMISSIONS,
    )
