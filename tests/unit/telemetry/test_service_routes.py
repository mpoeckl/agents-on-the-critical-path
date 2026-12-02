"""Check service route templates against the telemetry allowlist in section 6.7."""

import ast
from collections.abc import Callable
from pathlib import Path

import pytest
from connector_host.app import create as create_connector
from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.setup import configure
from decision_service.app import create as create_decision
from fastapi import FastAPI
from fastapi.routing import APIRoute
from tool_gateway.app import create as create_tool_gateway
from workflow_host.app import create as create_workflow_host

ALLOWLIST = Path(__file__).resolve().parents[3] / "config/telemetry/allowlist.yaml"
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    ("factory", "expected_routes"),
    [
        (create_decision, {"/api/v1/cases", "/internal/v1/runs"}),
        (
            create_connector,
            {"/internal/v1/connectors/read", "/internal/v1/connectors/validate"},
        ),
        (
            create_tool_gateway,
            {
                "/internal/v1/rules/evaluations",
                "/internal/v1/rules/rankings",
                "/internal/v1/tools/{tool}",
                "/internal/v1/validations",
            },
        ),
        (create_workflow_host, {"/healthz", "/readyz"}),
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
        assert allowlist.allows("http.route", route.path), route.path
        for method in route.methods:
            assert f"{method} {route.path}" in allowlist.span_names


def _literal_strings(node: ast.AST) -> set[str]:
    return {
        child.value
        for child in ast.walk(node)
        if isinstance(child, ast.Constant) and isinstance(child.value, str)
    }


def _m3_outcomes() -> set[str]:
    paths = [
        ROOT / "src/framework/critical_path/agents",
        ROOT / "src/framework/critical_path/models",
        ROOT / "src/services/tool-gateway/tool_gateway",
        ROOT / "src/services/evaluation-runner/evaluation_runner",
    ]
    outcomes: set[str] = set()
    for directory in paths:
        for path in directory.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = (
                        node.func.id
                        if isinstance(node.func, ast.Name)
                        else node.func.attr
                        if isinstance(node.func, ast.Attribute)
                        else ""
                    )
                    if (
                        name
                        in {
                            "AgentStepFailed",
                            "ContentFreeError",
                            "ModelCallError",
                        }
                        and node.args
                    ):
                        outcomes.update(_literal_strings(node.args[0]))
                    elif name == "_refuse" and len(node.args) >= 3:
                        outcomes.update(_literal_strings(node.args[2]))
                elif isinstance(node, ast.Dict):
                    for key, value in zip(node.keys, node.values, strict=True):
                        if isinstance(key, ast.Constant) and key.value == "outcome":
                            outcomes.update(_literal_strings(value))
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(
                        isinstance(target, ast.Name) and target.id == "_PROPOSAL_OUTCOMES"
                        for target in targets
                    ):
                        outcomes.update(_literal_strings(node.value))
    return outcomes


def test_m3_and_m4_outcomes_are_allowlisted() -> None:
    """Every literal M3 and M4 run, model or tool outcome is approved under section 6.7."""
    allowlist = Allowlist(ALLOWLIST)
    outcomes = _m3_outcomes()
    assert outcomes
    assert all(allowlist.allows("cp.outcome", value) for value in outcomes)


@pytest.mark.parametrize("service_name", ["workflow-host", "evaluation-runner"])
@pytest.mark.parametrize(
    "name", ["ENABLE_SENSITIVE_DATA", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"]
)
def test_agent_services_reject_sensitive_capture(
    monkeypatch: pytest.MonkeyPatch, service_name: str, name: str
) -> None:
    """Agent services never start with prompt or completion capture enabled, section 6.7."""
    monkeypatch.setenv(name, "true")
    with pytest.raises(ValueError, match="Sensitive telemetry capture is not permitted"):
        configure(
            service_name=service_name,
            environment="test",
            zone="local",
            collector_endpoint="http://localhost:4318",
            allowlist_path=ALLOWLIST,
        )


def test_route_allowlist_does_not_accept_values_or_queries() -> None:
    """Route attributes contain templates, not request data, under section 6.7."""
    allowlist = Allowlist(ALLOWLIST)
    assert not allowlist.allows("http.route", "/api/v1/cases/case-sensitive")
    assert not allowlist.allows("http.route", "/api/v1/cases?query=sensitive")
    assert "GET /api/v1/cases/case-sensitive" not in allowlist.span_names
