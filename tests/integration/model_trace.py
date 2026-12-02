"""Synthetic evaluation model-call artefacts, separate from section 6.7 telemetry."""

import json
from collections.abc import Callable
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any

import httpx

_run_label: ContextVar[str] = ContextVar("evaluation_run_label", default="setup")


def current_run_label() -> str:
    """Identify the currently seeded synthetic evaluation run, section 14.3."""
    return _run_label.get()


def set_run_label(label: str) -> Token[str]:
    """Set the current synthetic run label for model-call tracing, section 14.3."""
    return _run_label.set(label)


def reset_run_label(token: Token[str]) -> None:
    """Restore the label after the synthetic run, section 14.3."""
    _run_label.reset(token)


def trace_response(path: Path, run_label: Callable[[], str]) -> Callable[[httpx.Response], None]:
    """Record each synthetic chat response without changing its body, section 14.3."""
    last_label: str | None = None
    call_number = 0

    def record(response: httpx.Response) -> None:
        nonlocal last_label, call_number
        if not response.request.url.path.endswith("/chat/completions"):
            return
        label = run_label()
        if label != last_label:
            call_number = 0
            last_label = label
        call_number += 1
        request = json.loads(response.request.content)
        response.read()
        result = response.json()
        choice = (result.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        messages = request.get("messages") or []
        last = messages[-1] if messages else {}
        response_format = request.get("response_format") or {}
        entry: dict[str, Any] = {
            "run": label,
            "call": call_number,
            "model": request.get("model"),
            "tools": [tool.get("function", {}).get("name") for tool in request.get("tools") or []],
            "response_format": (response_format.get("json_schema") or {}).get("name"),
            "message_count": len(messages),
            "last_message": {"role": last.get("role"), "content": last.get("content")},
            "status": response.status_code,
            "finish_reason": choice.get("finish_reason"),
            "content": message.get("content"),
            "tool_calls": [
                {
                    "name": call.get("function", {}).get("name"),
                    "arguments": call.get("function", {}).get("arguments"),
                }
                for call in message.get("tool_calls") or []
            ],
            "usage": result.get("usage"),
        }
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry, ensure_ascii=False) + "\n")

    return record


def traced_http_client(path: Path, run_label: Callable[[], str]) -> httpx.Client:
    """Create a client tracing synthetic model calls, never telemetry, section 14.3."""
    return httpx.Client(
        event_hooks={"response": [trace_response(path, run_label)]}, trust_env=False
    )
