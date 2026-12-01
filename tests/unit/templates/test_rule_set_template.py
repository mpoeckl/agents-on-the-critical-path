"""Bind the rule-set template suite to hello-limits and its golden cases."""

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from critical_path.rules.model import Fact, RuleOutcome, RuleSet
from critical_path.rules.releases import RuleSetRelease, load_rule_sets

ROOT = Path(__file__).resolve().parents[3]
test_path = ROOT / "templates/rule-set/test_rule_set.py"
test_spec = importlib.util.spec_from_file_location("rule_set_template_tests", test_path)
assert test_spec is not None and test_spec.loader is not None
template_tests = importlib.util.module_from_spec(test_spec)
sys.modules[test_spec.name] = template_tests
test_spec.loader.exec_module(template_tests)

implementation_path = ROOT / "templates/rule-set/rule_set.py"
implementation_spec = importlib.util.spec_from_file_location(
    "rule_set_template_implementation", implementation_path
)
assert implementation_spec is not None and implementation_spec.loader is not None
template_implementation = importlib.util.module_from_spec(implementation_spec)
sys.modules[implementation_spec.name] = template_implementation
implementation_spec.loader.exec_module(template_implementation)

NOW = datetime(2026, 1, 31, tzinfo=UTC)
RELEASE = load_rule_sets(ROOT / "config/rule-sets")[("hello-limits", "1.2.0")]


def _fact(
    name: str,
    value: object,
    source: str,
    *,
    option_id: str | None = None,
) -> Fact:
    return Fact(
        name,
        value,  # type: ignore[arg-type]
        source,
        source_id="sample-id",
        source_version="1",
        option_id=option_id,
    )


def _case(
    name: str,
    facts: tuple[Fact, ...],
    within_limit: tuple[RuleOutcome, str | None],
    input_fresh: tuple[RuleOutcome, str | None] = (RuleOutcome.PASS, None),
    *,
    input_states: dict[str, str] | None = None,
    input_rules: dict[str, tuple[str, ...]] | None = None,
) -> template_tests.GoldenCase:
    """Make one hello-limits case with an expectation for every rule."""
    return template_tests.GoldenCase(
        name=name,
        option_ids=("OPT-1",),
        facts=facts,
        parameters=RELEASE.parameters,
        expected={
            ("OPT-1", "within-limit"): template_tests.ExpectedResult(*within_limit),
            ("OPT-1", "input-fresh"): template_tests.ExpectedResult(*input_fresh),
        },
        input_states=input_states or {},
        input_rules=input_rules or {},
    )


