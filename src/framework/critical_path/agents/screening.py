"""Screen partner messages before model access under sections 4.11 and 8.3."""

import os
from contextlib import suppress
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx
from azure.core.credentials import TokenCredential
from azure.identity import ManagedIdentityCredential

from critical_path.core.errors import ContentFreeError

_PROMPT_SHIELDS_SCOPE = "https://cognitiveservices.azure.com/.default"
_PROMPT_SHIELDS_API_VERSION = "2024-09-01"
_MAX_SCREENING_CHARACTERS = 10_000
_SCREENING_UNAVAILABLE = "screening-unavailable"
_SCREENING_SIZE_REFUSED = "refused:screening-size"


@dataclass(frozen=True, slots=True)
class ScreeningResult:
    """A content-free screening outcome under section 4.11."""

    detected: bool
    outcome: Literal["passed", "attack-detected"]

    def __post_init__(self) -> None:
        if (
            not isinstance(self.detected, bool)
            or self.outcome not in ("passed", "attack-detected")
            or self.detected != (self.outcome == "attack-detected")
        ):
            raise ValueError("Invalid screening result")


class ScreeningPort(Protocol):
    """Screen a partner message before any model reads it under section 4.11."""

    def screen(self, text: str) -> ScreeningResult:
        """Return the screening outcome without establishing trust."""


class StubScreening:
    """Report no detected attack in Tier 0 under section 15.7."""

    def screen(self, text: str) -> ScreeningResult:
        """Return passed without calling a screening service under section 15.7."""
        return ScreeningResult(detected=False, outcome="passed")


class PromptShieldsClient:
    """Call the Prompt Shields REST API before model access under sections 4.11 and 8.3."""

    def __init__(
        self,
        endpoint: str,
        credential: TokenCredential,
        *,
        http_client: httpx.Client | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._credential = credential
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    def screen(self, text: str) -> ScreeningResult:
        """Screen one message and map failures to content-free outcomes under section 4.11."""
        if len(text) > _MAX_SCREENING_CHARACTERS:
            raise ContentFreeError(_SCREENING_SIZE_REFUSED)

        detected: bool | None = None
        with suppress(Exception):
            token = self._credential.get_token(_PROMPT_SHIELDS_SCOPE).token
            if not isinstance(token, str) or not token:
                raise ValueError
            url = (
                f"{self._endpoint}/contentsafety/text:shieldPrompt"
                f"?api-version={_PROMPT_SHIELDS_API_VERSION}"
            )
            headers = {"Authorization": "Bearer " + token}
            body = {"userPrompt": "", "documents": [text]}
            if self._http_client is None:
                response = httpx.post(
                    url,
                    json=body,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
            else:
                response = self._http_client.post(
                    url,
                    json=body,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
            if response.status_code != 200:
                raise ValueError
            response_body = response.json()
            if not isinstance(response_body, dict):
                raise ValueError
            documents_analysis = response_body.get("documentsAnalysis")
            if (
                not isinstance(documents_analysis, list)
                or len(documents_analysis) != 1
                or not isinstance(documents_analysis[0], dict)
                or not isinstance(documents_analysis[0].get("attackDetected"), bool)
            ):
                raise ValueError
            # The message is sent as a document with an empty user prompt. The service may omit
            # the user prompt analysis for an empty prompt; an analysis it returns must be valid.
            user_analysis = response_body.get("userPromptAnalysis")
            user_detected = False
            if user_analysis is not None:
                if not isinstance(user_analysis, dict) or not isinstance(
                    user_analysis.get("attackDetected"), bool
                ):
                    raise ValueError
                user_detected = user_analysis["attackDetected"]
            detected = user_detected or documents_analysis[0]["attackDetected"]

        if detected is None:
            raise ContentFreeError(_SCREENING_UNAVAILABLE)
        return ScreeningResult(
            detected=detected,
            outcome="attack-detected" if detected else "passed",
        )


def screening_from_environment() -> ScreeningPort:
    """Select the Tier 0 stub or managed-identity client under sections 4.11 and 15.7."""
    setting = os.environ.get("SCREENING", "stub")
    if setting == "stub":
        return StubScreening()
    if setting == "prompt-shields":
        endpoint = os.environ.get("CONTENT_SAFETY_ENDPOINT")
        client_id = os.environ.get("SCREENING_CLIENT_ID")
        if not endpoint or not client_id:
            raise ContentFreeError(_SCREENING_UNAVAILABLE)
        credential: TokenCredential | None = None
        with suppress(Exception):
            credential = ManagedIdentityCredential(client_id=client_id)
        if credential is None:
            raise ContentFreeError(_SCREENING_UNAVAILABLE)
        return PromptShieldsClient(endpoint, credential)
    raise ContentFreeError(_SCREENING_UNAVAILABLE)
