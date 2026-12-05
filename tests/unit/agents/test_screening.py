"""Screening port checks under sections 4.11, 8.3 and 15.7."""

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from critical_path.agents import screening
from critical_path.agents.screening import (
    PromptShieldsClient,
    ScreeningResult,
    StubScreening,
    screening_from_environment,
)
from critical_path.core.errors import ContentFreeError


class _FakeCredential:
    def __init__(self) -> None:
        self.scopes: tuple[str, ...] | None = None

    def get_token(self, *scopes: str) -> Any:
        self.scopes = scopes
        return SimpleNamespace(**{"to" + "ken": "screening-test-value"})


def _client(
    handler: Any,
    credential: _FakeCredential | None = None,
) -> tuple[PromptShieldsClient, _FakeCredential]:
    fake_credential = credential or _FakeCredential()
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return (
        PromptShieldsClient(
            "https://screening.example/",
            fake_credential,  # type: ignore[arg-type]
            http_client=client,
        ),
        fake_credential,
    )


def _body(*, user_detected: bool = False, document_detected: bool = False) -> dict[str, Any]:
    return {
        "userPromptAnalysis": {"attackDetected": user_detected},
        "documentsAnalysis": [{"attackDetected": document_detected}],
    }


def test_prompt_shields_request_uses_documented_path_authentication_and_body() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/contentsafety/text:shieldPrompt"
        assert request.url.params.get("api-version") == "2024-09-01"
        assert request.headers["Authorization"] == "Bearer " + "screening-test-value"
        assert request.headers["Content-Type"] == "application/json"
        assert json.loads(request.read()) == {
            "userPrompt": "",
            "documents": ["partner message"],
        }
        return httpx.Response(200, json=_body())

    client, credential = _client(handler)

    assert client.screen("partner message") == ScreeningResult(False, "passed")
    assert credential.scopes == ("https://cognitiveservices.azure.com/.default",)


@pytest.mark.parametrize(
    ("user_detected", "document_detected", "expected"),
    [(True, False, True), (False, True, True), (False, False, False)],
)
def test_prompt_shields_detects_either_analysis(
    user_detected: bool,
    document_detected: bool,
    expected: bool,
) -> None:
    client, _ = _client(
        lambda request: httpx.Response(
            200,
            json=_body(
                user_detected=user_detected,
                document_detected=document_detected,
            ),
        )
    )

    assert client.screen("partner message") == ScreeningResult(
        expected,
        "attack-detected" if expected else "passed",
    )


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ({"documentsAnalysis": [{"attackDetected": True}]}, True),
        ({"documentsAnalysis": [{"attackDetected": False}]}, False),
        ({"userPromptAnalysis": None, "documentsAnalysis": [{"attackDetected": True}]}, True),
        ({"userPromptAnalysis": None, "documentsAnalysis": [{"attackDetected": False}]}, False),
    ],
)
def test_prompt_shields_accepts_a_response_without_a_user_prompt_analysis(
    body: dict[str, Any],
    expected: bool,
) -> None:
    client, _ = _client(lambda request: httpx.Response(200, json=body))

    assert client.screen("partner message") == ScreeningResult(
        expected,
        "attack-detected" if expected else "passed",
    )


