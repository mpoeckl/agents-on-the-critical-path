"""Provision deployment identities and migrations under sections 9.3 and 15.4."""

import argparse
import json
import os
import re
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Never, Protocol, cast
from uuid import UUID

from critical_path.core.configuration import load_yaml
from critical_path.core.errors import ContentFreeError
from critical_path.core.migrations import apply_migrations

_NAME = re.compile(r"[A-Za-z0-9_.@-]{1,128}\Z")
_DATABASE = re.compile(r"[A-Za-z0-9_]{1,64}\Z")
_ENV = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}\Z")
_IDENTIFIER = r"[a-zA-Z_][a-zA-Z0-9_]*"
_LITERAL = r"(?:NULL|-?[0-9]+|'[a-zA-Z0-9_ :{}\[\].-]*')"
_TABLE = rf"(?P<schema>{_IDENTIFIER})\.{_IDENTIFIER}"
_GUARD = r"\s+WHERE\s+1\s*=\s*0\s*"
_PROBES = (
    re.compile(
        rf"UPDATE\s+{_TABLE}\s+SET\s+{_IDENTIFIER}\s*=\s*{_LITERAL}"
        rf"(?:\s*,\s*{_IDENTIFIER}\s*=\s*{_LITERAL})*{_GUARD}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"INSERT\s+INTO\s+{_TABLE}\s*\(\s*{_IDENTIFIER}"
        rf"(?:\s*,\s*{_IDENTIFIER})*\s*\)\s+SELECT\s+{_LITERAL}"
        rf"(?:\s*,\s*{_LITERAL})*{_GUARD}",
        re.IGNORECASE,
    ),
    re.compile(rf"DELETE\s+FROM\s+{_TABLE}{_GUARD}", re.IGNORECASE),
)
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
_REFUSALS = frozenset(
    {
        "refused:principal-mapped",
        "refused:principal-role",
        "refused:principal-mismatch",
        "refused:provisioning-spec",
    }
)


class ProvisioningFailure(ContentFreeError):  # noqa: N818
    """Report a content-free failure and its step under sections 6.7 and 13.1."""

    def __init__(self, step: str, error: Exception, code: str = "failed:provisioning") -> None:
        """Retain only the error class and structured SQL number under section 6.7."""
        super().__init__(code)
        self.step = step
        name = type(error).__name__
        self.error_class = name if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", name) else "Error"
        native_error = getattr(error, "native_error", None)
        self.sql = (
            native_error if type(native_error) is int and 0 < native_error <= 2147483647 else None
        )

    def diagnostic(self) -> str:
        """Return the permitted provisioning diagnostic fields under section 6.7."""
        result = f"{self.code} step={self.step} error={self.error_class}"
        return f"{result} sql={self.sql}" if self.sql is not None else result


@contextmanager
def _step(step: str, *, refusal: str | None = None) -> Iterator[None]:
    try:
        yield
    except ProvisioningFailure:
        raise
    except Exception as error:
        code = refusal
        if isinstance(error, ContentFreeError) and error.code in _REFUSALS:
            code = error.code
        raise ProvisioningFailure(step, error, code or "failed:provisioning") from None


def _unit_step(unit: "Unit", action: str) -> str:
    name = unit.unit if unit.unit in _ROLES["local"] | _ROLES["cloud"] else "unknown"
    return f"unit:{name}:{action}"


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
    commit_interfaces: Path | None = None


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


def load_provisioning_spec(
    path: Path, config_directory: Path = Path("/app/config")
) -> ProvisioningSpec:
    """Load a strict zone specification for the access rules in sections 9.2 and 9.3."""
    try:
        raw = _resolve(json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_object))
        if not isinstance(raw, dict):
            raise ValueError
        keys = {"zone", "database", "createDatabase", "units"}
        if "commitInterfaces" in raw:
            keys.add("commitInterfaces")
        data = _fields(raw, keys)
        catalogue = None
        if "commitInterfaces" in data:
            relative = data["commitInterfaces"]
            if not isinstance(relative, str) or not re.fullmatch(
                r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_.-]+)+", relative
            ):
                raise ValueError
            catalogue = (config_directory / relative).resolve()
            if not catalogue.is_relative_to(config_directory.resolve()):
                raise ValueError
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
        return ProvisioningSpec(zone, database, data["createDatabase"], tuple(units), catalogue)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        raise ValueError("refused:provisioning-spec") from None


