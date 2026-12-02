import json

import httpx
import pytest
from critical_path.agents.gateway import GatewayRuleEvaluator, ToolGatewayClient
from critical_path.core.errors import ContentFreeError
from critical_path.security.labels import DC2
from critical_path.security.scope import AccessScope


def _answer(ids=("one", "two")):
    return {
        "ruleSets": ["hello@1"],
        "evaluations": [
            {
                "optionId": option_id,
                "feasible": True,
                "ruleResults": [{"ruleSet": "hello@1", "rule": "limit", "result": "pass"}],
                "acknowledgementsRequired": [],
            }
            for option_id in ids
        ],
    }


def _options():
    return [{"optionId": "one", "values": []}, {"optionId": "two", "values": []}]


@pytest.fixture
def token(monkeypatch):
    current = ["first"]
    monkeypatch.setattr(
        "critical_path.security.in_cluster.projected_token", lambda path: current[0]
    )
    return current


def test_evaluate_and_rank_carry_distinct_bindings_and_rotating_tokens(token):
    requests = []

    def handle(request):
        requests.append(request)
        answer = _answer()
        if request.url.path.endswith("/rankings"):
            answer.update(
                ranking=[{"optionId": "one", "rank": 1}, {"optionId": "two", "rank": 2}],
                rankingObjective="option_id",
            )
        return httpx.Response(200, json=answer)

    transport = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    gateway = ToolGatewayClient("https://gateway/base/", "unused", client=transport)
    run_token = "test-run"  # noqa: S105
    gateway.evaluate(_options(), [], run_token=run_token)
    token[0] = "second"
    gateway.evaluate(_options(), [], rule_sets=["hello@1"])
    gateway.rank(_options(), [], run_token=run_token)
    assert [request.url.path for request in requests] == [
        "/base/internal/v1/rules/evaluations",
        "/base/internal/v1/rules/evaluations",
        "/base/internal/v1/rules/rankings",
    ]
    assert [request.headers["Authorization"].split()[-1] for request in requests] == [
        "first",
        "second",
        "second",
    ]
    assert requests[0].headers["Run-Token"] == run_token
    assert "Run-Token" not in requests[1].headers
    assert "ruleSets" not in json.loads(requests[0].content)
    assert json.loads(requests[1].content)["ruleSets"] == ["hello@1"]
    assert "ruleSets" not in json.loads(requests[2].content)
    gateway.close()
    assert not transport.is_closed


def test_invoke_sends_run_binding_and_arguments(token):
    requests = []
    answer = {"tool": "read", "records": [], "resultHash": "sha256:" + "a" * 64}
    run_token = "test-run"  # noqa: S105

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=answer)

    transport = httpx.Client(transport=httpx.MockTransport(handle))
    gateway = ToolGatewayClient("https://gateway/base", "unused", client=transport)

    assert gateway.invoke("read", {"objectIds": ["case-object"]}, run_token=run_token) == answer
    assert requests[0].url.path == "/base/internal/v1/tools/read"
    assert requests[0].headers["Run-Token"] == run_token
    assert requests[0].headers["Authorization"].split()[-1] == "first"
    assert json.loads(requests[0].content) == {"arguments": {"objectIds": ["case-object"]}}


def test_invoke_sends_agent_origin(token):
    requests = []
    answer = {"tool": "read", "records": [], "resultHash": "sha256:" + "a" * 64}

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=answer)

    gateway = ToolGatewayClient(
        "https://gateway",
        "unused",
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    run_token = "test-run"  # noqa: S105
    gateway.invoke("read", {}, run_token=run_token, origin="agent")

    assert json.loads(requests[0].content) == {"arguments": {}, "origin": "agent"}


@pytest.mark.parametrize(
    ("status", "body", "code"),
    [
        (401, {}, "authentication-failed"),
        (403, {"type": "urn:problem:refused:manifest"}, "refused:manifest"),
        (404, {"type": "urn:problem:not-found"}, "not-found"),
        (409, {"type": "urn:problem:budget-exhausted"}, "budget-exhausted"),
        (409, {"type": "urn:problem:refused:data-class"}, "refused:data-class"),
        (503, {}, "tools-unavailable"),
    ],
)
def test_invoke_maps_problem_responses(token, status, body, code):
    run_token = "test-run"  # noqa: S105
    gateway = ToolGatewayClient(
        "https://gateway",
        "unused",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(status, json=body))
        ),
    )

    with pytest.raises(ContentFreeError) as error:
        gateway.invoke("read", {}, run_token=run_token)

    assert error.value.code == code


def test_invoke_maps_transport_errors_to_content_free_failure(token):
    run_token = "test-run"  # noqa: S105

    def handle(request):
        raise httpx.ConnectError("sensitive transport detail", request=request)

    gateway = ToolGatewayClient(
        "https://gateway",
        "unused",
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )

    with pytest.raises(ContentFreeError) as error:
        gateway.invoke("read", {}, run_token=run_token)

    assert error.value.code == "tools-unavailable"
    assert "sensitive transport detail" not in str(error.value)