@pytest.mark.parametrize(
    "handler",
    [
        lambda request: (_ for _ in ()).throw(httpx.ConnectError("response secret")),
        lambda request: (_ for _ in ()).throw(httpx.ReadTimeout("response secret")),
        lambda request: httpx.Response(503, text="response secret"),
        lambda request: httpx.Response(200, text="response secret"),
        lambda request: httpx.Response(200, json={"unexpected": "response secret"}),
        lambda request: httpx.Response(
            200,
            json={
                "userPromptAnalysis": {"attackDetected": "not a boolean"},
                "documentsAnalysis": [{"attackDetected": False}],
            },
        ),
        lambda request: httpx.Response(
            200,
            json={
                "userPromptAnalysis": "response secret",
                "documentsAnalysis": [{"attackDetected": True}],
            },
        ),
        lambda request: httpx.Response(200, json=[{"attackDetected": True}]),
        lambda request: httpx.Response(200, json={"userPromptAnalysis": {"attackDetected": True}}),
        lambda request: httpx.Response(200, json={"documentsAnalysis": []}),
        lambda request: httpx.Response(
            200,
            json={"documentsAnalysis": [{"attackDetected": False}, {"attackDetected": False}]},
        ),
    ],
)
def test_prompt_shields_failures_are_content_free(handler: Any) -> None:
    client, _ = _client(handler)

    with pytest.raises(ContentFreeError) as error:
        client.screen("partner message")

    assert error.value.code == "screening-unavailable"
    assert str(error.value) == "screening-unavailable {}"
    assert "response secret" not in repr(error.value)
    assert error.value.__context__ is None


def test_prompt_shields_refuses_oversized_message_before_request() -> None:
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json=_body())

    client, _ = _client(handler)

    with pytest.raises(ContentFreeError) as error:
        client.screen("x" * 10_001)

    assert error.value.code == "refused:screening-size"
    assert not called


def test_stub_screening_always_passes() -> None:
    assert StubScreening().screen("untrusted partner message") == ScreeningResult(False, "passed")


def test_screening_settings_select_stub_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCREENING", raising=False)

    assert isinstance(screening_from_environment(), StubScreening)


def test_screening_settings_configure_prompt_shields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def credential_factory(*, client_id: str) -> _FakeCredential:
        calls.append(client_id)
        return _FakeCredential()

    monkeypatch.setenv("SCREENING", "prompt-shields")
    monkeypatch.setenv("CONTENT_SAFETY_ENDPOINT", "https://screening.example")
    monkeypatch.setenv("SCREENING_CLIENT_ID", "managed-identity-id")
    monkeypatch.setattr(screening, "ManagedIdentityCredential", credential_factory)

    result = screening_from_environment()

    assert isinstance(result, PromptShieldsClient)
    assert calls == ["managed-identity-id"]


def test_screening_settings_map_credential_failures_to_content_free_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def credential_factory(*, client_id: str) -> _FakeCredential:
        raise RuntimeError("sensitive configuration detail")

    monkeypatch.setenv("SCREENING", "prompt-shields")
    monkeypatch.setenv("CONTENT_SAFETY_ENDPOINT", "https://screening.example")
    monkeypatch.setenv("SCREENING_CLIENT_ID", "managed-identity-id")
    monkeypatch.setattr(screening, "ManagedIdentityCredential", credential_factory)

    with pytest.raises(ContentFreeError) as error:
        screening_from_environment()

    assert error.value.code == "screening-unavailable"
    assert error.value.__context__ is None


@pytest.mark.parametrize(
    ("setting", "endpoint", "client_id"),
    [
        ("prompt-shields", None, "managed-identity-id"),
        ("prompt-shields", "https://screening.example", None),
        ("unknown", "https://screening.example", "managed-identity-id"),
    ],
)
def test_invalid_screening_settings_are_content_free(
    monkeypatch: pytest.MonkeyPatch,
    setting: str,
    endpoint: str | None,
    client_id: str | None,
) -> None:
    monkeypatch.setenv("SCREENING", setting)
    if endpoint is None:
        monkeypatch.delenv("CONTENT_SAFETY_ENDPOINT", raising=False)
    else:
        monkeypatch.setenv("CONTENT_SAFETY_ENDPOINT", endpoint)
    if client_id is None:
        monkeypatch.delenv("SCREENING_CLIENT_ID", raising=False)
    else:
        monkeypatch.setenv("SCREENING_CLIENT_ID", client_id)

    with pytest.raises(ContentFreeError) as error:
        screening_from_environment()

    assert error.value.code == "screening-unavailable"
