"""OpenAI-compatible model clients from sections 4.10, 4.12 and 15.4."""

import math
import os
import ssl
import threading
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, TypedDict

import httpx
from azure.identity import ManagedIdentityCredential
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from opentelemetry import trace

from critical_path.core.canonical import canonical_json
from critical_path.core.errors import ContentFreeError
from critical_path.models.profiles import ClientProfile, check_schema, request_schema
from critical_path.models.roles import ModelRole, cost
from critical_path.security.in_cluster import ProjectedTokenAuth


@dataclass
class _CallTelemetry:
    role: ModelRole
    model: str
    tokens: int = 0
    estimated_cost: float = 0
    outcome: str = "called"

    def record(self, model: str, input_tokens: int, output_tokens: int) -> None:
        self.model = model
        self.tokens = input_tokens + output_tokens
        self.estimated_cost = cost(self.role, input_tokens, output_tokens)


@contextmanager
def _model_call(role: ModelRole) -> Iterator[_CallTelemetry]:
    telemetry = _CallTelemetry(role=role, model=role.model)
    started = time.monotonic()
    with trace.get_tracer("critical_path.models").start_as_current_span("cp.model.call") as span:
        try:
            yield telemetry
        except ModelCallError as error:
            telemetry.tokens = error.charged_tokens
            input_tokens = (
                error.input_tokens
                if error.input_tokens + error.output_tokens
                else error.charged_tokens
            )
            telemetry.estimated_cost = cost(role, input_tokens, error.output_tokens)
            telemetry.outcome = error.code
            raise
        finally:
            span.set_attributes(
                {
                    "cp.model_role": role.name,
                    "cp.model": telemetry.model,
                    "cp.tokens": telemetry.tokens,
                    "cp.cost": telemetry.estimated_cost,
                    "cp.duration": time.monotonic() - started,
                    "cp.outcome": telemetry.outcome,
                }
            )


