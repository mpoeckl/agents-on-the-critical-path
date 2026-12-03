"""Verify durable workflow recovery under sections 4.4, 4.15 and 5.7."""

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from shutil import copyfile
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.runtime import resume, run
from critical_path.agents.workflow import Ports, RunInput
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, runs
from critical_path.security.run_tokens import LocalRunTokenKeys

from tests.integration.decision_test_support import record_run_label
from tests.unit.agents.test_workflow import Rules, Snapshots, Submitter, Tools

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
Connections = Callable[[], mssql_python.Connection]


def _record_result(connection: mssql_python.Connection, run_input: RunInput, result: Any) -> None:
    clock = SystemClock()
    record_outcome(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        run_id=run_input.run_id,
        case_id=run_input.case_id,
        decision_id=None,
        decision_type=run_input.decision_type,
        workflow=f"{run_input.workflow.workflow}@{run_input.workflow.version}",
        outcome=result.outcome,
        input_snapshot_hash=result.input_snapshot_hash,
        trace=result.trace,
    )


@pytest.fixture
def make_run(
    unit_sql_connections: dict[str, Connections],
    sql_connections: Connections,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    tmp_path: Path,
) -> Iterator[Callable[[], RunInput]]:
    """Create real runs and record a terminal outcome even when a test fails."""
    created: list[RunInput] = []
    workflow_directory = tmp_path / "workflows"
    workflow_directory.mkdir()
    copyfile(
        ROOT / "config" / "workflows" / "hello-request-1.yaml",
        workflow_directory / "hello-request-1.yaml",
    )
    definition = load_workflow_definitions(
        workflow_directory,
        decision_types=decision_types,
        rule_sets={("hello-limits", "1.2.0"): {}},
    )[("hello-request", 1)]

    def create() -> RunInput:
        clock = SystemClock()
        host = unit_sql_connections["workflow-host"]()
        try:
            case_id = cases.open_case(
                host.cursor(),
                AuditWriter(clock),
                clock,
                "hello-decision@1",
                "unit-7",
                new_id(IdPrefix.CORRELATION),
                (),
                {"type": "workload", "ref": "workflow-host"},
            )
            host.commit()
        finally:
            host.close()
        service = unit_sql_connections["decision-service"]()
        try:
            run_id, _ = runs.open_run(
                service.cursor(),
                AuditWriter(clock),
                clock,
                LocalRunTokenKeys.generate("local", "checkpoint-test"),
                case_id,
                decision_types[("hello-decision", 1)],
                "hello-request@1",
                None,
                {},
                {"type": "workload", "ref": "decision-service"},
                decision_types=decision_types,
            )
            service.commit()
        finally:
            service.close()
        item = RunInput(run_id, case_id, ["sample-record:R-17"], definition, "hello-decision@1")
        created.append(item)
        record_run_label(unit_sql_connections["tool-gateway"], run_id, data_class="DC2")
        return item

    yield create
    for item in created:
        admin = sql_connections()
        try:
            exists = (
                admin.cursor()
                .execute("SELECT COUNT(*) FROM ops.run_outcome WHERE run_id = ?", item.run_id)
                .fetchone()[0]
            )
            admin.rollback()
        finally:
            admin.close()
        if not exists:
            host = unit_sql_connections["workflow-host"]()
            try:
                _record_result(
                    host,
                    item,
                    SimpleNamespace(
                        outcome="source-unavailable", input_snapshot_hash=None, trace=[]
                    ),
                )
                host.commit()
            finally:
                host.close()