def _load_commit_interfaces(path: Path) -> tuple[str, ...]:
    try:
        data = _fields(load_yaml(path), {"version", "schemas", "interfaces"})
        schemas = data["schemas"]
        entries = data["interfaces"]
        if (
            type(data["version"]) is not int
            or data["version"] != 1
            or not isinstance(schemas, list)
            or not schemas
            or not all(isinstance(s, str) and re.fullmatch(r"[a-z][a-z0-9_]*", s) for s in schemas)
            or len(set(schemas)) != len(schemas)
            or not isinstance(entries, list)
            or not entries
        ):
            raise ValueError
        names: set[str] = set()
        statements = []
        for item in entries:
            entry = _fields(item, {"name", "statement"})
            name, statement = entry["name"], entry["statement"]
            if (
                not isinstance(name, str)
                or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", name)
                or name in names
                or not isinstance(statement, str)
            ):
                raise ValueError
            match = next((p.fullmatch(statement) for p in _PROBES if p.fullmatch(statement)), None)
            if match is None or match.group("schema").lower() not in schemas:
                raise ValueError
            names.add(name)
            statements.append(statement)
        return tuple(statements)
    except Exception:
        raise ValueError("refused:commit-catalogue") from None


class _Cursor(Protocol):
    def execute(self, operation: str, *parameters: object) -> object: ...

    def fetchall(self) -> list[tuple[object, ...]]: ...

    def close(self) -> None: ...


class _Connection(Protocol):
    def cursor(self) -> _Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


class _MigrationCursor:
    def __init__(self, connection: _Connection) -> None:
        self._connection = connection
        self._rows: list[tuple[object, ...]] = []

    def execute(self, operation: str, *parameters: object) -> object:
        with closing(self._connection.cursor()) as cursor:
            result = cursor.execute(operation, *parameters)
            self._rows = (
                [tuple(row) for row in cursor.fetchall()]
                if getattr(cursor, "description", None) is not None
                else []
            )
            return result

    def fetchall(self) -> list[tuple[object, ...]]:
        return self._rows

    def close(self) -> None:
        self._rows = []


class _MigrationConnection:
    def __init__(self, connection: _Connection) -> None:
        self._connection = connection
        self.autocommit = getattr(connection, "autocommit", False)

    def cursor(self) -> _MigrationCursor:
        return _MigrationCursor(self._connection)

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()


@dataclass(frozen=True)
class UnitResult:
    """Report one unit's provisioning state without credentials (section 9.3)."""

    unit: str
    principal: str
    user: str
    role: str
    mapping: str


@dataclass(frozen=True)
class ProvisioningResult:
    """Report the changes and existing resources of a release under section 13.1."""

    database: str
    migrations_applied: int
    migrations_present: int
    units: tuple[UnitResult, ...]


def _quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _entra_sid(principal: Principal) -> str:
    # A service principal may create users FROM EXTERNAL PROVIDER only when the server identity
    # can read the directory. Azure SQL Database also creates a user from the client ID without
    # directory validation; its SID is the client ID in the byte order of uniqueidentifier.
    return "0x" + UUID(_guid(principal.client_id)).bytes_le.hex().upper()


def _rows(cursor: _Cursor, query: str, *parameters: object) -> list[tuple[object, ...]]:
    cursor.execute(query, *parameters)
    return cursor.fetchall()


