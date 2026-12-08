"""Configuration release recording under sections 5.2 and 13.4."""

from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.agents.specifications import load_agent_specifications, load_tool_manifests
from critical_path.core.canonical import content_hash
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.decisions import releases
from critical_path.decisions.config import load_decision_types
from critical_path.rules.releases import load_rule_sets

ROOT = Path(__file__).resolve().parents[3]
CLOCK = ManualClock(datetime(2026, 1, 1, tzinfo=UTC))
HASH = "sha256:" + "a" * 64


class Cursor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.recorded: str | None = None
        self.rows: list[tuple[object, ...]] = []
        self.open_releases: list[tuple[object, ...]] = []
        self.insert_error: Exception | None = None
        self.closes = 0

    def execute(self, sql: str, *parameters: Any) -> "Cursor":
        self.calls.append((sql, parameters))
        if sql.startswith("INSERT INTO ops.config_release") and self.insert_error:
            error = self.insert_error
            self.insert_error = None
            raise error
        return self

    def fetchone(self) -> tuple[object, ...] | None:
        if "sp_getapplock" in self.calls[-1][0]:
            return (0,)
        return (self.recorded,) if self.recorded is not None else None

    def fetchall(self) -> list[tuple[object, ...]]:
        if "FROM ops.config_release WHERE applies_to" in self.calls[-1][0]:
            return self.open_releases
        return self.rows if "FROM ops.decision AS d" in self.calls[-1][0] else []

    def close(self) -> None:
        self.closes += 1


def connection_for(cursor: Cursor) -> Mock:
    connection = Mock()
    connection.cursor.return_value = cursor
    return connection


def loaded() -> tuple[dict[Any, Any], dict[Any, Any], dict[Any, Any]]:
    types = load_decision_types(ROOT / "config/decision-types", ROOT / "contracts")
    rules = load_rule_sets(ROOT / "config/rule-sets")
    manifests = load_tool_manifests(ROOT / "config/tools/manifests.yaml")
    agents = load_agent_specifications(
        ROOT / "config/agents",
        contracts_directory=ROOT / "contracts/agents",
        manifests=manifests,
    )
    workflows = load_workflow_definitions(
        ROOT / "config/workflows",
        decision_types=types,
        rule_sets=rules,
        tools=manifests.tools,
        agents=agents,
    )
    return types, rules, workflows


def test_hashes_stable_for_loaded_content_and_change_with_parameter() -> None:
    types, rules, workflows = loaded()
    baseline = releases.releases_of(types, rules, workflows)
    assert baseline == releases.releases_of(*loaded())
    rule = next(iter(rules.values()))
    workflow = next(iter(workflows.values()))
    assert baseline[0].content_hash == content_hash(next(iter(types.values())))
    assert baseline[1].content_hash == content_hash(asdict(rule))
    workflow_release = next(item for item in baseline if item.reference == "hello-request@1")
    assert workflow_release.content_hash == content_hash(asdict(workflow))
    changed = replace(rule, parameters={**rule.parameters, "newParameter": 123})
    changed_rules = {**rules, (rule.identifier, rule.version): changed}
    altered = releases.releases_of(types, changed_rules, workflows)
    assert baseline[0].content_hash == altered[0].content_hash
    assert baseline[1].content_hash != altered[1].content_hash
    assert baseline[2].content_hash == altered[2].content_hash


def test_release_order_is_identifier_then_numeric_or_semantic_version() -> None:
    types, rules, workflows = loaded()
    rule = next(iter(rules.values()))
    workflow = next(iter(workflows.values()))
    decision = next(iter(types.values()))
    types = {("b", 1): decision, ("a", 10): decision, ("a", 2): decision}
    rules = {
        ("a", version): replace(rule, identifier="a", version=version)
        for version in ("1.10.0", "1.2.0", "1.2.0-rc.2", "1.2.0-rc.10")
    }
    workflows = {
        ("w", version): replace(workflow, workflow="w", version=version) for version in (10, 2)
    }
    assert [
        (item.kind, item.reference) for item in releases.releases_of(types, rules, workflows)
    ] == [
        ("decision-type", "a@2"),
        ("decision-type", "a@10"),
        ("decision-type", "b@1"),
        ("rule-set", "a@1.2.0-rc.2"),
        ("rule-set", "a@1.2.0-rc.10"),
        ("rule-set", "a@1.2.0"),
        ("rule-set", "a@1.10.0"),
        ("workflow", "w@2"),
        ("workflow", "w@10"),
    ]