class _CrashOnce(Submitter):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def submit(self, proposal: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("Simulated crash before proposal submission")
        return super().submit(proposal)


def _ports(submitter: Submitter) -> tuple[Tools, Rules, Ports]:
    tools, rules, snapshots = Tools(), Rules(), Snapshots()
    return tools, rules, Ports(tools, rules, snapshots, submitter)


def _storage(connections: Connections, item: RunInput, workflow: str) -> SqlCheckpointStorage:
    return SqlCheckpointStorage(connections, run_id=item.run_id, workflow=workflow)


def _crash(item: RunInput, connections: Connections) -> tuple[Tools, Rules, _CrashOnce, Ports]:
    submitter = _CrashOnce()
    tools, rules, ports = _ports(submitter)
    with pytest.raises(RuntimeError, match="Simulated crash before proposal submission"):
        asyncio.run(
            run(
                item.workflow,
                item,
                ports,
                checkpoint_storage=_storage(connections, item, "hello-request@1"),
            )
        )
    assert submitter.calls == 1
    return tools, rules, submitter, ports


def test_restart_resumes_without_repeating_completed_steps(
    make_run: Callable[[], RunInput], workflow_host_sql_connections: Connections
) -> None:
    """Resume after a submit crash without repeating earlier steps (sections 4.15 and 5.7)."""
    item = make_run()
    tools, rules, submitter, ports = _crash(item, workflow_host_sql_connections)
    calls = list(tools.calls)
    assert rules.calls == 1
    storage = _storage(workflow_host_sql_connections, item, "hello-request@1")
    latest = asyncio.run(storage.latest_for_run())
    assert latest is not None
    checkpoints = asyncio.run(storage.list_checkpoints(workflow_name="hello-request@1"))
    assert [checkpoint.iteration_count for checkpoint in checkpoints] == list(range(6))
    assert latest[0].iteration_count == 5
    assert latest[1] == "hello-request@1"
    result = asyncio.run(resume(item.workflow, item, ports, checkpoint_storage=storage))

    baseline_tools, baseline_rules, baseline_ports = _ports(Submitter())
    baseline = asyncio.run(run(item.workflow, item, baseline_ports))
    assert result.outcome == baseline.outcome == "proposal"
    assert result.proposal == baseline.proposal
    assert tools.calls == calls == baseline_tools.calls
    assert rules.calls == baseline_rules.calls == 1
    assert submitter.calls == 2
    assert len(submitter.proposals) == 1
    host = workflow_host_sql_connections()
    try:
        _record_result(host, item, result)
        host.commit()
    finally:
        host.close()
    assert asyncio.run(storage.list_checkpoints(workflow_name="hello-request@1")) == []


def test_other_workflow_version_stops_and_records_outcome(
    make_run: Callable[[], RunInput],
    workflow_host_sql_connections: Connections,
    sql_connections: Connections,
) -> None:
    """Stop rather than resume another workflow version (sections 4.4 and 11.2)."""
    item = make_run()
    tools, rules, submitter, ports = _crash(item, workflow_host_sql_connections)
    changed = replace(item, workflow=replace(item.workflow, version=2))
    calls = list(tools.calls)
    result = asyncio.run(
        resume(
            changed.workflow,
            changed,
            ports,
            checkpoint_storage=_storage(workflow_host_sql_connections, item, "hello-request@2"),
        )
    )
    assert result.outcome == "workflow-version-changed"
    assert result.proposal is None
    assert result.trace == []
    assert tools.calls == calls
    assert rules.calls == 1
    assert submitter.calls == 1
    host = workflow_host_sql_connections()
    try:
        _record_result(host, changed, result)
        host.commit()
    finally:
        host.close()
    admin = sql_connections()
    try:
        cursor = admin.cursor()
        assert (
            cursor.execute(
                "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", item.run_id
            ).fetchone()[0]
            == "workflow-version-changed"
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM log.audit_record "
                "WHERE run_id = ? AND event_type = 'run.stopped'",
                item.run_id,
            ).fetchone()[0]
            == 1
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.workflow_checkpoint WHERE run_id = ?", item.run_id
            ).fetchone()[0]
            == 0
        )
    finally:
        admin.close()


def _insert_checkpoint(connection: mssql_python.Connection, run_id: str) -> str:
    checkpoint_id = uuid4().hex
    connection.cursor().execute(
        "INSERT INTO ops.workflow_checkpoint "
        "(checkpoint_id, run_id, workflow, sequence, content, created_at) "
        "VALUES (?, ?, 'hello-request@1', 1, '{}', SYSDATETIMEOFFSET())",
        checkpoint_id,
        run_id,
    )
    return checkpoint_id


