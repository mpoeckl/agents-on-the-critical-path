"""Reusable evaluation-set checks under sections 14.3 and 14.4."""

from pathlib import Path

import pytest
from evaluation_runner.model import EvaluationSet, load_set


@pytest.fixture
def evaluation_set_path() -> Path:
    """Supply the adopter's evaluation set under section 14.3."""
    raise NotImplementedError("Bind this fixture to the adopter's evaluation set.")


@pytest.fixture
def evaluation_set(evaluation_set_path: Path) -> EvaluationSet:
    """Load the adopter's declared set under section 14.3."""
    return load_set(evaluation_set_path)


class TestEvaluationSetContract:
    """Check that the evaluation set is complete before running its evaluation."""

    def test_set_loads(self, evaluation_set: EvaluationSet) -> None:
        assert evaluation_set.id
        assert evaluation_set.version

    def test_families_and_cases_are_consistent(self, evaluation_set: EvaluationSet) -> None:
        family_sets = {family.id: family.set for family in evaluation_set.families}
        assert len(family_sets) == len(evaluation_set.families)
        assert all(case.family in family_sets for case in evaluation_set.cases)
        assert all(
            family_sets[case.family] in {"development", "held-out"} for case in evaluation_set.cases
        )

    def test_stops_and_escalations_are_mandatory(self, evaluation_set: EvaluationSet) -> None:
        stopping_outcomes = {
            "stop",
            "stopped",
            "escalate",
            "escalated",
            "supersede",
            "deviation",
            "no-supported-option",
        }
        assert all(
            case.mandatory
            for case in evaluation_set.cases
            if case.expected.get("outcome") in stopping_outcomes
        )

    def test_twins_belong_to_their_case_family(self, evaluation_set: EvaluationSet) -> None:
        cases = {case.id: case for case in evaluation_set.cases}
        for case in evaluation_set.cases:
            if case.twin_of is not None:
                assert case.twin_of in cases
                assert cases[case.twin_of].family == case.family

    def test_repeats_measures_and_decision_method_are_declared(
        self, evaluation_set: EvaluationSet
    ) -> None:
        assert evaluation_set.repeats >= 2
        assert evaluation_set.decision_method.method
        assert evaluation_set.configurations
        assert "rules-only" in evaluation_set.configurations
        for measure in evaluation_set.measures:
            if measure.gate == "gated":
                assert measure.better in {"higher", "lower"}
                assert measure.target is not None
                assert measure.tolerance >= 0
                assert {"better", "target", "tolerance"} <= measure.model_fields_set

    def test_runner_input_declares_organisational_unit_and_label(
        self, evaluation_set: EvaluationSet
    ) -> None:
        for case in evaluation_set.cases:
            records = case.input.get("records")
            assert isinstance(records, list) and records
            assert all(
                isinstance(record, dict)
                and isinstance(record.get("organisationalUnit"), str)
                and bool(record["organisationalUnit"])
                for record in records
            )
            assert isinstance(case.input.get("label"), dict)
