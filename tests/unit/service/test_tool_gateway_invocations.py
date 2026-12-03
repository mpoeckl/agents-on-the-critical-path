from dataclasses import replace
from threading import BoundedSemaphore, Event

import pytest
from critical_path.connectors import ConnectorClient
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.security.labels import DC2
from critical_path.security.run_tokens import LocalRunTokenKeys, RunTokenClaims, issue
from critical_path.security.scope import AccessScope
from critical_path.security.service_tokens import PermissionMatrix, ServiceIdentity
from critical_path.service import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from tool_gateway import invocations
from tool_gateway.app import create
from tool_gateway.sample_tools import REGISTRY
from tool_gateway.tools import ToolResult


class Validator:
    def validate(self, token):
        return ServiceIdentity(token, "test", token)


class Connection:
    def __init__(self, row):
        self.row = row
        self.labels = []
        self.pending_labels = []
        self.commits = 0
        self.rollbacks = 0
        self.outcome = False
        self.submitted = False
        self.query = ""

    def cursor(self):
        return self

    def execute(self, query, *args):
        self.query = query
        if query.startswith("INSERT INTO ops.run_input_label"):
            if self.submitted:
                raise RuntimeError("[SQL Server]Run already submitted. (51000)")
            self.pending_labels.append(args)
        return self

    def fetchone(self):
        if self.query.startswith("SELECT run_id FROM ops.run_outcome"):
            return ("run",) if self.outcome else None
        return self.row

    def commit(self):
        self.labels.extend(self.pending_labels)
        self.pending_labels.clear()
        self.commits += 1

    def rollback(self):
        self.pending_labels.clear()
        self.rollbacks += 1

    def close(self):
        pass


@pytest.fixture
def gateway(monkeypatch):
    keys = LocalRunTokenKeys.generate("test", "one")
    claims = RunTokenClaims(
        new_id(IdPrefix.RUN),
        new_id(IdPrefix.CASE),
        "hello-decision@1",
        "hello-request@1",
        None,
        AccessScope(frozenset({"unit"}), DC2, frozenset()),
    )
    run = (
        claims.case_id,
        claims.decision_type,
        claims.workflow,
        None,
        '{"unit":["unit"],"clearance":"DC2","restrictions":[]}',
        None,
        "unit",
        new_id(IdPrefix.CORRELATION),
        0,
        "{}",
        None,
        0,
    )
    connection = Connection(run)
    audits = []
    monkeypatch.setattr(invocations, "_audit", lambda cursor, *args: audits.append(args))
    evidence = []
    monkeypatch.setattr(
        invocations.evidence,
        "put",
        lambda cursor, **kwargs: evidence.append(kwargs) or "sha256:" + "1" * 64,
    )
    app = create_app(
        "test",
        routers=[],
        internal_routers=[invocations.router],
        readiness_checks=[],
        service_validator=Validator(),
        permissions=PermissionMatrix({"workflow-host": ["tools.invoke"]}),
    )
    configured = create(service_validator=Validator(), run_keys=keys)
    app.state.configuration_valid = True
    app.state.run_keys = keys
    app.state.workflows = configured.state.workflows
    app.state.decision_types = configured.state.decision_types
    app.state.tools = REGISTRY.copy()
    app.state.connection_factory = lambda: connection
    app.state.connector_client = object()
    return TestClient(app), keys, claims, connection, audits, evidence


def headers(keys, claims):
    return {"Authorization": "Bearer " + "workflow-host", "Run-Token": issue(claims, keys)}


def result(records):
    return ToolResult(
        records,
        [{key: value for key, value in item.items() if key != "fields"} for item in records],
    )


def test_invocation_records_each_label_and_evidence(gateway):
    client, keys, claims, connection, audits, items = gateway
    records = [
        {
            "source": "sample-record",
            "sourceId": "id",
            "sourceVersion": "1",
            "retrievedAt": "2026-01-01T00:00:00Z",
            "dataClass": "DC2",
            "restrictions": ["unit"],
            "fields": {},
        }
    ]
    original = client.app.state.tools["get_reference_record"]
    client.app.state.tools["get_reference_record"] = replace(
        original, implementation=lambda arguments, scope, connector: result(records)
    )
    response = client.post(
        "/internal/v1/tools/get_reference_record",
        json={"arguments": {"objectIds": ["id"]}},
        headers=headers(keys, claims),
    )
    assert response.status_code == 200
    assert response.json()["records"] == records
    assert response.json()["resultHash"] == "sha256:" + "1" * 64
    assert connection.labels == [(claims.run_id, "DC2", '["unit"]')]
    assert connection.commits == 1
    assert audits[0][:2] == ("tool.called", "called")
    assert items[0]["content"]["records"] == records
    assert items[0]["access_attributes"]["restrictions"] == ["unit"]


