from typing import Any

from critical_path.connectors import ReferenceCheck
from critical_path.security.service_tokens import ServiceIdentity
from fastapi.testclient import TestClient
from tool_gateway.app import create


class ServiceValidator:
    def validate(self, token: str) -> ServiceIdentity:
        return ServiceIdentity(token, "test", token)


class ReferenceClient:
    def __init__(self) -> None:
        self.checks: list[ReferenceCheck] = []
        self.call: tuple[list[str], str] | None = None

    def validate(self, object_ids: list[str], sender: str) -> list[ReferenceCheck]:
        self.call = (object_ids, sender)
        return self.checks


def _client() -> tuple[TestClient, ReferenceClient]:
    app = create(service_validator=ServiceValidator())
    connector = ReferenceClient()
    app.state.connector_client = connector
    return TestClient(app), connector


def _check(
    object_id: str,
    *,
    exists: bool = True,
    unit: str | None = "team",
    permitted: bool = True,
) -> ReferenceCheck:
    return ReferenceCheck(
        objectId=object_id,
        exists=exists,
        version="3" if exists else None,
        organisationalUnit=unit if exists else None,
        senderPermitted=permitted if exists else False,
    )


def _post(
    client: TestClient, unit: str, object_ids: list[str], workflow: str = "hello-request@1"
) -> Any:
    return client.post(
        "/internal/v1/validations",
        headers={"Authorization": "Bearer " + unit},
        json={"workflow": workflow, "objectIds": object_ids, "sender": "reporter"},
    )


def test_validation_returns_only_reference_results() -> None:
    client, connector = _client()
    connector.checks = [_check("one"), _check("two")]
    response = _post(client, "workflow-host", ["one", "two"])
    assert response.status_code == 200
    assert response.json() == {
        "valid": True,
        "objects": [
            {"objectId": "one", "version": "3", "organisationalUnit": "team"},
            {"objectId": "two", "version": "3", "organisationalUnit": "team"},
        ],
    }
    assert connector.call == (["one", "two"], "reporter")


def test_validation_rejection_outcomes() -> None:
    client, connector = _client()
    outcomes = [
        ([_check("missing", exists=False)], "not-found"),
        ([_check("one", permitted=False)], "sender-refused"),
        ([_check("one"), _check("two", unit="other")], "units-differ"),
    ]
    for checks, outcome in outcomes:
        connector.checks = checks
        response = _post(client, "workflow-host", [item.object_id for item in checks])
        assert response.status_code == 200
        assert response.json() == {"valid": False, "outcome": outcome}


def test_validation_is_workflow_host_only() -> None:
    client, _ = _client()
    for unit in ("decision-service", "evaluation-runner"):
        assert _post(client, unit, ["one"]).status_code == 403
    missing = _post(client, "workflow-host", ["one"], workflow="unknown@1")
    assert missing.status_code == 404
