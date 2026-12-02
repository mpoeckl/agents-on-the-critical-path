"""Check service route templates against the telemetry allowlist in section 6.7."""

import ast
import re
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from action_executor.app import create as create_action_executor
from boundary_gateway.app import create as create_boundary_gateway
from connector_host.app import create as create_connector
from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.setup import configure
from decision_service.app import create as create_decision
from exchange_relay.app import create as create_exchange_relay
from fastapi import FastAPI
from fastapi.routing import APIRoute
from notification_service.app import create as create_notification
from partner_exchange.app import create as create_partner_exchange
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
        (create_action_executor, {"/healthz", "/readyz"}),
        (create_boundary_gateway, {"/healthz", "/readyz"}),
        (create_exchange_relay, {"/healthz", "/readyz"}),
        (create_notification, {"/healthz", "/readyz"}),
        (
            create_partner_exchange,
            {
                "/partner/v1/messages",
                "/partner/v1/messages/{messageId}",
                "/partner/v1/requests",
                "/partner/v1/requests/{requestRef}/responses",
            },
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
        ROOT / "src/framework/critical_path/exchange",
        ROOT / "src/framework/critical_path/agents",
        ROOT / "src/services/boundary-gateway/boundary_gateway",
        ROOT / "src/services/exchange-relay/exchange_relay",
        ROOT / "src/services/partner-exchange/partner_exchange",
        ROOT / "src/services/notification-service/notification_service",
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
                            "ReleaseRefused",
                        }
                        and node.args
                    ):
                        outcomes.update(_literal_strings(node.args[0]))
                    elif name == "_refuse" and len(node.args) >= 3:
                        outcomes.update(_literal_strings(node.args[2]))
                    elif name == "_refusal" and node.args:
                        outcomes.update(_literal_strings(node.args[0]))
                    elif name in {"security_signal", "_security_event"} and len(node.args) > 1:
                        outcomes.update(_literal_strings(node.args[1]))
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
    """Every literal framework, service and exchange outcome is approved under section 6.7."""
    allowlist = Allowlist(ALLOWLIST)
    outcomes = _m3_outcomes()
    assert outcomes
    assert all(allowlist.allows("cp.outcome", value) for value in outcomes)


def _values_for_key(value: object, key: str) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for name, child in value.items():
            if name == key and isinstance(child, str):
                found.add(child)
            found.update(_values_for_key(child, key))
    elif isinstance(value, list):
        for child in value:
            found.update(_values_for_key(child, key))
    return found


def test_agent_prompts_and_registered_models_are_allowlisted() -> None:
    """Prompt versions and model identifiers are registered before telemetry emits them."""
    allowlist = Allowlist(ALLOWLIST)
    prompts = {
        yaml.safe_load(path.read_text(encoding="utf-8"))["prompt"]
        for path in (ROOT / "config/agents").glob("*.yaml")
    }
    models = {
        model
        for path in (ROOT / "config/models").glob("*.yaml")
        for model in _values_for_key(yaml.safe_load(path.read_text(encoding="utf-8")), "model")
    }

    assert prompts
    assert models
    assert all(allowlist.allows("cp.prompt", prompt) for prompt in prompts)
    assert all(allowlist.allows("cp.model", model) for model in models)


def _literal_event_types(paths: list[Path]) -> set[str]:
    event_types: set[str] = set()
    for path in paths:
        files = path.glob("*.py") if path.is_dir() else [path]
        for file in files:
            tree = ast.parse(file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for keyword in node.keywords:
                        if keyword.arg == "event_type":
                            event_types.update(_literal_strings(keyword.value))
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if any(
                        isinstance(target, ast.Name) and target.id == "event_type"
                        for target in targets
                    ):
                        event_types.update(_literal_strings(node.value))
    return {event_type for event_type in event_types if "." in event_type}


def _cloud_writer_rows() -> set[tuple[str, str]]:
    rows: set[tuple[str, str]] = set()
    for path in (ROOT / "db/cloud").glob("*.sql"):
        text = path.read_text(encoding="utf-8")
        marker = "INSERT INTO log.event_type_writer"
        if marker not in text:
            continue
        section = text.split(marker, 1)[1].split(";", 1)[0]
        rows.update(re.findall(r"\(N'([^']+)',\s*N'([^']+)'\)", section))
    return rows


def test_cloud_event_types_have_registered_writers() -> None:
    """Every cloud unit's literal audit event type has a cloud-ledger writer row."""
    units = {
        "workflow-host": [
            ROOT / "src/framework/critical_path/agents/cloud_intake.py",
            ROOT / "src/services/workflow-host/workflow_host/cloud.py",
        ],
        "exchange-relay": [
            ROOT / "src/services/exchange-relay/exchange_relay",
        ],
        "partner-exchange": [
            ROOT / "src/services/partner-exchange/partner_exchange",
        ],
        "notification-service": [
            ROOT / "src/services/notification-service/notification_service",
        ],
    }
    registered = _cloud_writer_rows()

    for unit, paths in units.items():
        event_types = _literal_event_types(paths)
        assert all((event_type, unit) in registered for event_type in event_types), (
            unit,
            event_types - {event_type for event_type, writer in registered if writer == unit},
        )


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
