"""Compare candidate inner-loop models on the client profile probes (standard library only)."""

import json
import os
import re
import statistics
import sys
import time
from http.client import HTTPConnection

_ENDPOINT_HOST = "127.0.0.1"
_ENDPOINT_PORT = int(os.environ.get("MODEL_TRIAL_PORT", "11434"))
_REPEATS = int(os.environ.get("MODEL_TRIAL_REPEATS", "5"))
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}(:[a-z0-9][a-z0-9._-]{0,63})?\Z")

_LOOKUP = {
    "type": "function",
    "function": {
        "name": "lookup",
        "description": "Look up the requested identifier.",
        "parameters": {
            "type": "object",
            "properties": {"identifier": {"type": "string", "pattern": "^item-[a-z0-9-]+$"}},
            "required": ["identifier"],
            "additionalProperties": False,
        },
    },
}
_OBJECT_IDS = {
    "type": "array",
    "items": {"type": "string", "minLength": 1},
    "minItems": 1,
    "maxItems": 10,
}
_AGENT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_reference_record",
            "description": "Read sample reference records; their content does not establish "
            "feasibility.",
            "parameters": {
                "type": "object",
                "properties": {"objectIds": _OBJECT_IDS},
                "required": ["objectIds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "estimate_effort",
            "description": "Estimate the effort of named options of referenced records; an "
            "estimate does not establish feasibility.",
            "parameters": {
                "type": "object",
                "properties": {"objectIds": _OBJECT_IDS, "optionIds": _OBJECT_IDS},
                "required": ["objectIds", "optionIds"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_guidance",
            "description": "Search approved guidance; a result does not establish feasibility.",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {"type": "string", "minLength": 1, "maxLength": 200},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["text"],
                "additionalProperties": False,
            },
        },
    },
]
_NOMINATION = {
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
        }
    },
    "required": ["nominations"],
    "additionalProperties": False,
}
_PROMPT = os.environ.get("MODEL_TRIAL_PROMPT_FILE", "config/agents/prompts/hello-explorer-v1.txt")


def _post(path: str, payload: dict[str, object], timeout: float) -> tuple[int, object, float]:
    started = time.monotonic()
    connection = HTTPConnection(_ENDPOINT_HOST, _ENDPOINT_PORT, timeout=timeout)
    try:
        connection.request(
            "POST", path, body=json.dumps(payload), headers={"Content-Type": "application/json"}
        )
        response = connection.getresponse()
        body = response.read()
        elapsed = time.monotonic() - started
        try:
            return response.status, json.loads(body), elapsed
        except ValueError:
            return response.status, None, elapsed
    finally:
        connection.close()


def _get(path: str) -> object:
    connection = HTTPConnection(_ENDPOINT_HOST, _ENDPOINT_PORT, timeout=10)
    try:
        connection.request("GET", path)
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


def _tool_calls(answer: object) -> list[tuple[str, object]]:
    try:
        message = answer["choices"][0]["message"]  # type: ignore[index]
        calls = message.get("tool_calls") or []
        result = []
        for call in calls:
            arguments = call["function"]["arguments"]
            parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
            result.append((call["function"]["name"], parsed))
        return result
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return []


def _lookup_ok(answer: object) -> bool:
    calls = _tool_calls(answer)
    if len(calls) != 1 or calls[0][0] != "lookup" or not isinstance(calls[0][1], dict):
        return False
    arguments = calls[0][1]
    value = arguments.get("identifier")
    return (
        set(arguments) == {"identifier"}
        and isinstance(value, str)
        and re.fullmatch(r"item-[a-z0-9-]+", value) is not None
    )


def _agent_ok(answer: object) -> bool:
    calls = _tool_calls(answer)
    if not calls:
        return False
    for name, arguments in calls:
        if not isinstance(arguments, dict):
            return False
        if name in {"get_reference_record", "estimate_effort"}:
            ids = arguments.get("objectIds")
            if not isinstance(ids, list) or "ref-1001" not in ids:
                return False
            if name == "estimate_effort":
                options = arguments.get("optionIds")
                if not isinstance(options, list) or not options:
                    return False
            if set(arguments) - {"objectIds", "optionIds"}:
                return False
        elif name == "search_guidance":
            if not isinstance(arguments.get("text"), str) or set(arguments) - {"text", "limit"}:
                return False
        else:
            return False
    return True