def test_validate_uses_service_identity_and_preserves_reference_order(token):
    requests = []
    answer = {
        "valid": True,
        "objects": [
            {"objectId": item, "version": "3", "organisationalUnit": "team"}
            for item in ("two", "one")
        ],
    }

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=answer)

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    gateway = ToolGatewayClient("https://gateway/base", "unused", client=client)
    assert gateway.validate("workflow@1", ["two", "one"], "reporter") == answer
    request = requests[0]
    assert request.url.path == "/base/internal/v1/validations"
    assert request.headers["Authorization"].split()[-1] == "first"
    assert "Run-Token" not in request.headers
    assert json.loads(request.content) == {
        "workflow": "workflow@1",
        "objectIds": ["two", "one"],
        "sender": "reporter",
    }


@pytest.mark.parametrize("outcome", ["not-found", "sender-refused", "units-differ"])
def test_validate_returns_rejection_outcomes(token, outcome):
    result = {"valid": False, "outcome": outcome}
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=result))
    )
    assert (
        ToolGatewayClient("https://gateway", "unused", client=client).validate(
            "workflow@1", ["one"], "reporter"
        )
        == result
    )


@pytest.mark.parametrize(
    "answer",
    [
        {"valid": 1, "objects": []},
        {"valid": False, "outcome": "unknown"},
        {"valid": False, "outcome": "not-found", "record": "private"},
        {"valid": True, "objects": []},
        {
            "valid": True,
            "objects": [{"objectId": "other", "version": "1", "organisationalUnit": "team"}],
        },
        {
            "valid": True,
            "objects": [
                {"objectId": "one", "version": "1", "organisationalUnit": "team", "fields": {}}
            ],
        },
    ],
)
def test_validate_rejects_malformed_or_content_bearing_results(token, answer):
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer))
    )
    with pytest.raises(ContentFreeError, match="validation-unavailable"):
        ToolGatewayClient("https://gateway", "unused", client=client).validate(
            "workflow@1", ["one"], "reporter"
        )


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (302, "validation-unavailable"),
        (401, "authentication-failed"),
        (403, "refused:manifest"),
        (503, "validation-unavailable"),
    ],
)
def test_validate_handles_http_failures_without_redirects(token, status, code):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(
            status,
            headers={"Location": "https://elsewhere"},
            json={"type": "urn:problem:refused:manifest", "detail": "private"},
        )

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    with pytest.raises(ContentFreeError, match=code) as error:
        ToolGatewayClient("https://gateway", "unused", client=client).validate(
            "workflow@1", ["one"], "reporter"
        )
    assert "private" not in str(error.value)
    assert len(requests) == 1


def test_validate_normalises_transport_and_auth_failures(token, monkeypatch):
    def fail(request):
        raise httpx.ConnectError("private", request=request)

    client = httpx.Client(transport=httpx.MockTransport(fail))
    gateway = ToolGatewayClient("https://gateway", "unused", client=client)
    with pytest.raises(ContentFreeError, match="validation-unavailable"):
        gateway.validate("workflow@1", ["one"], "reporter")
    monkeypatch.setattr(
        "critical_path.security.in_cluster.projected_token",
        lambda path: (_ for _ in ()).throw(ContentFreeError("authentication-failed")),
    )
    with pytest.raises(ContentFreeError, match="validation-unavailable"):
        gateway.validate("workflow@1", ["one"], "reporter")


@pytest.mark.parametrize(
    ("workflow", "ids", "sender"),
    [
        ("", ["one"], "a"),
        ("w", [], "a"),
        ("w", [""], "a"),
        ("w", ["one"] * 11, "a"),
        ("w", ["one"], "  "),
        ("w", "one", "a"),
    ],
)
def test_validate_refuses_invalid_arguments(token, workflow, ids, sender):
    gateway = ToolGatewayClient("https://gateway", "unused")
    try:
        with pytest.raises(ContentFreeError, match="validation"):
            gateway.validate(workflow, ids, sender)
    finally:
        gateway.close()


@pytest.mark.parametrize(
    "url",
    ["http://gateway", "https://user" + "@gateway", "https://gateway/?q=1", "https://g/#f"],
)
def test_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        ToolGatewayClient(url, "unused")


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (302, "rules-unavailable"),
        (400, "rules-failed"),
        (401, "rules-unavailable"),
        (403, "rules-unavailable"),
        (503, "rules-unavailable"),
    ],
)
def test_content_free_errors_and_no_redirects(token, status, code):
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(status, headers={"Location": "https://other/"}, text="private data")

    client = httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=True)
    gateway = ToolGatewayClient("https://gateway", "unused", client=client)
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [], rule_sets=["hello@1"])
    assert error.value.code == code
    assert "private data" not in str(error.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "response",
    [
        b"not-json",
        b"[]",
    ],
)
def test_malformed_responses_fail_closed(token, response):
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=response))
    )
    gateway = ToolGatewayClient("https://gateway", "unused", client=client)
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [], rule_sets=["hello@1"])
    assert error.value.code == "rules-unavailable"


