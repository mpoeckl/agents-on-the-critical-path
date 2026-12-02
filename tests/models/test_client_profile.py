import json
import math
import os
from collections.abc import Callable
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
from critical_path.models import (
    ModelCallError,
    check_schema,
    create_chat_model,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)
from jsonschema import ValidationError, validate

pytestmark = pytest.mark.model

_ROOT = Path(__file__).resolve().parents[2]
_MODELS = _ROOT / "config" / "models"
_ROLES = load_model_roles(_MODELS, zone="local", environment="inner-loop")
_PROFILES = load_profiles(_MODELS / "profiles")
_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "identifier": {"type": "string", "pattern": "^item-[a-z0-9-]+$"},
    },
    "required": ["identifier"],
    "additionalProperties": False,
}
_NOMINATION_SCHEMA = {
    "type": "object",
    "properties": {
        "nominations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "identifier": {"type": "string", "pattern": "^nom-[a-z0-9-]+$"},
                    "reasons": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["identifier", "reasons"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["nominations"],
    "additionalProperties": False,
}


def _model_request[Response](label: str, operation: Callable[[], Response]) -> Response:
    try:
        return operation()
    except ModelCallError as error:
        pytest.fail(f"{label} profile request failed with {error.code}.", pytrace=False)


def _validate_response(value: object, schema: dict[str, object]) -> None:
    try:
        validate(value, schema)
    except ValidationError:
        pytest.fail("The model response does not validate against its schema.", pytrace=False)


@pytest.fixture(scope="module", autouse=True)
def model_endpoint_available() -> None:
    endpoint = os.environ.get("INNER_LOOP_MODEL_ENDPOINT", "http://127.0.0.1:11434/v1")
    parts = urlsplit(endpoint)
    if parts.scheme != "http" or parts.hostname not in {"127.0.0.1", "localhost"}:
        if os.environ.get("MODEL_REQUIRED") == "1":
            pytest.fail("The required inner-loop model endpoint is unavailable.")
        pytest.skip("The inner-loop model endpoint is unavailable.")
    connection = HTTPConnection(parts.hostname, parts.port, timeout=2)
    try:
        connection.request("GET", f"{parts.path.rstrip('/')}/models")
        if connection.getresponse().status == 200:
            return
    except (OSError, TimeoutError):
        if os.environ.get("MODEL_REQUIRED") == "1":
            pytest.fail("The required inner-loop model endpoint is unavailable.")
        pytest.skip("The inner-loop model endpoint is unavailable.")
    finally:
        connection.close()
    if os.environ.get("MODEL_REQUIRED") == "1":
        pytest.fail("The required inner-loop model endpoint is unavailable.")
    pytest.skip("The inner-loop model endpoint is unavailable.")


def test_chat_tools_and_structured_output_profile() -> None:
    role = _ROLES["reasoning"]
    profile = _PROFILES["chat-tools-structured-v1"]
    check_schema(_TOOL_SCHEMA, profile)
    check_schema(_NOMINATION_SCHEMA, profile)
    client = create_chat_model(role, profile)
    try:
        tool_response = _model_request(
            "Tool",
            lambda: client.complete(
                [
                    {
                        "role": "user",
                        "content": "Call lookup exactly once with identifier item-example.",
                    },
                ],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup",
                            "description": "Look up the requested identifier.",
                            "parameters": _TOOL_SCHEMA,
                        },
                    }
                ],
                timeout_seconds=role.timeout_seconds,
                max_output_tokens=128,
            ),
        )
        assert len(tool_response.tool_calls) == 1
        _, name, arguments = tool_response.tool_calls[0]
        assert name == "lookup"
        _validate_response(json.loads(arguments), _TOOL_SCHEMA)
        assert tool_response.model == role.model

        structured_response = _model_request(
            "Structured-output",
            lambda: client.complete(
                [
                    {
                        "role": "user",
                        "content": (
                            "Return one nomination with identifier nom-example and a reasons "
                            "array containing the string supported."
                        ),
                    }
                ],
                response_schema=_NOMINATION_SCHEMA,
                schema_name="nomination",
                timeout_seconds=role.timeout_seconds,
                max_output_tokens=256,
            ),
        )
        assert structured_response.content is not None
        _validate_response(json.loads(structured_response.content), _NOMINATION_SCHEMA)
        assert structured_response.model == role.model

        short_response = _model_request(
            "Short-answer",
            lambda: client.complete(
                [{"role": "user", "content": "Reply with the single word ready."}],
                timeout_seconds=role.timeout_seconds,
                max_output_tokens=16,
            ),
        )
        assert short_response.finish_reason == "stop"
        assert short_response.model == role.model
    finally:
        client.close()


def test_embedding_profile_returns_finite_384_dimension_vectors() -> None:
    role = _ROLES["embedding"]
    profile = _PROFILES["embeddings-v1"]
    client = create_embedding_model(role, profile)
    try:
        vectors = _model_request(
            "Embedding",
            lambda: client.embed(["a short first sentence", "a different second sentence"]),
        )
    finally:
        client.close()
    assert len(vectors) == 2
    assert all(len(vector) == 384 for vector in vectors)
    assert all(math.isfinite(value) for vector in vectors for value in vector)


def test_unsupported_schema_keyword_is_rejected_without_a_request() -> None:
    role = _ROLES["reasoning"]
    profile = _PROFILES["chat-tools-structured-v1"]
    schema = {"type": "object", "patternProperties": {}}
    with pytest.raises(ValueError):
        check_schema(schema, profile)
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={})

    http_client = httpx.Client(transport=httpx.MockTransport(record))
    client = create_chat_model(role, profile, http_client=http_client)
    try:
        with pytest.raises(ModelCallError, match="model-rejected"):
            client.complete(
                [{"role": "user", "content": "unused"}],
                response_schema=schema,
                timeout_seconds=role.timeout_seconds,
                max_output_tokens=32,
            )
        assert requests == []
    finally:
        client.close()
        http_client.close()
