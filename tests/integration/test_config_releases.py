"""Verify configuration releases against SQL Server (sections 5.2 and 13.4)."""

import json
import shutil
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import mssql_python
import pytest
import yaml
from critical_path.actions import DecisionActionCancellations
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import closures, releases, runs
from critical_path.rules.releases import load_rule_sets
from critical_path.security.run_tokens import LocalRunTokenKeys
from critical_path.security.user_tokens import UserIdentity
from decision_service import app as decision_app
from fastapi.testclient import TestClient

from tests.integration.decision_test_support import record_run_label
from tests.integration.test_operational_decisions import (
    Cancellations,
    _new_case,
    _proposal,
    _submit,
)

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]
NOW = datetime.now(UTC)


@pytest.fixture
def config_copy(tmp_path: Path) -> Path:
    """Keep test releases separate from the repository configuration (section 13.4)."""
    destination = tmp_path / "config"
    shutil.copytree(ROOT / "config", destination)
    (destination / "workflows" / "hello-request-2.yaml").unlink()
    (destination / "workflows" / "hello-request-3.yaml").unlink()
    (destination / "workflows" / "hello-request-4.yaml").unlink()
    (destination / "workflows" / "hello-request-5.yaml").unlink()
    (destination / "workflows" / "hello-request-6.yaml").unlink()
    return destination


def _write_rule(root: Path, identifier: str, version: str, applies_to: str) -> None:
    source = ROOT / "config" / "rule-sets" / "hello-limits-1.2.0.yaml"
    rule = yaml.safe_load(source.read_text(encoding="utf-8"))
    rule.update(id=identifier, version=version, appliesTo=applies_to)
    (root / "rule-sets" / f"{identifier}-{version}.yaml").write_text(
        yaml.safe_dump(rule), encoding="utf-8"
    )


def _write_workflow(root: Path, identifier: str, rule_id: str) -> None:
    source = ROOT / "config" / "workflows" / "hello-request-1.yaml"
    workflow = yaml.safe_load(source.read_text(encoding="utf-8"))
    workflow.update(
        workflow=identifier,
        ruleSets=[rule_id],
        trigger=f"org.example.exchange.{identifier}.v1",
    )
    (root / "workflows" / f"{identifier}-1.yaml").write_text(
        yaml.safe_dump(workflow), encoding="utf-8"
    )


def _loaded(
    root: Path, decision_types: dict[tuple[str, int], dict[str, Any]]
) -> list[releases.Release]:
    rule_sets = load_rule_sets(root / "rule-sets")
    workflows = load_workflow_definitions(
        root / "workflows", decision_types=decision_types, rule_sets=rule_sets
    )
    return releases.releases_of(decision_types, rule_sets, workflows)


def _record(connection: mssql_python.Connection, items: list[releases.Release]) -> int:
    clock = ManualClock(NOW)
    writer = AuditWriter(clock)
    return releases.record_releases(
        connection, writer, clock, items, cancellations=DecisionActionCancellations(writer)
    )


def _audit_rows(connection: mssql_python.Connection, reference: str) -> list[Any]:
    rows = (
        connection.cursor()
        .execute(
            "SELECT chain_id, zone, actor, versions, outcome FROM log.audit_record "
            "WHERE event_type = 'config.released' AND "
            "(JSON_VALUE(versions, '$.decisionType') = ? "
            "OR JSON_VALUE(versions, '$.workflow') = ? "
            "OR JSON_VALUE(versions, '$.ruleSets[0]') = ?)",
            reference,
            reference,
            reference,
        )
        .fetchall()
    )
    connection.rollback()
    return rows


