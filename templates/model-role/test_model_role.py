"""Reusable client profile checks under sections 4.10 and 11.10."""

import json
import os
from http.client import HTTPConnection
from urllib.parse import urlsplit

import pytest
from critical_path.models import (
    ClientProfile,
    ModelRole,
    check_schema,
    create_chat_model,
)

from tests.model_double import Content, ScriptedModel, ToolCalls

_TOOL_SCHEMA = {
    "type": "object",
    "properties": {"identifier": {"type": "string"}},
    "required": ["identifier"],
    "additionalProperties": False,
}
_OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"status": {"const": "ready"}},
    "required": ["status"],
    "additionalProperties": False,
}


@pytest.fixture
def model_role() -> ModelRole:
    """Provide one configured model role under section 4.10."""
    raise NotImplementedError("Bind this fixture to the adopter's model role.")


@pytest.fixture
def client_profile(model_role: ModelRole) -> ClientProfile:
    """Provide the role's declared client profile."""
    raise NotImplementedError("Bind this fixture to the role's client profile.")


@pytest.fixture
def scripted_model() -> ScriptedModel:
    """Provide a deterministic endpoint double for the default profile tests."""
    return ScriptedModel()


class TestModelRoleContract:
    """Check the profile's supported schema and OpenAI-compatible client behaviour."""

    def test_profile_supports_tool_and_output_schemas(self, client_profile: ClientProfile) -> None:
        assert client_profile.operation == "chat-tools-structured"
        check_schema(_TOOL_SCHEMA, client_profile)
        check_schema(_OUTPUT_SCHEMA, client_profile)

    def test_scripted_endpoint_accepts_tool_and_structured_requests(
        self,
        model_role: ModelRole,
        client_profile: ClientProfile,
        scripted_model: ScriptedModel,
    ) -> None:
        scripted_model.queue(
            ToolCalls([("lookup", {"identifier": "example-item"})]),
            Content('{"status":"ready"}'),
        )
        http_client = scripted_model.client()
        client = create_chat_model(model_role, client_profile, http_client=http_client)
        try:
            tool_result = client.complete(
                [{"role": "user", "content": "Look up the requested example item."}],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "lookup",
                            "description": "Look up an example item.",
                            "parameters": _TOOL_SCHEMA,
                        },
                    }
                ],
                timeout_seconds=model_role.timeout_seconds,
                max_output_tokens=model_role.max_output_tokens,
            )
            assert len(tool_result.tool_calls) == 1
            assert tool_result.tool_calls[0][1] == "lookup"
            assert json.loads(tool_result.tool_calls[0][2]) == {"identifier": "example-item"}

            structured_result = client.complete(
                [{"role": "user", "content": "Return the required ready status."}],
                response_schema=_OUTPUT_SCHEMA,
                schema_name="profile_check",
                timeout_seconds=model_role.timeout_seconds,
                max_output_tokens=model_role.max_output_tokens,
            )
            assert structured_result.content is not None
            assert json.loads(structured_result.content) == {"status": "ready"}
            assert scripted_model.requests[0]["parallel_tool_calls"] is (
                client_profile.parallel_tool_calls
            )
        finally:
            client.close()
            http_client.close()

    @pytest.mark.model
    def test_profile_against_model_endpoint(
        self,
        model_role: ModelRole,
        client_profile: ClientProfile,
    ) -> None:
        _require_model_endpoint(model_role)
        check_schema(_TOOL_SCHEMA, client_profile)
        check_schema(_OUTPUT_SCHEMA, client_profile)
        client = create_chat_model(model_role, client_profile)
        try:
            response = client.complete(
                [{"role": "user", "content": "Return the required ready status."}],
                response_schema=_OUTPUT_SCHEMA,
                schema_name="profile_check",
                timeout_seconds=model_role.timeout_seconds,
                max_output_tokens=model_role.max_output_tokens,
            )
        finally:
            client.close()
        assert response.content is not None
        assert json.loads(response.content) == {"status": "ready"}
        assert response.model == model_role.model


def _require_model_endpoint(model_role: ModelRole) -> None:
    """Skip or fail when the configured loopback model endpoint is unavailable."""
    parts = urlsplit(model_role.endpoint)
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
