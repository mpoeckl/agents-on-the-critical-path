from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from critical_path.rules.model import Fact
from critical_path.rules.releases import load_rule_sets
from tool_gateway.sample_rules import HelloLimits

NOW = datetime(2026, 1, 31, tzinfo=UTC)
RELEASE = load_rule_sets(Path("config/rule-sets"))[("hello-limits", "1.2.0")]


@pytest.mark.parametrize(
    "effort,result,feasible,ack",
    [
        (6, "pass", True, []),
        (9, "warning", True, ["near-limit"]),
        (10, "warning", True, ["near-limit"]),
        (11, "fail", False, []),
    ],
)
def test_effort_golden(effort, result, feasible, ack):
    facts = [
        Fact("effortHours", effort, "list_hello_options", option_id="OPT-1"),
        Fact("asOf", NOW.isoformat(), "sample-record"),
    ]
    evaluation = HelloLimits(RELEASE).evaluate(["OPT-1"], facts, RELEASE.parameters, NOW)[0]
    assert evaluation.results[0].result == result
    assert evaluation.feasible is feasible
    assert evaluation.acknowledgements_required == ack


@pytest.mark.parametrize(
    "facts,reason",
    [
        ([Fact("asOf", NOW.isoformat(), "sample-record")], "input-missing"),
        (
            [
                Fact("effortHours", 6, "other", option_id="OPT-1"),
                Fact("asOf", NOW.isoformat(), "sample-record"),
            ],
            "input-missing",
        ),
        (
            [
                Fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
                Fact("effortHours", 7, "estimate_effort", option_id="OPT-1"),
                Fact("asOf", NOW.isoformat(), "sample-record"),
            ],
            "input-contradictory",
        ),
        (
            [
                Fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
                Fact("asOf", (NOW - timedelta(days=31)).isoformat(), "sample-record"),
            ],
            "input-stale",
        ),
        (
            [
                Fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
                Fact("asOf", None, "sample-record"),
            ],
            "input-missing",
        ),
        ([Fact("effortHours", 6, "list_hello_options", option_id="OPT-1")], "input-missing"),
    ],
)
def test_unknown_golden(facts, reason):
    evaluation = HelloLimits(RELEASE).evaluate(["OPT-1"], facts, RELEASE.parameters, NOW)[0]
    assert not evaluation.feasible
    assert evaluation.acknowledgements_required == []
    assert reason in [result.reason for result in evaluation.results]
    assert any(result.result == "not_assessed" for result in evaluation.results)


def test_out_of_range_utc_confirmation_is_missing():
    facts = [
        Fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
        Fact("asOf", "0001-01-01T00:00:00+01:00", "sample-record"),
    ]
    evaluation = HelloLimits(RELEASE).evaluate(["OPT-1"], facts, RELEASE.parameters, NOW)[0]
    assert not evaluation.feasible
    assert evaluation.results[1].reason == "input-missing"


def test_every_accepted_record_requires_its_own_as_of() -> None:
    facts = [
        Fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
        Fact("asOf", NOW.isoformat(), "sample-record", source_id="record-one"),
        Fact("plannedEffort", 5, "sample-record", source_id="record-two"),
    ]
    evaluation = HelloLimits(RELEASE).evaluate(["OPT-1"], facts, RELEASE.parameters, NOW)[0]
    assert not evaluation.feasible
    assert evaluation.results[1].result == "not_assessed"
    assert evaluation.results[1].reason == "input-missing"
