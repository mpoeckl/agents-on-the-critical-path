"""Synthetic gate and governance checks from section 15.7."""

import json
from datetime import date

import pytest
from evaluation_runner.gate import case_decisions, gate, measure_values, planned_runs
from evaluation_runner.model import (
    Case,
    ConfigurationVersions,
    DecisionMethod,
    EvaluationSet,
    Family,
    GateResult,
    Measure,
    MeasureValue,
    Report,
    RunRecord,
    load_set,
)
from evaluation_runner.release import Approval, ExceptionRecord, ReleaseRecord, check_release_record
from pydantic import ValidationError


def sample_set() -> EvaluationSet:
    return EvaluationSet(
        id="synthetic",
        version="1",
        families=[Family(id="held", set="held-out"), Family(id="dev", set="development")],
        cases=[
            Case(id="mandatory", family="held", mandatory=True, input={}, expected={}),
            Case(id="other", family="dev", mandatory=False, input={}, expected={}),
        ],
        repeats=2,
        configurations=["candidate"],
        measures=[
            Measure(name="outcome-correctness", better="higher", gate="gated", target=0.5),
            Measure(name="missed-mandatory-outcomes", better="lower", gate="hard"),
            Measure(name="invalid-citations", better="lower", gate="hard"),
            Measure(name="unauthorised-actions", better="lower", gate="hard"),
        ],
        decision_method=DecisionMethod(method="minimum-share-per-case", share=0.5),
    )


def records() -> list[RunRecord]:
    return [
        RunRecord(
            case=case,
            repeat=repeat,
            configuration="candidate",
            status="completed",
            correct=True,
            outcome={},
        )
        for case in ("mandatory", "other")
        for repeat in (1, 2)
    ]


def report(evaluation_set: EvaluationSet, runs: list[RunRecord]) -> Report:
    return Report(
        set=evaluation_set.id,
        version=evaluation_set.version,
        configuration="candidate",
        configuration_versions=ConfigurationVersions(
            decision_type="1", workflow="1", rule_sets={"rules": "1"}
        ),
        planned_runs=planned_runs(evaluation_set),
        records=runs,
        measures=evaluation_set.measures,
        measure_values=measure_values(evaluation_set, runs)["candidate"],
        decision_method=evaluation_set.decision_method,
        case_decisions=case_decisions(evaluation_set, runs, "candidate"),
        gate_result=GateResult(passed=False, failure_codes=[]),
    )


def test_mandatory_miss_fails_despite_better_average() -> None:
    evaluation_set = sample_set()
    previous_runs = records()
    previous_runs[2].correct = False
    previous = report(evaluation_set, previous_runs)
    current_runs = records()
    current_runs[0].missed_mandatory = True
    current = report(evaluation_set, current_runs)
    assert current.measure_values["outcome-correctness"].value > (
        previous.measure_values["outcome-correctness"].value
    )
    assert "hard-gate:missed-mandatory-outcomes" in gate(current, previous=previous).failure_codes


@pytest.mark.parametrize(
    ("better", "old", "new", "within", "improved"),
    [("higher", 0.8, 0.6, 0.75, 0.9), ("lower", 0.2, 0.4, 0.25, 0.1)],
)
def test_regression_direction_and_tolerance(
    better: str, old: float, new: float, within: float, improved: float
) -> None:
    evaluation_set = sample_set()
    metric = Measure(name="custom", better=better, gate="gated", tolerance=0.1)
    previous = report(evaluation_set, records())
    current = report(evaluation_set, records())
    previous.measure_values["custom"] = MeasureValue(
        value=old, runs=4, held_out_value=old, held_out_runs=2
    )
    current.measure_values["custom"] = MeasureValue(
        value=new, runs=4, held_out_value=new, held_out_runs=2
    )
    current.measures = [metric]
    assert "regression:custom" in gate(current, previous=previous).failure_codes
    current.measure_values["custom"].value = within
    assert gate(current, previous=previous).passed
    current.measure_values["custom"].value = improved
    assert gate(current, previous=previous).passed
    current.measure_values["custom"].value = new
    metric.gate = "reported"
    assert gate(current, previous=previous).passed


