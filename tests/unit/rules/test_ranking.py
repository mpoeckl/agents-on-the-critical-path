import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.rules.model import OptionEvaluation, RuleOutcome, RuleResult
from critical_path.rules.ranking import parse_objective, rank

OBJECTIVE = ["no_unacknowledged_warning", "lowest:effortHours", "option_id"]


def _evaluation(option_id: str, *outcomes: RuleOutcome) -> OptionEvaluation:
    return OptionEvaluation(
        "hello-limits",
        "1.2.0",
        option_id,
        tuple(
            RuleResult(
                f"rule-{index}",
                outcome,
                "near-limit" if outcome != RuleOutcome.PASS else None,
            )
            for index, outcome in enumerate(outcomes)
        ),
    )


def test_rank_applies_warning_value_missing_and_option_id_criteria() -> None:
    evaluations = [
        _evaluation("OPT-C", RuleOutcome.PASS),
        _evaluation("OPT-B", RuleOutcome.WARNING),
        _evaluation("OPT-A", RuleOutcome.PASS),
        _evaluation("OPT-D", RuleOutcome.PASS),
    ]
    values = {
        "OPT-C": {"effortHours": 5},
        "OPT-B": {"effortHours": 1},
        "OPT-A": {"effortHours": 5},
    }

    assert rank(evaluations, values, OBJECTIVE) == {
        "OPT-A": 1,
        "OPT-C": 2,
        "OPT-D": 3,
        "OPT-B": 4,
    }


def test_rank_supports_highest_numeric_criterion() -> None:
    evaluations = [_evaluation("OPT-1"), _evaluation("OPT-2")]

    assert rank(
        evaluations,
        {"OPT-1": {"score": 2}, "OPT-2": {"score": 4}},
        [
            "highest:score",
            "option_id",
        ],
    ) == {"OPT-2": 1, "OPT-1": 2}


def test_infeasible_options_are_unranked() -> None:
    evaluations = [
        _evaluation("OPT-1", RuleOutcome.FAIL),
        _evaluation("OPT-2", RuleOutcome.PASS),
    ]

    assert rank(evaluations, {}, ["option_id"]) == {"OPT-1": None, "OPT-2": 1}


@pytest.mark.parametrize(
    "objective",
    [
        [],
        ["lowest:value"],
        ["option_id", "lowest:value"],
        ["unknown", "option_id"],
        ["lowest:", "option_id"],
        ["option_id", "option_id"],
        ["no_unacknowledged_warning", "no_unacknowledged_warning", "option_id"],
    ],
)
def test_invalid_objectives_are_refused(objective: list[str]) -> None:
    with pytest.raises(ContentFreeError) as error:
        parse_objective(objective)

    assert error.value.code == "refused:invalid-objective"
