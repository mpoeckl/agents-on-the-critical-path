"""Connector host read, evidence and service authorisation tests from sections 5.4 and 11.6."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from connector_host.app import create
from connector_host.sample import SqlReadConnector
from critical_path.connectors import FeedPosition, MatchRule, Query, ReferenceCheck
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope
from critical_path.security.service_tokens import ServiceIdentity, ServiceTokenValidator
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

NOW = datetime(2026, 1, 1, tzinfo=UTC)


class Database:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows
        self.sql = ""
        self.parameters: tuple = ()
        self.closed = False

    def cursor(self) -> "Database":
        return self

    def execute(self, sql: str, *parameters: object) -> None:
        self.sql = sql
        self.parameters = parameters

    def fetchall(self) -> list[tuple]:
        return self.rows

    def close(self) -> None:
        self.closed = True


def test_read_filters_class_restrictions_and_unit() -> None:
    db = Database(
        [
            ("one", "sample", 1, '{"plannedEffort":5}', 1, "[]", "team"),
            ("two", "sample", 2, "{}", 2, "[]", "team"),
            ("three", "sample", 3, "{}", 1, '["secret"]', "team"),
            ("four", "sample", 4, "{}", 1, "[]", "other"),
        ]
    )
    connector = SqlReadConnector(lambda: db)
    scope = AccessScope(frozenset({"team"}), DataClass.DC1, frozenset())
    records = connector.read(Query(object_ids=("one", "two", "three", "four")), scope)
    assert [record.source_id for record in records] == ["one"]
    assert records[0].source_system == "sample"
    assert records[0].source_version == "1"
    assert records[0].label.restrictions == frozenset({"team"})
    assert db.parameters == ("one", "two", "three", "four")
    assert db.closed


def test_feed_returns_source_versions_including_stale() -> None:
    db = Database(
        [
            (1, "one", 4, 5, NOW, 2, '["restricted"]', "handoff", "sample-guidance", "unit"),
            (2, "one", 2, 3, NOW, 1, "[]", None, "sample-record", "other"),
        ]
    )
    batch = SqlReadConnector(lambda: db).changes(FeedPosition(value="0"))
    assert [(item.version_before, item.version_after) for item in batch.changes] == [
        ("4", "5"),
        ("2", "3"),
    ]
    assert batch.position.value == "2"
    assert batch.changes[0].label.data_class == DataClass.DC2
    assert batch.changes[0].label.restrictions == frozenset({"restricted"})
    assert batch.changes[0].reference_field == "handoff"
    assert batch.changes[0].source_system == "sample-guidance"
    assert batch.changes[0].organisational_unit == "unit"
    assert "fields" not in batch.changes[0].model_dump()
    assert db.parameters == (0,)
    assert db.closed


@pytest.mark.parametrize("value", ["-1", "abc", "9223372036854775808", "０"])
def test_feed_rejects_bad_positions(value: str) -> None:
    connector = SqlReadConnector(lambda: Database([]))
    with pytest.raises(ContentFreeError):
        connector.changes(FeedPosition(value=value))


def test_read_back_returns_whole_commits_and_preserves_candidates() -> None:
    db = Database(
        [
            ("commit-1", "one", NOW, "alice", '{"quantity":2}', 1, 2, "handoff"),
            ("commit-1", "two", NOW, "alice", '{"quantity":3}', 7, 8, "handoff"),
            ("commit-2", "one", NOW, "alice", '{"quantity":4}', 2, 3, None),
        ]
    )
    connector = SqlReadConnector(lambda: db)
    match = MatchRule.by_window(("one",), NOW - timedelta(seconds=1), NOW, "alice")
    result = connector.read_back(match)
    assert [item.commit_ref for item in result] == ["commit-1", "commit-2"]
    assert [(item.object, item.value) for item in result[0].changed_fields] == [
        ("one", 2),
        ("two", 3),
    ]
    assert [(item.object, item.version) for item in result[0].versions_before] == [
        ("one", "1"),
        ("two", "7"),
    ]
    assert "commit_ref IN (SELECT commit_ref" in db.sql
    assert db.parameters == ("one", NOW - timedelta(seconds=1), NOW, "alice")
    connector.read_back(MatchRule.by_reference("handoff"))
    assert db.parameters == ("handoff",)


def test_validate_returns_only_reference_and_sender_checks() -> None:
    db = Database(
        [
            ("one", 4, "team", '{"reporters":["alice"]}'),
            ("two", 7, "other", '{"reporters":["bob"]}'),
        ]
    )
    checks = SqlReadConnector(lambda: db).validate(["one", "two", "missing"], "alice")
    assert checks == [
        ReferenceCheck(
            objectId="one",
            exists=True,
            version="4",
            organisationalUnit="team",
            senderPermitted=True,
        ),
        ReferenceCheck(
            objectId="two",
            exists=True,
            version="7",
            organisationalUnit="other",
            senderPermitted=False,
        ),
        ReferenceCheck(
            objectId="missing",
            exists=False,
            version=None,
            organisationalUnit=None,
            senderPermitted=False,
        ),
    ]
    assert "fields" in db.sql
    assert db.parameters == ("one", "two", "missing")
    assert db.closed


class Validator:
    def validate(self, token: str) -> ServiceIdentity:
        if token not in {"decision-service", "tool-gateway", "workflow-host"}:
            raise ContentFreeError("authentication-failed")
        return ServiceIdentity(token, "local", token)


def test_internal_routes_authentication_and_matrix() -> None:
    connector = SqlReadConnector(lambda: Database([]))
    client = TestClient(
        create(connector=connector, service_validator=cast(ServiceTokenValidator, Validator()))
    )
    read = {
        "query": {"object_ids": ["one"]},
        "scope": {"organisational_units": ["team"], "clearance": 1, "held_restrictions": []},
    }
    changes = {"since": {"value": "0"}}
    read_back = {"match": {"handoff_id": "handoff"}}
    validate = {"objectIds": ["one"], "sender": "alice"}
    paths = [
        ("read", read, {"decision-service", "tool-gateway"}),
        ("changes", changes, {"decision-service", "tool-gateway", "workflow-host"}),
        ("read-back", read_back, {"decision-service"}),
        ("validate", validate, {"tool-gateway"}),
    ]
    for path, body, allowed_units in paths:
        url = f"/internal/v1/connectors/{path}"
        assert client.post(url, json=body).status_code == 401
        for unit in ("workflow-host", "decision-service", "tool-gateway"):
            expected = 200 if unit in allowed_units else 403
            response = client.post(
                url, json=body, headers={"Authorization": " ".join(("Bearer", unit))}
            )
            assert response.status_code == expected
            if path == "validate" and unit == "tool-gateway":
                assert response.json()[0]["exists"] is False


def test_change_route_returns_label_and_reference_without_values() -> None:
    db = Database([(1, "one", 1, 2, NOW, 2, '["restricted"]', "handoff", "sample", "unit")])
    client = TestClient(
        create(
            connector=SqlReadConnector(lambda: db),
            service_validator=cast(ServiceTokenValidator, Validator()),
        )
    )
    response = client.post(
        "/internal/v1/connectors/changes",
        headers={"Authorization": " ".join(("Bearer", "workflow-host"))},
        json={"since": {"value": "0"}},
    )
    assert response.status_code == 200
    change = response.json()["changes"][0]
    assert change["label"] == {"data_class": 2, "restrictions": ["restricted"]}
    assert change["reference_field"] == "handoff"
    assert change["source_system"] == "sample"
    assert change["organisational_unit"] == "unit"
    assert "fields" not in change


def test_read_back_without_reference_matches_contract() -> None:
    db = Database([("commit-1", "one", NOW, "alice", '{"quantity":null}', 1, 2, None)])
    client = TestClient(
        create(
            connector=SqlReadConnector(lambda: db),
            service_validator=cast(ServiceTokenValidator, Validator()),
        )
    )
    response = client.post(
        "/internal/v1/connectors/read-back",
        headers={"Authorization": " ".join(("Bearer", "decision-service"))},
        json={"match": {"objects": ["one"], "start": NOW.isoformat(), "end": NOW.isoformat()}},
    )
    assert response.status_code == 200
    result = response.json()[0]
    assert "referenceField" not in result
    assert result["changedFields"][0]["value"] is None
    common = json.loads(Path("contracts/common.schema.json").read_text())
    schema = json.loads(Path("contracts/decision/committed-change.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    Draft202012Validator(schema, registry=registry).validate(result)


def test_default_startup_without_infrastructure(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_CONNECTION_STRING", "CONNECTOR_AUDIENCE", "CONNECTOR_SERVICE_ACCOUNTS"):
        monkeypatch.delenv(name, raising=False)
    client = TestClient(create())
    assert client.get("/healthz").status_code == 200
    assert client.get("/readyz").status_code == 200
    assert (
        client.post("/internal/v1/connectors/changes", json={"since": {"value": "0"}}).status_code
        == 401
    )
