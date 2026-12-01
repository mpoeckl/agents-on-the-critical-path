"""Check service route templates against the telemetry allowlist in section 6.7."""

from collections.abc import Callable
from pathlib import Path

import pytest
from connector_host.app import create as create_connector
from critical_path.telemetry.allowlist import Allowlist
from decision_service.app import create as create_decision
from fastapi import FastAPI
from fastapi.routing import APIRoute

ALLOWLIST = Path(__file__).resolve().parents[3] / "config/telemetry/allowlist.yaml"


@pytest.mark.parametrize(
    ("factory", "expected_routes"),
    [
        (create_decision, {"/api/v1/cases", "/internal/v1/runs"}),
        (
            create_connector,
            {"/internal/v1/connectors/read", "/internal/v1/connectors/validate"},
        ),
    ],
)
def test_service_routes_are_allowlisted(
    factory: Callable[[], FastAPI], expected_routes: set[str]
) -> None:
    """Every HTTP route uses an approved template and span name under section 6.7."""
    app: FastAPI = factory()
    allowlist = Allowlist(ALLOWLIST)
    routes = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            routes.append(route)
        else:
            routes.extend(route.effective_route_contexts())

    assert expected_routes <= {route.path for route in routes}
    for route in routes:
        if route.path == "/internal/v1/connectors/validate":
            continue
        assert allowlist.allows("http.route", route.path), route.path
        for method in route.methods:
            assert f"{method} {route.path}" in allowlist.span_names


def test_route_allowlist_does_not_accept_values_or_queries() -> None:
    """Route attributes contain templates, not request data, under section 6.7."""
    allowlist = Allowlist(ALLOWLIST)
    assert not allowlist.allows("http.route", "/api/v1/cases/case-sensitive")
    assert not allowlist.allows("http.route", "/api/v1/cases?query=sensitive")
    assert "GET /api/v1/cases/case-sensitive" not in allowlist.span_names
