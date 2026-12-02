"""Verify deterministic evaluation reports and command-line gate checks."""

import json
import shutil
from pathlib import Path

import pytest
from critical_path.agents.definitions import load_workflow_definitions
from critical_path.core.clock import SystemClock
from critical_path.core.ids import IdPrefix, new_id
from evaluation_runner import __main__ as command_line
from evaluation_runner.gate import case_decisions, gate, measure_values, planned_runs
from evaluation_runner.model import (
    ConfigurationVersions,
    EvaluationSet,
    GateResult,
    Report,
    RunRecord,
    load_set,
)
from evaluation_runner.release import Approval, ReleaseRecord
from evaluation_runner.runner import (
    _run_timeout_seconds,
    build_evaluation_envelope,
    read_report,
    same_outcomes,
    write_report,
)
from evaluation_runner.scoring import build_candidate
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.yaml"
BASELINE_PATH = ROOT / "samples" / "hello-world" / "evaluation" / "hello-v1.rules-only.report.json"


def _report(evaluation_set: EvaluationSet) -> Report:
    records = [
        RunRecord(
            case=case.id,
            repeat=repeat,
            configuration="rules-only",
            status="completed",
            correct=True,
            twin_as_intended=case.twin_of is not None,
            machine_time_ms=12.5,
            outcome={"code": str(case.expected["outcome"])},
        )
        for case in evaluation_set.cases
        for repeat in range(1, evaluation_set.repeats + 1)
    ]
    report = Report(
        set=evaluation_set.id,
        version=evaluation_set.version,
        configuration="rules-only",
        configuration_versions=ConfigurationVersions(
            decision_type="1",
            workflow="1",
            rule_sets={"hello-limits": "1.2.0"},
        ),
        planned_runs=planned_runs(evaluation_set, "rules-only"),
        records=records,
        measures=evaluation_set.measures,
        measure_values=measure_values(evaluation_set, records)["rules-only"],
        decision_method=evaluation_set.decision_method,
        case_decisions=case_decisions(evaluation_set, records, "rules-only"),
        gate_result=GateResult(passed=False, failure_codes=[]),
    )
    report.gate_result = gate(report)
    return report


def test_report_round_trip_omits_runtime_identifiers_and_times(tmp_path: Path) -> None:
    report = _report(load_set(SET_PATH))
    path = tmp_path / "report.json"

    write_report(report, path)
    restored = read_report(path)
    data = json.loads(path.read_text(encoding="utf-8"))

    assert same_outcomes(report, restored)
    assert all(record["machineTimeMs"] is None for record in data["records"])
    assert data["measureValues"]["machine-time"]["value"] is None
    assert "runId" not in path.read_text(encoding="utf-8")
    assert "messageId" not in path.read_text(encoding="utf-8")
    assert all(
        record["case"] in {case.id for case in load_set(SET_PATH).cases}
        for record in data["records"]
    )


def test_same_outcomes_ignores_machine_time_and_derived_measure() -> None:
    first = _report(load_set(SET_PATH))
    second = first.model_copy(deep=True)
    second.records[0].machine_time_ms = 900
    second.measure_values["machine-time"].value = 900
    second.measure_values["machine-time"].held_out_value = 900

    assert same_outcomes(first, second)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0"])
def test_run_timeout_requires_a_positive_finite_value(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("RUN_TIMEOUT_SECONDS", value)

    with pytest.raises(ValueError, match="invalid:run-timeout"):
        _run_timeout_seconds()


def test_stored_evaluation_envelope_matches_schema(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    workflow_directory = tmp_path / "workflows"
    workflow_directory.mkdir()
    shutil.copy(root / "config" / "workflows" / "hello-request-1.yaml", workflow_directory)
    evaluation_set = load_set(SET_PATH)
    case = evaluation_set.cases[0]
    definition = load_workflow_definitions(
        workflow_directory,
        decision_types={("hello-decision", 1): {}},
        rule_sets={("hello-limits", "1.2.0"): {}},
    )[("hello-request", 1)]
    clock = SystemClock()
    message_id = new_id(IdPrefix.MESSAGE)
    correlation_id = new_id(IdPrefix.CORRELATION)
    candidate = build_candidate(case, {"record-1": "evaluation:object"}, clock.now())
    envelope = build_evaluation_envelope(
        case,
        candidate=candidate,
        message_id=message_id,
        correlation_id=correlation_id,
        definition=definition,
        now=clock.now(),
    )
    common = json.loads((root / "contracts/common.schema.json").read_text(encoding="utf-8"))
    schema = json.loads(
        (root / "contracts/exchange/envelope.schema.json").read_text(encoding="utf-8")
    )
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))

    Draft202012Validator(schema, registry=registry).validate(envelope)
    assert envelope["id"] == message_id
    assert envelope["correlationid"] == correlation_id
    assert envelope["data"] == candidate


def test_gate_cli_checks_frozen_baseline_and_missed_mandatory_run(
    tmp_path: Path,
) -> None:
    assert (
        command_line.main(
            ["gate", "--report", str(BASELINE_PATH), "--baseline", str(BASELINE_PATH)]
        )
        == 0
    )

    evaluation_set = load_set(SET_PATH)
    report = read_report(BASELINE_PATH)
    mandatory_case = next(case.id for case in evaluation_set.cases if case.mandatory)
    missed = next(record for record in report.records if record.case == mandatory_case)
    missed.correct = False
    missed.missed_mandatory = True
    report.measure_values = measure_values(evaluation_set, report.records)["rules-only"]
    report.case_decisions = case_decisions(evaluation_set, report.records, "rules-only")
    failed_path = tmp_path / "missed-mandatory.json"
    write_report(report, failed_path)

    assert command_line.main(["gate", "--report", str(failed_path)]) == 1


def test_check_release_cli_refuses_author_approval(tmp_path: Path) -> None:
    record = ReleaseRecord(
        configuration_versions=ConfigurationVersions(
            decision_type="1", workflow="1", rule_sets={"hello-limits": "1.2.0"}
        ),
        evaluation_report="hello-v1.rules-only.report.json",
        authors=["author-1"],
        approvals=[Approval(role="evaluation-result", person="author-1")],
        exceptions=[],
    )
    path = tmp_path / "release.json"
    path.write_text(record.model_dump_json(by_alias=True), encoding="utf-8")

    assert command_line.main(["check-release", "--record", str(path)]) == 1