class ModelCallError(ContentFreeError):  # noqa: N818
    """Content-free model outcome and token charge under section 4.10."""

    def __init__(
        self,
        code: str,
        charged_tokens: int = 0,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        """Create a model outcome without retaining endpoint content."""
        self.charged_tokens = charged_tokens
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        super().__init__(code)


class ManagedIdentityAuth(httpx.Auth):
    """Attach a cached Azure Cognitive Services token under section 9.2."""

    def __init__(self, client_id: str) -> None:
        self._credential = ManagedIdentityCredential(client_id=client_id)
        self._token: str | None = None
        self._expires_on = 0.0
        self._lock = threading.Lock()

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        """Refresh the managed-identity token five minutes before expiry."""
        try:
            with self._lock:
                if self._token is None or self._expires_on <= time.time() + 300:
                    token = self._credential.get_token(
                        "https://cognitiveservices.azure.com/.default"
                    )
                    self._token = token.token
                    self._expires_on = token.expires_on
                request.headers["Authorization"] = "Bearer " + self._token
        except Exception:
            raise ContentFreeError("model-unavailable") from None
        yield request

    def close(self) -> None:
        """Close the credential session with its owning model client."""
        self._credential.close()


@dataclass(frozen=True)
class ModelResponse:
    """One chat completion and endpoint token usage under section 4.10."""

    content: str | None
    tool_calls: tuple[tuple[str, str, str], ...]
    finish_reason: str | None
    model: str
    input_tokens: int
    output_tokens: int


class ChatModel:
    """Bounded chat-completions client under sections 4.10 and 4.12."""

    def __init__(
        self,
        role: ModelRole,
        profile: ClientProfile,
        client: OpenAI,
        *,
        owns_client: bool,
        auth: httpx.Auth | None,
    ) -> None:
        self._role = role
        self._profile = profile
        self._client = client
        self._owns_client = owns_client
        self._auth = auth

    def close(self) -> None:
        """Close the SDK transport only when this model created it."""
        if self._owns_client:
            self._client.close()
        if isinstance(self._auth, ManagedIdentityAuth):
            self._auth.close()

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        schema_name: str = "output",
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> ModelResponse:
        """Complete a bounded chat request and emit content-free telemetry, section 6.7."""
        with _model_call(self._role) as telemetry:
            response = self._complete(
                messages,
                tools=tools,
                response_schema=response_schema,
                schema_name=schema_name,
                timeout_seconds=timeout_seconds,
                max_output_tokens=max_output_tokens,
            )
            telemetry.record(response.model, response.input_tokens, response.output_tokens)
            return response

    def _complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        response_schema: dict[str, Any] | None = None,
        schema_name: str = "output",
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> ModelResponse:
        """Complete a bounded chat request under section 4.10."""
        if (
            self._profile.operation != "chat-tools-structured"
            or not isinstance(messages, list)
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
            or not isinstance(max_output_tokens, int)
            or isinstance(max_output_tokens, bool)
            or max_output_tokens <= 0
        ):
            raise ModelCallError("model-rejected")
        try:
            request_tools = deepcopy(tools)
            if request_tools is not None:
                for tool in request_tools:
                    function = tool["function"]
                    check_schema(function["parameters"], self._profile)
                    function["parameters"] = request_schema(function["parameters"], self._profile)
            request_response_schema = None
            if response_schema is not None:
                check_schema(response_schema, self._profile)
                request_response_schema = request_schema(response_schema, self._profile)
        except (KeyError, TypeError, ValueError):
            raise ModelCallError("model-rejected") from None
        request: dict[str, Any] = {
            "model": self._role.model,
            "messages": messages,
            self._profile.output_limit_parameter or "max_tokens": min(
                max_output_tokens, self._role.max_output_tokens
            ),
        }
        if self._role.temperature is not None:
            request["temperature"] = self._role.temperature
        if request_tools is not None:
            request["tools"] = request_tools
            request["parallel_tool_calls"] = self._profile.parallel_tool_calls
        if request_response_schema is not None:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "schema": request_response_schema,
                    "strict": True,
                },
            }
        input_estimate = _token_estimate({"messages": messages, "tools": tools})
        output_estimate = min(max_output_tokens, self._role.max_output_tokens)
        timeout = min(timeout_seconds, self._role.timeout_seconds)
        started = time.monotonic()
        response = self._request_chat(request, timeout, started, input_estimate, output_estimate)
        try:
            choice = response.choices[0]
            message = choice.message
            if message.refusal or choice.finish_reason == "content_filter":
                input_tokens = _usage(response, "prompt_tokens")
                output_tokens = _usage(response, "completion_tokens")
                raise ModelCallError(
                    "model-refused",
                    input_tokens + output_tokens,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            if choice.finish_reason == "length":
                input_tokens = _usage(response, "prompt_tokens")
                output_tokens = _usage(response, "completion_tokens")
                raise ModelCallError(
                    "output-truncated",
                    input_tokens + output_tokens,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                )
            calls = tuple(
                (call.id, call.function.name, call.function.arguments)
                for call in (message.tool_calls or [])
            )
            return ModelResponse(
                content=message.content if isinstance(message.content, str) else None,
                tool_calls=calls,
                finish_reason=choice.finish_reason,
                model=response.model or self._role.model,
                input_tokens=_usage(response, "prompt_tokens"),
                output_tokens=_usage(response, "completion_tokens"),
            )
        except ModelCallError:
            raise
        except (AttributeError, IndexError, TypeError, ValueError):
            raise ModelCallError("model-unavailable") from None

    def _request_chat(
        self,
        request: dict[str, Any],
        timeout: float,
        started: float,
        input_estimate: int,
        output_estimate: int,
    ) -> Any:
        for attempt in range(2):
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise ModelCallError("model-unavailable")
            try:
                return self._client.chat.completions.create(**request, timeout=remaining)
            except APITimeoutError as error:
                if isinstance(error.__cause__, (httpx.ConnectTimeout, httpx.PoolTimeout)):
                    raise ModelCallError("model-unavailable") from None
                raise ModelCallError(
                    "model-timeout",
                    input_estimate + output_estimate,
                    input_tokens=input_estimate,
                    output_tokens=output_estimate,
                ) from None
            except APIConnectionError:
                raise ModelCallError("model-unavailable") from None
            except ContentFreeError:
                raise ModelCallError("model-unavailable") from None
            except APIStatusError as error:
                outcome = _status_error(error)
                if error.status_code != 429:
                    raise outcome from None
                if attempt:
                    raise ModelCallError("model-unavailable") from None
                delay = min(_retry_after(error.response.headers.get("retry-after")), remaining)
                if delay:
                    time.sleep(delay)
        raise ModelCallError("model-unavailable")


class EmbeddingModel:
    """Bounded embeddings client under sections 4.10 and 4.12."""

    def __init__(
        self,
        role: ModelRole,
        profile: ClientProfile,
        client: OpenAI,
        *,
        owns_client: bool,
        auth: httpx.Auth | None,
    ) -> None:
        self._role = role
        self._profile = profile
        self._client = client
        self._owns_client = owns_client
        self._auth = auth
        self.reported_model = role.reported_model

    def close(self) -> None:
        """Close the SDK transport only when this model created it."""
        if self._owns_client:
            self._client.close()
        if isinstance(self._auth, ManagedIdentityAuth):
            self._auth.close()

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed bounded text and emit content-free telemetry, section 6.7."""
        with _model_call(self._role) as telemetry:
            return self._embed(texts, telemetry)

    def _embed(self, texts: list[str], telemetry: _CallTelemetry) -> list[list[float]]:
        """Embed one to 64 texts and validate vectors under section 4.10."""
        if (
            self._role.dimensions is None
            or not isinstance(texts, list)
            or not 1 <= len(texts) <= 64
            or any(not isinstance(text, str) for text in texts)
        ):
            raise ModelCallError("model-rejected")
        input_estimate = _token_estimate(texts)
        started = time.monotonic()
        timeout = self._role.timeout_seconds
        response: Any = None
        for attempt in range(2):
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                raise ModelCallError("model-unavailable")
            try:
                request: dict[str, Any] = {
                    "model": self._role.model,
                    "input": texts,
                    "timeout": remaining,
                }
                if self._profile.dimensions_parameter:
                    request["dimensions"] = self._role.dimensions
                response = self._client.embeddings.create(**request)
                break
            except APITimeoutError as error:
                if isinstance(error.__cause__, (httpx.ConnectTimeout, httpx.PoolTimeout)):
                    raise ModelCallError("model-unavailable") from None
                raise ModelCallError("model-timeout", input_estimate) from None
            except APIConnectionError:
                raise ModelCallError("model-unavailable") from None
            except ContentFreeError:
                raise ModelCallError("model-unavailable") from None
            except APIStatusError as error:
                if error.status_code != 429:
                    raise _status_error(error) from None
                if attempt:
                    raise ModelCallError("model-unavailable") from None
                delay = min(_retry_after(error.response.headers.get("retry-after")), remaining)
                if delay:
                    time.sleep(delay)
        if response is None:
            raise ModelCallError("model-unavailable")
        telemetry.record(
            getattr(response, "model", None) or self._role.model,
            _usage(response, "prompt_tokens"),
            0,
        )
        self.reported_model = getattr(response, "model", None) or self._role.model
        try:
            vectors = [item.embedding for item in response.data]
            if len(vectors) != len(texts) or any(
                len(vector) != self._role.dimensions
                or any(not math.isfinite(value) for value in vector)
                for vector in vectors
            ):
                raise ValueError
            return vectors
        except (AttributeError, TypeError, ValueError):
            raise ModelCallError("model-unavailable") from None


def create_chat_model(
    role: ModelRole,
    profile: ClientProfile,
    *,
    token_path: str | Path | None = None,
    ca_file: str | Path | None = None,
    client_id: str | None = None,
    http_client: httpx.Client | None = None,
) -> ChatModel:
    """Create a chat client for a configured role under sections 4.10 and 15.4."""
    if role.profile != profile.name or profile.operation != "chat-tools-structured":
        raise ValueError("Model role and client profile do not match")
    client, owns, auth = _openai_client(role, token_path, ca_file, client_id, http_client)
    return ChatModel(role, profile, client, owns_client=owns, auth=auth)


def create_embedding_model(
    role: ModelRole,
    profile: ClientProfile,
    *,
    token_path: str | Path | None = None,
    ca_file: str | Path | None = None,
    client_id: str | None = None,
    http_client: httpx.Client | None = None,
) -> EmbeddingModel:
    """Create an embeddings client for a configured role under sections 4.10 and 15.4."""
    if role.profile != profile.name or profile.operation != "embeddings" or role.dimensions is None:
        raise ValueError("Model role and client profile do not match")
    client, owns, auth = _openai_client(role, token_path, ca_file, client_id, http_client)
    return EmbeddingModel(role, profile, client, owns_client=owns, auth=auth)


def _openai_client(
    role: ModelRole,
    token_path: str | Path | None,
    ca_file: str | Path | None,
    client_id: str | None,
    http_client: httpx.Client | None,
) -> tuple[OpenAI, bool, httpx.Auth | None]:
    auth: httpx.Auth | None = None
    if role.authentication == "service-account-token":
        if token_path is None:
            raise ValueError("An audience-bound model token path is required")
        auth = ProjectedTokenAuth(token_path)
    elif role.authentication == "managed-identity":
        if not client_id:
            raise ValueError("A managed-identity client ID is required")
        auth = ManagedIdentityAuth(client_id)
    owns_http_client = http_client is None
    if http_client is None:
        verify: ssl.SSLContext | bool = (
            ssl.create_default_context(cafile=str(ca_file)) if ca_file is not None else True
        )
        http_client = httpx.Client(
            auth=auth,
            verify=verify,
            follow_redirects=False,
            trust_env=False,
        )
    elif auth is not None:
        http_client.auth = auth
    http_client.follow_redirects = False
    sdk_client = OpenAI(
        api_key="not-used",
        base_url=role.endpoint,
        max_retries=0,
        timeout=role.timeout_seconds,
        http_client=http_client,
    )
    return sdk_client, owns_http_client, auth


class ModelClientSettings(TypedDict):
    token_path: str | None
    ca_file: str | None
    client_id: str | None


def model_settings_from_environment() -> ModelClientSettings:
    """Return model client settings under section 13.2."""
    return {
        "token_path": os.environ.get("MODEL_TOKEN_FILE"),
        "ca_file": os.environ.get("MODEL_CA_FILE"),
        "client_id": os.environ.get("MODEL_CLIENT_ID"),
    }


def _status_error(error: APIStatusError) -> ModelCallError:
    """Map endpoint status codes without exposing endpoint response content."""
    if error.status_code in {400, 404, 422}:
        return ModelCallError("model-rejected")
    return ModelCallError("model-unavailable")


def _retry_after(value: str | None) -> float:
    if value is None:
        return 0
    try:
        return max(0, float(value))
    except ValueError:
        try:
            retry_at = parsedate_to_datetime(value)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=UTC)
            return max(0, (retry_at - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def _usage(response: Any, name: str) -> int:
    value = getattr(response.usage, name, 0) if response.usage is not None else 0
    return value if isinstance(value, int) and value >= 0 else 0


def _token_estimate(value: Any) -> int:
    return math.ceil(len(canonical_json(value).decode("utf-8")) / 4)
