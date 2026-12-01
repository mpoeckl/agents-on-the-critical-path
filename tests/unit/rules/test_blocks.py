from datetime import UTC, date, datetime, timedelta

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.rules.blocks import (
    Freshness,
    allowed_values,
    date_order,
    date_window,
    input_freshness,
    required_evidence,
    threshold,
)
from critical_path.rules.model import Fact, RuleOutcome

NOW = datetime(2026, 1, 10, tzinfo=UTC)
SOURCES = {"value": ["records"], "first": ["records"], "second": ["records"]}
FRESHNESS = Freshness(NOW, {"records": timedelta(days=1)})


@pytest.mark.parametrize(
    ("value", "result", "reason"),
    [
        (9, "fail", "below-limit"),
        (10, "warning", "near-limit"),
        (12, "warning", "near-limit"),
        (12.01, "pass", None),
        (17.99, "pass", None),
        (18, "warning", "near-limit"),
        (20, "warning", "near-limit"),
        (21, "fail", "over-limit"),
        (True, "not_assessed", "input-missing"),
        ("12", "not_assessed", "input-missing"),
    ],
)
def test_threshold_golden(value, result, reason):
    fact = Fact("value", value, "records", observed_at=NOW)
    actual = threshold(
        [fact],
        "threshold",
        name="value",
        accepted_sources=SOURCES,
        lower=10,
        upper=20,
        warning_band=2,
        unit="unit",
        freshness=FRESHNESS,
    )
    assert (actual.result, actual.reason, actual.facts) == (result, reason, (fact,))


@pytest.mark.parametrize(
    ("value", "result", "reason"),
    [
        ("2026-01-07", "fail", "outside-window"),
        ("2026-01-08", "warning", "window-tolerance"),
        ("2026-01-09", "warning", "window-tolerance"),
        ("2026-01-10", "pass", None),
        ("2026-01-20", "pass", None),
        ("2026-01-21", "warning", "window-tolerance"),
        ("2026-01-22", "warning", "window-tolerance"),
        ("2026-01-23", "fail", "outside-window"),
        ("invalid", "not_assessed", "input-missing"),
    ],
)
def test_date_window_golden(value, result, reason):
    actual = date_window(
        [Fact("value", value, "records", observed_at=NOW)],
        "window",
        name="value",
        accepted_sources=SOURCES,
        start=date(2026, 1, 10),
        end=date(2026, 1, 20),
        tolerance=timedelta(days=2),
        freshness=FRESHNESS,
    )
    assert (actual.result, actual.reason) == (result, reason)


@pytest.mark.parametrize(
    ("first", "second", "non_working", "result", "reason"),
    [
        ("2026-01-10", "2026-01-09", None, "fail", "order-violated"),
        ("2026-01-10", "2026-01-10", None, "fail", "order-violated"),
        ("2026-01-10", "2026-01-11", None, "fail", "gap-too-small"),
        ("2026-01-10", "2026-01-12", None, "pass", None),
        ("2026-01-10", "2026-01-13", None, "pass", None),
        ("2026-01-10", "2026-01-12", {date(2026, 1, 11)}, "fail", "gap-too-small"),
        ("2026-01-10", "2026-01-13", {date(2026, 1, 11)}, "pass", None),
        ("bad", "2026-01-13", None, "not_assessed", "input-missing"),
    ],
)
def test_date_order_golden(first, second, non_working, result, reason):
    actual = date_order(
        [
            Fact("first", first, "records", observed_at=NOW),
            Fact("second", second, "records", observed_at=NOW),
        ],
        "order",
        earlier="first",
        later="second",
        accepted_sources=SOURCES,
        minimum_gap=2,
        non_working_dates=non_working,
        freshness=FRESHNESS,
    )
    assert (actual.result, actual.reason) == (result, reason)


