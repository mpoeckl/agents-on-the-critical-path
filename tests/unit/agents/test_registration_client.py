"""Run registration client tests under sections 4.4, 4.6 and 10.7."""

import json

import httpx
import pytest
from critical_path.agents.registration import RunRegistrationClient
from critical_path.core.errors import ContentFreeError


@pytest.mark.parametrize(
    "url",
    [
        "http://decision-service",
        "https://user@decision-service",
        "https://" + "user" + ":" + "password" + "@" + "decision-service",
        "https://decision-service?query=value",
        "https://decision-service#fragment",
    ],
)
def test_registration_requires_credential_free_https(url: str, tmp_path) -> None:
    with pytest.raises(ValueError):
        RunRegistrationClient(url, tmp_path / "token")


def test_registration_requests_and_responses(tmp_path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("test-token", encoding="utf-8")
    seen: list[tuple[str, str, dict[str, object] | None, str]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        seen.append(
            (request.method, request.url.path, body, request.headers.get("Idempotency-Key", ""))
        )
        assert request.headers["Authorization"] == "Bearer " + token_file.read_text(
            encoding="utf-8"
        )
        if request.url.path == "/internal/v1/runs":
            return httpx.Response(201, json={"runId": "run-id", "runToken": "first-token"})
        if request.url.path.endswith("/token"):
            return httpx.Response(200, json={"runToken": "renewed-token"})
        if request.url.path.endswith("/proposals"):
            return httpx.Response(200, json={"version": 1})
        if request.url.path.endswith("/run-requests"):
            return httpx.Response(200, json=[{"requestId": "request-id"}])
        return httpx.Response(200, json={"superseded": 2})

    transport = httpx.MockTransport(handle)
    http_client = httpx.Client(transport=transport)
    registration = RunRegistrationClient("https://decision-service", token_file, client=http_client)
    proposal = {"versions": {"decisionType": "hello@1"}}

    assert registration.open_run(
        case_id="case-id",
        decision_type="hello@1",
        workflow="hello@1",
        idempotency_key="key",
        request_id="request-id",
    ) == ("run-id", "first-token")
    assert registration.renew_token("run-id") == "renewed-token"
    assert registration.submit("run-id", proposal) == {"version": 1}
    assert registration.open_requests("case-id") == [{"requestId": "request-id"}]
    assert registration.report_object_changes({"object-id": "2"}) == 2
    assert registration.report_source_changes({"source-id": "2", "withdrawn": None}) == 2
    assert seen == [
        (
            "POST",
            "/internal/v1/runs",
            {
                "caseId": "case-id",
                "decisionType": "hello@1",
                "workflow": "hello@1",
                "requestId": "request-id",
            },
            "key",
        ),
        ("POST", "/internal/v1/runs/run-id/token", None, ""),
        ("POST", "/internal/v1/runs/run-id/proposals", proposal, ""),
        ("GET", "/internal/v1/cases/case-id/run-requests", None, ""),
        ("POST", "/internal/v1/object-changes", {"objects": {"object-id": "2"}}, ""),
        (
            "POST",
            "/internal/v1/source-changes",
            {"sources": {"source-id": "2", "withdrawn": None}},
            "",
        ),
    ]
    assert "label" not in seen[0][2]

    registration.close()
    assert not http_client.is_closed
    http_client.close()


@pytest.mark.parametrize(
    ("status", "problem_type", "expected"),
    [
        (409, "urn:problem:refused:suspended", "refused:suspended"),
        (412, "urn:problem:state-conflict", "state-conflict"),
        (409, "urn:problem:expired", "expired"),
        (400, "urn:problem:validation", "validation"),
        (503, "urn:problem:not-ready", "registration-unavailable"),
    ],
)
def test_problem_answers_map_to_content_free_codes(
    status: int, problem_type: str, expected: str, tmp_path
) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("test-token", encoding="utf-8")
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={"type": problem_type})
        )
    )
    registration = RunRegistrationClient("https://decision-service", token_file, client=client)

    with pytest.raises(ContentFreeError) as raised:
        registration.open_requests("case-id")

    assert raised.value.code == expected


def test_transport_errors_are_content_free(tmp_path) -> None:
    token_file = tmp_path / "token"
    token_file.write_text("test-token", encoding="utf-8")

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("private transport detail", request=request)

    client = httpx.Client(transport=httpx.MockTransport(fail))
    registration = RunRegistrationClient("https://decision-service", token_file, client=client)

    with pytest.raises(ContentFreeError) as raised:
        registration.open_requests("case-id")

    assert raised.value.code == "registration-unavailable"
    assert "private transport detail" not in str(raised.value)