def test_adapter_converts_records_and_preserves_option_order(token):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_answer(("two", "one")))

    client = httpx.Client(transport=httpx.MockTransport(handle))
    evaluator = GatewayRuleEvaluator(ToolGatewayClient("https://gateway", "unused", client=client))
    proposal = {
        "versions": {"ruleSets": ["hello@1"]},
        "currentData": [
            {
                "source_system": "sample-record",
                "source_id": "record",
                "source_version": "3",
                "retrieved_at": "2026-01-01T00:00:00Z",
                "fields": {"asOf": "2026-01-01T00:00:00Z"},
            }
        ],
    }
    options = [
        {"optionId": "one", "values": [], "rank": 2, "feasible": False},
        {"optionId": "two", "rank": 1, "rationale": "original"},
    ]
    result = evaluator.evaluate(
        proposal, options, AccessScope(frozenset({"unit"}), DC2, frozenset())
    )
    assert [item["optionId"] for item in result] == ["one", "two"]
    assert result[0]["feasible"] is True
    assert set(result[1]) == {"optionId", "feasible", "ruleResults"}
    assert requests[0]["options"] == _options()
    assert requests[0]["ruleSets"] == ["hello@1"]
    record = requests[0]["records"][0]
    assert record["source"] == "sample-record"
    assert record["sourceId"] == "record"
    assert record["sourceVersion"] == "3"
    assert record["fields"] == proposal["currentData"][0]["fields"]


def test_adapter_rejects_changed_rule_releases(token):
    client = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=_answer()))
    )
    evaluator = GatewayRuleEvaluator(ToolGatewayClient("https://gateway", "unused", client=client))
    with pytest.raises(ContentFreeError) as error:
        evaluator.evaluate(
            {"versions": {"ruleSets": ["other@1"]}, "currentData": []},
            _options(),
            AccessScope(frozenset({"unit"}), DC2, frozenset()),
        )
    assert error.value.code == "rules-unavailable"


def test_problem_type_and_generic_response(token):
    replies = iter(
        [
            httpx.Response(400, json={"type": "urn:problem:validation", "detail": "private"}),
            httpx.Response(
                400, json={"type": "https://gateway.test/problems/validation", "detail": "private"}
            ),
            httpx.Response(400, json={"type": "https://gateway.test/problems/private%20data"}),
            httpx.Response(200, json={"custom": "response"}),
        ]
    )
    client = httpx.Client(transport=httpx.MockTransport(lambda request: next(replies)))
    gateway = ToolGatewayClient("https://gateway", "unused", client=client)
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [])
    assert error.value.code == "validation"
    assert "private" not in str(error.value)
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [])
    assert error.value.code == "validation"
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [])
    assert error.value.code == "rules-failed"
    assert gateway.evaluate(_options(), []) == {"custom": "response"}


@pytest.mark.parametrize(
    ("problem_type", "code"),
    [
        ("https://gateway.test/problems#validation", "validation"),
        ("http://gateway.test/problems/validation", "validation"),
        ("http://gateway.test/problems#refused:suspended", "refused:suspended"),
        ("http://gateway.test/problems/invalid%20code", "rules-failed"),
        ("urn:example:custom:validation", "validation"),
        ("https://gateway.test/problems#custom-code", "custom-code"),
        ("urn:example:custom:custom-code", "custom-code"),
        ("urn:problem:refused:suspended", "refused:suspended"),
        ("urn:example:custom:refused:suspended", "refused:suspended"),
        ("https://gateway.test/problems/refused:suspended", "refused:suspended"),
        ("https://gateway.test/problems#refused:suspended", "refused:suspended"),
        ("https://gateway.test/problems#private%20data", "rules-failed"),
        ("urn:example:custom:private%20data", "rules-failed"),
        ("urn:problem:INVALID", "rules-failed"),
        ("urn:problem:bad code", "rules-failed"),
        ("https://gateway.test/problems/validation?private", "rules-failed"),
    ],
)
def test_problem_type_suffixes_are_validated(token, problem_type, code):
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"type": problem_type, "detail": "private"})
        )
    )
    gateway = ToolGatewayClient("https://gateway", "unused", client=client)
    with pytest.raises(ContentFreeError) as error:
        gateway.evaluate(_options(), [])
    assert error.value.code == code
    assert "private" not in str(error.value)


def test_adapter_missing_current_data_and_incomplete_response(token):
    requests = []

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_answer(("one",)))

    client = httpx.Client(transport=httpx.MockTransport(handle))
    evaluator = GatewayRuleEvaluator(ToolGatewayClient("https://gateway", "unused", client=client))
    with pytest.raises(ContentFreeError) as error:
        evaluator.evaluate(
            {"versions": {"ruleSets": ["hello@1"]}},
            _options(),
            AccessScope(frozenset({"unit"}), DC2, frozenset()),
        )
    assert error.value.code == "rules-unavailable"
    assert requests[0]["records"] == []
