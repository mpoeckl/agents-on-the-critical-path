"""Rank feasible options by a use-case objective under section 4.7."""

import math
import re
from collections.abc import Mapping, Sequence

from critical_path.core.errors import ContentFreeError
from critical_path.rules.model import OptionEvaluation, RuleOutcome

type Objective = tuple[str, ...]

_VALUE_CRITERION = re.compile(r"^(lowest|highest):([A-Za-z][A-Za-z0-9_-]*)$")
_INVALID_OBJECTIVE = "refused:invalid-objective"


def parse_objective(criteria: Sequence[str]) -> Objective:
    """Validate ordered ranking criteria and require the stable tie-breaker in section 4.7."""
    if isinstance(criteria, (str, bytes)) or not isinstance(criteria, Sequence) or not criteria:
        raise ContentFreeError(_INVALID_OBJECTIVE)
    if any(not isinstance(criterion, str) for criterion in criteria):
        raise ContentFreeError(_INVALID_OBJECTIVE)
    if criteria[-1] != "option_id" or criteria.count("option_id") != 1:
        raise ContentFreeError(_INVALID_OBJECTIVE)

    seen: set[str] = set()
    for criterion in criteria[:-1]:
        if criterion == "no_unacknowledged_warning":
            valid = True
        else:
            valid = _VALUE_CRITERION.fullmatch(criterion) is not None
        if not valid or criterion in seen:
            raise ContentFreeError(_INVALID_OBJECTIVE)
        seen.add(criterion)
    return tuple(criteria)


def rank(
    evaluations: Sequence[OptionEvaluation],
    option_values: Mapping[str, Mapping[str, object]],
    objective: Sequence[str],
) -> dict[str, int | None]:
    """Rank feasible options and leave infeasible options unranked under section 4.7."""
    criteria = parse_objective(objective)
    if len({evaluation.option_id for evaluation in evaluations}) != len(evaluations):
        raise ValueError("Option identifiers must be unique")

    def key(evaluation: OptionEvaluation) -> tuple[object, ...]:
        option_key: list[object] = []
        values = option_values.get(evaluation.option_id, {})
        for criterion in criteria[:-1]:
            if criterion == "no_unacknowledged_warning":
                has_warning = any(
                    result.result == RuleOutcome.WARNING for result in evaluation.results
                )
                option_key.append(int(has_warning))
                continue
            match = _VALUE_CRITERION.fullmatch(criterion)
            if match is None:
                raise ContentFreeError(_INVALID_OBJECTIVE)
            direction, value_name = match.groups()
            value = values.get(value_name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or isinstance(value, float)
                and not math.isfinite(value)
            ):
                option_key.append((1, 0))
            else:
                number = -value if direction == "highest" else value
                option_key.append((0, number))
        option_key.append(evaluation.option_id)
        return tuple(option_key)

    feasible = sorted(
        (evaluation for evaluation in evaluations if evaluation.feasible),
        key=key,
    )
    ranks: dict[str, int | None] = {
        evaluation.option_id: None for evaluation in evaluations if not evaluation.feasible
    }
    ranks.update(
        (evaluation.option_id, position) for position, evaluation in enumerate(feasible, start=1)
    )
    return ranks