@pytest.mark.parametrize(
    ("items", "when", "result", "reason"),
    [
        (
            [{"kind": "permit", "validFrom": "2026-01-10", "validUntil": "2026-01-20"}],
            "2026-01-10",
            "pass",
            None,
        ),
        (
            [{"kind": "permit", "validFrom": "2026-01-10", "validUntil": "2026-01-20"}],
            "2026-01-20",
            "pass",
            None,
        ),
        (
            [{"kind": "permit", "validFrom": "2026-01-10", "validUntil": "2026-01-20"}],
            "2026-01-09",
            "fail",
            "evidence-invalid",
        ),
        (
            [{"kind": "permit", "validFrom": "2026-01-10", "validUntil": "2026-01-20"}],
            "2026-01-21",
            "fail",
            "evidence-invalid",
        ),
        ([], "2026-01-10", "fail", "evidence-missing"),
        ([{"kind": "permit"}], "2026-01-10", "not_assessed", "input-missing"),
    ],
)
def test_required_evidence_golden(items, when, result, reason):
    actual = required_evidence(
        [
            Fact("first", items, "records", observed_at=NOW),
            Fact("second", when, "records", observed_at=NOW),
        ],
        "evidence",
        evidence="first",
        relevant_date="second",
        accepted_sources=SOURCES,
        required_kinds=["permit"],
        freshness=FRESHNESS,
    )
    assert (actual.result, actual.reason) == (result, reason)


@pytest.mark.parametrize(
    ("value", "allowed", "denied", "result", "reason"),
    [
        ("a", ["a"], None, "pass", None),
        ("b", ["a"], None, "fail", "value-not-allowed"),
        ("a", None, ["a"], "fail", "value-denied"),
        ("b", None, ["a"], "pass", None),
        (None, ["a"], None, "not_assessed", "input-missing"),
    ],
)
def test_allowed_values_golden(value, allowed, denied, result, reason):
    actual = allowed_values(
        [Fact("value", value, "records", observed_at=NOW)],
        "values",
        name="value",
        accepted_sources=SOURCES,
        list_reference="codes",
        list_version="1",
        allowed=allowed,
        denied=denied,
        freshness=FRESHNESS,
    )
    assert (actual.result, actual.reason) == (result, reason)


@pytest.mark.parametrize(
    ("observed", "result", "reason"),
    [
        (NOW, "pass", None),
        (NOW - timedelta(days=1), "pass", None),
        (NOW - timedelta(days=1, microseconds=1), "not_assessed", "input-stale"),
        (None, "not_assessed", "input-missing"),
        (NOW + timedelta(seconds=1), "not_assessed", "input-missing"),
    ],
)
def test_freshness_golden(observed, result, reason):
    actual = input_freshness(
        [Fact("value", 1, "records", observed_at=observed)],
        "freshness",
        names=["value"],
        accepted_sources=SOURCES,
        freshness=Freshness(NOW, {"records": timedelta(days=1)}),
    )
    assert (actual.result, actual.reason) == (result, reason)


@pytest.mark.parametrize(
    "block", ["threshold", "window", "order", "evidence", "values", "freshness"]
)
@pytest.mark.parametrize("mode", ["missing", "contradictory", "unaccepted", "stale"])
def test_all_blocks_refuse_unknown_inputs(block, mode):
    values = {"value": 15, "first": "2026-01-10", "second": "2026-01-12"}
    if block == "window":
        values["value"] = "2026-01-10"
    if block == "values":
        values["value"] = "a"
    if block == "evidence":
        values["first"] = [
            {"kind": "permit", "validFrom": "2026-01-01", "validUntil": "2026-02-01"}
        ]
    names = ["first", "second"] if block in ("order", "evidence") else ["value"]
    facts = [Fact(name, values[name], "records", observed_at=NOW) for name in names]
    if mode == "missing":
        facts.pop(0)
    elif mode == "unaccepted":
        facts[0] = Fact(names[0], values[names[0]], "other", observed_at=NOW)
    elif mode == "contradictory":
        facts.append(Fact(names[0], "different", "records", observed_at=NOW))
    else:
        facts[0] = Fact(names[0], values[names[0]], "records", observed_at=NOW - timedelta(days=2))
    freshness = Freshness(NOW, {"records": timedelta(days=1)})
    common = {"accepted_sources": SOURCES, "freshness": freshness}
    if block == "threshold":
        result = threshold(facts, block, name="value", lower=10, unit="unit", **common)
    elif block == "window":
        result = date_window(
            facts, block, name="value", start=date(2026, 1, 1), end=date(2026, 1, 31), **common
        )
    elif block == "order":
        result = date_order(facts, block, earlier="first", later="second", minimum_gap=1, **common)
    elif block == "evidence":
        result = required_evidence(
            facts,
            block,
            evidence="first",
            relevant_date="second",
            required_kinds=["permit"],
            **common,
        )
    elif block == "values":
        result = allowed_values(
            facts,
            block,
            name="value",
            allowed=["a"],
            list_reference="list",
            list_version="1",
            **common,
        )
    else:
        result = input_freshness(facts, block, names=names, **common)
    reason = {
        "missing": "input-missing",
        "unaccepted": "input-missing",
        "contradictory": "input-contradictory",
        "stale": "input-stale",
    }[mode]
    assert (result.result, result.reason) == (RuleOutcome.NOT_ASSESSED, reason)


