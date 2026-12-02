"""Tests for deployment database provisioning (sections 9.3 and 15.4)."""

import json
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from critical_path.core import provisioning
from critical_path.core.errors import ContentFreeError
from critical_path.core.provisioning import load_provisioning_spec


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
    assert any(
        statement
        == (
            "CREATE USER [workflow.identity] FROM EXTERNAL PROVIDER "
            f"WITH OBJECT_ID = '{principal['objectId']}'"
        )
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
    assert output.err == "failed:provisioning\n"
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
    assert capsys.readouterr().err == "failed:provisioning\n"


def test_service_image_includes_migrations() -> None:
    root = Path(__file__).resolve().parents[3]
    dockerfile = (root / "src/services/Dockerfile").read_text(encoding="utf-8")
    dockerignore = (root / ".dockerignore").read_text(encoding="utf-8")
    assert "COPY db /app/db" in dockerfile
    assert all(line in dockerignore.splitlines() for line in ("!db/", "!db/*/", "!db/*/*.sql"))