@pytest.mark.parametrize("kind", ["decision-type", "rule-set", "workflow"])
@pytest.mark.parametrize("applies_to", ["new-proposals", "open-decisions"])
def test_records_release_event(kind: str, applies_to: str, monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = Cursor()
    connection = connection_for(cursor)
    record = Mock()
    monkeypatch.setattr(releases.events, "record", record)
    release = releases.Release(
        kind, "example", "1.2.0" if kind == "rule-set" else "2", applies_to, HASH
    )
    writer, cancellations = Mock(), Mock()
    assert (
        releases.record_releases(connection, writer, CLOCK, [release], cancellations=cancellations)
        == 1
    )
    event = record.call_args.args[2]
    key = {"decision-type": "decisionType", "rule-set": "ruleSets", "workflow": "workflow"}[kind]
    expected = [release.reference] if kind == "rule-set" else release.reference
    assert event.versions == {key: expected}
    assert event.chain_id == "unit:decision-service"
    assert event.event_type == "config.released"
    assert event.zone == "local"
    assert event.actor == {"type": "workload", "ref": "decision-service"}
    assert event.outcome == f"released:{applies_to}"
    assert record.call_args.args[:2] == (cursor, writer)
    connection.commit.assert_called_once()
    connection.rollback.assert_not_called()
    assert cursor.closes == 1


def test_existing_release_is_skipped_or_changed_release_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = Cursor()
    connection = connection_for(cursor)
    record = Mock()
    monkeypatch.setattr(releases.events, "record", record)
    release = releases.Release("rule-set", "example", "1.0.0", "new-proposals", HASH)
    cursor.recorded = HASH
    assert releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock()) == 0
    cursor.recorded = "sha256:" + "b" * 64
    with pytest.raises(ContentFreeError) as error:
        releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock())
    assert error.value.code == "refused:release-changed"
    assert not any(sql.startswith("INSERT") for sql, _ in cursor.calls)
    record.assert_not_called()
    connection.rollback.assert_called_once()


def test_recorded_open_release_does_not_lock_cases() -> None:
    cursor = Cursor()
    cursor.recorded = HASH
    connection = connection_for(cursor)
    release = releases.Release("rule-set", "example", "1.0.0", "open-decisions", HASH)
    assert releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock()) == 0
    assert not any("ops.[case]" in sql for sql, _ in cursor.calls)
    connection.commit.assert_called_once()


def test_configuration_lock_failure_is_content_free_and_rolls_back() -> None:
    cursor = Cursor()
    cursor.fetchone = Mock(return_value=(-1,))  # type: ignore[method-assign]
    connection = connection_for(cursor)
    release = releases.Release("workflow", "example", "1", "new-proposals", HASH)
    with pytest.raises(ContentFreeError) as error:
        releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock())
    assert error.value.code == "refused:database-error"
    assert len(cursor.calls) == 1
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_open_release_selects_only_earlier_matching_rule_sets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cursor = Cursor()
    cursor.rows = [
        ("earlier", "e1"),
        ("same", "e2"),
        ("other", "e3"),
        ("later", "e4"),
        ("pre", "e5"),
    ]
    contents = {
        "e1": ["example@1.9.0"],
        "e2": ["example@1.10.0"],
        "e3": ["another@1.0.0"],
        "e4": ["example@2.0.0"],
        "e5": ["example@1.10.0-rc.1"],
    }
    read = Mock(
        side_effect=lambda _cursor, key: SimpleNamespace(
            content={"versions": {"ruleSets": contents[key]}}
        )
    )
    supersede = Mock()
    monkeypatch.setattr(releases.evidence, "get", read)
    monkeypatch.setattr(releases.supersession, "supersede_with_cursor", supersede)
    monkeypatch.setattr(releases.events, "record", Mock())
    release = releases.Release("rule-set", "example", "1.10.0", "open-decisions", HASH)
    connection = connection_for(cursor)
    writer, cancellations = Mock(), Mock()
    assert (
        releases.record_releases(connection, writer, CLOCK, [release], cancellations=cancellations)
        == 1
    )
    assert [call.kwargs["decision_id"] for call in supersede.call_args_list] == ["earlier", "pre"]
    assert all(
        call.args == (cursor,) and call.kwargs["reason"] == "supersession"
        for call in supersede.call_args_list
    )
    query = next(sql for sql, _ in cursor.calls if "FROM ops.decision AS d" in sql)
    assert "ops.readback_candidate" in query and "ops.reconciliation" in query
    assert "p.status = 'current'" in query
    case_lock = next(
        index
        for index, (sql, _) in enumerate(cursor.calls)
        if "ops.[case] WITH (UPDLOCK, HOLDLOCK)" in sql
    )
    decision_read = next(
        index for index, (sql, _) in enumerate(cursor.calls) if "FROM ops.decision AS d" in sql
    )
    insert = next(index for index, (sql, _) in enumerate(cursor.calls) if sql.startswith("INSERT"))
    hash_read = next(
        index for index, (sql, _) in enumerate(cursor.calls) if "SELECT content_hash" in sql
    )
    assert hash_read < case_lock < insert < decision_read
    assert "sp_getapplock" in cursor.calls[0][0]
    connection.commit.assert_called_once()


