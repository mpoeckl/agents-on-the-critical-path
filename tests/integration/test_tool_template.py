"""Bind reusable tool checks to the hello-world gateway tools, section 11.4."""

import importlib.util
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.connectors import ConnectorClient
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.security.run_tokens import LocalRunTokenKeys
from fastapi.testclient import TestClient
from tool_gateway import app as gateway_app

from tests.integration.decision_test_support import UnitServiceValidator, seed_hello_record

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = dict[str, Callable[[], mssql_python.Connection]]

test_path = ROOT / "templates/tool/test_tool.py"
test_spec = importlib.util.spec_from_file_location("tool_template_tests", test_path)
assert test_spec is not None and test_spec.loader is not None
template_tests = importlib.util.module_from_spec(test_spec)
sys.modules[test_spec.name] = template_tests
test_spec.loader.exec_module(template_tests)

tool_path = ROOT / "templates/tool/tool.py"
tool_spec = importlib.util.spec_from_file_location("tool_template_implementation", tool_path)
assert tool_spec is not None and tool_spec.loader is not None
template_tool = importlib.util.module_from_spec(tool_spec)
sys.modules[tool_spec.name] = template_tool
tool_spec.loader.exec_module(template_tool)


@pytest.fixture
def gateway(
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    connector_client_for: Callable[[str], ConnectorClient],
    run_token_keys: LocalRunTokenKeys,
) -> Iterator[TestClient]:
    """Provide the sample gateway with its run-bound connector client."""
    app = gateway_app.create(service_validator=UnitServiceValidator(), run_keys=run_token_keys)
    app.state.connection_factory = tool_gateway_sql_connections
    app.state.connector_client = connector_client_for("tool-gateway")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def decision_types() -> dict[tuple[str, int], dict[str, Any]]:
    """Load the released hello-world decision type."""
    from critical_path.decisions.config import load_decision_types

    return load_decision_types(ROOT / "config/decision-types", ROOT / "contracts")


@pytest.fixture
def scenario(sql_connections: Callable[[], mssql_python.Connection]) -> dict[str, str]:
    """Seed one in-scope and one inaccessible sample record."""
    visible = f"tool-template:{uuid4().hex}"
    inaccessible = f"tool-template:{uuid4().hex}"
    seed_hello_record(sql_connections, visible)
    seed_hello_record(sql_connections, inaccessible, unit="unit-outside")
    return {"visible": visible, "inaccessible": inaccessible}


@pytest.fixture
def in_scope_arguments(scenario: dict[str, str]) -> dict[str, dict[str, object]]:
    """Provide valid arguments for both released sample tools."""
    return {
        name: {"objectIds": [scenario["visible"]]}
        for name in ("get_reference_record", "list_hello_options")
    }


@pytest.fixture
def out_of_scope_arguments(scenario: dict[str, str]) -> dict[str, dict[str, object]]:
    """Request only the inaccessible record through both sample tools."""
    return {
        name: {"objectIds": [scenario["inaccessible"]]}
        for name in ("get_reference_record", "list_hello_options")
    }


@pytest.fixture
def invoke(
    gateway: TestClient,
    unit_sql_connections: Connections,
    sql_connections: Callable[[], mssql_python.Connection],
    run_token_keys: LocalRunTokenKeys,
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> Callable[[str, object], Any]:
    """Open a case and run, then invoke a sample tool through its route."""

    def call(name: str, arguments: object) -> Any:
        clock = SystemClock()
        connection = unit_sql_connections["workflow-host"]()
        try:
            case_id = cases.open_case(
                connection.cursor(),
                AuditWriter(clock),
                clock,
                "hello-decision@1",
                "unit-7",
                new_id(IdPrefix.CORRELATION),
                (),
                {"type": "system", "ref": "workflow-host"},
            )
            connection.commit()
        finally:
            connection.close()

        connection = unit_sql_connections["decision-service"]()
        try:
            run_id, token = runs.open_run(
                connection.cursor(),
                AuditWriter(clock),
                clock,
                run_token_keys,
                case_id,
                decision_types[("hello-decision", 1)],
                "hello-request@1",
                None,
                {},
                {"type": "system", "ref": "decision-service"},
                decision_types=decision_types,
            )
            connection.commit()
        finally:
            connection.close()

        response = gateway.post(
            f"/internal/v1/tools/{name}",
            headers={
                "Authorization": "Bearer " + "workflow-host",
                "Run-Token": token,
            },
            json={"arguments": arguments},
        )
        connection = sql_connections()
        try:
            audit = (
                connection.cursor()
                .execute(
                    "SELECT TOP (1) event_type, outcome FROM log.audit_record "
                    "WHERE run_id = ? ORDER BY record_sequence DESC",
                    run_id,
                )
                .fetchone()
            )
        finally:
            connection.close()
        return template_tests.InvocationResult(
            response.status_code,
            response.json(),
            str(audit[0]) if audit else None,
            str(audit[1]) if audit else None,
        )

    return call


@pytest.fixture
def unavailable_source(gateway: TestClient) -> AbstractContextManager[None]:
    """Make connector-host reads unavailable during one invocation."""
    original = gateway.app.state.connector_client

    class UnavailableConnector:
        def read(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError

    @contextmanager
    def unavailable() -> Iterator[None]:
        gateway.app.state.connector_client = UnavailableConnector()
        try:
            yield
        finally:
            gateway.app.state.connector_client = original

    return unavailable()


class TestHelloWorldToolContract(template_tests.TestToolContract):
    """Apply the reusable route checks to both hello-world tools."""


def test_tool_template_declares_a_strict_registered_tool() -> None:
    """Import the copy-and-adapt tool and validate its declaration."""
    tool = template_tool.REGISTRY["example_read"]
    assert tool.argument_schema["additionalProperties"] is False
    assert {
        "source",
        "sourceId",
        "sourceVersion",
        "retrievedAt",
        "dataClass",
        "restrictions",
    } <= set(tool.result_schema["items"]["required"])
    assert tool.category == "read"
    assert tool.timeout_seconds > 0
    assert tool.max_result_bytes > 0
