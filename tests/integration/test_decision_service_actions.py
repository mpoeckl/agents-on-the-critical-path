"""Exercise the scoped action routes against the inner-loop database."""

import copy
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import mssql_python
import pytest
from critical_path.actions import request_action
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import runs
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.user_tokens import UserIdentity

from tests.integration.decision_test_support import record_run_label
from tests.integration.test_action_executor import _executor, _new_request
from tests.integration.test_decision_service import _validate_contract
from tests.integration.test_decision_service_protocol import _client
from tests.integration.test_operational_decisions import _queued_decision, _queued_proposal

pytestmark = pytest.mark.integration


class _Users:
    def validate(self, user: str) -> UserIdentity:
        roles = {
            "none": (),
            "auditor": ("Auditor",),
            "approver": ("HelloApprover",),
            "low": ("HelloApprover",),
            "committer": ("HelloCommitter",),
            "outside": ("Auditor",),
            "new-approver": ("NewApprover",),
            "new-consent": ("NewConsent",),
        }
        return UserIdentity(
            "action-" + user,
            frozenset(roles[user]),
            {
                "unit": ("unit-other",) if user == "outside" else ("unit-7",),
                "clearance": "DC1" if user == "low" else "DC2",
            },
            datetime.now(UTC) + timedelta(minutes=2),
        )


def _headers(user: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + user}


def test_action_scope_parameters_paging_and_dispatch(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    case_id, run_id, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    _, _, second, _ = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        case_id=case_id,
        clock=clock,
    )
    record_run_label(tool_gateway_sql_connections, run_id, data_class="DC2")

    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.user_validator = _Users()
    detail_path = f"/api/v1/actions/{action.action_id}"
    list_path = f"/api/v1/cases/{case_id}/actions"
    for path in (detail_path, list_path):
        correlation_id = new_id(IdPrefix.CORRELATION)
        denied = client.get(path, headers={**_headers("none"), "X-Correlation-Id": correlation_id})
        assert denied.status_code == 403
        connection = sql_connections()
        try:
            assert (
                connection.cursor()
                .execute(
                    "SELECT 1 FROM log.audit_record WHERE event_type = 'access.denied' "
                    "AND correlation_id = ?",
                    correlation_id,
                )
                .fetchone()
            )
        finally:
            connection.close()
        assert client.get(path, headers=_headers("outside")).status_code == 404

    for token, visible in (
        ("auditor", True),
        ("approver", True),
        ("committer", False),
        ("low", False),
    ):
        response = client.get(detail_path, headers=_headers(token))
        assert response.status_code == 200, response.text
        result = response.json()
        assert ("parameters" in result) is visible
        assert result["state"] == "Requested" and result["transitions"] == []
        _validate_contract("action", result)
        listed = client.get(list_path, headers=_headers(token))
        assert listed.status_code == 200
        selected = next(
            item for item in listed.json()["items"] if item["actionId"] == action.action_id
        )
        assert ("parameters" in selected) is visible

    case = client.get(f"/api/v1/cases/{case_id}", headers=_headers("auditor"))
    assert case.status_code == 200
    assert set(case.json()["actions"]) == {action.action_id, second.action_id}
    first = client.get(list_path, params={"limit": 1}, headers=_headers("auditor")).json()
    next_page = client.get(first["next"], headers=_headers("auditor")).json()
    assert {first["items"][0]["actionId"], next_page["items"][0]["actionId"]} == {
        action.action_id,
        second.action_id,
    }
    assert "next" not in next_page

    executor, _ = _executor(action_executor_sql_connections, decision_types, clock)
    work = executor._claim(action.action_id)
    assert work is not None
    executor._perform(work)
    handled = client.get(detail_path, headers=_headers("auditor"))
    assert handled.status_code == 200, handled.text
    assert handled.json()["state"] == "Accepted"
    assert [item["state"] for item in handled.json()["transitions"]] == ["Requested", "Accepted"]
    _validate_contract("action", handled.json())


