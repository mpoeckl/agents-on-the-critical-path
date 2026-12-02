"""Provision deployment identities and migrations under sections 9.3 and 15.4."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

_NAME = re.compile(r"[A-Za-z0-9_.@-]{1,128}\Z")
_DATABASE = re.compile(r"[A-Za-z0-9_]{1,64}\Z")
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}\Z")
_ROLES = {
    "local": frozenset(
        {
            "action-executor",
            "boundary-gateway",
            "connector-host",
            "decision-service",
            "evaluation-runner",
            "log-verifier",
            "retention-job",
            "sample-committer",
            "tool-gateway",
            "workflow-host",
        }
    ),
    "cloud": frozenset(
        {"exchange-relay", "partner-exchange", "workflow-host", "notification-service"}
    ),
}


@dataclass(frozen=True)
class Principal:
    """Describe a deployment unit's principal under section 9.2."""

    type: str
    name: str
    password_file: Path | None = None
    object_id: str | None = None
    client_id: str | None = None
    tenant_id: str | None = None

    @property
    def login_name(self) -> str:
        """Return the audit principal for section 15.4."""
        if self.type == "sql-login":
            return self.name
        return f"{self.client_id}@{self.tenant_id}"


@dataclass(frozen=True)
class Unit:
    """Describe the role and audit access of a unit under section 9.3."""

    unit: str
    writes_audit: bool
    principal: Principal


@dataclass(frozen=True)
class ProvisioningSpec:
    """Describe one zone's database provisioning under section 13.1."""

    zone: str
    database: str
    create_database: bool
    units: tuple[Unit, ...]


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _resolve(value: object) -> object:
    if isinstance(value, str):
        match = _ENV.fullmatch(value)
        return os.environ[match.group(1)] if match else value
    if isinstance(value, list):
        return [_resolve(item) for item in value]
    if isinstance(value, dict):
        return {key: _resolve(item) for key, item in value.items()}
    return value


def _fields(value: object, keys: set[str]) -> dict[str, object]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValueError
    return value


def _name(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError
    return value


def _guid(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError
    parsed = UUID(value)
    if str(parsed) != value.lower():
        raise ValueError
    return str(parsed)


def load_provisioning_spec(path: Path) -> ProvisioningSpec:
    """Load a strict zone specification for the access rules in sections 9.2 and 9.3."""
    try:
        data = _fields(
            _resolve(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object)),
            {"zone", "database", "createDatabase", "units"},
        )
        zone = data["zone"]
        if not isinstance(zone, str) or zone not in _ROLES:
            raise ValueError
        database = _name(data["database"], _DATABASE)
        if type(data["createDatabase"]) is not bool or not isinstance(data["units"], list):
            raise ValueError
        units: list[Unit] = []
        seen_units: set[str] = set()
        seen_names: set[str] = set()
        seen_logins: set[str] = set()
        for item in data["units"]:
            entry = _fields(item, {"unit", "writesAudit", "principal"})
            unit = entry["unit"]
            if not isinstance(unit, str) or unit not in _ROLES[zone] or unit in seen_units:
                raise ValueError
            if type(entry["writesAudit"]) is not bool:
                raise ValueError
            principal_data = entry["principal"]
            if zone == "local":
                principal_data = _fields(principal_data, {"type", "login", "passwordFile"})
                if principal_data["type"] != "sql-login":
                    raise ValueError
                password_file = principal_data["passwordFile"]
                if not isinstance(password_file, str) or not password_file:
                    raise ValueError
                principal = Principal(
                    "sql-login", _name(principal_data["login"], _NAME), Path(password_file)
                )
            else:
                principal_data = _fields(
                    principal_data, {"type", "name", "objectId", "clientId", "tenantId"}
                )
                if principal_data["type"] != "managed-identity":
                    raise ValueError
                principal = Principal(
                    "managed-identity",
                    _name(principal_data["name"], _NAME),
                    object_id=_guid(principal_data["objectId"]),
                    client_id=_guid(principal_data["clientId"]),
                    tenant_id=_guid(principal_data["tenantId"]),
                )
            if (
                principal.name.casefold() in seen_names
                or principal.login_name.casefold() in seen_logins
            ):
                raise ValueError
            seen_units.add(unit)
            seen_names.add(principal.name.casefold())
            seen_logins.add(principal.login_name.casefold())
            units.append(Unit(unit, entry["writesAudit"], principal))
        return ProvisioningSpec(zone, database, data["createDatabase"], tuple(units))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise ValueError("refused:provisioning-spec") from None