def _hello_limits_cases(release: RuleSetRelease) -> tuple[template_tests.GoldenCase, ...]:
    """Fix representative, boundary and not-assessable hello-limits cases."""
    effort_source = release.contract.inputs[0].accepted_sources
    as_of_source = release.contract.inputs[1].accepted_sources[0]

    def facts(effort: object = 6, as_of: object = NOW.isoformat()) -> tuple[Fact, ...]:
        values = [_fact("asOf", as_of, as_of_source)]
        if effort is not None:
            values.append(_fact("effortHours", effort, effort_source[0], option_id="OPT-1"))
        return tuple(values)

    return (
        _case("representative-pass", facts(6), (RuleOutcome.PASS, None)),
        _case("warning-boundary", facts(9), (RuleOutcome.WARNING, "near-limit")),
        _case("upper-boundary", facts(10), (RuleOutcome.WARNING, "near-limit")),
        _case("over-limit", facts(11), (RuleOutcome.FAIL, "over-limit")),
        _case(
            "missing-effort",
            facts(None),
            (RuleOutcome.NOT_ASSESSED, "input-missing"),
            input_states={"effortHours": "missing"},
            input_rules={"effortHours": ("within-limit",)},
        ),
        _case(
            "contradictory-effort",
            (
                _fact("effortHours", 6, effort_source[0], option_id="OPT-1"),
                _fact("effortHours", 7, effort_source[1], option_id="OPT-1"),
                _fact("asOf", NOW.isoformat(), as_of_source),
            ),
            (RuleOutcome.NOT_ASSESSED, "input-contradictory"),
            input_states={"effortHours": "contradictory"},
            input_rules={"effortHours": ("within-limit",)},
        ),
        _case(
            "missing-as-of",
            (_fact("effortHours", 6, effort_source[0], option_id="OPT-1"),),
            (RuleOutcome.PASS, None),
            (RuleOutcome.NOT_ASSESSED, "input-missing"),
            input_states={"asOf": "missing"},
            input_rules={"asOf": ("input-fresh",)},
        ),
        _case(
            "contradictory-as-of",
            _facts_as_of_conflict(as_of_source),
            (RuleOutcome.PASS, None),
            (RuleOutcome.NOT_ASSESSED, "input-contradictory"),
            input_states={"asOf": "contradictory"},
            input_rules={"asOf": ("input-fresh",)},
        ),
        _case(
            "stale-as-of",
            facts(
                6,
                (NOW - timedelta(days=31)).isoformat(),
            ),
            (RuleOutcome.PASS, None),
            (RuleOutcome.NOT_ASSESSED, "input-stale"),
            input_states={"asOf": "stale"},
            input_rules={"asOf": ("input-fresh",)},
        ),
        template_tests.GoldenCase(
            name="separate-option-results",
            option_ids=("OPT-1", "OPT-2"),
            facts=(
                _fact("effortHours", 6, effort_source[0], option_id="OPT-1"),
                _fact("effortHours", 11, effort_source[0], option_id="OPT-2"),
                _fact("asOf", NOW.isoformat(), as_of_source),
            ),
            parameters=release.parameters,
            expected={
                ("OPT-1", "within-limit"): template_tests.ExpectedResult(RuleOutcome.PASS, None),
                ("OPT-1", "input-fresh"): template_tests.ExpectedResult(RuleOutcome.PASS, None),
                ("OPT-2", "within-limit"): template_tests.ExpectedResult(
                    RuleOutcome.FAIL, "over-limit"
                ),
                ("OPT-2", "input-fresh"): template_tests.ExpectedResult(RuleOutcome.PASS, None),
            },
        ),
    )


def _facts_as_of_conflict(source: str) -> tuple[Fact, ...]:
    """Return two inconsistent confirmations for one sample record input."""
    return (
        _fact("effortHours", 6, "list_hello_options", option_id="OPT-1"),
        _fact("asOf", NOW.isoformat(), source),
        _fact("asOf", (NOW - timedelta(days=1)).isoformat(), source),
    )


@pytest.fixture
def rule_set() -> RuleSet:
    """Provide the template implementation bound to hello-limits."""
    return template_implementation.TemplateRuleSet(RELEASE)


@pytest.fixture
def golden_cases() -> tuple[template_tests.GoldenCase, ...]:
    """Provide independently specified golden cases for hello-limits."""
    return _hello_limits_cases(RELEASE)


class TestHelloLimitsContract(template_tests.TestRuleSetContract):
    """Apply the reusable golden-case checks to hello-limits 1.2.0."""


def test_example_rule_set_release_loads_from_template(tmp_path: Path) -> None:
    """Load the copied release using the versioned filename required by the loader."""
    release_path = tmp_path / "example-limits-1.0.0.yaml"
    release_path.write_text((ROOT / "templates/rule-set/rule-set.yaml").read_text())
    releases = load_rule_sets(tmp_path)
    release = releases[("example-limits", "1.0.0")]
    assert template_implementation.TemplateRuleSet(release).identifier == "example-limits"


def test_golden_cases_cover_hello_limits_contract() -> None:
    """Bind the required cases to the current hello-limits release."""
    cases = _hello_limits_cases(RELEASE)
    assert len(cases) >= 5
    assert all(case.expected for case in cases)