def test_manifest_invalid_arguments_and_bad_token_are_audited(gateway):
    client, keys, claims, connection, audits, _ = gateway
    path = "/internal/v1/tools/"
    auth = headers(keys, claims)
    assert client.post(path + "other", json={"arguments": {}}, headers=auth).status_code == 403
    assert audits[-1][:2] == ("tool.refused", "refused:manifest")
    assert (
        client.post(
            path + "get_reference_record",
            json={"arguments": {"objectIds": ["id"], "scope": "other"}},
            headers=auth,
        ).status_code
        == 400
    )
    assert audits[-1][:2] == ("tool.refused", "refused:invalid-arguments")
    auth["Run-Token"] = "bad"
    assert (
        client.post(path + "get_reference_record", json={"arguments": {}}, headers=auth).status_code
        == 401
    )
    assert audits[-1][:2] == ("tool.refused", "authentication-failed")
    assert audits[-1][2] is None
    assert not connection.labels


@pytest.mark.parametrize(
    "object_ids",
    [[], ["id"] * 11, ["id", "id"], [""]],
)
def test_argument_schema_validation_keywords_are_enforced(gateway, object_ids):
    client, keys, claims, _, audits, _ = gateway

    response = client.post(
        "/internal/v1/tools/get_reference_record",
        json={"arguments": {"objectIds": object_ids}},
        headers=headers(keys, claims),
    )

    assert response.status_code == 400
    assert audits[-1][:2] == ("tool.refused", "refused:invalid-arguments")


def test_timeout_is_bounded(gateway):
    client, keys, claims, _, audits, _ = gateway
    release = Event()
    original = client.app.state.tools["get_reference_record"]

    def slow(arguments, scope, connector):
        release.wait(5)
        return []

    client.app.state.tools["get_reference_record"] = replace(
        original, implementation=slow, timeout_seconds=0.01
    )
    try:
        response = client.post(
            "/internal/v1/tools/get_reference_record",
            json={"arguments": {"objectIds": ["id"]}},
            headers=headers(keys, claims),
        )
        assert response.status_code == 409
        assert response.json()["type"].endswith("source-unavailable")
        assert audits[-1][:2] == ("tool.called", "source-unavailable")
    finally:
        release.set()


@pytest.mark.parametrize(
    ("submitted", "outcome", "code"),
    [(True, False, "refused:run-submitted"), (False, True, "refused:run-ended")],
)
def test_submission_and_concurrent_outcome_roll_back(gateway, submitted, outcome, code):
    client, keys, claims, connection, audits, items = gateway
    connection.submitted = submitted
    record = {
        "source": "sample-record",
        "sourceId": "id",
        "sourceVersion": "1",
        "retrievedAt": "2026-01-01T00:00:00Z",
        "dataClass": "DC2",
        "restrictions": ["unit"],
        "fields": {},
    }
    original = client.app.state.tools["get_reference_record"]
    calls = []

    def implementation(arguments, scope, connector):
        calls.append(True)
        connection.outcome = outcome
        return result([record])

    client.app.state.tools["get_reference_record"] = replace(
        original, implementation=implementation
    )
    response = client.post(
        "/internal/v1/tools/get_reference_record",
        json={"arguments": {"objectIds": ["id"]}},
        headers=headers(keys, claims),
    )
    assert response.status_code == 409
    assert response.json()["type"].endswith(code)
    assert connection.rollbacks >= 1
    assert not connection.labels
    assert calls == [True]
    assert audits[-1][:2] == ("tool.refused", code)
    assert not items


@pytest.mark.parametrize("with_option", [True, False])
def test_empty_option_source_contributes_its_label(gateway, with_option):
    client, keys, claims, connection, audits, items = gateway
    source = {
        "source": "sample-record",
        "sourceId": "empty",
        "sourceVersion": "1",
        "retrievedAt": "2026-01-01T00:00:00Z",
        "dataClass": "DC2",
        "restrictions": ["hidden-input"],
    }
    record = {
        **source,
        "sourceId": "option",
        "dataClass": "DC1",
        "restrictions": ["unit"],
        "fields": {"optionId": "one", "effortHours": 1},
    }
    records = [record] if with_option else []
    sources = [source]
    if with_option:
        sources.extend(result(records).sources)
    original = client.app.state.tools["list_hello_options"]
    client.app.state.tools["list_hello_options"] = replace(
        original, implementation=lambda arguments, scope, connector: ToolResult(records, sources)
    )
    response = client.post(
        "/internal/v1/tools/list_hello_options",
        json={"arguments": {"objectIds": ["empty"]}},
        headers=headers(keys, claims),
    )
    assert response.status_code == 200
    assert response.json()["records"] == records
    assert response.json()["resultHash"] == "sha256:" + "1" * 64
    assert (claims.run_id, "DC2", '["hidden-input"]') in connection.labels
    assert items[0]["data_class"] == "DC2"
    assert "hidden-input" in items[0]["access_attributes"]["restrictions"]
    assert source in items[0]["content"]["sources"]
    assert audits[0][:2] == ("tool.called", "called")
    assert connection.commits == 1


