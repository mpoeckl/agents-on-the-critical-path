"""Reusable golden-case checks for a deterministic rule set, section 11.5."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from critical_path.rules.model import Fact, JSONValue, RuleOutcome, RuleSet


@dataclass(frozen=True)
class ExpectedResult:
    """Fix one rule outcome and reason in a golden case."""

    result: RuleOutcome
    reason: str | None


@dataclass(frozen=True)
class GoldenCase:
    """Provide one deterministic case and expected results per option and rule."""

    name: str
    option_ids: tuple[str, ...]
    facts: tuple[Fact, ...]
    parameters: Mapping[str, JSONValue]
    expected: Mapping[tuple[str, str], ExpectedResult]
    input_states: Mapping[str, str] = field(default_factory=dict)
    input_rules: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


@pytest.fixture
def rule_set() -> RuleSet:
    """Supply the adopter's implementation under section 11.5."""
    raise NotImplementedError("Bind this fixture to the adopter's released rule set.")


@pytest.fixture
def golden_cases() -> Sequence[GoldenCase]:
    """Supply adopter-owned representative, boundary and unknown cases."""
    raise NotImplementedError("Bind this fixture to independently specified golden cases.")


class TestRuleSetContract:
    """Exercise golden results, unknown inputs and repeatability."""

    def test_every_golden_result_matches_its_option_and_rule(
        self, rule_set: RuleSet, golden_cases: Sequence[GoldenCase]
    ) -> None:
        """Fix every result and reason for each option under section 4.7."""
        now = datetime_now()
        for case in golden_cases:
            evaluations = rule_set.evaluate(case.option_ids, case.facts, case.parameters, now)
            actual = {
                (evaluation.option_id, result.rule): ExpectedResult(result.result, result.reason)
                for evaluation in evaluations
                for result in evaluation.results
            }
            assert actual == case.expected

    def test_not_assessable_inputs_never_pass_and_block_mandatory_options(
        self, rule_set: RuleSet, golden_cases: Sequence[GoldenCase]
    ) -> None:
        """Keep unknown inputs not assessed and mandatory options infeasible, section 4.7."""
        now = datetime_now()
        for case in golden_cases:
            if not case.input_states:
                continue
            evaluations = rule_set.evaluate(case.option_ids, case.facts, case.parameters, now)
            for evaluation in evaluations:
                results = {result.rule: result for result in evaluation.results}
                unknown = [
                    results[rule]
                    for name, rules in case.input_rules.items()
                    if name in case.input_states
                    for rule in rules
                ]
                assert unknown
                assert all(result.result is RuleOutcome.NOT_ASSESSED for result in unknown)
                assert all(result.result is not RuleOutcome.PASS for result in unknown)
                assert any(result.mandatory for result in unknown)
                assert not evaluation.feasible

    def test_contract_inputs_cover_unknown_paths(
        self, rule_set: RuleSet, golden_cases: Sequence[GoldenCase]
    ) -> None:
        """Require missing, contradictory and age-relevant stale golden cases, section 4.7."""
        states: dict[str, set[str]] = {}
        for case in golden_cases:
            for name, state in case.input_states.items():
                states.setdefault(name, set()).add(state)
        first_parameters = golden_cases[0].parameters if golden_cases else {}
        max_age_seconds = first_parameters.get("maxAgeSeconds", {})
        for item in rule_set.contract.inputs:
            required = {"missing", "contradictory"}
            if isinstance(max_age_seconds, dict) and any(
                source in max_age_seconds for source in item.accepted_sources
            ):
                required.add("stale")
            assert required <= states.get(item.name, set())

    def test_identical_inputs_have_identical_results(
        self, rule_set: RuleSet, golden_cases: Sequence[GoldenCase]
    ) -> None:
        """Keep rule-set evaluation deterministic under section 4.7."""
        now = datetime_now()
        for case in golden_cases:
            first = rule_set.evaluate(case.option_ids, case.facts, case.parameters, now)
            second = rule_set.evaluate(case.option_ids, case.facts, case.parameters, now)
            assert [item.to_contract() for item in first] == [item.to_contract() for item in second]


def datetime_now() -> datetime:
    """Return one fixed UTC evaluation time for portable golden cases."""
    return datetime(2026, 1, 31, tzinfo=UTC)