def _assert_release(
    connection: mssql_python.Connection, kind: str, identifier: str, version: str, applies: str
) -> None:
    row = (
        connection.cursor()
        .execute(
            "SELECT applies_to, content_hash FROM ops.config_release "
            "WHERE kind = ? AND identifier = ? AND version = ?",
            kind,
            identifier,
            version,
        )
        .fetchall()
    )
    connection.rollback()
    assert len(row) == 1
    assert row[0][0] == applies
    assert row[0][1].startswith("sha256:")
    audit = _audit_rows(connection, f"{identifier}@{version}")
    assert len(audit) == 1
    chain, zone, actor, versions, outcome = audit[0]
    key = {"decision-type": "decisionType", "rule-set": "ruleSets", "workflow": "workflow"}[kind]
    reference = f"{identifier}@{version}"
    assert (chain, zone, json.loads(actor), outcome) == (
        "unit:decision-service",
        "local",
        {"type": "workload", "ref": "decision-service"},
        f"released:{applies}",
    )
    assert json.loads(versions) == {key: [reference] if kind == "rule-set" else reference}


def _open_decision(
    factories: dict[str, Callable[[], mssql_python.Connection]],
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_token_keys: LocalRunTokenKeys,
    workflow: str,
    rule: str,
    request: pytest.FixtureRequest,
    before_submit: Callable[[mssql_python.Connection, str], None] | None = None,
) -> str:
    case_id = _new_case(factories, now=NOW)
    connection = factories["decision-service"]()
    clock = ManualClock(NOW)
    run_id, _ = runs.open_run(
        connection.cursor(),
        AuditWriter(clock),
        clock,
        run_token_keys,
        case_id,
        decision_types[("hello-decision", 1)],
        f"{workflow}@1",
        "hello-explorer@1",
        {},
        {"type": "workload", "ref": "decision-service"},
        decision_types=decision_types,
    )
    connection.commit()
    record_run_label(factories["tool-gateway"], run_id)
    submission = _proposal()
    submission["versions"]["workflow"] = f"{workflow}@1"
    submission["versions"]["ruleSets"] = [f"{rule}@1.0.0"]
    for option in submission["options"]:
        for result in option["ruleResults"]:
            result["ruleSet"] = f"{rule}@1.0.0"
    if before_submit is not None:
        before_submit(connection, case_id)
    result = _submit(connection, run_id, submission, decision_types, Cancellations(), now=NOW)

    def close_case() -> None:
        closures.close_case_handled_outside(
            connection,
            AuditWriter(clock),
            case_id,
            identity=UserIdentity(
                f"owner-{uuid4().hex}",
                frozenset({"HelloOwner"}),
                {"unit": "unit-7", "clearance": "DC2"},
            ),
            decision_types=decision_types,
            clock=clock,
            cancellations=Cancellations(),
            reason="Integration test cleanup.",
        )

    request.addfinalizer(close_case)
    return str(result["decisionId"])


def _decision_snapshot(connection: mssql_python.Connection, decision_id: str) -> tuple[Any, ...]:
    row = (
        connection.cursor()
        .execute(
            "SELECT d.state, d.current_version, p.status, "
            "(SELECT COUNT(*) FROM ops.run_request r WHERE r.decision_id = d.decision_id), "
            "(SELECT COUNT(*) FROM log.audit_record a WHERE a.decision_id = d.decision_id "
            "AND a.event_type = 'proposal.superseded') "
            "FROM ops.decision d JOIN ops.proposal_version p "
            "ON p.decision_id = d.decision_id AND p.version = d.current_version "
            "WHERE d.decision_id = ?",
            decision_id,
        )
        .fetchone()
    )
    connection.rollback()
    assert row is not None
    return tuple(row)