@pytest.mark.parametrize("code", ["source-refused", "source-unavailable", "not-found"])
def test_connector_failure_is_audited_without_evidence(gateway, code):
    client, keys, claims, _, audits, items = gateway
    original = client.app.state.tools["get_reference_record"]

    def fail(arguments, scope, connector):
        raise ContentFreeError(code)

    client.app.state.tools["get_reference_record"] = replace(original, implementation=fail)
    response = client.post(
        "/internal/v1/tools/get_reference_record",
        json={"arguments": {"objectIds": ["id"]}},
        headers=headers(keys, claims),
    )
    assert response.status_code == (404 if code == "not-found" else 409)
    assert audits[-1][:2] == ("tool.called", code)
    assert not items


@pytest.mark.parametrize("ended", [False, True])
def test_failure_records_tool_outcome_if_run_changes_during_call(gateway, ended):
    client, keys, claims, connection, audits, items = gateway
    original = client.app.state.tools["get_reference_record"]

    def fail(arguments, scope, connector):
        connection.outcome = ended
        connection.submitted = not ended
        raise ContentFreeError("not-found")

    client.app.state.tools["get_reference_record"] = replace(original, implementation=fail)
    response = client.post(
        "/internal/v1/tools/get_reference_record",
        json={"arguments": {"objectIds": ["missing"]}},
        headers=headers(keys, claims),
    )
    assert response.status_code == 404
    assert response.json()["type"].endswith("not-found")
    assert audits[-1][:2] == ("tool.called", "not-found")
    assert not connection.labels
    assert not items


def test_timed_out_execution_keeps_its_slot_until_finished(gateway, monkeypatch):
    client, keys, claims, _, _, _ = gateway
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(invocations, "_EXECUTION_SLOTS", slots)
    release = Event()
    started = Event()
    calls = []
    original = client.app.state.tools["get_reference_record"]

    def slow(arguments, scope, connector):
        calls.append(1)
        started.set()
        release.wait(5)
        return result([])

    client.app.state.tools["get_reference_record"] = replace(
        original, implementation=slow, timeout_seconds=0.01
    )
    try:
        auth = headers(keys, claims)
        body = {"arguments": {"objectIds": ["id"]}}
        path = "/internal/v1/tools/get_reference_record"
        assert client.post(path, json=body, headers=auth).status_code == 409
        assert started.is_set()
        assert client.post(path, json=body, headers=auth).status_code == 409
        assert len(calls) == 1
    finally:
        release.set()
    assert slots.acquire(timeout=2)
    slots.release()


@pytest.mark.parametrize(("limit", "expected"), [(4096, 200), (32, 409)])
def test_gateway_bounds_injected_testclient_connector(gateway, tmp_path, limit, expected):
    client, keys, claims, _, audits, _ = gateway
    app = FastAPI()

    @app.post("/internal/v1/connectors/read")
    def read():
        return [
            {
                "source_system": "sample",
                "source_id": "id",
                "source_version": "1",
                "retrieved_at": "2026-01-01T00:00:00Z",
                "fields": {},
                "label": {"data_class": 2, "restrictions": []},
                "organisational_unit": "unit",
            }
        ]

    token_file = tmp_path / "token"
    token_file.write_text("token")
    with TestClient(app, base_url="https://connector") as transport:
        client.app.state.connector_client = ConnectorClient(
            "https://connector", token_file, client=transport
        )
        original = client.app.state.tools["get_reference_record"]
        client.app.state.tools["get_reference_record"] = replace(original, max_result_bytes=limit)
        response = client.post(
            "/internal/v1/tools/get_reference_record",
            json={"arguments": {"objectIds": ["id"]}},
            headers=headers(keys, claims),
        )
    assert response.status_code == expected
    assert audits[-1][:2] == ("tool.called", "called" if expected == 200 else "source-unavailable")