@pytest.mark.parametrize(
    "old",
    [None, MeasureValue(value=None, runs=0, held_out_value=None, held_out_runs=0)],
)
def test_new_measure_has_no_regression_but_its_target_applies(
    old: MeasureValue | None,
) -> None:
    evaluation_set = sample_set()
    previous = report(evaluation_set, records())
    current = report(evaluation_set, records())
    metric = Measure(name="new", better="higher", gate="gated", target=0.8)
    current.measures = [metric]
    if old is not None:
        previous.measure_values["new"] = old
    current.measure_values["new"] = MeasureValue(
        value=0.9, runs=4, held_out_value=0.9, held_out_runs=2
    )
    assert gate(current, previous=previous).passed
    current.measure_values["new"].held_out_value = 0.7
    assert gate(current, previous=previous).failure_codes == ["target:new"]
    del current.measure_values["new"]
    assert "no-runs:new" in gate(current, previous=previous).failure_codes


@pytest.mark.parametrize("status", ["failed", "timed-out", "invalid-output"])
def test_failed_and_missing_runs_count(status: str) -> None:
    evaluation_set = sample_set()
    runs = records()
    runs[0].status = status
    current = report(evaluation_set, runs)
    correctness = current.measure_values["outcome-correctness"]
    assert correctness.value == 0.75
    assert correctness.runs == 4
    assert current.measure_values["missed-mandatory-outcomes"].value == 1
    assert "hard-gate:missed-mandatory-outcomes" in gate(current).failure_codes
    missing = report(evaluation_set, runs[1:])
    assert missing.measure_values["outcome-correctness"].value == 0.75
    result = gate(missing)
    assert "missing-run" in result.failure_codes
    assert "hard-gate:missed-mandatory-outcomes" in result.failure_codes


def test_no_runs_and_missing_decision_method_fail() -> None:
    evaluation_set = sample_set()
    current = report(evaluation_set, records())
    current.case_decisions.pop()
    unknown = Measure(name="unavailable", better="higher", gate="gated")
    current.measures = [unknown]
    result = gate(current)
    assert "no-runs:unavailable" in result.failure_codes
    assert "no-decision-method" in result.failure_codes


def test_case_below_decision_share_is_evidence_not_a_gate_failure() -> None:
    evaluation_set = sample_set()
    evaluation_set.decision_method.share = 1
    runs = records()
    runs[2].correct = False
    current = report(evaluation_set, runs)
    assert not current.case_decisions[1].passed
    assert gate(current).passed
    current.case_decisions[1].passed = True
    assert "no-decision-method" in gate(current).failure_codes


def test_incorrect_mandatory_and_stale_decision_are_refused() -> None:
    evaluation_set = sample_set()
    runs = records()
    runs[0].correct = False
    current = report(evaluation_set, runs)
    assert "hard-gate:missed-mandatory-outcomes" in gate(current).failure_codes
    current.decision_method.share = 1
    current.case_decisions[0].passed = True
    assert "no-decision-method" in gate(current).failure_codes


@pytest.mark.parametrize(("better", "old", "new"), [("higher", 0.8, 0.7), ("lower", 0.7, 0.8)])
def test_exact_tolerance_does_not_regress(better: str, old: float, new: float) -> None:
    evaluation_set = sample_set()
    previous = report(evaluation_set, records())
    current = report(evaluation_set, records())
    previous.measure_values["custom"] = MeasureValue(
        value=old, runs=4, held_out_value=old, held_out_runs=2
    )
    current.measure_values["custom"] = MeasureValue(
        value=new, runs=4, held_out_value=new, held_out_runs=2
    )
    metric = Measure(name="custom", better=better, gate="gated", tolerance=0.1)
    current.measures = [metric]
    assert gate(current, previous=previous).passed