def test_action_decision_version_follows_run_submission(
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    case_id, decision_id = _queued_decision(
        unit_sql_connections, decision_types, now=datetime.now(UTC)
    )
    connection = decision_service_sql_connections()
    try:
        proposal = _queued_proposal(connection, decision_id)
    finally:
        connection.close()
    connection = workflow_host_sql_connections()
    try:
        action = request_action(
            connection.cursor(),
            AuditWriter(SystemClock()),
            run_id=proposal["runId"],
            option_id="action-version-test",
            action_type="sample-hold",
            parameters={"quantity": 1},
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
            clock=SystemClock(),
            correlation_id=new_id(IdPrefix.CORRELATION),
        )
        connection.commit()
    finally:
        connection.close()
    _, run_id, pending, _ = _new_request(
        workflow_host_sql_connections,
        decision_service_sql_connections,
        decision_types,
        case_id=case_id,
    )
    connection = sql_connections()
    try:
        connection.cursor().execute(
            "UPDATE ops.run SET decision_id = ? WHERE run_id = ?", decision_id, run_id
        )
        connection.commit()
    finally:
        connection.close()

    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.user_validator = _Users()
    submitted = client.get(f"/api/v1/actions/{action.action_id}", headers=_headers("auditor"))
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["decisionId"] == decision_id
    assert submitted.json()["version"] == 1
    _validate_contract("action", submitted.json())
    opened = client.get(f"/api/v1/actions/{pending.action_id}", headers=_headers("auditor"))
    assert opened.status_code == 200, opened.text
    assert opened.json()["decisionId"] == decision_id
    assert "version" not in opened.json()
    _validate_contract("action", opened.json())


def test_action_parameters_use_run_decision_type_version(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    tool_gateway_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    case_id, _, _, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    new_type = copy.deepcopy(decision_types[("hello-decision", 1)])
    new_type["version"] = 2
    new_type["approverMapping"]["role"] = "NewApprover"
    new_type["approverMapping"]["consents"] = [{"role": "NewConsent"}]
    decision_types[("hello-decision", 2)] = new_type
    connection = decision_service_sql_connections()
    try:
        run_id, _ = runs.open_run(
            connection.cursor(),
            AuditWriter(clock),
            clock,
            LocalRunTokenKeys.generate("test", "test-key"),
            case_id,
            new_type,
            "hello-request@1",
            "hello-explorer@1",
            {},
            {"type": "workload", "ref": "decision-service"},
            decision_types=decision_types,
        )
        connection.commit()
    finally:
        connection.close()
    record_run_label(tool_gateway_sql_connections, run_id)
    connection = workflow_host_sql_connections()
    try:
        action = request_action(
            connection.cursor(),
            AuditWriter(clock),
            run_id=run_id,
            option_id="new-version",
            action_type="sample-hold",
            parameters={"quantity": 1},
            expires_at=clock.now() + timedelta(minutes=5),
            clock=clock,
            correlation_id=new_id(IdPrefix.CORRELATION),
        )
        connection.commit()
    finally:
        connection.close()

    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.user_validator = _Users()
    paths = (f"/api/v1/actions/{action.action_id}", f"/api/v1/cases/{case_id}/actions")
    for path in paths:
        for user, visible in (
            ("approver", False),
            ("new-approver", True),
            ("new-consent", True),
            ("auditor", True),
        ):
            response = client.get(path, headers=_headers(user))
            assert response.status_code == 200, response.text
            value = response.json()
            if "items" in value:
                value = next(
                    item for item in value["items"] if item["actionId"] == action.action_id
                )
            assert ("parameters" in value) is visible


def test_action_state_matches_transitions_when_dispatch_interleaves_read(
    workflow_host_sql_connections: Callable[[], mssql_python.Connection],
    decision_service_sql_connections: Callable[[], mssql_python.Connection],
    action_executor_sql_connections: Callable[[], mssql_python.Connection],
    decision_types: dict[tuple[str, int], dict[str, Any]],
) -> None:
    _, _, action, clock = _new_request(
        workflow_host_sql_connections, decision_service_sql_connections, decision_types
    )
    executor, _ = _executor(action_executor_sql_connections, decision_types, clock)
    dispatched = False

    class _Cursor:
        def __init__(self, cursor: Any) -> None:
            self.cursor = cursor

        def execute(self, statement: str, *parameters: Any) -> "_Cursor":
            nonlocal dispatched
            if statement.startswith("SELECT state, occurred_at, outcome") and not dispatched:
                dispatched = True
                work = executor._claim(action.action_id)
                assert work is not None
                executor._perform(work)
            self.cursor.execute(statement, *parameters)
            return self

        def __getattr__(self, name: str) -> Any:
            return getattr(self.cursor, name)

    class _Connection:
        def __init__(self) -> None:
            self.connection = decision_service_sql_connections()

        def cursor(self) -> _Cursor:
            return _Cursor(self.connection.cursor())

        def __getattr__(self, name: str) -> Any:
            return getattr(self.connection, name)

    client = _client(decision_service_sql_connections, decision_types)
    client.app.state.user_validator = _Users()
    client.app.state.connection_factory = _Connection
    response = client.get(f"/api/v1/actions/{action.action_id}", headers=_headers("auditor"))
    assert response.status_code == 200, response.text
    assert dispatched
    result = response.json()
    assert [item["state"] for item in result["transitions"]] == ["Requested", "Accepted"]
    assert result["state"] == result["transitions"][-1]["state"]