def test_duplicate_observation_cannot_hide_staleness():
    facts = [
        Fact("value", 1, "records", observed_at=NOW),
        Fact("value", 1, "records", observed_at=NOW - timedelta(days=2)),
    ]
    result = input_freshness(
        facts,
        "fresh",
        names=["value"],
        accepted_sources=SOURCES,
        freshness=Freshness(NOW, {"records": timedelta(days=1)}),
    )
    assert (result.result, result.reason) == (RuleOutcome.NOT_ASSESSED, "input-stale")


def test_invalid_configuration_has_content_free_error():
    with pytest.raises(ContentFreeError):
        threshold(
            [],
            "r",
            name="value",
            accepted_sources=SOURCES,
            lower=2,
            upper=1,
            unit="u",
            freshness=FRESHNESS,
        )


def test_mixed_case_and_option_facts():
    facts = [
        Fact("first", "2026-01-10", "records", observed_at=NOW),
        Fact("second", "2026-01-12", "records", observed_at=NOW, option_id="option"),
    ]
    result = date_order(
        facts,
        "order",
        earlier="first",
        later="second",
        minimum_gap=2,
        accepted_sources=SOURCES,
        freshness=FRESHNESS,
        option_id="option",
        input_options={"first": None},
    )
    assert result.result == RuleOutcome.PASS
    result = input_freshness(
        facts,
        "fresh",
        names=["first", "second"],
        accepted_sources=SOURCES,
        freshness=FRESHNESS,
        option_id="option",
        input_options={"first": None},
    )
    assert result.result == RuleOutcome.PASS


def test_evidence_from_case_with_option_date():
    facts = [
        Fact(
            "first",
            [{"kind": "permit", "validFrom": "2026-01-01", "validUntil": "2026-01-31"}],
            "records",
            observed_at=NOW,
        ),
        Fact("second", "2026-01-12", "records", observed_at=NOW, option_id="option"),
    ]
    result = required_evidence(
        facts,
        "evidence",
        evidence="first",
        relevant_date="second",
        required_kinds=["permit"],
        accepted_sources=SOURCES,
        freshness=FRESHNESS,
        option_id="option",
        input_options={"first": None},
    )
    assert result.result == RuleOutcome.PASS


def test_null_fact_is_not_fresh():
    result = input_freshness(
        [Fact("value", None, "records", observed_at=NOW)],
        "fresh",
        names=["value"],
        accepted_sources=SOURCES,
        freshness=FRESHNESS,
    )
    assert (result.result, result.reason) == (RuleOutcome.NOT_ASSESSED, "input-missing")


@pytest.mark.parametrize(
    "observed,limits,expected",
    [(None, {"records": timedelta(days=1)}, "not_assessed"), (None, {}, "pass")],
)
def test_freshness_metadata_for_declared_sources(observed, limits, expected):
    result = threshold(
        [Fact("value", 12, "records", observed_at=observed)],
        "threshold",
        name="value",
        accepted_sources=SOURCES,
        lower=10,
        unit="unit",
        freshness=Freshness(NOW, limits),
    )
    assert result.result == expected


def test_input_freshness_requires_age_limits_for_accepted_sources():
    with pytest.raises(ContentFreeError, match="refused:invalid-arguments"):
        input_freshness(
            [], "fresh", names=["value"], accepted_sources=SOURCES, freshness=Freshness(NOW, {})
        )


@pytest.mark.parametrize("lower,upper,value", [(10, None, 10), (None, 20, 20)])
def test_threshold_one_sided_limits_are_inclusive(lower, upper, value):
    result = threshold(
        [Fact("value", value, "records", observed_at=NOW)],
        "threshold",
        name="value",
        accepted_sources=SOURCES,
        lower=lower,
        upper=upper,
        unit="unit",
        freshness=FRESHNESS,
    )
    assert result.result == RuleOutcome.PASS
