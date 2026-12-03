"""Tests for deployment database provisioning (sections 9.3 and 15.4)."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
import yaml
from critical_path.core import provisioning
from critical_path.core.errors import ContentFreeError
from critical_path.core.provisioning import load_provisioning_spec
from jsonschema import Draft202012Validator


def _local() -> dict:
    return {
        "zone": "local",
        "database": "example_db",
        "createDatabase": True,
        "units": [
            {
                "unit": "decision-service",
                "writesAudit": True,
                "principal": {
                    "type": "sql-login",
                    "login": "decision.login",
                    "passwordFile": "${PASSWORD_FILE}",
                },
            }
        ],
    }


def _cloud() -> dict:
    return {
        "zone": "cloud",
        "database": "example_db",
        "createDatabase": False,
        "units": [
            {
                "unit": "workflow-host",
                "writesAudit": True,
                "principal": {
                    "type": "managed-identity",
                    "name": "workflow.identity",
                    "objectId": str(uuid4()),
                    "clientId": str(uuid4()),
                    "tenantId": str(uuid4()),
                },
            }
        ],
    }


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_load_local_and_cloud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PASSWORD_FILE", "/secrets/decision")
    local = load_provisioning_spec(_write(tmp_path / "spec.json", _local()))
    assert local.units[0].principal.password_file == Path("/secrets/decision")
    cloud = load_provisioning_spec(_write(tmp_path / "spec.json", _cloud()))
    principal = cloud.units[0].principal
    assert principal.login_name == f"{principal.client_id}@{principal.tenant_id}"


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(zone="elsewhere"),
        lambda d: d.update(database="bad-name"),
        lambda d: d.update(database="x" * 65),
        lambda d: d.update(createDatabase=1),
        lambda d: d.update(extra=True),
        lambda d: d["units"][0].update(extra=True),
        lambda d: d["units"][0].update(unit="exchange-relay"),
        lambda d: d["units"][0].update(writesAudit=1),
        lambda d: d["units"][0]["principal"].update(login="bad]name"),
        lambda d: d["units"][0]["principal"].update(type="managed-identity"),
        lambda d: d["units"][0]["principal"].update(extra=True),
        lambda d: d["units"].append(d["units"][0]),
        lambda d: d["units"].append({**d["units"][0], "unit": "workflow-host"}),
    ],
)
def test_refuses_invalid_local_specs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: object
) -> None:
    monkeypatch.setenv("PASSWORD_FILE", "/secrets/decision")
    data = _local()
    change(data)  # type: ignore[operator]
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(tmp_path / "spec.json", data))


def test_refuses_missing_environment_and_bad_cloud_principal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(tmp_path / "spec.json", _local()))
    data = _cloud()
    data["units"][0]["principal"]["objectId"] = "not-a-guid"
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(tmp_path / "spec.json", data))
    data = _cloud()
    data["units"][0]["principal"] = {
        "type": "sql-login",
        "login": "login",
        "passwordFile": "/secret",
    }
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(tmp_path / "spec.json", data))


def test_refuses_duplicate_keys_and_cloud_identities(tmp_path: Path) -> None:
    path = tmp_path / "spec.json"
    path.write_text('{"zone":"local","zone":"cloud"}', encoding="utf-8")
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(path)
    data = _cloud()
    data["units"].append({**data["units"][0], "unit": "partner-exchange"})
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(path, data))


class RecordingConnection:
    def __init__(self, mapped_unit: str | None = None) -> None:
        self.statements: list[tuple[str, tuple[object, ...]]] = []
        self.rows: list[tuple[object, ...]] = []
        self.mapped_unit = mapped_unit
        self.autocommit = False
        self.user_exists = False
        self.member = False

    def cursor(self) -> "RecordingConnection":
        return self

    def execute(self, query: str, *parameters: object) -> None:
        self.statements.append((query, parameters))
        if query == "SELECT DB_NAME()":
            self.rows = [("example_db",)]
        elif query.startswith("SELECT unit FROM"):
            self.rows = [(self.mapped_unit,)] if self.mapped_unit else []
        elif query.startswith("INSERT INTO log.unit_principal"):
            self.mapped_unit = str(parameters[1])
            self.rows = []
        elif query.startswith("SELECT CASE WHEN type = 'E'"):
            self.rows = [(1,)] if self.user_exists else []
        elif query.startswith("CREATE USER"):
            self.user_exists = True
            self.rows = []
        elif query.startswith("SELECT 1 FROM sys.database_role_members"):
            self.rows = [(1,)] if self.member else []
        elif query.startswith("ALTER ROLE"):
            self.member = True
            self.rows = []
        else:
            self.rows = []

    def fetchall(self) -> list[tuple[object, ...]]:
        return self.rows

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        pass

    def close(self) -> None:
        pass


def test_cloud_provisioning_and_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = _cloud()
    spec = load_provisioning_spec(_write(tmp_path / "spec.json", data))
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    monkeypatch.setattr(provisioning, "apply_migrations", lambda connection, directory: [])
    connection = RecordingConnection()
    result = provisioning.provision(lambda database, autocommit: connection, spec, tmp_path)
    principal = data["units"][0]["principal"]
    assert result.units[0].principal == "created"
    sid = "0x" + UUID(principal["clientId"]).bytes_le.hex().upper()
    assert any(
        statement == f"CREATE USER [workflow.identity] WITH SID = {sid}, TYPE = E"
        for statement, _ in connection.statements
    )
    assert any(
        statement == "ALTER ROLE [workflow-host] ADD MEMBER [workflow.identity]"
        for statement, _ in connection.statements
    )
    assert any(
        statement.startswith("INSERT INTO log.unit_principal")
        and parameters == (f"{principal['clientId']}@{principal['tenantId']}", "workflow-host")
        for statement, parameters in connection.statements
    )
    second = provisioning.provision(lambda database, autocommit: connection, spec, tmp_path)
    assert second.units[0].principal == "present"
    assert second.units[0].role == "present"
    assert any(
        statement.startswith("SELECT CASE WHEN type = 'E'")
        and parameters[0] == principal["clientId"]
        for statement, parameters in connection.statements
    )
    assert sum(statement.startswith("CREATE USER") for statement, _ in connection.statements) == 1
    conflict = RecordingConnection("partner-exchange")
    with pytest.raises(ContentFreeError, match="refused:principal-mapped"):
        provisioning.provision(lambda database, autocommit: conflict, spec, tmp_path)
    assert not any(
        sql.startswith(("CREATE USER", "ALTER ROLE", "INSERT")) for sql, _ in conflict.statements
    )


def test_cloud_user_is_created_from_the_client_id_without_directory_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _cloud()
    data["units"][0]["principal"]["clientId"] = "00112233-4455-6677-8899-aabbccddeeff"
    spec = load_provisioning_spec(_write(tmp_path / "spec.json", data))
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    monkeypatch.setattr(provisioning, "apply_migrations", lambda connection, directory: [])
    connection = RecordingConnection()
    provisioning.provision(lambda database, autocommit: connection, spec, tmp_path)
    created = [sql for sql, _ in connection.statements if sql.startswith("CREATE USER")]
    # The SID is the client ID in the byte order of uniqueidentifier: the first three groups
    # are little endian, as CONVERT(varbinary(16), CONVERT(uniqueidentifier, ...)) returns them.
    assert created == [
        "CREATE USER [workflow.identity] WITH SID = 0x33221100554477668899AABBCCDDEEFF, TYPE = E"
    ]
    assert not any("EXTERNAL PROVIDER" in sql for sql, _ in connection.statements)


def test_mismatched_user_refused_before_password_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _local()
    data["createDatabase"] = False
    data["units"][0]["principal"]["passwordFile"] = str(tmp_path / "secret")
    spec = load_provisioning_spec(_write(tmp_path / "spec.json", data))
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    monkeypatch.setattr(provisioning, "apply_migrations", lambda connection, directory: [])

    class Mismatch(RecordingConnection):
        def execute(self, query: str, *parameters: object) -> None:
            super().execute(query, *parameters)
            if query.startswith("SELECT CASE WHEN type = 'S'"):
                self.rows = [(0,)]

    connection = Mismatch()
    with pytest.raises(ContentFreeError, match="refused:principal-mismatch"):
        provisioning.provision(lambda database, autocommit: connection, spec, tmp_path)
    assert not any("PASSWORD" in sql for sql, _ in connection.statements)


def test_cli_content_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _cloud()
    path = _write(tmp_path / "spec.json", data)
    connection = RecordingConnection()
    monkeypatch.setenv("PROVISIONING_ADMIN_CONNECTION_STRING", "sensitive-value")
    monkeypatch.setitem(
        sys.modules, "mssql_python", SimpleNamespace(connect=lambda *args, **kwargs: connection)
    )

    def fake_provision(factory: Callable, spec: provisioning.ProvisioningSpec, directory: Path):
        assert factory(spec.database, False) is connection
        return provisioning.ProvisioningResult(
            "present",
            0,
            1,
            (provisioning.UnitResult("workflow-host", "created", "created", "created", "created"),),
        )

    monkeypatch.setattr(provisioning, "provision", fake_provision)
    assert provisioning.main(["--spec", str(path)]) == 0
    output = capsys.readouterr()
    assert "unit workflow-host" in output.out
    assert "sensitive-value" not in output.out + output.err
    for key in ("objectId", "clientId", "tenantId"):
        assert data["units"][0]["principal"][key] not in output.out + output.err

    def fail_provision(factory: Callable, spec: provisioning.ProvisioningSpec, directory: Path):
        raise RuntimeError("sensitive-value " + data["units"][0]["principal"]["objectId"])

    monkeypatch.setattr(provisioning, "provision", fail_provision)
    assert provisioning.main(["--spec", str(path)]) == 1
    output = capsys.readouterr()
    assert output.err == "failed:provisioning step=provisioning error=RuntimeError\n"
    assert "sensitive-value" not in output.out + output.err
    assert data["units"][0]["principal"]["objectId"] not in output.out + output.err


def test_cli_retries_first_connection_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _write(tmp_path / "spec.json", _cloud())
    monkeypatch.setenv("PROVISIONING_ADMIN_CONNECTION_STRING", "sensitive-value")
    monkeypatch.setattr(provisioning.time, "sleep", lambda delay: None)
    connection = RecordingConnection()
    attempts = 0

    def connect(*args: object, **kwargs: object) -> RecordingConnection:
        nonlocal attempts
        attempts += 1
        if attempts != 2:
            raise RuntimeError("sensitive-value")
        return connection

    monkeypatch.setitem(sys.modules, "mssql_python", SimpleNamespace(connect=connect))

    def fake_provision(factory: Callable, spec: provisioning.ProvisioningSpec, directory: Path):
        assert factory(spec.database, False) is connection
        factory(spec.database, False)

    monkeypatch.setattr(provisioning, "provision", fake_provision)
    assert provisioning.main(["--spec", str(path)]) == 1
    assert attempts == 3
    assert capsys.readouterr().err == "failed:provisioning step=provisioning error=RuntimeError\n"


@pytest.mark.parametrize(
    ("statement", "step"),
    [
        ("SELECT DB_NAME()", "database"),
        ("SELECT unit FROM", "unit:workflow-host:mapping"),
        ("SELECT CASE WHEN type = 'E'", "unit:workflow-host:user"),
        ("CREATE USER", "unit:workflow-host:user"),
        ("ALTER ROLE", "unit:workflow-host:role"),
        ("INSERT INTO log.unit_principal", "unit:workflow-host:mapping"),
    ],
)
def test_cli_reports_failed_statement_without_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    statement: str,
    step: str,
) -> None:
    data = _cloud()
    path = _write(tmp_path / "spec.json", data)
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    secret = str(uuid4())
    identifier = data["units"][0]["principal"]["objectId"]

    class ProgrammingError(Exception):
        native_error = 15023

    class FailingConnection(RecordingConnection):
        def execute(self, query: str, *parameters: object) -> None:
            if query.startswith(statement):
                raise ProgrammingError(f"{secret} {identifier} {query}")
            super().execute(query, *parameters)

    connection = FailingConnection()
    monkeypatch.setenv("PROVISIONING_ADMIN_CONNECTION_STRING", secret)
    monkeypatch.setitem(
        sys.modules, "mssql_python", SimpleNamespace(connect=lambda *args, **kwargs: connection)
    )
    monkeypatch.setattr(provisioning, "apply_migrations", lambda connection, directory: [])
    assert provisioning.main(["--spec", str(path), "--migrations", str(tmp_path)]) == 1
    output = capsys.readouterr()
    assert output.err == f"failed:provisioning step={step} error=ProgrammingError sql=15023\n"
    assert secret not in output.out + output.err
    assert identifier not in output.out + output.err
    assert statement not in output.out + output.err


def test_cli_reports_spec_and_mapping_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "spec.json"
    path.write_text("invalid", encoding="utf-8")
    assert provisioning.main(["--spec", str(path)]) == 1
    assert capsys.readouterr().err == "refused:provisioning-spec step=spec error=ValueError\n"

    path = _write(path, _cloud())
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    connection = RecordingConnection("partner-exchange")
    monkeypatch.setenv("PROVISIONING_ADMIN_CONNECTION_STRING", "sensitive-value")
    monkeypatch.setitem(
        sys.modules, "mssql_python", SimpleNamespace(connect=lambda *args, **kwargs: connection)
    )
    monkeypatch.setattr(provisioning, "apply_migrations", lambda connection, directory: [])
    assert provisioning.main(["--spec", str(path), "--migrations", str(tmp_path)]) == 1
    assert capsys.readouterr().err == (
        "refused:principal-mapped step=unit:workflow-host:mapping error=ContentFreeError\n"
    )


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("connection", "failed:provisioning step=connection error=RuntimeError"),
        ("migrations", "failed:provisioning step=migrations error=RuntimeError"),
        ("principal", "failed:provisioning step=unit:decision-service:principal error=OSError"),
        ("mismatch", "refused:principal-mismatch step=unit:decision-service:user"),
        ("role", "refused:principal-role step=unit:decision-service:role"),
    ],
)
def test_cli_failure_stages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
    expected: str,
) -> None:
    data = _local()
    data["createDatabase"] = False
    data["units"][0]["principal"]["passwordFile"] = str(tmp_path / "missing")
    path = _write(tmp_path / "spec.json", data)
    (tmp_path / "0001_test.sql").write_text("SELECT 1", encoding="utf-8")
    secret = str(uuid4())

    class Connection(RecordingConnection):
        def execute(self, query: str, *parameters: object) -> None:
            super().execute(query, *parameters)
            if query.startswith("SELECT CASE WHEN type = 'S'"):
                self.rows = (
                    [(0 if failure == "mismatch" else 1,)]
                    if failure
                    in (
                        "mismatch",
                        "role",
                    )
                    else []
                )
            if query.startswith("SELECT r.name FROM") and failure == "role":
                self.rows = [("other-role",)]

    connection = Connection()

    def connect(*args: object, **kwargs: object) -> Connection:
        if failure == "connection":
            raise RuntimeError(secret)
        return connection

    def migrations(*args: object) -> list[str]:
        if failure == "migrations":
            raise RuntimeError(secret)
        return []

    monkeypatch.setenv("PROVISIONING_ADMIN_CONNECTION_STRING", secret)
    monkeypatch.setitem(sys.modules, "mssql_python", SimpleNamespace(connect=connect))
    monkeypatch.setattr(provisioning, "apply_migrations", migrations)
    if failure == "connection":
        times = iter((0.0, 301.0))
        monkeypatch.setattr(provisioning.time, "monotonic", lambda: next(times))
    assert provisioning.main(["--spec", str(path), "--migrations", str(tmp_path)]) == 1
    output = capsys.readouterr()
    if failure == "principal":
        expected = expected.replace("error=OSError", "error=FileNotFoundError")
    assert output.err.startswith(expected)
    assert secret not in output.out + output.err


def test_diagnostics_ignore_unstructured_error_numbers() -> None:
    failure = provisioning.ProvisioningFailure("connection", RuntimeError("secret (15023)"))
    assert failure.diagnostic() == "failed:provisioning step=connection error=RuntimeError"


def test_service_image_includes_migrations() -> None:
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "src/services/Dockerfile").read_text(encoding="utf-8")
    dockerignore = (root / ".dockerignore").read_text(encoding="utf-8")
    assert "COPY db /app/db" in dockerfile
    assert all(line in dockerignore.splitlines() for line in ("!db/", "!db/*/", "!db/*/*.sql"))


def test_commit_boundary_checks_each_unit_and_rolls_back(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class RefusedError(Exception):
        native_error = 229

    class Connection(RecordingConnection):
        def execute(self, query: str, *parameters: object) -> None:
            super().execute(query, *parameters)
            if query.startswith(("UPDATE", "DELETE")):
                raise RefusedError("private statement and values")

        def rollback(self) -> None:
            self.statements.append(("ROLLBACK", ()))

    units = (
        provisioning.Unit("decision-service", True, provisioning.Principal("sql-login", "one")),
        provisioning.Unit("connector-host", False, provisioning.Principal("sql-login", "two")),
    )
    statements = (
        "UPDATE sample.record SET version = 1 WHERE 1 = 0",
        "DELETE FROM sample.change WHERE 1 = 0",
    )
    connection = Connection()
    provisioning._verify_commit_boundary(connection, units, statements)
    queries = [query for query, _ in connection.statements]
    assert queries == [
        query
        for name in ("one", "two")
        for statement in statements
        for query in (
            f"EXECUTE AS USER = N'{name}'",
            "BEGIN TRANSACTION",
            statement,
            "ROLLBACK",
            "REVERT",
        )
    ]
    output = capsys.readouterr().out
    assert output.count("refused=2 allowed=0 error=0") == 2
    assert all(statement not in output for statement in statements)


@pytest.mark.parametrize("outcome", ["allowed", "error", "fallback"])
def test_commit_boundary_failures_and_revert(
    outcome: str, capsys: pytest.CaptureFixture[str]
) -> None:
    class DriverError(Exception):
        sqlstate = "42000"

    class Connection(RecordingConnection):
        def execute(self, query: str, *parameters: object) -> None:
            super().execute(query, *parameters)
            if query.startswith("DELETE") and outcome != "allowed":
                raise DriverError(
                    "The DELETE permission was denied" if outcome == "fallback" else "secret"
                )

        def rollback(self) -> None:
            self.statements.append(("ROLLBACK", ()))

    connection = Connection()
    unit = provisioning.Unit("decision-service", True, provisioning.Principal("sql-login", "one"))
    statements = ("DELETE FROM sample.change WHERE 1 = 0",)
    if outcome == "fallback":
        provisioning._verify_commit_boundary(connection, (unit,), statements)
    else:
        with pytest.raises(ContentFreeError) as failure:
            provisioning._verify_commit_boundary(connection, (unit,), statements)
        assert failure.value.code == "commit-boundary"
    assert [query for query, _ in connection.statements][-2:] == ["ROLLBACK", "REVERT"]
    output = capsys.readouterr().out
    assert statements[0] not in output and "secret" not in output
    assert f"{'refused' if outcome == 'fallback' else outcome}=1" in output


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM sample.record WHERE 1 = 0",
        "DELETE FROM sample.record",
        "DELETE FROM other.record WHERE 1 = 0",
        "DELETE FROM sample.record WHERE 1 = 0 OR 1 = 1",
        "DELETE FROM sample.record WHERE 1 = 0; DELETE FROM sample.record",
    ],
)
def test_invalid_commit_catalogue_fails_before_connecting(tmp_path: Path, statement: str) -> None:
    catalogue = tmp_path / "catalogue.yaml"
    catalogue.write_text(
        json.dumps(
            {
                "version": 1,
                "schemas": ["sample"],
                "interfaces": [{"name": "probe", "statement": statement}],
            }
        ),
        encoding="utf-8",
    )
    spec = provisioning.ProvisioningSpec("local", "example_db", False, (), catalogue)
    called = False

    def connect(database: str, autocommit: bool) -> RecordingConnection:
        nonlocal called
        called = True
        return RecordingConnection()

    with pytest.raises(ContentFreeError) as failure:
        provisioning.provision(connect, spec, tmp_path)
    assert failure.value.code == "commit-boundary"
    assert not called


def test_load_catalogue_path_rejects_escape(tmp_path: Path) -> None:
    data = _cloud()
    data["commitInterfaces"] = "connectors/../../outside.yaml"
    with pytest.raises(ValueError, match="^refused:provisioning-spec$"):
        load_provisioning_spec(_write(tmp_path / "spec.json", data), tmp_path)


def test_sample_catalogue_matches_provisioning_configmap_and_schema() -> None:
    root = Path(__file__).resolve().parents[3]
    catalogue = (root / "config/connectors/sample-commit-interfaces.yaml").read_text()
    manifest = next(
        yaml.safe_load_all(
            (root / "deploy/overlays/cloud/local-data/provisioning.yaml").read_text()
        )
    )
    assert manifest["data"]["sample-commit-interfaces.yaml"] == catalogue
    schema = json.loads((root / "contracts/commit-interfaces.schema.json").read_text())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(yaml.safe_load(catalogue))
    assert (
        len(
            provisioning._load_commit_interfaces(
                root / "config/connectors/sample-commit-interfaces.yaml"
            )
        )
        == 27
    )