def _check_mapping(cursor: _Cursor, unit: Unit) -> bool:
    rows = _rows(
        cursor,
        "SELECT unit FROM log.unit_principal WHERE login_name = ?",
        unit.principal.login_name,
    )
    if rows and rows[0][0] != unit.unit:
        raise ContentFreeError("refused:principal-mapped")
    return bool(rows)


def _sql_login(connection: _Connection, principal: Principal) -> str:
    _name(principal.name, _NAME)
    if principal.password_file is None:
        raise ValueError
    password = principal.password_file.read_text(encoding="utf-8").rstrip("\r\n")
    if not password or len(password) > 128 or "\x00" in password:
        raise ValueError
    with closing(connection.cursor()) as cursor:
        rows = _rows(
            cursor,
            "SELECT PWDCOMPARE(?, password_hash) FROM sys.sql_logins WHERE name = ?",
            password,
            principal.name,
        )
        if not rows or rows[0][0] != 1:
            action = "ALTER" if rows else "CREATE"
            suffix = "" if rows else ", CHECK_POLICY = OFF"
            cursor.execute(
                f"DECLARE @sql nvarchar(max) = N'{action} LOGIN {_quote(principal.name)} "
                "WITH PASSWORD = ' + QUOTENAME(?, N'''') + N'"
                f"{suffix}'; EXEC (@sql)",
                password,
            )
            return "updated" if rows else "created"
        return "present"


def _check_user(cursor: _Cursor, unit: Unit) -> bool:
    principal = unit.principal
    if principal.type == "sql-login":
        rows = _rows(
            cursor,
            "SELECT CASE WHEN type = 'S' AND sid = SUSER_SID(?) THEN 1 ELSE 0 END "
            "FROM sys.database_principals WHERE name = ?",
            principal.name,
            principal.name,
        )
    else:
        client_id = _guid(principal.client_id)
        rows = _rows(
            cursor,
            "SELECT CASE WHEN type = 'E' AND sid = CONVERT(varbinary(16), "
            "CONVERT(uniqueidentifier, ?)) THEN 1 ELSE 0 END "
            "FROM sys.database_principals WHERE name = ?",
            client_id,
            principal.name,
        )
    if rows and rows[0][0] != 1:
        raise ContentFreeError("refused:principal-mismatch")
    with _step(_unit_step(unit, "role")):
        if rows and _rows(
            cursor,
            "SELECT r.name FROM sys.database_role_members AS m "
            "JOIN sys.database_principals AS r ON r.principal_id = m.role_principal_id "
            "JOIN sys.database_principals AS p ON p.principal_id = m.member_principal_id "
            "WHERE p.name = ? AND r.name <> ?",
            principal.name,
            unit.unit,
        ):
            raise ContentFreeError("refused:principal-role")
    return bool(rows)


def _unit(connection: _Connection, server: _Connection | None, unit: Unit) -> UnitResult:
    with closing(connection.cursor()) as cursor:
        return _unit_with_cursor(cursor, server, unit)