def test_only_workflow_host_can_access_checkpoints(
    make_run: Callable[[], RunInput], unit_sql_connections: dict[str, Connections]
) -> None:
    """Keep checkpoint contents restricted to the workflow identity (section 4.15)."""
    item = make_run()
    host = unit_sql_connections["workflow-host"]()
    try:
        checkpoint_id = _insert_checkpoint(host, item.run_id)
        host.commit()
        assert (
            host.cursor()
            .execute(
                "SELECT checkpoint_id FROM ops.workflow_checkpoint WHERE checkpoint_id = ?",
                checkpoint_id,
            )
            .fetchone()[0]
            == checkpoint_id
        )
        host.rollback()
        with pytest.raises(mssql_python.Error):
            host.cursor().execute(
                "UPDATE ops.workflow_checkpoint SET content = '{}' WHERE checkpoint_id = ?",
                checkpoint_id,
            )
        host.rollback()
    finally:
        host.close()
    for unit in ("tool-gateway", "decision-service", "action-executor", "boundary-gateway"):
        for statement in (
            "SELECT content FROM ops.workflow_checkpoint WHERE checkpoint_id = ?",
            "DELETE FROM ops.workflow_checkpoint WHERE checkpoint_id = ?",
            "UPDATE ops.workflow_checkpoint SET content = '{}' WHERE checkpoint_id = ?",
        ):
            other = unit_sql_connections[unit]()
            try:
                with pytest.raises(mssql_python.Error):
                    other.cursor().execute(statement, checkpoint_id)
                other.rollback()
            finally:
                other.close()
        other = unit_sql_connections[unit]()
        try:
            with pytest.raises(mssql_python.Error):
                _insert_checkpoint(other, item.run_id)
            other.rollback()
        finally:
            other.close()


@pytest.mark.parametrize("outcome", ["proposal", "workflow-version-changed"])
def test_outcome_checkpoint_cleanup_is_transactional_and_scoped(
    make_run: Callable[[], RunInput],
    workflow_host_sql_connections: Connections,
    sql_connections: Connections,
    outcome: str,
) -> None:
    """Roll back cleanup with the outcome and leave other runs intact (section 5.7)."""
    item, other = make_run(), make_run()
    host = workflow_host_sql_connections()
    try:
        _insert_checkpoint(host, item.run_id)
        _insert_checkpoint(host, other.run_id)
        host.commit()
        result = SimpleNamespace(outcome=outcome, input_snapshot_hash=None, trace=[])
        _record_result(host, item, result)
        assert (
            host.cursor()
            .execute("SELECT COUNT(*) FROM ops.workflow_checkpoint WHERE run_id = ?", item.run_id)
            .fetchone()[0]
            == 0
        )
        host.rollback()
    finally:
        host.close()
    admin = sql_connections()
    try:
        assert (
            admin.cursor()
            .execute("SELECT COUNT(*) FROM ops.workflow_checkpoint WHERE run_id = ?", item.run_id)
            .fetchone()[0]
            == 1
        )
        assert (
            admin.cursor()
            .execute("SELECT COUNT(*) FROM ops.run_outcome WHERE run_id = ?", item.run_id)
            .fetchone()[0]
            == 0
        )
    finally:
        admin.close()
    host = workflow_host_sql_connections()
    try:
        _record_result(host, item, result)
        host.commit()
    finally:
        host.close()
    admin = sql_connections()
    try:
        cursor = admin.cursor()
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.workflow_checkpoint WHERE run_id = ?", item.run_id
            ).fetchone()[0]
            == 0
        )
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM ops.workflow_checkpoint WHERE run_id = ?", other.run_id
            ).fetchone()[0]
            == 1
        )
        assert (
            cursor.execute(
                "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", item.run_id
            ).fetchone()[0]
            == outcome
        )
        event = "run.completed" if outcome == "proposal" else "run.stopped"
        assert (
            cursor.execute(
                "SELECT COUNT(*) FROM log.audit_record WHERE run_id = ? AND event_type = ?",
                item.run_id,
                event,
            ).fetchone()[0]
            == 1
        )
    finally:
        admin.close()
