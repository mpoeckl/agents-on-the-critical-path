"""Test-only sample committer runner for the Tier A site."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

DECISION_ID = re.compile(r"^dec-[0-9A-HJKMNP-TV-Z]{26}$")
HANDOFF_ID = re.compile(r"^ho-[0-9A-HJKMNP-TV-Z]{26}$")
RUN_ID = re.compile(r"^t[0-9a-f]{6}$")
UrlOpen = Callable[..., Any]
ConnectionFactory = Callable[..., Any]


class _HandoffRefusalError(Exception):
    def __init__(self, code: str) -> None:
        self.code = code


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        _request: urllib.request.Request,
        _response: Any,
        _code: int,
        _message: str,
        _headers: Any,
        _new_url: str,
    ) -> None:
        return None


def _open_without_redirects(
    request: urllib.request.Request, *, timeout: float, context: ssl.SSLContext
) -> Any:
    opener = urllib.request.build_opener(
        _NoRedirectHandler(),
        urllib.request.HTTPSHandler(context=context),
    )
    return opener.open(request, timeout=timeout)


def _repository_file(relative: str) -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / relative
        if candidate.is_file():
            return candidate
    raise FileNotFoundError


def _load_commit_sample() -> Callable[..., str]:
    path = _repository_file("samples/hello-world/commit_sample_change.py")
    spec = importlib.util.spec_from_file_location("hello_world_commit_sample", path)
    if spec is None or spec.loader is None:
        raise ImportError
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.commit_sample_change


def _confirmed_today() -> str:
    """Return the start of the current UTC day as the record's confirmation time.

    `hello-limits` assesses a sample record only while its `asOf` is at most 30 days old, so
    a fixed date would leave every option not assessed once that time has passed.
    """
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return today.isoformat()


def _prepared_fields() -> dict[str, Any]:
    source = yaml.safe_load(_repository_file("config/exchange/partners.yaml").read_text())
    partners = source.get("partners") if isinstance(source, dict) else None
    if not isinstance(partners, list) or not partners:
        raise ValueError
    reporters = [item["partition"] for item in partners if isinstance(item, dict)]
    if not reporters or any(not isinstance(item, str) or not item for item in reporters):
        raise ValueError
    return {
        "reporters": reporters,
        "options": [
            {"optionId": "OPT-1", "effortHours": 6},
            {"optionId": "OPT-2", "effortHours": 9},
        ],
        "asOf": _confirmed_today(),
    }


def _connect(environment: Mapping[str, str], factory: ConnectionFactory | None) -> Any:
    server = environment.get("SAMPLE_COMMIT_SERVER", "")
    login = environment.get("SAMPLE_COMMIT_LOGIN", "")
    password_file = environment.get("SAMPLE_COMMIT_PASSWORD_FILE", "")
    if not server or not login or not password_file:
        raise ValueError
    password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n")
    if not password or any(character in password for character in "\r\n\x00"):
        raise ValueError
    connection_string = (
        f"Server={server};Database=critical_path;UID={login};"
        + "P"
        + "WD="
        + password
        + ";Encrypt=yes;TrustServerCertificate=no"
    )
    if factory is None:
        import mssql_python

        factory = mssql_python.connect
    return factory(connection_string, autocommit=False)


def _read_handoff(environment: Mapping[str, str], opener: UrlOpen) -> dict[str, Any]:
    base_url = environment.get("DECISION_SERVICE_URL", "")
    decision_id = environment.get("SAMPLE_COMMIT_DECISION_ID", "")
    token_file = environment.get("SAMPLE_COMMIT_TOKEN_FILE", "")
    ca_file = environment.get("TIER_A_CA_FILE", "")
    token = Path(token_file).read_text(encoding="utf-8").strip() if token_file else ""
    parsed = urlsplit(base_url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or not token
        or not ca_file
    ):
        raise ValueError
    context = ssl.create_default_context(cafile=ca_file)
    request = urllib.request.Request(  # noqa: S310
        f"{base_url.rstrip('/')}/decisions/{decision_id}/handoff",
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
    )
    try:
        with opener(request, timeout=10, context=context) as response:
            if not 200 <= int(response.status) < 300:
                raise ValueError
            payload = json.loads(response.read())
    except (OSError, ValueError, urllib.error.URLError, urllib.error.HTTPError):
        raise ValueError from None
    if not isinstance(payload, dict):
        raise ValueError
    return payload


def _handoff_changes(handoff: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    entries = handoff.get("change")
    if not isinstance(entries, list) or not entries:
        raise ValueError
    changes: dict[str, dict[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError
        if entry.get("withheld") is True:
            raise _HandoffRefusalError("handoff-withheld")
        object_id = entry.get("object")
        field = entry.get("field")
        if (
            not isinstance(object_id, str)
            or not object_id
            or not isinstance(field, str)
            or not field
            or "value" not in entry
        ):
            raise ValueError
        fields = changes.setdefault(object_id, {})
        if field in fields:
            raise ValueError
        fields[field] = entry["value"]
    return changes


def _commit_function() -> Callable[..., str]:
    return _load_commit_sample()


def run(
    mode: str | None,
    *,
    environment: Mapping[str, str] | None = None,
    opener: UrlOpen | None = None,
    connection_factory: ConnectionFactory | None = None,
) -> dict[str, Any]:
    values = os.environ if environment is None else environment
    run_id = values.get("SAMPLE_COMMIT_RUN")
    handoff_id = values.get("SAMPLE_COMMIT_HANDOFF_ID")
    result: dict[str, Any] = {
        "run": run_id if isinstance(run_id, str) and RUN_ID.fullmatch(run_id) else None,
        "step": "sample-commit",
        "handoffId": handoff_id if isinstance(handoff_id, str) else None,
        "outcome": "failed",
        "code": None,
    }
    if values.get("DEPLOYMENT_ENVIRONMENT") != "tier-a":
        result["code"] = "environment"
        return result
    if mode not in {"prepare", "commit"}:
        result["code"] = "arguments"
        return result
    if result["run"] is None:
        result["code"] = "arguments"
        return result

    handoff: dict[str, Any] | None = None
    if mode == "commit":
        decision_id = values.get("SAMPLE_COMMIT_DECISION_ID", "")
        if not DECISION_ID.fullmatch(decision_id) or not HANDOFF_ID.fullmatch(
            values.get("SAMPLE_COMMIT_HANDOFF_ID", "")
        ):
            result["code"] = "arguments"
            return result
        try:
            handoff = _read_handoff(values, _open_without_redirects if opener is None else opener)
        except Exception:
            result["code"] = "handoff-unavailable"
            return result
        if (
            handoff.get("handoffId") != values.get("SAMPLE_COMMIT_HANDOFF_ID")
            or handoff.get("decisionId") != decision_id
        ):
            result["code"] = "handoff-mismatch"
            return result
        try:
            changes = _handoff_changes(handoff)
        except _HandoffRefusalError as error:
            result["code"] = error.code
            return result
        except (TypeError, ValueError):
            result["code"] = "handoff-unavailable"
            return result
    else:
        object_id = values.get("SAMPLE_COMMIT_OBJECT_ID", "sample-record:R-17")
        if not object_id or len(object_id) > 255:
            result["code"] = "arguments"
            return result
        try:
            changes = {object_id: _prepared_fields()}
        except Exception:
            result["code"] = "database-error"
            return result

    connection: Any = None
    try:
        connection = _connect(values, connection_factory)
        if mode == "prepare":
            object_id = next(iter(changes))
            row = (
                connection.cursor()
                .execute("SELECT fields FROM sample.record WHERE object_id = ?", object_id)
                .fetchone()
            )
            if row is None:
                raise ValueError
            current_fields = row[0] if isinstance(row[0], dict) else json.loads(row[0])
            if not isinstance(current_fields, dict):
                raise ValueError
            if all(current_fields.get(key) == value for key, value in changes[object_id].items()):
                result.update(outcome="unchanged", code=None)
                return result
            commit_changes = _commit_function()
            commit_changes(connection, changes=changes)
            result.update(outcome="prepared", code=None)
            return result

        assert handoff is not None
        _commit_function()(
            connection,
            changes=changes,
            handoff_id=values["SAMPLE_COMMIT_HANDOFF_ID"],
        )
        result.update(outcome="committed", code=None)
        return result
    except Exception:
        result["code"] = "database-error"
        return result
    finally:
        if connection is not None:
            with suppress(Exception):
                connection.close()


def main(arguments: list[str] | None = None) -> int:
    supplied = sys.argv[1:] if arguments is None else arguments
    mode = supplied[0] if len(supplied) == 1 else None
    result = run(mode)
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result["outcome"] != "failed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