def _unit_with_cursor(cursor: _Cursor, server: _Connection | None, unit: Unit) -> UnitResult:
    principal = unit.principal
    with _step(_unit_step(unit, "user")):
        present = _check_user(cursor, unit)
    with _step(_unit_step(unit, "principal")):
        principal_state = _sql_login(server, principal) if server else "present"
    with _step(_unit_step(unit, "user")):
        if principal.type == "sql-login":
            if not present:
                cursor.execute(
                    f"CREATE USER {_quote(principal.name)} FOR LOGIN {_quote(principal.name)}"
                )
            user_state = "present" if present else "created"
        else:
            if not present:
                cursor.execute(
                    f"CREATE USER {_quote(principal.name)} "
                    f"WITH SID = {_entra_sid(principal)}, TYPE = E"
                )
            principal_state = user_state = "present" if present else "created"
    with _step(_unit_step(unit, "role")):
        membership = _rows(
            cursor,
            "SELECT 1 FROM sys.database_role_members AS m "
            "JOIN sys.database_principals AS r ON r.principal_id = m.role_principal_id "
            "JOIN sys.database_principals AS p ON p.principal_id = m.member_principal_id "
            "WHERE r.name = ? AND p.name = ?",
            unit.unit,
            principal.name,
        )
        if not membership:
            cursor.execute(f"ALTER ROLE {_quote(unit.unit)} ADD MEMBER {_quote(principal.name)}")
    with _step(_unit_step(unit, "mapping")):
        mapped = _check_mapping(cursor, unit)
        if unit.writes_audit and not mapped:
            cursor.execute(
                "INSERT INTO log.unit_principal (login_name, unit) VALUES (?, ?)",
                principal.login_name,
                unit.unit,
            )
    return UnitResult(
        unit.unit,
        principal_state,
        user_state,
        "present" if membership else "created",
        ("present" if mapped else "created") if unit.writes_audit else "not required",
    )


def _permission_refused(error: Exception) -> bool:
    native = getattr(error, "native_error", None)
    if native is not None:
        return type(native) is int and native in (229, 230)
    state = getattr(error, "sqlstate", None)
    return state in ("42000", "42501") and bool(
        re.search(r"\b(?:permission|permissions)\b.*\bdenied\b", str(error), re.IGNORECASE)
    )


def _verify_commit_boundary(
    connection: _Connection, units: tuple[Unit, ...], statements: tuple[str, ...]
) -> None:
    failed = False
    for unit in units:
        counts = {"refused": 0, "allowed": 0, "error": 0}
        unsafe = False
        for statement in statements:
            outcome = "error"
            impersonated = False
            cursor_opened = False
            try:
                with closing(connection.cursor()) as cursor:
                    cursor_opened = True
                    try:
                        name = _name(unit.principal.name, _NAME)
                        cursor.execute(f"EXECUTE AS USER = N'{name}'")
                        impersonated = True
                        cursor.execute("BEGIN TRANSACTION")
                        try:
                            cursor.execute(statement)
                            outcome = "allowed"
                        except Exception as error:
                            outcome = "refused" if _permission_refused(error) else "error"
                    except Exception:
                        outcome = "error"
                    finally:
                        try:
                            connection.rollback()
                        except Exception:
                            outcome = "error"
                            unsafe = True
                        if impersonated:
                            try:
                                cursor.execute("REVERT")
                            except Exception:
                                outcome = "error"
                                unsafe = True
            except Exception:
                outcome = "error"
            finally:
                if not cursor_opened:
                    try:
                        connection.rollback()
                    except Exception:
                        outcome = "error"
                        unsafe = True
            counts[outcome] += 1
            if unsafe:
                break
        print(
            f"unit {unit.unit}: commit-boundary refused={counts['refused']} "
            f"allowed={counts['allowed']} error={counts['error']}"
        )
        failed = failed or counts["allowed"] > 0 or counts["error"] > 0
        if unsafe:
            break
    if failed:
        raise ProvisioningFailure("commit-boundary", ValueError(), "commit-boundary")


