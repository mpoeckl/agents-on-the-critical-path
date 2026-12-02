"""Content-free model endpoint checks under sections 4.10 and 13.2."""

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from critical_path.models.client import (
    ModelCallError,
    ModelClientSettings,
    create_chat_model,
    create_embedding_model,
    model_settings_from_environment,
)
from critical_path.models.profiles import load_profiles
from critical_path.models.roles import ModelRole, load_model_roles

_CHAT_PROBE = 'Return the JSON object {"ok":true}.'
_CHAT_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


def run_smoke(
    zone: str,
    *,
    model_directory: str | Path | None = None,
    environment: str | None = None,
    http_client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Check every configured model role and report only outcomes and model names."""
    config_directory = Path(
        model_directory or Path(os.environ.get("CONFIG_DIRECTORY", "config")) / "models"
    )
    selected_environment = environment or os.environ.get("MODEL_ENVIRONMENT", "inner-loop")
    roles = load_model_roles(
        config_directory,
        zone=zone,
        environment=selected_environment,
    )
    profiles = load_profiles(config_directory / "profiles")
    settings = model_settings_from_environment()
    rows = []
    exit_code = 0
    for role in roles.values():
        row, failed = _check_role(role, profiles[role.profile], settings, http_client)
        rows.append(row)
        exit_code |= int(failed)
    return rows, exit_code


def _check_role(
    role: ModelRole,
    profile: Any,
    settings: ModelClientSettings,
    http_client: httpx.Client | None,
) -> tuple[dict[str, Any], bool]:
    started = time.monotonic()
    reported_model: str | None = None
    outcome = "ok"
    model: Any = None
    try:
        kwargs: dict[str, Any] = dict(settings)
        if http_client is not None:
            kwargs["http_client"] = http_client
        if role.name == "embedding":
            model = create_embedding_model(role, profile, **kwargs)
            vectors = model.embed(["fixed model endpoint probe"])
            reported_model = model.reported_model
            if len(vectors) != 1 or len(vectors[0]) != role.dimensions:
                outcome = "model-unavailable"
        else:
            model = create_chat_model(role, profile, **kwargs)
            response = model.complete(
                [{"role": "user", "content": _CHAT_PROBE}],
                response_schema=_CHAT_SCHEMA,
                timeout_seconds=role.timeout_seconds,
                max_output_tokens=min(32, role.max_output_tokens),
            )
            reported_model = response.model
            try:
                valid_response = json.loads(response.content or "")
            except (TypeError, ValueError):
                valid_response = None
            if valid_response != {"ok": True}:
                outcome = "model-rejected"
    except ModelCallError as error:
        outcome = error.code
    except (OSError, ValueError):
        outcome = "model-unavailable"
    finally:
        if model is not None:
            model.close()
    if outcome == "ok" and reported_model != role.reported_model:
        outcome = "model-changed"
    failed = outcome != "ok"
    return (
        {
            "check": "model-role",
            "zone": role.zone,
            "role": role.name,
            "outcome": outcome,
            "reportedModel": reported_model,
            "expectedModel": role.reported_model,
            "durationSeconds": round(time.monotonic() - started, 3),
        },
        failed,
    )


def main(argv: list[str] | None = None) -> int:
    """Run the zone model smoke check and print one JSON line per role."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--zone", choices=("local", "cloud"), required=True)
    arguments = parser.parse_args(argv)
    try:
        rows, exit_code = run_smoke(arguments.zone)
    except (OSError, TypeError, ValueError):
        return 1
    for row in rows:
        print(json.dumps(row, separators=(",", ":"), sort_keys=True), file=sys.stdout)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