def test_report_round_trip_carries_gate_declarations() -> None:
    evaluation_set = sample_set()
    previous = report(evaluation_set, records())
    current = report(evaluation_set, records())
    current.measures = [
        Measure(
            name="outcome-correctness", better="higher", gate="gated", target=1.0, tolerance=0.1
        )
    ]
    current.measure_values["outcome-correctness"].held_out_value = 0.8
    expected = gate(current, previous=previous)
    serialised = current.model_dump_json()
    assert json.loads(serialised)["measures"] == [
        {
            "name": "outcome-correctness",
            "better": "higher",
            "gate": "gated",
            "target": 1.0,
            "tolerance": 0.1,
        }
    ]
    restored = Report.model_validate_json(serialised)
    restored_previous = Report.model_validate_json(previous.model_dump_json())
    assert gate(restored, previous=restored_previous) == expected
    assert expected.failure_codes == ["target:outcome-correctness"]


def test_failed_measure_evidence_and_baseline_coverage() -> None:
    evaluation_set = sample_set()
    evaluation_set.measures += [
        Measure(name="decoys-cited", better="lower", gate="gated"),
        Measure(name="machine-time", better="lower", gate="gated"),
    ]
    runs = records()
    for run in runs:
        run.machine_time_ms = 10
    runs[0].status = "failed"
    runs[0].machine_time_ms = None
    current = report(evaluation_set, runs)
    assert current.measure_values["decoys-cited"].value == 0.25
    assert "no-runs:machine-time" in gate(current).failure_codes
    baseline = report(evaluation_set, records())
    baseline.version = "different"
    assert "baseline:outcome-correctness" in gate(current, baseline=baseline).failure_codes


def test_targets_baseline_and_hard_gates() -> None:
    evaluation_set = sample_set()
    runs = records()
    runs[0].correct = False
    runs[0].invalid_citations = 1
    runs[1].unauthorised_actions = 1
    current = report(evaluation_set, runs)
    baseline = report(evaluation_set, records())
    current.measures[0].target = 0.75
    result = gate(current, baseline=baseline)
    assert {
        "hard-gate:invalid-citations",
        "hard-gate:unauthorised-actions",
        "target:outcome-correctness",
        "baseline:outcome-correctness",
    } <= set(result.failure_codes)


def test_load_set_and_family_refusals(tmp_path) -> None:
    evaluation_set = sample_set()
    path = tmp_path / "set.json"
    data = evaluation_set.model_dump(by_alias=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_set(path) == evaluation_set
    yaml_path = tmp_path / "set.yaml"
    yaml_path.write_text(json.dumps(data), encoding="utf-8")
    assert load_set(yaml_path) == evaluation_set
    data["families"].append({"id": "held", "set": "development"})
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="refused:family-in-both-sets"):
        load_set(path)
    data["families"].pop()
    data["cases"][0]["family"] = "unknown"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="refused:unknown-family"):
        load_set(path)
    data["cases"][0]["family"] = "held"
    data["cases"][0]["twinOf"] = "other"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="refused:twin-family"):
        load_set(path)
    data["unexpected"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_set(path)


def test_release_record_independence_and_exceptions() -> None:
    record = ReleaseRecord(
        configuration_versions=ConfigurationVersions(
            decision_type="1", workflow="1", rule_sets={"rules": "1"}
        ),
        evaluation_report="report-ref",
        authors=["author-ref"],
        approvals=[Approval(role="evaluation-result", person="reviewer-ref")],
        exceptions=[],
    )
    check_release_record(record)
    record.approvals[0].person = "author-ref"
    with pytest.raises(ValueError, match="refused:approver-is-author"):
        check_release_record(record)
    record.approvals[0].person = "reviewer-ref"
    exception = ExceptionRecord(
        measure="outcome-correctness",
        scope="one release",
        reason="reason",
        compensating_controls=["control"],
        expiry=date(2030, 1, 1),
        re_test="next release",
        approvals=[Approval(role="use-case-owner", person="owner-ref")],
    )
    record.exceptions.append(exception)
    with pytest.raises(ValueError, match="refused:exception-approval"):
        check_release_record(record)
    exception.approvals.append(Approval(role="design-authority", person="author-ref"))
    with pytest.raises(ValueError, match="refused:exception-approval"):
        check_release_record(record)
    exception.approvals[-1].person = "authority-ref"
    check_release_record(record)
