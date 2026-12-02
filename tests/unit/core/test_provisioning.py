"""Tests for deployment database provisioning (sections 9.3 and 15.4)."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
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
