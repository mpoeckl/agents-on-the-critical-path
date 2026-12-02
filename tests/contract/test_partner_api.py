"""Check the Partner API contract against sections 10.1 and 10.6."""

from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from openapi_spec_validator import validate

ROOT = Path(__file__).parents[2]
API = ROOT / "contracts/api/partner-api.openapi.yaml"
METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "trace"}


def _resolve(reference: str, document: dict[str, Any]) -> Any:
    assert reference.startswith("#/")
    result: Any = document
    for token in reference[2:].split("/"):
        result = result[token.replace("~1", "/").replace("~0", "~")]
    return result


def _walk_references(value: Any, document: dict[str, Any]) -> None:
    if isinstance(value, dict):
        if "$ref" in value:
            _resolve(value["$ref"], document)
        for child in value.values():
            _walk_references(child, document)
    elif isinstance(value, list):
        for child in value:
            _walk_references(child, document)


def test_partner_api_is_valid_and_references_resolve() -> None:
    api = yaml.safe_load(API.read_text(encoding="utf-8"))
    assert api["openapi"] == "3.1.0"
    validate(api)
    _walk_references(api, api)


def test_partner_operations_require_bearer_and_exclude_partner_fields() -> None:
    api = yaml.safe_load(API.read_text(encoding="utf-8"))
    assert api["components"]["securitySchemes"]["partnerBearer"] == {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "JWT",
        "description": "App-only Microsoft Entra access token for this partner API.",
    }
    operations = [
        (path_item, operation)
        for path_item in api["paths"].values()
        for method, operation in path_item.items()
        if method in METHODS
    ]
    assert len(operations) == 4
    for path_item, operation in operations:
        assert operation["security"] == [{"partnerBearer": []}]
        for parameter in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
            resolved = _resolve(parameter["$ref"], api) if "$ref" in parameter else parameter
            assert resolved.get("name") != "partner"
    assert all(
        "partner" not in schema.get("properties", {})
        for schema in api["components"]["schemas"].values()
    )
    message_schema = _resolve(
        api["paths"]["/partner/v1/messages"]["post"]["requestBody"]["content"]["application/json"][
            "schema"
        ]["$ref"],
        api,
    )
    assert message_schema["additionalProperties"] is False
    assert set(message_schema["properties"]) == {"type", "references", "text"}


def test_implemented_message_routes_match_the_contract() -> None:
    from partner_exchange.app import create

    api = yaml.safe_load(API.read_text(encoding="utf-8"))
    implemented_operations = {
        (path, method)
        for path, path_item in api["paths"].items()
        if path.startswith("/partner/v1/messages")
        for method in path_item
        if method in METHODS
    }
    app = create()
    actual_operations: set[tuple[str, str]] = set()
    for route in app.router.routes:
        if isinstance(route, APIRoute):
            route_prefix = ""
            candidates = [route]
        elif hasattr(route, "original_router"):
            route_prefix = route.include_context.prefix
            candidates = route.original_router.routes
        else:
            continue
        for candidate in candidates:
            if not isinstance(candidate, APIRoute):
                continue
            for method in candidate.methods:
                operation = (f"{route_prefix}{candidate.path}", method.lower())
                if operation[0].startswith("/partner/v1/messages"):
                    actual_operations.add(operation)
    assert actual_operations == implemented_operations


def test_unconfigured_partner_service_rejects_requests_and_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import critical_path.service.app as service_app
    from partner_exchange.app import create

    monkeypatch.setattr(service_app, "_configure", lambda _name: None)
    for setting in (
        "DATABASE_CONNECTION_STRING",
        "PARTNER_DIRECTORY_FILE",
        "PARTNER_TOKEN_ISSUER",
        "PARTNER_TOKEN_AUDIENCE",
        "PARTNER_JWKS_URL",
    ):
        monkeypatch.delenv(setting, raising=False)
    with TestClient(create()) as client:
        response = client.post(
            "/partner/v1/messages",
            json={"type": "sample-report", "references": ["sample-1"], "text": "sample"},
        )
        assert response.status_code == 401
        assert response.json()["type"].endswith("authentication-failed")
        assert client.get("/readyz").status_code == 503
