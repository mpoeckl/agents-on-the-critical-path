import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from critical_path.core.canonical import canonical_json
from critical_path.models import (
    ModelCallError,
    create_chat_model,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)

from tests.model_double import (
    Content,
    Refusal,
    ScriptedModel,
    Status,
    Stopped,
    ToolCalls,
    Truncated,
)

_ROOT = Path(__file__).resolve().parents[3]
_MODELS = _ROOT / "config" / "models"
_PROFILES = load_profiles(_MODELS / "profiles")
_ROLES = load_model_roles(_MODELS, zone="local", environment="inner-loop")


def _chat(script: ScriptedModel):
    return create_chat_model(
        _ROLES["reasoning"],
        _PROFILES["chat-tools-structured-v1"],
        http_client=script.client(),
    )


@pytest.mark.parametrize("temperature", [None, 0, 0.7, 2])
def test_chat_sends_temperature_only_when_configured(temperature: float | None) -> None:
    script = ScriptedModel()
    script.queue(Content("answer"))
    model = create_chat_model(
        replace(_ROLES["reasoning"], temperature=temperature),
        _PROFILES["chat-tools-structured-v1"],
        http_client=script.client(),
    )
    model.complete(
        [{"role": "user", "content": "question"}],
        timeout_seconds=5,
        max_output_tokens=20,
    )
    if temperature is None:
        assert "temperature" not in script.requests[0]
    else:
        assert script.requests[0]["temperature"] == temperature


def test_complete_maps_tool_and_structured_responses() -> None:
    script = ScriptedModel()
    script.queue(
        ToolCalls([("lookup", {"id": "one"})]),
        Content('{"answer":"yes"}'),
    )
    model = _chat(script)
    tool_schema = {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
    }
    response_schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
    }
    tool_response = model.complete(
        [{"role": "user", "content": "question"}],
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "lookup",
                    "description": "Look up a value",
                    "parameters": tool_schema,
                },
            }
        ],
        response_schema=response_schema,
        timeout_seconds=5,
        max_output_tokens=20,
    )
    structured = model.complete(
        [{"role": "user", "content": "question"}],
        response_schema=response_schema,
        timeout_seconds=5,
        max_output_tokens=20,
    )
    assert tool_response.tool_calls == (("call-0", "lookup", '{"id": "one"}'),)
    assert tool_response.input_tokens == 12
    assert tool_response.output_tokens == 3
    assert tool_response.model == "test-model"
    assert structured.content == '{"answer":"yes"}'
    assert script.requests[0]["parallel_tool_calls"] is False
    assert script.requests[1]["response_format"]["json_schema"]["strict"] is True


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (Refusal(), "model-refused"),
        (Truncated(), "output-truncated"),
        (Status(400), "model-rejected"),
        (Status(404), "model-rejected"),
        (Status(422), "model-rejected"),
        (Status(401), "model-unavailable"),
        (Status(403), "model-unavailable"),
        (Status(500), "model-unavailable"),
        (Stopped(), "model-unavailable"),
    ],
)
def test_complete_maps_outcomes(answer: Any, code: str) -> None:
    script = ScriptedModel()
    script.queue(answer)
    with pytest.raises(ModelCallError) as error:
        _chat(script).complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    assert error.value.code == code
    assert "scripted endpoint stopped" not in str(error.value)
    if code == "model-refused" or code == "output-truncated":
        assert error.value.charged_tokens == 15
    else:
        assert error.value.charged_tokens == 0


def test_throttled_request_waits_and_is_repeated_once(monkeypatch: pytest.MonkeyPatch) -> None:
    script = ScriptedModel()
    script.queue(Status(429, "2"), Content("answer"))
    waits: list[float] = []
    monkeypatch.setattr("critical_path.models.client.time.sleep", waits.append)
    assert (
        _chat(script)
        .complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
        .content
        == "answer"
    )
    assert len(script.requests) == 2
    assert waits == [2]


def test_second_throttle_and_server_error_are_not_retried() -> None:
    throttled = ScriptedModel()
    throttled.queue(Status(429, "0"), Status(429, "0"))
    with pytest.raises(ModelCallError, match="model-unavailable"):
        _chat(throttled).complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    failed = ScriptedModel()
    failed.queue(Status(500))
    with pytest.raises(ModelCallError):
        _chat(failed).complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    assert len(throttled.requests) == 2
    assert len(failed.requests) == 1


