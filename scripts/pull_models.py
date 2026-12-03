#!/usr/bin/env python3
"""Pull and verify deployment-pinned Ollama models using the standard library."""

import contextlib
import json
import os
import re
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_SCALAR = re.compile(r"[A-Za-z0-9._:-]+\Z")


def _deployment_models(path: Path) -> list[tuple[str, str]]:
    """Read model references and pins for local-inner-loop from the register."""
    entries: list[dict[str, object]] = []
    current: dict[str, object] | None = None
    in_models = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line == "models:":
            in_models = True
            continue
        if in_models and line and not line[0].isspace():
            break
        if not in_models:
            continue
        if line.startswith("  - model: "):
            current = {"model": line.removeprefix("  - model: ").strip()}
            entries.append(current)
        elif current is not None and line.startswith("    "):
            key, separator, value = line.strip().partition(":")
            if not separator:
                raise ValueError
            if key == "digest":
                current[key] = value.strip()
            elif key == "deployments":
                match = re.fullmatch(r"\[([^\]]*)\]", value.strip())
                if match is None:
                    raise ValueError
                current[key] = tuple(item.strip() for item in match.group(1).split(","))
    if not in_models:
        raise ValueError
    selected: list[tuple[str, str]] = []
    for entry in entries:
        model = entry.get("model")
        deployments = entry.get("deployments")
        if not isinstance(model, str) or not isinstance(deployments, tuple):
            raise ValueError
        # Only models of the inner loop are pulled here. Models of other deployments may be
        # pinned by revision or version, or be managed by a service without a digest.
        if "local-inner-loop" not in deployments:
            continue
        digest = entry.get("digest")
        if (
            not _SCALAR.fullmatch(model)
            or not isinstance(digest, str)
            or not digest.startswith("sha256:")
            or not _DIGEST.fullmatch(digest.removeprefix("sha256:"))
        ):
            raise ValueError
        selected.append((model, digest.removeprefix("sha256:")))
    if not selected:
        raise ValueError
    return selected


def _endpoint() -> str:
    endpoint = os.environ.get("INNER_LOOP_MODEL_ENDPOINT", "http://127.0.0.1:11434")
    parts = urlsplit(endpoint)
    if (
        parts.scheme != "http"
        or not parts.hostname
        or parts.hostname not in {"127.0.0.1", "localhost"}
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/", "/v1", "/v1/"}
        or parts.query
        or parts.fragment
    ):
        raise ValueError
    return endpoint.rstrip("/").removesuffix("/v1")


class ServerError(OSError):
    """A response of the model server other than 200, with its status and error text."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(status, detail)
        self.status = status
        self.detail = detail


def _describe(error: BaseException) -> str:
    """Describe a failed request by its status and the server's error text, or its kind."""
    if isinstance(error, ServerError):
        return f"HTTP {error.status}: {error.detail}" if error.detail else f"HTTP {error.status}"
    return type(error).__name__


def _request(url: str, data: bytes | None = None) -> object:
    parts = urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        raise ValueError
    connection = HTTPConnection(parts.hostname, parts.port, timeout=900 if data else 10)
    try:
        headers = {"Content-Type": "application/json"} if data is not None else {}
        connection.request(
            "POST" if data is not None else "GET",
            parts.path or "/",
            body=data,
            headers=headers,
        )
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            detail = ""
            with contextlib.suppress(ValueError):
                parsed = json.loads(body)
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                    detail = parsed["error"][:300]
            raise ServerError(response.status, detail)
        return json.loads(body)
    finally:
        connection.close()


def main() -> int:
    register = Path(__file__).resolve().parents[1] / "config" / "models" / "register.yaml"
    try:
        models = _deployment_models(register)
        endpoint = _endpoint()
    except (OSError, ValueError):
        print("Invalid inner-loop model register or endpoint.", file=sys.stderr)
        return 1

    durations: dict[str, float] = {}
    for model, _ in models:
        started = time.monotonic()
        try:
            result = _request(
                f"{endpoint}/api/pull",
                json.dumps({"model": model, "stream": False}).encode("utf-8"),
            )
        except (HTTPException, OSError, TimeoutError, ValueError) as error:
            print(
                f"Failed to pull model {model} in {time.monotonic() - started:.2f}s "
                f"({_describe(error)}).",
                file=sys.stderr,
            )
            return 1
        if not isinstance(result, dict) or result.get("error"):
            error_text = result.get("error") if isinstance(result, dict) else None
            detail = f" ({str(error_text)[:300]})" if error_text else ""
            print(
                f"Failed to pull model {model} in {time.monotonic() - started:.2f}s{detail}.",
                file=sys.stderr,
            )
            return 1
        durations[model] = time.monotonic() - started
        print(f"Pulled {model} in {durations[model]:.2f}s")

    try:
        result = _request(f"{endpoint}/api/tags")
    except (HTTPException, OSError, TimeoutError, ValueError):
        print("Failed to read model digests.", file=sys.stderr)
        return 1
    if not isinstance(result, dict) or not isinstance(result.get("models"), list):
        print("Failed to read model digests.", file=sys.stderr)
        return 1
    available = {
        item.get("name"): item.get("digest")
        for item in result["models"]
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }

    for model, expected in models:
        actual = available.get(model)
        if not isinstance(actual, str) or not _DIGEST.fullmatch(actual):
            print(f"Model {model} is missing from the model server.", file=sys.stderr)
            return 1
        if actual != expected:
            print(
                f"Digest mismatch for {model}: expected sha256:{expected}, got sha256:{actual}.",
                file=sys.stderr,
            )
            return 1
        print(f"Verified {model}: sha256:{actual}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
