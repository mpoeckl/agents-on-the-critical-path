"""Proposal release checks under sections 5.2 and 13.4."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.core.errors import ContentFreeError
from critical_path.decisions import config, releases
from critical_path.rules.releases import load_rule_sets
from decision_service import routes


@pytest.fixture
def release_input(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, SimpleNamespace, dict]:
    """Create recorded releases for the sample workflow under section 13.4."""
    monkeypatch.setenv("CONFIG_DIRECTORY", "config")
    types = config.load_decision_types(Path("config/decision-types"), Path("contracts"))
    rules = load_rule_sets("config/rule-sets")
    workflows = load_workflow_definitions("config/workflows", decision_types=types, rule_sets=rules)
    loaded = releases.releases_of(types, rules, workflows)
    rows = [(r.kind, r.identifier, r.version, r.content_hash) for r in loaded]
    cursor = Mock()
    cursor.execute.return_value.fetchall.return_value = rows
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(decision_types=types)))
    body = {
        "versions": {
            "decisionType": "hello-decision@1",
            "workflow": "hello-request@1",
            "ruleSets": ["hello-limits@1.2.0"],
        },
        "options": [{"ruleResults": [{"ruleSet": "hello-limits@1.2.0"}]}],
    }
    return cursor, request, body


def test_current_releases_accepted(release_input: tuple[Mock, SimpleNamespace, dict]) -> None:
    cursor, request, body = release_input
    routes._check_current_releases(cursor, request, body)


@pytest.mark.parametrize(
    "release",
    [
        ("decision-type", "hello-decision", "2"),
        ("workflow", "hello-request", "2"),
        ("rule-set", "hello-limits", "1.10.0"),
        ("rule-set", "hello-limits", "1.2.1-rc.1"),
    ],
)
def test_stale_releases_refused(
    release_input: tuple[Mock, SimpleNamespace, dict], release: tuple[str, str, str]
) -> None:
    cursor, request, body = release_input
    cursor.execute.return_value.fetchall.return_value.append((*release, "sha256:new"))
    with pytest.raises(ContentFreeError, match="validation"):
        routes._check_current_releases(cursor, request, body)


@pytest.mark.parametrize("change", ["missing", "extra", "result", "hash", "unknown"])
def test_unbound_or_unrecorded_configuration_refused(
    release_input: tuple[Mock, SimpleNamespace, dict], change: str
) -> None:
    cursor, request, body = release_input
    body = deepcopy(body)
    if change == "missing":
        body["versions"]["ruleSets"] = []
    elif change == "extra":
        body["versions"]["ruleSets"].append("unknown@1.0.0")
    elif change == "result":
        body["options"][0]["ruleResults"][0]["ruleSet"] = "unknown@1.0.0"
    elif change == "unknown":
        body["versions"]["workflow"] = "unknown@1"
    else:
        rows = cursor.execute.return_value.fetchall.return_value
        rows[0] = (*rows[0][:3], "sha256:wrong")
    with pytest.raises(ContentFreeError, match="validation"):
        routes._check_current_releases(cursor, request, body)


def test_submission_locks_before_check_and_rolls_back_on_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = Mock()
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(connection_factory=lambda: connection))
    )
    connection.cursor.return_value.execute.return_value.fetchone.return_value = None
    calls = []
    monkeypatch.setattr(routes.releases, "lock_configuration", lambda cursor: calls.append("lock"))

    def reject(cursor: object, request: object, body: object) -> None:
        calls.append("check")
        raise ContentFreeError("validation")

    monkeypatch.setattr(routes, "_check_current_releases", reject)
    with pytest.raises(ContentFreeError):
        routes.submit_proposal("run", request, {}, identity=Mock())
    assert calls == ["lock", "check"]
    connection.rollback.assert_called_once()
    connection.close.assert_called_once()


def test_submission_replay_skips_current_check(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Mock()
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                connection_factory=lambda: connection,
                decision_types={},
                contracts_dir="contracts",
            )
        )
    )
    connection.cursor.return_value.execute.return_value.fetchone.return_value = (1,)
    lock = Mock()
    check = Mock()
    submit = Mock(return_value={"version": 1})
    monkeypatch.setattr(routes.releases, "lock_configuration", lock)
    monkeypatch.setattr(routes, "_check_current_releases", check)
    monkeypatch.setattr(routes.proposals, "submit", submit)
    assert routes.submit_proposal("run", request, {}, identity=Mock()) == {"version": 1}
    lock.assert_called_once()
    check.assert_not_called()
    submit.assert_called_once()
