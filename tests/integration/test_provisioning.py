"""Verify isolated database provisioning on the Tier 0 server (sections 9.3 and 15.4)."""

import json
import secrets
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import new_id
from critical_path.core.provisioning import (
    Principal,
    ProvisioningSpec,
    Unit,
    load_provisioning_spec,
    main,
    provision,
)
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from tests.integration.conftest import connect_sql

pytestmark = pytest.mark.integration
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "local"
ROOT = Path(__file__).resolve().parents[2]


def test_local_provisioning(
    inner_loop_settings: dict[str, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database = f"cp_prov_{uuid4().hex}"
    units = ("decision-service", "workflow-host", "connector-host")
    logins = {unit: f"cp_prov_{uuid4().hex}" for unit in units}
    passwords = {unit: secrets.token_urlsafe(32) + "';]" for unit in units}
    paths = {unit: tmp_path / unit for unit in units}
    for unit in units:
        paths[unit].write_text(passwords[unit], encoding="utf-8")
    spec = ProvisioningSpec(
        "local",
        database,
        True,
        tuple(
            Unit(
                unit,
                unit != "connector-host",
                Principal("sql-login", logins[unit], paths[unit]),
            )
            for unit in units
        ),
    )

    def factory(name: str, autocommit: bool):
        return connect_sql(inner_loop_settings, name, autocommit=autocommit)

    try:
        first = provision(factory, spec, MIGRATIONS)
        assert first.database == "created"
        assert first.migrations_applied == len(list(MIGRATIONS.glob("*.sql")))
        assert all(
            result.principal == result.user == result.role == "created" for result in first.units
        )
        admin = factory(database, True)
        try:
            cursor = admin.cursor()
            cursor.execute(
                "SELECT snapshot_isolation_state FROM sys.databases WHERE name = ?", database
            )
            assert cursor.fetchone()[0] == 1
            cursor.execute("SELECT COUNT(*) FROM dbo.schema_migration")
            assert cursor.fetchone()[0] == first.migrations_applied
            cursor.execute("SELECT login_name, unit FROM log.unit_principal")
            assert {tuple(row) for row in cursor.fetchall()} == {
                (logins["decision-service"], "decision-service"),
                (logins["workflow-host"], "workflow-host"),
            }
        finally:
            admin.close()
        for unit in units:
            connection = connect_sql(
                inner_loop_settings, database, False, logins[unit], passwords[unit]
            )
            try:
                cursor = connection.cursor()
                cursor.execute(
                    "SELECT r.name FROM sys.database_role_members m "
                    "JOIN sys.database_principals r ON r.principal_id=m.role_principal_id "
                    "JOIN sys.database_principals p ON p.principal_id=m.member_principal_id "
                    "WHERE p.name = ?",
                    logins[unit],
                )
                assert [row[0] for row in cursor.fetchall()] == [unit]
                if unit == "workflow-host":
                    record = AuditRecord(
                        chain_id="unit:workflow-host",
                        event_type="signal.received",
                        zone="local",
                        correlation_id=new_id("cor"),
                        actor={"type": "workload", "ref": "workflow-host"},
                        versions={},
                        evidence=(),
                        outcome="accepted",
                    )
                    AuditWriter(ManualClock(datetime(2026, 11, 30, tzinfo=UTC))).append(
                        cursor, record
                    )
                    connection.commit()
            finally:
                connection.close()
        second = provision(factory, spec, MIGRATIONS)
        assert second.database == "present"
        assert second.migrations_applied == 0
        assert all(
            result.principal == result.user == result.role == "present" for result in second.units
        )
        assert [result.mapping for result in second.units] == ["present", "present", "not required"]

        server_name = inner_loop_settings["server"].replace("localhost,1433", "127.0.0.1,1433")
        credential = inner_loop_settings["password"].replace("}", "}}")
        monkeypatch.setenv(
            "PROVISIONING_ADMIN_CONNECTION_STRING",
            f"Server={{{server_name}}};Database=master;UID=sa;"
            + "PWD"
            + f"={{{credential}}};Encrypt=yes;TrustServerCertificate=yes;",
        )
        spec_path = tmp_path / "spec.json"
        spec_path.write_text(
            json.dumps(
                {
                    "zone": "local",
                    "database": database,
                    "createDatabase": True,
                    "units": [
                        {
                            "unit": unit,
                            "writesAudit": unit != "connector-host",
                            "principal": {
                                "type": "sql-login",
                                "login": logins[unit],
                                "passwordFile": str(paths[unit]),
                            },
                        }
                        for unit in units
                    ],
                }
            ),
            encoding="utf-8",
        )
        assert main(["--spec", str(spec_path), "--migrations", str(MIGRATIONS)]) == 0
        output = capsys.readouterr()
        assert "database: present" in output.out
        assert "migrations: 0 applied" in output.out
        assert all(value not in output.out + output.err for value in passwords.values())

        passwords["decision-service"] = secrets.token_urlsafe(32) + "';]"
        paths["decision-service"].write_text(passwords["decision-service"], encoding="utf-8")
        rotated = provision(factory, spec, MIGRATIONS)
        assert rotated.units[0].principal == "updated"
        connection = connect_sql(
            inner_loop_settings,
            database,
            False,
            logins["decision-service"],
            passwords["decision-service"],
        )
        connection.close()

        conflict = replace(spec, units=(replace(spec.units[0], unit="workflow-host"),))
        paths["decision-service"].write_text(secrets.token_urlsafe(32), encoding="utf-8")
        with pytest.raises(ContentFreeError, match="refused:principal-mapped"):
            provision(factory, conflict, MIGRATIONS)
        connection = connect_sql(
            inner_loop_settings,
            database,
            False,
            logins["decision-service"],
            passwords["decision-service"],
        )
        connection.close()
        paths["decision-service"].write_text(passwords["decision-service"], encoding="utf-8")
        assert provision(factory, spec, MIGRATIONS).units[0].principal == "present"

        admin = factory(database, True)
        try:
            admin.cursor().execute(
                f"ALTER ROLE [sample-committer] ADD MEMBER [{logins['connector-host']}]"
            )
            paths["connector-host"].write_text(secrets.token_urlsafe(32), encoding="utf-8")
            with pytest.raises(ContentFreeError, match="refused:principal-role"):
                provision(factory, spec, MIGRATIONS)
            connection = connect_sql(
                inner_loop_settings,
                database,
                False,
                logins["connector-host"],
                passwords["connector-host"],
            )
            connection.close()
        finally:
            admin.close()
    finally:
        server = factory("master", True)
        try:
            server.cursor().execute(
                f"IF DB_ID(N'{database}') IS NOT NULL "
                f"BEGIN ALTER DATABASE [{database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
                f"DROP DATABASE [{database}]; END"
            )
            for login in logins.values():
                server.cursor().execute(f"IF SUSER_ID(N'{login}') IS NOT NULL DROP LOGIN [{login}]")
        finally:
            server.close()


def test_local_commit_boundary(
    inner_loop_settings: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = yaml.safe_load(
        (ROOT / "deploy/overlays/cloud/local-data/provisioning.yaml").read_text().split("---")[0]
    )
    data = json.loads(manifest["data"]["local.json"])
    assert (
        manifest["data"]["sample-commit-interfaces.yaml"]
        == (ROOT / "config/connectors/sample-commit-interfaces.yaml").read_text()
    )
    database = f"cp_boundary_{uuid4().hex}"
    logins = {entry["unit"]: f"cp_boundary_{uuid4().hex}" for entry in data["units"]}
    for entry in data["units"]:
        unit = entry["unit"]
        password = tmp_path / unit
        password.write_text(secrets.token_urlsafe(32), encoding="utf-8")
        entry["principal"]["login"] = logins[unit]
        entry["principal"]["passwordFile"] = str(password)
    data["database"] = database
    spec_path = tmp_path / "local.json"
    spec_path.write_text(json.dumps(data), encoding="utf-8")
    spec = load_provisioning_spec(spec_path, ROOT / "config")

    def factory(name: str, autocommit: bool):
        return connect_sql(inner_loop_settings, name, autocommit=autocommit)

    try:
        provision(factory, spec, MIGRATIONS)
        output = capsys.readouterr().out
        assert all(f"unit {unit.unit}: commit-boundary refused=27" in output for unit in spec.units)
        admin = factory(database, True)
        try:
            cursor = admin.cursor()
            cursor.execute("SELECT COUNT(*) FROM sample.change")
            before = cursor.fetchone()[0]
            cursor.execute("CREATE USER [boundary-committer] WITHOUT LOGIN")
            cursor.execute("ALTER ROLE [sample-committer] ADD MEMBER [boundary-committer]")
            cursor.execute("EXECUTE AS USER = 'boundary-committer'")
            try:
                cursor.execute(
                    "INSERT INTO sample.change (commit_ref, object_id, source_id, "
                    "organisational_unit, data_class, restrictions, committed_at, author, "
                    "changed_fields, version_before, version_after) "
                    "SELECT '', '', '', '', 1, '[]', '2026-01-01', '', '{}', 0, 1 WHERE 1 = 0"
                )
            finally:
                cursor.execute("REVERT")
            cursor.execute("GRANT INSERT ON OBJECT::sample.change TO [decision-service]")
            try:
                with pytest.raises(ContentFreeError) as failure:
                    provision(factory, spec, MIGRATIONS)
                assert failure.value.code == "commit-boundary"
                output = capsys.readouterr().out
                assert (
                    "unit decision-service: commit-boundary refused=26 allowed=1 error=0" in output
                )
                cursor.execute("SELECT COUNT(*) FROM sample.change")
                assert cursor.fetchone()[0] == before
            finally:
                cursor.execute("REVOKE INSERT ON OBJECT::sample.change FROM [decision-service]")
        finally:
            admin.close()
    finally:
        server = factory("master", True)
        try:
            server.cursor().execute(
                f"IF DB_ID(N'{database}') IS NOT NULL "
                f"BEGIN ALTER DATABASE [{database}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
                f"DROP DATABASE [{database}]; END"
            )
            for login in logins.values():
                server.cursor().execute(f"IF SUSER_ID(N'{login}') IS NOT NULL DROP LOGIN [{login}]")
        finally:
            server.close()