def provision(
    admin_connection_factory: Callable[[str, bool], _Connection],
    spec: ProvisioningSpec,
    migrations_directory: Path,
) -> ProvisioningResult:
    """Apply zone migrations and provision each unit under sections 9.3 and 15.4."""
    server: _Connection | None = None
    database: _Connection | None = None
    try:
        statements: tuple[str, ...] = ()
        if spec.commit_interfaces is not None:
            with _step("commit-boundary", refusal="commit-boundary"):
                statements = _load_commit_interfaces(spec.commit_interfaces)
        with _step("migrations"):
            if not migrations_directory.is_dir() or not list(migrations_directory.glob("*.sql")):
                raise ValueError
        database_state = "present"
        if spec.create_database or spec.zone == "local":
            with _step("connection"):
                server = admin_connection_factory("master", True)
        if spec.create_database:
            with _step("database"):
                if server is None:
                    raise ValueError
                with closing(server.cursor()) as cursor:
                    if not _rows(cursor, "SELECT DB_ID(?)", spec.database)[0][0]:
                        cursor.execute(f"CREATE DATABASE {_quote(spec.database)}")
                        database_state = "created"
                    cursor.execute(
                        f"ALTER DATABASE {_quote(spec.database)} SET ALLOW_SNAPSHOT_ISOLATION ON"
                    )
        with _step("connection"):
            database = admin_connection_factory(spec.database, False)
        with _step("database"), closing(database.cursor()) as cursor:
            if _rows(cursor, "SELECT DB_NAME()")[0][0] != spec.database:
                raise ValueError
        with _step("migrations"):
            applied = apply_migrations(_MigrationConnection(database), migrations_directory)
        for unit in spec.units:
            with _step(_unit_step(unit, "mapping")), closing(database.cursor()) as cursor:
                _check_mapping(cursor, unit)
            with _step(_unit_step(unit, "user")), closing(database.cursor()) as cursor:
                _check_user(cursor, unit)
        with _step("database"):
            database.commit()
        results = []
        for unit in spec.units:
            results.append(_unit(database, server, unit))
            with _step(_unit_step(unit, "commit")):
                database.commit()
        if statements:
            _verify_commit_boundary(database, spec.units, statements)
        with _step("migrations"):
            return ProvisioningResult(
                database_state,
                len(applied),
                len(list(migrations_directory.glob("*.sql"))) - len(applied),
                tuple(results),
            )
    except Exception:
        if database:
            with suppress(Exception):
                database.rollback()
        raise
    finally:
        if sys.exc_info()[0] is not None:
            if database:
                with suppress(Exception):
                    database.close()
            if server:
                with suppress(Exception):
                    server.close()
        else:
            with _step("connection"):
                try:
                    if database:
                        database.close()
                finally:
                    if server:
                        server.close()


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError("refused:arguments")


def main(argv: list[str] | None = None) -> int:
    """Run the release provisioning entry point under section 13.1."""
    try:
        with _step("arguments"):
            parser = _Parser()
            parser.add_argument("--spec", required=True, type=Path)
            parser.add_argument("--migrations", type=Path)
            parser.add_argument("--config", type=Path, default=Path("/app/config"))
            args = parser.parse_args(argv)
        with _step("spec", refusal="refused:provisioning-spec"):
            spec = load_provisioning_spec(args.spec, args.config)
        with _step("connection"):
            directory = args.migrations or Path("/app/db") / spec.zone
            connection_string = os.environ["PROVISIONING_ADMIN_CONNECTION_STRING"]

            import mssql_python

        first = True

        def connect(database: str, autocommit: bool) -> _Connection:
            nonlocal first
            deadline = time.monotonic() + 300
            while True:
                try:
                    connection = mssql_python.connect(
                        connection_string,
                        database=database,
                        autocommit=autocommit,
                        timeout=5,
                    )
                    first = False
                    return cast(_Connection, connection)
                except Exception:
                    remaining = deadline - time.monotonic()
                    if not first or remaining <= 0:
                        raise
                    time.sleep(min(2, remaining))

        result = provision(connect, spec, directory)
        print(f"database: {result.database}")
        print(f"migrations: {result.migrations_applied} applied")
        for unit in result.units:
            label = "login" if spec.zone == "local" else "identity"
            print(
                f"unit {unit.unit}: {label} {unit.principal}, user {unit.user}, "
                f"role {unit.role}, mapping {unit.mapping}"
            )
        return 0
    except Exception as error:
        failure = (
            error
            if isinstance(error, ProvisioningFailure)
            else ProvisioningFailure("provisioning", error)
        )
        print(failure.diagnostic(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