def test_repository_releases_are_recorded_once(
    config_copy: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
) -> None:
    """Record each repository release once, even after earlier passes (section 15.8)."""
    service = unit_sql_connections["decision-service"]()
    items = _loaded(config_copy, decision_types)
    _record(service, items)
    assert _record(service, items) == 0
    admin = sql_connections()
    for kind, identifier, version in (
        ("decision-type", "hello-decision", "1"),
        ("rule-set", "hello-limits", "1.2.0"),
        ("workflow", "hello-request", "1"),
    ):
        _assert_release(admin, kind, identifier, version, "new-proposals")
    permissions = (
        service.cursor()
        .execute(
            "SELECT HAS_PERMS_BY_NAME('ops.config_release', 'OBJECT', 'SELECT'), "
            "HAS_PERMS_BY_NAME('ops.config_release', 'OBJECT', 'INSERT'), "
            "HAS_PERMS_BY_NAME('ops.config_release', 'OBJECT', 'UPDATE'), "
            "HAS_PERMS_BY_NAME('ops.config_release', 'OBJECT', 'DELETE')"
        )
        .fetchone()
    )
    service.rollback()
    assert tuple(permissions) == (1, 1, 0, 0)


def test_rule_release_supersedes_only_matching_open_decisions(
    config_copy: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_token_keys: LocalRunTokenKeys,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    request: pytest.FixtureRequest,
) -> None:
    """Apply new-proposal and open-decision releases atomically (section 5.2)."""
    suffix = uuid4().hex
    rule, other_rule = f"rs-{suffix}", f"rs-{uuid4().hex}"
    workflow, other_workflow = f"wf-{suffix}", f"wf-{uuid4().hex}"
    for rule_id, workflow_id in ((rule, workflow), (other_rule, other_workflow)):
        _write_rule(config_copy, rule_id, "1.0.0", "new-proposals")
        _write_workflow(config_copy, workflow_id, rule_id)
    service, admin = unit_sql_connections["decision-service"](), sql_connections()
    _record(service, _loaded(config_copy, decision_types))
    _assert_release(admin, "rule-set", rule, "1.0.0", "new-proposals")
    _assert_release(admin, "workflow", workflow, "1", "new-proposals")
    target = _open_decision(
        unit_sql_connections, decision_types, run_token_keys, workflow, rule, request
    )
    other = _open_decision(
        unit_sql_connections, decision_types, run_token_keys, other_workflow, other_rule, request
    )
    before = _decision_snapshot(admin, target)
    other_before = _decision_snapshot(admin, other)
    assert before[2:] == ("current", 0, 0)
    assert other_before[2:] == ("current", 0, 0)
    _write_rule(config_copy, rule, "1.1.0", "new-proposals")
    assert _record(service, _loaded(config_copy, decision_types)) == 1
    _assert_release(admin, "rule-set", rule, "1.1.0", "new-proposals")
    assert _decision_snapshot(admin, target) == before
    assert _decision_snapshot(admin, other) == other_before
    after_new = _open_decision(
        unit_sql_connections, decision_types, run_token_keys, workflow, rule, request
    )
    assert _decision_snapshot(admin, after_new) == ("AwaitingDecision", 1, "current", 0, 0)
    _write_rule(config_copy, rule, "1.2.0", "open-decisions")
    items = _loaded(config_copy, decision_types)

    class FailingWriter(AuditWriter):
        def append(self, cursor: Any, draft: AuditRecord) -> AuditRecord:
            if draft.event_type == "config.released":
                raise RuntimeError("injected release failure")
            return super().append(cursor, draft)

    clock = ManualClock(NOW)
    writer = FailingWriter(clock)
    with pytest.raises(RuntimeError, match="injected release failure"):
        releases.record_releases(
            service, writer, clock, items, cancellations=DecisionActionCancellations(writer)
        )
    assert _decision_snapshot(admin, target) == before
    assert _decision_snapshot(admin, other) == other_before
    row = (
        admin.cursor()
        .execute(
            "SELECT COUNT(*) FROM ops.config_release WHERE kind = 'rule-set' "
            "AND identifier = ? AND version = '1.2.0'",
            rule,
        )
        .fetchone()
    )
    admin.rollback()
    assert row[0] == 0
    assert _audit_rows(admin, f"{rule}@1.2.0") == []
    assert _record(service, items) == 1
    _assert_release(admin, "rule-set", rule, "1.2.0", "open-decisions")
    assert _decision_snapshot(admin, target) == ("Proposed", 1, "superseded", 1, 1)
    assert _decision_snapshot(admin, after_new) == ("Proposed", 1, "superseded", 1, 1)
    assert _decision_snapshot(admin, other) == other_before
    after_open = _open_decision(
        unit_sql_connections, decision_types, run_token_keys, workflow, rule, request
    )
    assert _decision_snapshot(admin, after_open) == ("Proposed", 1, "superseded", 1, 1)
    row = (
        admin.cursor()
        .execute("SELECT reason FROM ops.run_request WHERE decision_id = ?", target)
        .fetchone()
    )
    admin.rollback()
    assert row[0] == "supersession"


