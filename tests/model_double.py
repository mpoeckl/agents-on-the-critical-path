"""Deterministic OpenAI-compatible test endpoint for model access tests."""

import hashlib
import json
import math
import re
from collections import deque
from dataclasses import dataclass
from typing import Any

import httpx


@dataclass(frozen=True)
class ToolCalls:
    calls: list[tuple[str, dict[str, Any] | str]]


@dataclass(frozen=True)
class Content:
    value: str


@dataclass(frozen=True)
class Refusal:
    pass


@dataclass(frozen=True)
class Truncated:
    pass


@dataclass(frozen=True)
class Status:
    code: int
    retry_after: str | None = None


@dataclass(frozen=True)
class Stopped:
    pass


class ScriptedModel:
    """Serve queued chat outcomes and deterministic word-based embeddings."""

    def __init__(self, model_name: str = "test-model") -> None:
        self.model_name = model_name
        self.requests: list[dict[str, Any]] = []
        self._answers: deque[ToolCalls | Content | Refusal | Truncated | Status | Stopped] = deque()

    def queue(self, *answers: ToolCalls | Content | Refusal | Truncated | Status | Stopped) -> None:
        self._answers.extend(answers)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=self.transport())

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        if request.url.path.endswith("/chat/completions"):
            return self._chat(request, body)
        if request.url.path.endswith("/embeddings"):
            return self._embeddings(body)
        return httpx.Response(404, json={"error": {"message": "unknown endpoint"}})

    def _chat(self, request: httpx.Request, body: dict[str, Any]) -> httpx.Response:
        if not self._answers:
            return httpx.Response(500, json={"error": {"message": "unexpected request"}})
        answer = self._answers.popleft()
        if isinstance(answer, Stopped):
            raise httpx.ConnectError("scripted endpoint stopped", request=request)
        if isinstance(answer, Status):
            headers = {"Retry-After": answer.retry_after} if answer.retry_after else None
            return httpx.Response(answer.code, headers=headers, json={"error": {"message": "test"}})
        message: dict[str, Any] = {"role": "assistant", "content": None}
        finish_reason = "stop"
        if isinstance(answer, ToolCalls):
            finish_reason = "tool_calls"
            message["tool_calls"] = [
                {
                    "id": f"call-{index}",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": arguments
                        if isinstance(arguments, str)
                        else json.dumps(arguments),
                    },
                }
                for index, (name, arguments) in enumerate(answer.calls)
            ]
        elif isinstance(answer, Content):
            message["content"] = answer.value
        elif isinstance(answer, Refusal):
            message["refusal"] = "scripted refusal"
        elif isinstance(answer, Truncated):
            finish_reason = "length"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": self.model_name,
                "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15},
            },
        )

    def _embeddings(self, body: dict[str, Any]) -> httpx.Response:
        texts = body["input"]
        if isinstance(texts, str):
            texts = [texts]
        data = [
            {"object": "embedding", "index": index, "embedding": _word_embedding(text)}
            for index, text in enumerate(texts)
        ]
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": data,
                "model": self.model_name,
                "usage": {"prompt_tokens": 1, "total_tokens": 1},
            },
        )


def _word_embedding(text: str) -> list[float]:
    vector = [0.0] * 384
    for word in re.findall(r"\w+", text.lower()):
        seed = hashlib.sha256(word.encode()).digest()
        for block in range(12):
            values = hashlib.sha256(seed + block.to_bytes(2, "big")).digest()
            offset = block * 32
            for index, value in enumerate(values):
                vector[offset + index] += (value - 127.5) / 127.5
    norm = math.sqrt(sum(value * value for value in vector))
    return [value / norm for value in vector] if norm else vector
