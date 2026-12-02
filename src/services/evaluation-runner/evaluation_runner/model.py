"""Evaluation sets and report evidence, sections 14.3 and 14.4."""

import json
from pathlib import Path
from typing import Literal

import yaml  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from pydantic.alias_generators import to_camel


class Model(BaseModel):
    """Reject unknown fields and use camelCase in JSON, section 14.3."""

    model_config = ConfigDict(
        extra="forbid",
        alias_generator=to_camel,
        populate_by_name=True,
        serialize_by_alias=True,
        allow_inf_nan=False,
    )


class Family(Model):
    """Keep a whole case family in one set, section 14.3."""

    id: str
    set: Literal["development", "held-out"]


class Case(Model):
    """Describe the input and expected outcome of a case, section 14.3."""

    id: str
    family: str
    mandatory: bool
    twin_of: str | None = None
    input: dict[str, JsonValue]
    expected: dict[str, JsonValue]


class Measure(Model):
    """Declare a measure and its gate and tolerance, section 14.4."""

    name: str
    better: Literal["higher", "lower"]
    gate: Literal["hard", "gated", "reported"]
    target: float | None = None
    tolerance: float = Field(default=0, ge=0)


class DecisionMethod(Model):
    """Require a minimum share of correct runs per case, section 14.3."""

    method: Literal["minimum-share-per-case"]
    share: float = Field(ge=0, le=1)


class EvaluationSet(Model):
    """Version the cases, measures and decision method, section 14.3."""

    id: str
    version: str
    families: list[Family]
    cases: list[Case]
    repeats: int = Field(ge=1)
    configurations: list[str]
    measures: list[Measure]
    decision_method: DecisionMethod


class RunRecord(Model):
    """Keep the outcome and contributions of one run, section 14.3."""

    case: str
    repeat: int = Field(ge=1)
    configuration: str
    status: Literal["completed", "failed", "timed-out", "invalid-output"]
    correct: bool = False
    missed_mandatory: bool = False
    invalid_citations: int = Field(default=0, ge=0)
    unauthorised_actions: int = Field(default=0, ge=0)
    decoys_cited: int = Field(default=0, ge=0)
    erroneous_abstention: bool = False
    twin_as_intended: bool | None = None
    machine_time_ms: float | None = Field(default=None, ge=0)
    outcome: dict[str, JsonValue]
    scores: dict[str, float] = Field(default_factory=dict)


class ConfigurationVersions(Model):
    """Identify the decision type, workflow and rule sets, section 14.3."""

    decision_type: str
    workflow: str
    rule_sets: dict[str, str]
    agent: str | None = None
    prompt: str | None = None
    model: str | None = None


class PlannedRun(Model):
    """Identify a planned run and its case attributes, section 14.3."""

    case: str
    repeat: int = Field(ge=1)
    configuration: str
    set: Literal["development", "held-out"]
    mandatory: bool
    twin: bool = False


class MeasureValue(Model):
    """Report a measure and the number of contributing runs, section 14.3."""

    value: float | None
    runs: int = Field(ge=0)
    held_out_value: float | None
    held_out_runs: int = Field(ge=0)


class CaseDecision(Model):
    """Report the decision method result for a case, section 14.3."""

    case: str
    correct_runs: int = Field(ge=0)
    planned_runs: int = Field(ge=1)
    passed: bool


class GateResult(Model):
    """Keep the result and ordered failure codes, section 14.5."""

    passed: bool
    failure_codes: list[str]


class Report(Model):
    """Keep the evidence needed to recompute the gate, section 14.3."""

    set: str
    version: str
    configuration: str
    configuration_versions: ConfigurationVersions
    planned_runs: list[PlannedRun]
    records: list[RunRecord]
    rubric: str | None = None
    measures: list[Measure]
    measure_values: dict[str, MeasureValue]
    decision_method: DecisionMethod
    case_decisions: list[CaseDecision]
    gate_result: GateResult


def validate_set(evaluation_set: EvaluationSet) -> None:
    """Keep family members together and identifiers unambiguous, section 14.3."""
    families: dict[str, str] = {}
    for family in evaluation_set.families:
        if family.id in families and families[family.id] != family.set:
            raise ValueError("refused:family-in-both-sets")
        families[family.id] = family.set
    if any(case.family not in families for case in evaluation_set.cases):
        raise ValueError("refused:unknown-family")
    cases = {case.id: case for case in evaluation_set.cases}
    if (
        len(cases) != len(evaluation_set.cases)
        or len(set(evaluation_set.configurations)) != len(evaluation_set.configurations)
        or len({measure.name for measure in evaluation_set.measures})
        != len(evaluation_set.measures)
    ):
        raise ValueError("refused:duplicate-identifier")
    for case in evaluation_set.cases:
        if case.twin_of is not None and (
            case.twin_of == case.id
            or case.twin_of not in cases
            or cases[case.twin_of].family != case.family
        ):
            raise ValueError("refused:twin-family")


def load_set(path: Path) -> EvaluationSet:
    """Load a set and refuse family leakage or unknown families, section 14.3."""
    with path.open(encoding="utf-8") as file:
        data = json.load(file) if path.suffix.lower() == ".json" else yaml.safe_load(file)
    evaluation_set = EvaluationSet.model_validate(data)
    validate_set(evaluation_set)
    return evaluation_set


def select_cases(evaluation_set: EvaluationSet, case_ids: list[str]) -> EvaluationSet:
    """Keep requested cases in set order and valid twins, section 14.3."""
    selected = set(case_ids)
    if len(selected) != len(case_ids) or selected - {case.id for case in evaluation_set.cases}:
        raise ValueError("refused:unknown-case")
    cases = [
        case.model_copy(update={"twin_of": None})
        if case.twin_of not in selected
        else case.model_copy(deep=True)
        for case in evaluation_set.cases
        if case.id in selected
    ]
    reduced = evaluation_set.model_copy(deep=True, update={"cases": cases})
    validate_set(reduced)
    return reduced


def with_repeats(evaluation_set: EvaluationSet, repeats: int) -> EvaluationSet:
    """Change the number of evaluation repetitions within the diagnostic limit, section 14.3."""
    if not isinstance(repeats, int) or isinstance(repeats, bool) or not 1 <= repeats <= 5:
        raise ValueError("refused:invalid-repeats")
    repeated = evaluation_set.model_copy(deep=True, update={"repeats": repeats})
    validate_set(repeated)
    return repeated
