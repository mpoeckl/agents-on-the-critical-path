"""Exercise the connector host and SQL permissions in Tier 0 (sections 9.3 and 11.6)."""

import asyncio
import json
import secrets
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import jwt
import mssql_python
import pytest
from connector_host.app import create  # type: ignore[import-untyped]
from connector_host.sample import SqlReadConnector  # type: ignore[import-untyped]
from critical_path.security.service_tokens import ServiceTokenValidator
from fastapi import FastAPI

pytestmark = pytest.mark.integration
BASE = "/internal/v1/connectors"


class ASGIClient:
    """Run HTTPX's ASGI transport on one event loop for synchronous tests."""

    def __init__(self, app: FastAPI) -> None:
        self.runner = asyncio.Runner()
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://connector.test"
        )

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.runner.run(self.client.post(path, **kwargs))

    def close(self) -> None:
        self.runner.run(self.client.aclose())
        self.runner.close()


@pytest.fixture
def host_client(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
) -> Iterator[tuple[ASGIClient, dict[str, str]]]:
    """Review synthetic service accounts through a fake Kubernetes TokenReview."""
    units = ("decision-service", "tool-gateway", "workflow-host")
    key = secrets.token_hex(32)
    tokens = {
        unit: jwt.encode(
            {"exp": datetime.now(UTC) + timedelta(minutes=5), "unit": unit}, key, algorithm="HS256"
        )
        for unit in units
    }
    accounts = {token: f"system:serviceaccount:local:{unit}" for unit, token in tokens.items()}

    def review(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["spec"]["audiences"] == ["connector-host"]
        username = accounts[body["spec"]["token"]]
        return httpx.Response(
            200,
            json={
                "status": {
                    "authenticated": True,
                    "audiences": ["connector-host"],
                    "user": {"username": username},
                }
            },
        )

    reviewer = httpx.Client(transport=httpx.MockTransport(review))
    validator = ServiceTokenValidator(
        token_review_url="https://kubernetes.test/review",  # noqa: S106
        audience="connector-host",
        service_account_units={
            name: unit for unit, name in zip(units, accounts.values(), strict=True)
        },
        client=reviewer,
    )
    client = ASGIClient(
        create(
            connector=SqlReadConnector(connector_host_sql_connections), service_validator=validator
        )
    )
    yield client, tokens
    client.close()
    reviewer.close()


def headers(tokens: dict[str, str], unit: str) -> dict[str, str]:
    return {"Authorization": " ".join(("Bearer", tokens[unit]))}


def test_read_back_reference_window_and_feed_resume(
    host_client: tuple[ASGIClient, dict[str, str]], sample_connector_scenario: dict[str, Any]
) -> None:
    """Read every candidate and resume the feed without duplicates (sections 5.4 and 11.6)."""
    client, tokens = host_client
    case = sample_connector_scenario
    auth = headers(tokens, "decision-service")
    by_ref = client.post(
        f"{BASE}/read-back",
        headers=auth,
        json={"match": {"handoff_id": case["handoff"]}},
    )
    assert by_ref.status_code == 200
    candidates = by_ref.json()
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["commitRef"] == case["expected_ref"]
    assert candidate["author"] == case["author"]
    assert (
        datetime.fromisoformat(candidate["committedAt"].replace("Z", "+00:00"))
        == case["times"][case["expected_ref"]]
    )
    assert {
        (item["object"], item["field"], item["value"]) for item in candidate["changedFields"]
    } == {
        (case["visible"], "plannedEffort", 7),
        (case["other"], "plannedEffort", 9),
    }
    assert {(v["object"], v["version"]) for v in candidate["versionsBefore"]} == {
        (case["visible"], "1"),
        (case["other"], "1"),
    }
    assert {(v["object"], v["version"]) for v in candidate["versionsAfter"]} == {
        (case["visible"], "2"),
        (case["other"], "2"),
    }
    window = client.post(
        f"{BASE}/read-back",
        headers=auth,
        json={
            "match": {
                "objects": [case["visible"]],
                "start": case["start"].isoformat(),
                "end": case["end"].isoformat(),
            }
        },
    )
    assert window.status_code == 200
    assert {item["commitRef"] for item in window.json()} == {
        case["expected_ref"],
        case["intervening_ref"],
    }
    author_window = client.post(
        f"{BASE}/read-back",
        headers=auth,
        json={
            "match": {
                "objects": [case["visible"]],
                "start": case["start"].isoformat(),
                "end": case["end"].isoformat(),
                "user": case["author"],
            }
        },
    )
    assert author_window.status_code == 200
    assert [item["commitRef"] for item in author_window.json()] == [case["expected_ref"]]
    feed = client.post(f"{BASE}/changes", headers=auth, json={"since": {"value": case["since"]}})
    assert feed.status_code == 200
    data = feed.json()
    assert [
        (change["object_id"], change["version_before"], change["version_after"])
        for change in data["changes"]
    ] == [(case["visible"], "1", "2"), (case["other"], "1", "2"), (case["visible"], "2", "3")]
    resume = client.post(f"{BASE}/changes", headers=auth, json={"since": data["position"]})
    assert resume.status_code == 200
    assert resume.json()["changes"] == []
    assert resume.json()["position"] == data["position"]


def test_scoped_reads_and_authorisation(
    host_client: tuple[ASGIClient, dict[str, str]], sample_connector_scenario: dict[str, Any]
) -> None:
    """Enforce caller identity and access scope for internal reads (sections 9.3 and 11.6)."""
    client, tokens = host_client
    case = sample_connector_scenario
    request = {
        "query": {"object_ids": [case["visible"], case["hidden"]]},
        "scope": {"organisational_units": ["sample"], "clearance": 1, "held_restrictions": []},
    }
    response = client.post(f"{BASE}/read", headers=headers(tokens, "tool-gateway"), json=request)
    assert response.status_code == 200
    assert [r["source_id"] for r in response.json()] == [case["visible"]]
    assert client.post(f"{BASE}/read", json=request).status_code == 401
    assert (
        client.post(
            f"{BASE}/read", headers=headers(tokens, "workflow-host"), json=request
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"{BASE}/read-back",
            headers=headers(tokens, "tool-gateway"),
            json={"match": {"handoff_id": case["handoff"]}},
        ).status_code
        == 403
    )


def test_all_workload_logins_cannot_write_sample_tables(
    connector_host_sql_connections: Callable[[], mssql_python.Connection],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    sample_connector_scenario: dict[str, Any],
) -> None:
    """Refuse each SQL write operation to every workload login (sections 9.3 and 11.6)."""
    factories = {**unit_sql_connections, "connector-host": connector_host_sql_connections}
    statements = (
        (
            "INSERT INTO sample.record (object_id, source_id, organisational_unit, data_class, "
            "restrictions, version, planned_effort, handoff_id, author, committed_at, fields) "
            "VALUES (?, 'sample-record', 'sample', 1, '[]', 1, 5, NULL, 'test', "
            "TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), '{\"plannedEffort\":5}')",
            (f"permission-test:{uuid4().hex}",),
        ),
        (
            "INSERT INTO sample.change (commit_ref, object_id, source_id, organisational_unit, "
            "data_class, restrictions, handoff_id, committed_at, author, changed_fields, "
            "version_before, version_after) VALUES (?, ?, 'sample-record', 'sample', 1, '[]', "
            "NULL, TODATETIMEOFFSET(SYSUTCDATETIME(), '+00:00'), 'test', "
            "'{\"plannedEffort\":6}', 1, 2)",
            (f"permission-test:{uuid4().hex}", sample_connector_scenario["visible"]),
        ),
        ("UPDATE sample.record SET object_id = object_id WHERE 1 = 0", ()),
        ("DELETE FROM sample.record WHERE 1 = 0", ()),
        ("UPDATE sample.change SET object_id = object_id WHERE 1 = 0", ()),
        ("DELETE FROM sample.change WHERE 1 = 0", ()),
    )
    admin = sql_connections()
    for operation, parameters in statements:
        admin.cursor().execute(operation, *parameters)
        admin.rollback()
    for factory in factories.values():
        connection = factory()
        for operation, parameters in statements:
            with pytest.raises(mssql_python.Error, match="(?i)permission"):
                connection.cursor().execute(operation, *parameters)
            connection.rollback()


def test_committer_identity_and_least_privilege(
    sample_connector_scenario: dict[str, Any],
    sample_committer_sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Attribute commits to the SQL login and restrict writes (sections 5.4 and 15.5)."""
    case = sample_connector_scenario
    connection = sample_committer_sql_connections()
    cursor = connection.cursor()
    rows = cursor.execute(
        "SELECT commit_ref, author FROM sample.change WHERE commit_ref IN (?, ?) ORDER BY position",
        case["expected_ref"],
        case["intervening_ref"],
    ).fetchall()
    assert [(row[0], row[1]) for row in rows] == [
        (case["expected_ref"], case["author"]),
        (case["expected_ref"], case["author"]),
        (case["intervening_ref"], case["other_author"]),
    ]
    record = cursor.execute(
        "SELECT author FROM sample.record WHERE object_id = ?", case["visible"]
    ).fetchone()
    assert record[0] == case["other_author"]
    statements = (
        "INSERT INTO sample.record (object_id) VALUES ('permission-test')",
        "UPDATE sample.record SET source_id = source_id WHERE 1 = 0",
        "DELETE FROM sample.record WHERE 1 = 0",
        "UPDATE sample.change SET author = author WHERE 1 = 0",
        "DELETE FROM sample.change WHERE 1 = 0",
    )
    for statement in statements:
        with pytest.raises(mssql_python.Error, match="(?i)permission"):
            cursor.execute(statement)
        connection.rollback()
