from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from critical_path.core.ids import IdPrefix, new_id
from critical_path.security.labels import DC2
from critical_path.security.run_tokens import LocalRunTokenKeys, RunTokenClaims, issue
from critical_path.security.scope import AccessScope
from critical_path.security.service_tokens import ServiceIdentity
from fastapi.testclient import TestClient
from tool_gateway.app import create


class Validator:
    def validate(self, token):
        return ServiceIdentity(token, "test", token)


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch):
    keys = LocalRunTokenKeys.generate("test", "one")
    client = TestClient(create(service_validator=Validator(), run_keys=keys))
    claims = RunTokenClaims(
        new_id(IdPrefix.RUN),
        new_id(IdPrefix.CASE),
        "hello-decision@1",
        "hello-request@1",
        None,
        AccessScope(frozenset({"unit"}), DC2, frozenset()),
    )
    from tool_gateway import rules
    from tool_gateway.invocations import _Run

    class Connection:
        def close(self):
            pass

    monkeypatch.setattr(rules, "_connection", lambda request: Connection())
    monkeypatch.setattr(
        rules,
        "_read_run",
        lambda connection, claims: _Run(claims, None, "unit", "correlation"),
    )
    monkeypatch.setattr(rules, "_record_evaluation", lambda *args: None)
    return client, keys, claims


def body():
    now = datetime.now(UTC).isoformat()
    return {
        "options": [
            {
                "optionId": f"OPT-{i}",
                "values": [
                    {
                        "name": "effortHours",
                        "value": effort,
                        "origin": "tool",
                        "source": "list_hello_options",
                        "sourceVersion": "1",
                    }
                ],
            }
            for i, effort in enumerate((6, 9, 11), 1)
        ],
        "records": [
            {
                "source": "sample-record",
                "sourceId": "record",
                "sourceVersion": "1",
                "retrievedAt": now,
                "fields": {"asOf": now},
            }
        ],
    }


def headers(unit, token=None):
    result = {"Authorization": "Bearer " + unit}
    if token is not None:
        result["Run-Token"] = token
    return result


def test_evaluate_and_rank_run(gateway):
    client, keys, claims = gateway
    token = issue(claims, keys)
    auth = headers("workflow-host", token)
    response = client.post("/internal/v1/rules/evaluations", json=body(), headers=auth)
    assert response.status_code == 200
    assert response.json()["ruleSets"] == ["hello-limits@1.2.0"]
    response = client.post("/internal/v1/rules/rankings", json=body(), headers=auth)
    assert response.status_code == 200
    payload = response.json()
    assert payload["ranking"] == [
        {"optionId": "OPT-1", "rank": 1},
        {"optionId": "OPT-2", "rank": 2},
        {"optionId": "OPT-3", "rank": None, "reason": "over-limit"},
    ]
    assert payload["evaluations"][1]["acknowledgementsRequired"] == ["near-limit"]
    assert payload["rankingObjective"] == "no_unacknowledged_warning,lowest:effortHours,option_id"
    assert (
        client.post(
            "/internal/v1/rules/evaluations",
            json={**body(), "ruleSets": ["hello-limits@1.2.0"]},
            headers=auth,
        ).status_code
        == 400
    )


def test_empty_options_can_be_evaluated_and_ranked(gateway):
    client, keys, claims = gateway
    auth = headers("workflow-host", issue(claims, keys))
    empty = {**body(), "options": []}
    evaluation = client.post("/internal/v1/rules/evaluations", json=empty, headers=auth)
    assert evaluation.status_code == 200
    assert evaluation.json() == {
        "ruleSets": ["hello-limits@1.2.0"],
        "evaluations": [],
    }
    ranking = client.post("/internal/v1/rules/rankings", json=empty, headers=auth)
    assert ranking.status_code == 200
    assert ranking.json() == {
        "ruleSets": ["hello-limits@1.2.0"],
        "evaluations": [],
        "ranking": [],
        "rankingObjective": "no_unacknowledged_warning,lowest:effortHours,option_id",
    }


def test_recheck_and_permissions(gateway):
    client, keys, claims = gateway
    path = "/internal/v1/rules/evaluations"
    auth = headers("decision-service")
    assert (
        client.post(
            path, json={**body(), "ruleSets": ["hello-limits@1.2.0"]}, headers=auth
        ).status_code
        == 200
    )
    assert (
        client.post(
            path, json={**body(), "ruleSets": ["hello-limits@9.0.0"]}, headers=auth
        ).status_code
        == 400
    )
    assert client.post(path, json=body(), headers=headers("workflow-host")).status_code == 403
    assert client.post("/internal/v1/rules/rankings", json=body(), headers=auth).status_code == 403
    assert (
        client.post(path, json=body(), headers=headers("other", issue(claims, keys))).status_code
        == 403
    )


def test_invalid_run_tokens(gateway):
    client, keys, claims = gateway
    _, private = keys.signing_key()
    foreign = LocalRunTokenKeys("foreign", "one", private)
    for token in (
        issue(claims, foreign),
        issue(claims, keys, now=datetime.now(UTC) - timedelta(minutes=11)),
    ):
        response = client.post(
            "/internal/v1/rules/evaluations", json=body(), headers=headers("workflow-host", token)
        )
        assert response.status_code == 401


def test_rank_by_value_not_used_by_a_rule(gateway):
    client, keys, claims = gateway
    definition = client.app.state.workflows[("hello-request", 1)]
    client.app.state.workflows[("hello-request", 1)] = replace(
        definition, ranking_objective=("lowest:cost", "option_id")
    )
    request = body()
    for option, cost in zip(request["options"], (100, 1, 0), strict=True):
        option["values"].append(
            {
                "name": "cost",
                "value": cost,
                "origin": "tool",
                "source": "list_hello_options",
                "sourceVersion": "1",
            }
        )
    response = client.post(
        "/internal/v1/rules/rankings",
        json=request,
        headers=headers("workflow-host", issue(claims, keys)),
    )
    assert response.status_code == 200
    assert [item["rank"] for item in response.json()["ranking"]] == [2, 1, None]
