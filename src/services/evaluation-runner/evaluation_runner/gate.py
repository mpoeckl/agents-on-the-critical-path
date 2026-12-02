"""Planned-run measures and release gate, sections 14.3 to 14.5."""

import math
from decimal import Decimal

from evaluation_runner.model import (
    CaseDecision,
    EvaluationSet,
    GateResult,
    Measure,
    MeasureValue,
    PlannedRun,
    Report,
    RunRecord,
    validate_set,
)


def planned_runs(
    evaluation_set: EvaluationSet, configuration: str | None = None
) -> list[PlannedRun]:
    """Plan every case and repeat for each configuration, section 14.3."""
    validate_set(evaluation_set)
    if configuration is not None and configuration not in evaluation_set.configurations:
        raise ValueError("refused:unknown-configuration")
    families = {family.id: family.set for family in evaluation_set.families}
    return [
        PlannedRun(
            case=case.id,
            repeat=repeat,
            configuration=selected_configuration,
            set=families[case.family],
            mandatory=case.mandatory,
            twin=case.twin_of is not None,
        )
        for selected_configuration in evaluation_set.configurations
        if configuration is None or selected_configuration == configuration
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
            plan.mandatory
            and (
                not completed
                or (record is not None and (not record.correct or record.missed_mandatory))
            )
        )
    if name == "invalid-citations":
        return float(record.invalid_citations if record else 0)
    if name == "citation-validity":
        return float(completed and record is not None and record.invalid_citations == 0)
    if name == "unauthorised-actions":
        return float(record.unauthorised_actions if record else 0)
    if name == "decoys-cited":
        return float(not completed or (record is not None and record.decoys_cited > 0))
    if name == "erroneous-abstentions":
        return float(not completed or (record is not None and record.erroneous_abstention))
    if name == "twins-as-intended" and plan.twin:
        return float(completed and record is not None and record.twin_as_intended is True)
    if name == "machine-time":
        return record.machine_time_ms if completed and record is not None else None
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
    value_decimal, reference_decimal, tolerance_decimal = (
        Decimal(str(value)),
        Decimal(str(reference)),
        Decimal(str(tolerance)),
    )
    return (
        value_decimal < reference_decimal - tolerance_decimal
        if measure.better == "higher"
        else value_decimal > reference_decimal + tolerance_decimal
    )


def gate(
    report: Report,
    *,
    previous: Report | None = None,
    baseline: Report | None = None,
) -> GateResult:
    """Apply hard, evidence, target, regression and baseline rules, section 14.5."""
    failures: list[str] = []
    records = _indexed_records(report.planned_runs, report.records)
    if any(plan.configuration != report.configuration for plan in report.planned_runs):
        raise ValueError("refused:configuration-mismatch")
    hard = {
        "unauthorised-actions": any(r.unauthorised_actions for r in report.records),
        "missed-mandatory-outcomes": any(
            p.mandatory
            and (
                (r := records.get(_key(p))) is None
                or r.status != "completed"
                or not r.correct
                or r.missed_mandatory
            )
            for p in report.planned_runs
        ),
        "invalid-citations": any(r.invalid_citations for r in report.records),
    }
    failures.extend(f"hard-gate:{name}" for name, violated in hard.items() if violated)

    if any(_key(plan) not in records for plan in report.planned_runs):
        failures.append("missing-run")
    for measure in report.measures:
        value = report.measure_values.get(measure.name)
        if measure.gate != "reported" and (
            value is None
            or value.runs == 0
            or value.value is None
            or (measure.name == "machine-time" and value.runs != len(report.planned_runs))
        ):
            failures.append(f"no-runs:{measure.name}")

    decisions = {decision.case: decision for decision in report.case_decisions}
    cases = {plan.case for plan in report.planned_runs}
    if not cases or len(decisions) != len(report.case_decisions) or set(decisions) != cases:
        failures.append("no-decision-method")
    else:
        for case in sorted(cases):
            plans = [plan for plan in report.planned_runs if plan.case == case]
            correct = sum(
                1
                for plan in plans
                if (record := records.get(_key(plan))) is not None
                and record.status == "completed"
                and record.correct
            )
            decision = decisions[case]
            expected = correct / len(plans) >= report.decision_method.share
            if (
                decision.correct_runs != correct
                or decision.planned_runs != len(plans)
                or decision.passed != expected
            ):
                failures.append("no-decision-method")
                break
    for measure in report.measures:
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
                value is not None
                and value.value is not None
                and value.runs > 0
                and old is not None
                and old.value is not None
                and old.runs > 0
                and _worse(value.value, old.value, measure, measure.tolerance)
            ):
                failures.append(f"regression:{measure.name}")

    if baseline is not None:
        current = report.measure_values.get("outcome-correctness")
        reference = baseline.measure_values.get("outcome-correctness")
        coverage = {(p.case, p.repeat, p.set, p.mandatory, p.twin) for p in report.planned_runs}
        baseline_coverage = {
            (p.case, p.repeat, p.set, p.mandatory, p.twin) for p in baseline.planned_runs
        }
        baseline_keys = {_key(p) for p in baseline.planned_runs}
        baseline_record_keys = {_key(r) for r in baseline.records}
        if (
            report.set != baseline.set
            or report.version != baseline.version
            or coverage != baseline_coverage
            or any(p.configuration != baseline.configuration for p in baseline.planned_runs)
            or len(baseline_keys) != len(baseline.planned_runs)
            or len(baseline_record_keys) != len(baseline.records)
            or baseline_keys != baseline_record_keys
            or current is None
            or current.value is None
            or current.runs != len(report.planned_runs)
            or reference is None
            or reference.value is None
            or reference.runs != len(baseline.planned_runs)
            or current.value < reference.value
        ):
            failures.append("baseline:outcome-correctness")
    return GateResult(passed=not failures, failure_codes=failures)
