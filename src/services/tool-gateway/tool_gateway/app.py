"""Tool gateway application and trusted configuration under sections 4.6 and 9.3."""

import json
import os
from pathlib import Path

from critical_path.agents.definitions import load_workflow_definitions
from critical_path.decisions.config import load_decision_types
from critical_path.rules.releases import load_rule_sets
from critical_path.security.in_cluster import create_service_token_validator
from critical_path.security.run_tokens import PublicRunTokenKeys, RunTokenKeys
from critical_path.security.service_tokens import PermissionMatrix, ServiceTokenValidator
from critical_path.service import create_app
from fastapi import FastAPI

from tool_gateway.rules import router
from tool_gateway.sample_rules import REGISTRY

_PERMISSIONS = PermissionMatrix(
    {
        "workflow-host": ["rules.evaluate", "rules.rank"],
        "evaluation-runner": ["rules.evaluate", "rules.rank"],
        "decision-service": ["rules.evaluate"],
    }
)


def _validator() -> ServiceTokenValidator | None:
    audience = os.environ.get("SERVICE_TOKEN_AUDIENCE")
    accounts = os.environ.get("SERVICE_ACCOUNT_UNITS")
    if audience and accounts:
        try:
            mapping = json.loads(accounts)
            if isinstance(mapping, dict) and all(
                isinstance(key, str) and isinstance(value, str) for key, value in mapping.items()
            ):
                return create_service_token_validator(
                    audience=audience, service_account_units=mapping
                )
        except (OSError, ValueError):
            pass
    return None


def create(
    *, service_validator: ServiceTokenValidator | None = None, run_keys: RunTokenKeys | None = None
) -> FastAPI:
    """Create the gateway and fail readiness when trusted configuration is missing."""
    root = Path(os.environ.get("CONFIG_DIRECTORY", "config"))
    valid = False
    releases = {}
    definitions = {}
    decision_types = {}
    implementations = {}
    try:
        if not all((root / name).is_dir() for name in ("decision-types", "rule-sets", "workflows")):
            raise ValueError
        decision_types = load_decision_types(
            root / "decision-types", Path(os.environ.get("CONTRACTS_DIRECTORY", "contracts"))
        )
        releases = load_rule_sets(root / "rule-sets")
        definitions = load_workflow_definitions(
            root / "workflows", decision_types=decision_types, rule_sets=releases
        )
        implementations = {
            key: REGISTRY[release.identifier](release) for key, release in releases.items()
        }
        valid = bool(decision_types and releases and definitions)
    except (OSError, ValueError, KeyError):
        pass
    if run_keys is None:
        try:
            key_file = os.environ.get("RUN_TOKEN_PUBLIC_KEY_FILE")
            if key_file:
                run_keys = PublicRunTokenKeys.from_pem(
                    os.environ.get("RUN_TOKEN_ENVIRONMENT", "local"),
                    os.environ.get("RUN_TOKEN_KEY_ID", "local"),
                    key_file,
                )
        except (OSError, ValueError):
            pass
    app = create_app(
        "tool-gateway",
        routers=[],
        internal_routers=[router],
        readiness_checks=[lambda: valid, lambda: run_keys is not None],
        service_validator=service_validator if service_validator is not None else _validator(),
        permissions=_PERMISSIONS,
    )
    app.state.rule_sets = releases
    app.state.workflows = definitions
    app.state.decision_types = decision_types
    app.state.implementations = implementations
    app.state.configuration_valid = valid
    app.state.run_keys = run_keys
    return app