def test_timeout_charges_maximum_request_tokens() -> None:
    def timeout(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("endpoint details")

    client = create_chat_model(
        _ROLES["reasoning"],
        _PROFILES["chat-tools-structured-v1"],
        http_client=httpx.Client(transport=httpx.MockTransport(timeout)),
    )
    messages = [{"role": "user", "content": "café"}]
    with pytest.raises(ModelCallError) as error:
        client.complete(messages, timeout_seconds=5, max_output_tokens=20)
    expected = (
        math.ceil(len(canonical_json({"messages": messages, "tools": None}).decode("utf-8")) / 4)
        + 20
    )
    assert error.value.code == "model-timeout"
    assert error.value.charged_tokens == expected


def test_connection_timeout_is_unavailable_without_charges() -> None:
    def connect_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connection details", request=request)

    client = create_chat_model(
        _ROLES["reasoning"],
        _PROFILES["chat-tools-structured-v1"],
        http_client=httpx.Client(transport=httpx.MockTransport(connect_timeout)),
    )
    with pytest.raises(ModelCallError) as error:
        client.complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    assert error.value.code == "model-unavailable"
    assert error.value.charged_tokens == 0


def test_projected_token_is_reread_for_each_request(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("alpha", encoding="utf-8")
    requests: list[httpx.Request] = []
    script = ScriptedModel()
    script.queue(Content("one"), Content("two"))
    transport = script.transport()

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return transport.handle_request(request)

    client = create_chat_model(
        replace(_ROLES["reasoning"], authentication="service-account-token"),
        _PROFILES["chat-tools-structured-v1"],
        token_path=token,
        http_client=httpx.Client(transport=httpx.MockTransport(record)),
    )
    for index, value_to_write in enumerate(("alpha", "beta")):
        if index:
            token.write_text(value_to_write, encoding="utf-8")
        client.complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    assert [request.headers["Authorization"] for request in requests] == [
        "Bearer " + value for value in ("alpha", "beta")
    ]


@pytest.mark.parametrize("with_http_client", [False, True])
def test_service_account_token_requires_explicit_path(with_http_client: bool) -> None:
    kwargs = {"http_client": httpx.Client()} if with_http_client else {}
    with pytest.raises(ValueError, match="audience-bound model token path"):
        create_chat_model(
            replace(_ROLES["reasoning"], authentication="service-account-token"),
            _PROFILES["chat-tools-structured-v1"],
            **kwargs,
        )


def test_missing_projected_token_is_content_free_unavailability(tmp_path: Path) -> None:
    script = ScriptedModel()
    client = create_chat_model(
        replace(_ROLES["reasoning"], authentication="service-account-token"),
        _PROFILES["chat-tools-structured-v1"],
        token_path=tmp_path / "missing",
        http_client=script.client(),
    )
    with pytest.raises(ModelCallError) as error:
        client.complete(
            [{"role": "user", "content": "question"}],
            timeout_seconds=5,
            max_output_tokens=20,
        )
    assert error.value.code == "model-unavailable"
    assert error.value.charged_tokens == 0
    assert script.requests == []


def test_embeddings_have_expected_dimension_and_finite_values() -> None:
    script = ScriptedModel()
    model = create_embedding_model(
        _ROLES["embedding"], _PROFILES["embeddings-v1"], http_client=script.client()
    )
    vectors = model.embed(["shared phrase", "shared words"])
    assert len(vectors) == 2
    assert all(len(vector) == 384 for vector in vectors)
    assert all(math.isfinite(value) for vector in vectors for value in vector)
    assert sum(left * right for left, right in zip(*vectors, strict=True)) > 0.5
    assert "dimensions" not in script.requests[0]


def test_embedding_dimensions_parameter_is_sent_when_profile_requests_it() -> None:
    script = ScriptedModel()
    model = create_embedding_model(
        _ROLES["embedding"],
        replace(_PROFILES["embeddings-v1"], dimensions_parameter=True),
        http_client=script.client(),
    )
    model.embed(["text"])
    assert script.requests[0]["dimensions"] == 384


def test_embedding_with_wrong_vector_length_is_unavailable() -> None:
    def short_vector(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.1] * 383}],
                "model": "test-model",
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )

    model = create_embedding_model(
        _ROLES["embedding"],
        _PROFILES["embeddings-v1"],
        http_client=httpx.Client(transport=httpx.MockTransport(short_vector)),
    )
    with pytest.raises(ModelCallError) as error:
        model.embed(["text"])
    assert error.value.code == "model-unavailable"
