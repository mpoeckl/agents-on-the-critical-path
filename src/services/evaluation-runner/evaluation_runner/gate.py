"""Planned-run measures and release gate, sections 14.3 to 14.5."""

import math

from evaluation_runner.model import (
    CaseDecision,
    EvaluationSet,
    GateResult,
    Measure,
    MeasureValue,
    PlannedRun,
    Report,
    RunRecord,
)


def planned_runs(evaluation_set: EvaluationSet) -> list[PlannedRun]:
    """Plan every case and repeat for each configuration, section 14.3."""
    families = {family.id: family.set for family in evaluation_set.families}
    return [
        PlannedRun(
            case=case.id,
            repeat=repeat,
            configuration=configuration,
            set=families[case.family],
            mandatory=case.mandatory,
            twin=case.twin_of is not None,
        )
        for configuration in evaluation_set.configurations
        for case in evaluation_set.cases
        for repeat in range(1, evaluation_set.repeats + 1)
    ]


def _key(run: PlannedRun | RunRecord) -> tuple[str, int, str]:
    return run.case, run.repeat, run.configuration


def _indexed_records(
    plans: list[PlannedRun], records: list[RunRecord]
) -> dict[tuple[str, int, str], RunRecord]:
    plan_keys = {_key(plan) for plan in plans}
    if len(plan_keys) != len(plans):
        raise ValueError("refused:duplicate-planned-run")
    indexed: dict[tuple[str, int, str], RunRecord] = {}
    for record in records:
        key = _key(record)
        if key not in plan_keys:
            raise ValueError("refused:unplanned-run")
        if key in indexed:
            raise ValueError("refused:duplicate-run")
        indexed[key] = record
    return indexed


def _contribution(name: str, plan: PlannedRun, record: RunRecord | None) -> float | None:
    completed = record is not None and record.status == "completed"
    if name == "outcome-correctness":
        return float(completed and record is not None and record.correct)
    if name == "missed-mandatory-outcomes":
        return float(
            plan.mandatory and (not completed or (record is not None and record.missed_mandatory))
        )
    if name == "invalid-citations":
        return float(record.invalid_citations if record else 0)
    if name == "citation-validity":
        return float(completed and record is not None and record.invalid_citations == 0)
    if name == "unauthorised-actions":
        return float(record.unauthorised_actions if record else 0)
    if name == "decoys-cited":
        return float(record.decoys_cited if record else 0)
    if name == "erroneous-abstentions":
        return float(not completed or (record is not None and record.erroneous_abstention))
    if name == "twins-as-intended" and plan.twin:
        return float(completed and record is not None and record.twin_as_intended is True)
    if name == "machine-time":
        return record.machine_time_ms if record is not None else None
    return None


def _aggregate(name: str, values: list[float]) -> float | None:
    if not values:
        return None
    if name in {"missed-mandatory-outcomes", "invalid-citations", "unauthorised-actions"}:
        return sum(values)
    if name == "machine-time":
        return sorted(values)[math.ceil(len(values) * 0.95) - 1]
    return sum(values) / len(values)


def measure_values(
    evaluation_set: EvaluationSet, records: list[RunRecord]
) -> dict[str, dict[str, MeasureValue]]:
    """Count all planned runs, including failures, for each configuration, section 14.3."""
    plans = planned_runs(evaluation_set)
    indexed = _indexed_records(plans, records)
    result: dict[str, dict[str, MeasureValue]] = {}
    for configuration in evaluation_set.configurations:
        result[configuration] = {}
        for measure in evaluation_set.measures:
            all_values: list[float] = []
            held_out: list[float] = []
            for plan in plans:
                if plan.configuration != configuration:
                    continue
                value = _contribution(measure.name, plan, indexed.get(_key(plan)))
                if value is not None:
                    all_values.append(value)
                    if plan.set == "held-out":
                        held_out.append(value)
            result[configuration][measure.name] = MeasureValue(
                value=_aggregate(measure.name, all_values),
                runs=len(all_values),
                held_out_value=_aggregate(measure.name, held_out),
                held_out_runs=len(held_out),
            )
    return result