@pytest.mark.parametrize(
    ("kind", "release_version", "versions", "matches"),
    [
        ("decision-type", "10", {"decisionType": "example@2"}, True),
        ("decision-type", "2", {"decisionType": "example@2"}, False),
        ("workflow", "2", {"workflow": "example@1"}, True),
        ("workflow", "2", {"workflow": "other@1"}, False),
        ("rule-set", "1.2.0", {"ruleSets": ["example@1.2.0+build"]}, False),
    ],
)
def test_version_matching(
    kind: str, release_version: str, versions: dict[str, Any], matches: bool
) -> None:
    release = releases.Release(kind, "example", release_version, "open-decisions", HASH)
    assert releases._matches(versions, release) is matches


@pytest.mark.parametrize(
    ("rows", "versions", "expected"),
    [
        ([("rule-set", "example", "1.2.0")], {"ruleSets": ["example@1.0.0"]}, True),
        ([("rule-set", "example", "1.2.0")], {"ruleSets": ["example@1.2.0"]}, False),
        ([("rule-set", "other", "2.0.0")], {"ruleSets": ["example@1.0.0"]}, False),
        ([("decision-type", "example", "2")], {"decisionType": "example@1"}, True),
        ([("workflow", "example", "2")], {"workflow": "example@1"}, True),
        ([], {"ruleSets": ["example@1.0.0"]}, False),
    ],
)
def test_submission_checks_only_open_decision_releases(
    rows: list[tuple[object, ...]], versions: dict[str, Any], expected: bool
) -> None:
    cursor = Cursor()
    cursor.open_releases = rows
    assert releases.superseded_by_release(cursor, versions) is expected
    assert cursor.calls[0][1] == ("open-decisions",)


def test_failure_rolls_back_release_and_supersession(monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = Cursor()
    cursor.rows = [("decision", "evidence")]
    connection = connection_for(cursor)
    monkeypatch.setattr(
        releases.evidence,
        "get",
        Mock(return_value=SimpleNamespace(content={"versions": {"workflow": "example@1"}})),
    )
    supersede = Mock()
    monkeypatch.setattr(releases.supersession, "supersede_with_cursor", supersede)
    monkeypatch.setattr(releases.events, "record", Mock(side_effect=RuntimeError("failure")))
    release = releases.Release("workflow", "example", "2", "open-decisions", HASH)
    with pytest.raises(RuntimeError):
        releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock())
    supersede.assert_called_once()
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


@pytest.mark.parametrize("same", [True, False])
def test_replica_insert_race_rechecks_hash(same: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    cursor = Cursor()
    cursor.insert_error = RuntimeError("SQL error 2627")
    connection = connection_for(cursor)
    record = Mock()
    monkeypatch.setattr(releases.events, "record", record)
    recorded_hash = Mock(side_effect=[None, HASH if same else "sha256:" + "b" * 64])
    monkeypatch.setattr(releases, "_recorded_hash", recorded_hash)
    release = releases.Release("workflow", "example", "2", "new-proposals", HASH)
    if same:
        assert (
            releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock())
            == 0
        )
        connection.commit.assert_called_once()
    else:
        with pytest.raises(ContentFreeError) as error:
            releases.record_releases(connection, Mock(), CLOCK, [release], cancellations=Mock())
        assert error.value.code == "refused:release-changed"
        connection.commit.assert_not_called()
    record.assert_not_called()
    assert connection.rollback.call_count >= 1
    assert sum("sp_getapplock" in sql for sql, _ in cursor.calls) == 2