def test_submission_racing_open_release_is_superseded(
    config_copy: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_token_keys: LocalRunTokenKeys,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Serialise a release and a submission on the case row under section 5.2."""
    suffix = uuid4().hex
    rule, workflow = f"rs-{suffix}", f"wf-{suffix}"
    _write_rule(config_copy, rule, "1.0.0", "new-proposals")
    _write_workflow(config_copy, workflow, rule)
    service = unit_sql_connections["decision-service"]()
    _record(service, _loaded(config_copy, decision_types))
    _write_rule(config_copy, rule, "1.1.0", "open-decisions")
    release = next(
        item
        for item in _loaded(config_copy, decision_types)
        if item.kind == "rule-set" and item.identifier == rule and item.version == "1.1.0"
    )
    acquired = threading.Event()
    failures: list[Exception] = []
    lock = releases.lock_configuration

    def signal_lock(cursor: Any) -> None:
        lock(cursor)
        acquired.set()

    monkeypatch.setattr(releases, "lock_configuration", signal_lock)

    def record() -> None:
        connection = unit_sql_connections["decision-service"]()
        try:
            assert _record(connection, [release]) == 1
        except Exception as error:
            failures.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=record)

    def start_release(connection: mssql_python.Connection, case_id: str) -> None:
        connection.cursor().execute(
            "SELECT case_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?", case_id
        ).fetchone()
        thread.start()
        assert acquired.wait(10)

    decision = _open_decision(
        unit_sql_connections,
        decision_types,
        run_token_keys,
        workflow,
        rule,
        request,
        before_submit=start_release,
    )
    thread.join(20)
    assert not thread.is_alive()
    assert failures == []
    assert _decision_snapshot(sql_connections(), decision) == ("Proposed", 1, "superseded", 1, 1)


def test_changed_release_refused_and_service_unready(
    config_copy: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_token_keys: LocalRunTokenKeys,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    sql_connections: Callable[[], mssql_python.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Refuse changed content for a recorded release and fail readiness (section 13.4)."""
    rule = f"rs-{uuid4().hex}"
    _write_rule(config_copy, rule, "1.0.0", "new-proposals")
    service, admin = unit_sql_connections["decision-service"](), sql_connections()
    _record(service, _loaded(config_copy, decision_types))
    original_hash = (
        admin.cursor()
        .execute(
            "SELECT content_hash FROM ops.config_release "
            "WHERE kind = 'rule-set' AND identifier = ? AND version = '1.0.0'",
            rule,
        )
        .fetchone()[0]
    )
    admin.rollback()

    completed = threading.Event()
    real_record = decision_app._record_configuration

    def observe(application: Any) -> bool:
        try:
            return real_record(application)
        finally:
            completed.set()

    monkeypatch.setenv("CONFIG_DIRECTORY", str(config_copy))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    monkeypatch.delenv("DECISION_TYPES_DIRECTORY", raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "configured")
    monkeypatch.setattr(
        decision_app, "_database_connection", unit_sql_connections["decision-service"]
    )
    monkeypatch.setattr(decision_app, "_database_ready", lambda: True)
    monkeypatch.setattr(decision_app.LocalRunTokenKeys, "from_pem", lambda *args: run_token_keys)
    monkeypatch.setattr(decision_app, "_record_configuration", observe)
    with TestClient(decision_app.create()) as client:
        assert completed.wait(30), "startup release pass did not complete"
        deadline = time.monotonic() + 30
        while client.get("/readyz").status_code != 200 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.get("/readyz").status_code == 200

    path = config_copy / "rule-sets" / f"{rule}-1.0.0.yaml"
    contents = yaml.safe_load(path.read_text(encoding="utf-8"))
    contents["parameters"]["withinLimit"]["upper"] = 11
    path.write_text(yaml.safe_dump(contents), encoding="utf-8")
    with pytest.raises(ContentFreeError) as error:
        _record(service, _loaded(config_copy, decision_types))
    assert error.value.code == "refused:release-changed"
    _assert_release(admin, "rule-set", rule, "1.0.0", "new-proposals")
    completed.clear()
    application = decision_app.create()
    with TestClient(application) as client:
        assert completed.wait(30), "startup release pass did not complete"
        assert client.get("/readyz").status_code == 503
        assert not application.state.releases_ready
    _assert_release(admin, "rule-set", rule, "1.0.0", "new-proposals")
    row = (
        admin.cursor()
        .execute(
            "SELECT content_hash FROM ops.config_release "
            "WHERE kind = 'rule-set' AND identifier = ? AND version = '1.0.0'",
            rule,
        )
        .fetchone()
    )
    admin.rollback()
    assert row[0] == original_hash


def test_missing_open_decision_rule_version_blocks_startup(
    config_copy: Path,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    run_token_keys: LocalRunTokenKeys,
    unit_sql_connections: dict[str, Callable[[], mssql_python.Connection]],
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> None:
    """Keep the rule versions of open decisions available for re-check (section 5.2)."""
    suffix = uuid4().hex
    rule, workflow = f"rs-{suffix}", f"wf-{suffix}"
    _write_rule(config_copy, rule, "1.0.0", "new-proposals")
    _write_rule(config_copy, rule, "1.1.0", "new-proposals")
    _write_workflow(config_copy, workflow, rule)
    service = unit_sql_connections["decision-service"]()
    _record(service, _loaded(config_copy, decision_types))
    _open_decision(unit_sql_connections, decision_types, run_token_keys, workflow, rule, request)

    completed = threading.Event()
    real_record = decision_app._record_configuration

    def observe(application: Any) -> bool:
        try:
            return real_record(application)
        finally:
            completed.set()

    monkeypatch.setenv("CONFIG_DIRECTORY", str(config_copy))
    monkeypatch.setenv("CONTRACTS_DIRECTORY", str(ROOT / "contracts"))
    monkeypatch.delenv("DECISION_TYPES_DIRECTORY", raising=False)
    monkeypatch.setenv("DATABASE_CONNECTION_STRING", "configured")
    monkeypatch.setenv("RUN_TOKEN_PRIVATE_KEY_FILE", "configured")
    monkeypatch.setattr(
        decision_app, "_database_connection", unit_sql_connections["decision-service"]
    )
    monkeypatch.setattr(decision_app, "_database_ready", lambda: True)
    monkeypatch.setattr(decision_app.LocalRunTokenKeys, "from_pem", lambda *args: run_token_keys)
    monkeypatch.setattr(decision_app, "_record_configuration", observe)
    with TestClient(decision_app.create()) as client:
        assert completed.wait(30), "startup release pass did not complete"
        deadline = time.monotonic() + 30
        while client.get("/readyz").status_code != 200 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert client.get("/readyz").status_code == 200

    (config_copy / "rule-sets" / f"{rule}-1.0.0.yaml").unlink()
    assert _loaded(config_copy, decision_types)
    completed.clear()
    application = decision_app.create()
    with TestClient(application) as client:
        assert completed.wait(30), "startup release pass did not complete"
        assert client.get("/readyz").status_code == 503
        assert not application.state.releases_ready