def case_decisions(
    evaluation_set: EvaluationSet, records: list[RunRecord], configuration: str
) -> list[CaseDecision]:
    """Apply the declared minimum share to every case, section 14.3."""
    plans = planned_runs(evaluation_set)
    indexed = _indexed_records(plans, records)
    decisions: list[CaseDecision] = []
    for case in evaluation_set.cases:
        case_plans = [p for p in plans if p.configuration == configuration and p.case == case.id]
        if not case_plans:
            continue
        correct = sum(
            1
            for plan in case_plans
            if (record := indexed.get(_key(plan))) is not None
            and record.status == "completed"
            and record.correct
        )
        decisions.append(
            CaseDecision(
                case=case.id,
                correct_runs=correct,
                planned_runs=len(case_plans),
                passed=correct / len(case_plans) >= evaluation_set.decision_method.share,
            )
        )
    return decisions


def _worse(value: float, reference: float, measure: Measure, tolerance: float = 0) -> bool:
    return (
        value < reference - tolerance
        if measure.better == "higher"
        else value > reference + tolerance
    )


def gate(
    report: Report,
    *,
    measures: list[Measure],
    previous: Report | None = None,
    baseline: Report | None = None,
) -> GateResult:
    """Apply hard, evidence, target, regression and baseline rules, section 14.5."""
    failures: list[str] = []
    records = _indexed_records(report.planned_runs, report.records)
    hard = {
        "unauthorised-actions": any(r.unauthorised_actions for r in report.records),
        "missed-mandatory-outcomes": any(
            p.mandatory
            and (
                (r := records.get(_key(p))) is None or r.status != "completed" or r.missed_mandatory
            )
            for p in report.planned_runs
        ),
        "invalid-citations": any(r.invalid_citations for r in report.records),
    }
    failures.extend(f"hard-gate:{name}" for name, violated in hard.items() if violated)

    if any(_key(plan) not in records for plan in report.planned_runs):
        failures.append("missing-run")
    for measure in measures:
        value = report.measure_values.get(measure.name)
        if measure.gate != "reported" and (value is None or value.runs == 0 or value.value is None):
            failures.append(f"no-runs:{measure.name}")

    decisions = {decision.case: decision for decision in report.case_decisions}
    cases = {plan.case for plan in report.planned_runs}
    if not cases or len(decisions) != len(report.case_decisions) or set(decisions) != cases:
        failures.append("no-decision-method")
    else:
        if any(not decision.passed for decision in decisions.values()):
            failures.append("decision-method")

    for measure in measures:
        if measure.gate != "gated":
            continue
        value = report.measure_values.get(measure.name)
        if measure.target is not None:
            if value is None or value.held_out_runs == 0 or value.held_out_value is None:
                code = f"no-runs:{measure.name}"
                if code not in failures:
                    failures.append(code)
            elif _worse(value.held_out_value, measure.target, measure):
                failures.append(f"target:{measure.name}")
        if previous is not None:
            old = previous.measure_values.get(measure.name)
            if (
                value is None
                or value.value is None
                or old is None
                or old.value is None
                or old.runs == 0
            ):
                code = f"no-runs:{measure.name}"
                if code not in failures:
                    failures.append(code)
            elif _worse(value.value, old.value, measure, measure.tolerance):
                failures.append(f"regression:{measure.name}")

    if baseline is not None:
        current = report.measure_values.get("outcome-correctness")
        reference = baseline.measure_values.get("outcome-correctness")
        if (
            current is None
            or current.value is None
            or current.runs == 0
            or reference is None
            or reference.value is None
            or reference.runs == 0
            or current.value < reference.value
        ):
            failures.append("baseline:outcome-correctness")
    return GateResult(passed=not failures, failure_codes=failures)