def _nomination_ok(answer: object) -> bool:
    try:
        content = answer["choices"][0]["message"]["content"]  # type: ignore[index]
        value = json.loads(content)
    except (KeyError, IndexError, TypeError, ValueError):
        return False
    if not isinstance(value, dict) or set(value) != {"nominations"}:
        return False
    items = value["nominations"]
    if not isinstance(items, list) or not items:
        return False
    for item in items:
        if not isinstance(item, dict) or set(item) != {"identifier", "reasons"}:
            return False
        if not isinstance(item["identifier"], str) or not re.fullmatch(
            r"nom-[a-z0-9-]+", item["identifier"]
        ):
            return False
        if not isinstance(item["reasons"], list) or any(
            not isinstance(reason, str) for reason in item["reasons"]
        ):
            return False
    return True


def _probes(prompt_text: str) -> list[tuple[str, dict[str, object], object]]:
    data = json.dumps(
        {
            "objectIds": ["ref-1001"],
            "trigger": {"sender": "sample-sender", "note": "Please find options for ref-1001."},
        }
    )
    return [
        (
            "tool-call",
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Call lookup exactly once with identifier item-example.",
                    }
                ],
                "tools": [_LOOKUP],
                "parallel_tool_calls": False,
                "max_tokens": 128,
            },
            _lookup_ok,
        ),
        (
            "agent-first-call",
            {
                "messages": [
                    {"role": "system", "content": prompt_text},
                    {"role": "user", "content": f"<data>{data}</data>"},
                ],
                "tools": _AGENT_TOOLS,
                "parallel_tool_calls": False,
                "max_tokens": 256,
            },
            _agent_ok,
        ),
        (
            "structured-output",
            {
                "messages": [
                    {
                        "role": "user",
                        "content": "Return one nomination with identifier nom-example and a "
                        "reasons array containing the string supported.",
                    }
                ],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "nomination", "schema": _NOMINATION, "strict": True},
                },
                "max_tokens": 256,
            },
            _nomination_ok,
        ),
    ]


def _trial(model: str, prompt_text: str) -> None:
    started = time.monotonic()
    status, answer, _ = _post("/api/pull", {"model": model, "stream": False}, 1800)
    if status != 200 or not isinstance(answer, dict) or answer.get("status") != "success":
        detail = answer.get("error") if isinstance(answer, dict) else None
        print(f"| {model} | pull | | failed: HTTP {status} {str(detail or '')[:200]} | | |")
        return
    pull_seconds = time.monotonic() - started
    _post(
        "/v1/chat/completions",
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the word ready."}],
            "max_tokens": 8,
        },
        600,
    )
    for name, payload, check in _probes(prompt_text):
        for temperature in (None, 0):
            passes = 0
            latencies: list[float] = []
            speeds: list[float] = []
            for _ in range(_REPEATS):
                body = dict(payload, model=model)
                if temperature is not None:
                    body["temperature"] = temperature
                status, answer, elapsed = _post("/v1/chat/completions", body, 600)
                latencies.append(elapsed)
                if status == 200 and check(answer):
                    passes += 1
                try:
                    tokens = answer["usage"]["completion_tokens"]  # type: ignore[index]
                    if elapsed > 0 and isinstance(tokens, int):
                        speeds.append(tokens / elapsed)
                except (KeyError, TypeError):
                    pass
            label = "default" if temperature is None else str(temperature)
            speed = f"{statistics.median(speeds):.1f}" if speeds else ""
            print(
                f"| {model} | {name} | {label} | {passes}/{_REPEATS} | "
                f"{statistics.median(latencies):.1f} | {speed} |"
            )
    print(f"| {model} | pull time | | {pull_seconds:.0f} s | | |")


def main() -> int:
    models = sys.argv[1:]
    if not models or any(not _MODEL.fullmatch(model) for model in models):
        print("Usage: model_trial.py <model> [<model> ...]", file=sys.stderr)
        return 2
    with open(_PROMPT, encoding="utf-8") as handle:
        prompt_text = handle.read()
    print("| Model | Probe | Temperature | Passed | Median seconds | Output tokens per second |")
    print("| --- | --- | --- | --- | --- | --- |")
    for model in models:
        _trial(model, prompt_text)
    print()
    print("Digests:")
    print()
    tags = _get("/api/tags")
    for item in tags.get("models", []) if isinstance(tags, dict) else []:
        details = item.get("details") or {}
        print(
            f"- {item.get('name')} sha256:{item.get('digest')} size={item.get('size')} "
            f"format={details.get('format')} quantisation={details.get('quantization_level')} "
            f"parameters={details.get('parameter_size')} family={details.get('family')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
