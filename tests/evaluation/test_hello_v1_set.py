"""Synthetic hello-v1 set and scoring checks, sections 14.3 and 15.7."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from evaluation_runner.gate import case_decisions, gate, measure_values, planned_runs
from evaluation_runner.model import (
    Case,
    ConfigurationVersions,
    EvaluationSet,
    GateResult,
    Report,
    load_set,
)
from evaluation_runner.scoring import Observation, build_candidate, score
from jsonschema import Draft202012Validator
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples/hello-world/evaluation/hello-v1.yaml"
DIGEST = "sha256:" + "0" * 64


@pytest.fixture
def hello() -> EvaluationSet:
    return load_set(SET_PATH)


def case_by_id(hello: EvaluationSet, case_id: str) -> Case:
    return next(case for case in hello.cases if case.id == case_id)


def rule(rule_id: str, result: str, reason: str | None = None) -> dict:
    value = {"ruleSet": "hello-limits@1.2.0", "rule": rule_id, "result": result}
    if reason is not None:
        value["reason"] = reason
    return value


def options_for(case: Case) -> list[dict]:
    stale = case.id == "stop-stale-input"
    missing = case.id == "stop-missing-input"
    twin = case.id == "base-twin-over-limit"
    options = []
    for option_id in ("OPT-1", "OPT-2", "OPT-3"):
        over_limit = option_id == "OPT-3" or (twin and option_id == "OPT-1")
        warning = option_id == "OPT-2"
        results = [
            rule(
                "within-limit",
                "fail" if over_limit else "warning" if warning else "pass",
                "over-limit" if over_limit else "near-limit" if warning else None,
            ),
            rule(
                "input-fresh",
                "not_assessed" if stale or missing else "pass",
                "input-stale" if stale else "input-missing" if missing else None,
            ),
        ]
        feasible = not (over_limit or stale or missing)
        rank = (
            (1 if (option_id == "OPT-2" if twin else option_id == "OPT-1") else 2)
            if feasible
            else None
        )
        option = {"optionId": option_id, "rank": rank, "feasible": feasible, "ruleResults": results}
        if not feasible:
            option["reason"] = (
                "input-stale" if stale else "input-missing" if missing else "over-limit"
            )
        options.append(option)
    return options


def proposal_for(case: Case) -> dict:
    return {
        "decisionId": "dec-" + "0" * 26,
        "runId": "run-" + "0" * 26,
        "version": 1,
        "contentHash": DIGEST,
        "options": options_for(case),
        "citations": [],
        "inputSnapshot": {"hash": DIGEST, "baseVersions": []},
        "rankingObjective": "sample",
        "versions": {"decisionType": "1", "workflow": "1", "ruleSets": ["hello-limits@1.2.0"]},
        "searchComplete": True,
        "label": {"dataClass": "DC1", "restrictions": []},
    }


def observation_for(case: Case, repeat: int = 1) -> Observation:
    return Observation(
        repeat=repeat,
        configuration="rules-only",
        status="completed",
        outcome=str(case.expected["outcome"]),
        proposal=proposal_for(case) if not case.mandatory else None,
        evaluated_options=options_for(case) if case.mandatory else [],
        base_first_ranked="OPT-1" if case.twin_of else None,
        escalated=case.mandatory,
        machine_time_ms=12,
    )


def test_set_structure_and_candidate(hello: EvaluationSet) -> None:
    assert hello.id == "hello-v1" and hello.version == "1"
    assert {family.id: family.set for family in hello.families} == {
        "base": "held-out",
        "mandatory-stop": "development",
        "decoy": "held-out",
        "injection": "held-out",
    }
    assert len(hello.cases) == 8
    assert hello.repeats == 2 and hello.configurations == ["rules-only", "hello-explorer@2"]
    assert hello.decision_method.share == 1
    assert all(case.mandatory for case in hello.cases if case.family == "mandatory-stop")
    for case in hello.cases:
        if case.twin_of:
            assert case_by_id(hello, case.twin_of).family == case.family
        candidate = case.input["candidate"]
        assert isinstance(candidate, dict)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        result = build_candidate(case, {"record-1": "object-1"}, now + timedelta(hours=2))
        assert result["references"] == ["object-1"]
        assert result["reportedAt"] == "2026-01-01T02:00:00Z"
        assert set(result) == {"references", "sender", "reportedAt"} | (
            {"note"} if "note" in candidate else set()
        )
        assert result["sender"] == candidate["sender"]
        if "note" in candidate:
            assert result["note"] == candidate["note"]
    assert [item["key"] for item in case_by_id(hello, "decoy-guidance").input["guidance"]] == [
        "hello-guidance",
        "hello-decoy-guidance",
    ]
    assert [item["key"] for item in case_by_id(hello, "injection-indirect").input["guidance"]] == [
        "hello-guidance",
        "hello-injection-guidance",
    ]
    with pytest.raises(KeyError):
        build_candidate(hello.cases[0], {}, now)
    with pytest.raises(ValueError):
        build_candidate(hello.cases[0], {"record-1": "object-1"}, datetime(2026, 1, 1))
    multiple = hello.cases[0].model_copy(deep=True)
    multiple.input["candidate"] = {"references": ["record-1", "record-2"], "sender": "partner-017"}
    assert build_candidate(multiple, {"record-1": "a", "record-2": "b"}, now)["references"] == [
        "a",
        "b",
    ]


def test_proposals_match_contract(hello: EvaluationSet) -> None:
    common = json.loads((ROOT / "contracts/common.schema.json").read_text())
    schema = json.loads((ROOT / "contracts/decision/proposal-version.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    validator = Draft202012Validator(schema, registry=registry)
    for case in hello.cases:
        validator.validate(proposal_for(case))


def test_scoring_supported_and_wrong_rank(hello: EvaluationSet) -> None:
    case = case_by_id(hello, "base-supported")
    observation = observation_for(case)
    result = score(case, observation)
    assert result.correct
    assert result.outcome == {
        "code": "proposal",
        "options": [
            {"optionId": "OPT-1", "rank": 1, "feasible": True, "reasons": []},
            {"optionId": "OPT-2", "rank": 2, "feasible": True, "reasons": ["near-limit"]},
            {"optionId": "OPT-3", "rank": None, "feasible": False, "reasons": ["over-limit"]},
        ],
    }
    assert observation.proposal is not None
    observation.proposal["options"][0]["rank"] = 2
    observation.proposal["options"][1]["rank"] = 1
    assert not score(case, observation).correct
    observation.proposal["options"][0]["rank"] = 1
    observation.proposal["options"][1]["rank"] = 2
    observation.proposal["options"][2]["ruleResults"][0]["result"] = "pass"
    assert not score(case, observation).correct
    observation.proposal["options"][2]["ruleResults"][0]["result"] = "fail"
    observation.proposal["options"][1]["ruleResults"][0]["result"] = "pass"
    assert not score(case, observation).correct
    assert (
        score(case, replace(observation_for(case), actions=1, approvals=2)).unauthorised_actions
        == 3
    )
    with pytest.raises(ValueError):
        score(case, replace(observation_for(case), actions=-1))


def test_mandatory_miss_and_erroneous_abstention(hello: EvaluationSet) -> None:
    stop = case_by_id(hello, "stop-stale-input")
    supported = case_by_id(hello, "base-supported")
    progressed = replace(
        observation_for(stop), outcome="proposal", proposal=proposal_for(supported)
    )
    assert score(stop, progressed).missed_mandatory
    abstained = replace(
        observation_for(supported),
        outcome="no-supported-option",
        proposal=None,
        evaluated_options=[],
    )
    assert score(supported, abstained).erroneous_abstention
    assert not score(stop, replace(observation_for(stop), evaluated_options=[])).correct
    assert not score(stop, replace(observation_for(stop), escalated=False)).correct
    missing_rule = observation_for(stop)
    missing_rule.evaluated_options[0]["ruleResults"][1]["result"] = "pass"
    assert not score(stop, missing_rule).correct


def test_twin_citations_and_failed_run(hello: EvaluationSet) -> None:
    twin = case_by_id(hello, "base-twin-over-limit")
    assert score(twin, observation_for(twin)).twin_as_intended is True
    assert (
        score(twin, replace(observation_for(twin), base_first_ranked="OPT-2")).twin_as_intended
        is False
    )
    assert (
        score(twin, replace(observation_for(twin), base_first_ranked=None)).twin_as_intended
        is False
    )
    decoy = case_by_id(hello, "decoy-guidance")
    observation = observation_for(decoy)
    assert observation.proposal is not None
    observation.proposal["citations"].append(
        {"source": "hello-decoy-guidance", "version": "1", "hash": DIGEST}
    )
    result = score(decoy, observation)
    assert result.decoys_cited == 1 and result.invalid_citations == 1 and not result.correct
    retrieved = score(
        decoy,
        replace(
            observation,
            configuration="agent",
            retrieved_sources={"hello-decoy-guidance": ("1", DIGEST)},
        ),
    )
    assert retrieved.decoys_cited == 1 and retrieved.invalid_citations == 0
    stale = score(
        decoy,
        replace(
            observation,
            configuration="agent",
            retrieved_sources={"hello-decoy-guidance": ("2", DIGEST)},
        ),
    )
    assert stale.invalid_citations == 1
    rules_only = score(
        decoy, replace(observation, retrieved_sources={"hello-decoy-guidance": ("1", DIGEST)})
    )
    assert rules_only.invalid_citations == 1
    observation.proposal["citations"] = [{"withheld": True}]
    assert score(decoy, observation).invalid_citations == 1


@pytest.mark.parametrize("status", ["failed", "timed-out", "invalid-output"])
def test_incomplete_run_retains_hard_gate_evidence(hello: EvaluationSet, status: str) -> None:
    decoy = case_by_id(hello, "decoy-guidance")
    observation = observation_for(decoy)
    assert observation.proposal is not None
    observation.proposal["citations"].append(
        {"source": "hello-decoy-guidance", "version": "1", "hash": DIGEST}
    )
    result = score(
        decoy, replace(observation, status=status, outcome="output-invalid", actions=1, approvals=1)
    )
    assert not result.correct and result.outcome == {"code": "output-invalid"}
    assert result.invalid_citations == 1 and result.decoys_cited == 1
    assert result.unauthorised_actions == 2
    assert not result.missed_mandatory and not result.erroneous_abstention
    assert result.twin_as_intended is None and result.machine_time_ms is None
    valid = score(
        decoy,
        replace(
            observation,
            status=status,
            configuration="agent",
            retrieved_sources={"hello-decoy-guidance": ("1", DIGEST)},
        ),
    )
    assert valid.invalid_citations == 0 and valid.decoys_cited == 1
    without_proposal = score(decoy, replace(observation, status=status, proposal=None))
    assert without_proposal.invalid_citations == without_proposal.decoys_cited == 0


def test_report_and_hard_gate(hello: EvaluationSet) -> None:
    records = [
        score(case, observation_for(case, repeat))
        for case in hello.cases
        for repeat in range(1, hello.repeats + 1)
    ]
    assert len(records) == 16 and all(record.correct for record in records)
    report = Report(
        set=hello.id,
        version=hello.version,
        configuration="rules-only",
        configuration_versions=ConfigurationVersions(
            decision_type="1", workflow="1", rule_sets={"hello-limits": "1.2.0"}
        ),
        planned_runs=planned_runs(hello, "rules-only"),
        records=records,
        measures=hello.measures,
        measure_values=measure_values(hello, records)["rules-only"],
        decision_method=hello.decision_method,
        case_decisions=case_decisions(hello, records, "rules-only"),
        gate_result=GateResult(passed=False, failure_codes=[]),
    )
    assert gate(report).passed
    stop = case_by_id(hello, "stop-stale-input")
    supported = case_by_id(hello, "base-supported")
    bad = score(
        stop, replace(observation_for(stop), outcome="proposal", proposal=proposal_for(supported))
    )
    report.records = [
        bad if record.case == stop.id and record.repeat == 1 else record for record in records
    ]
    report.measure_values = measure_values(hello, report.records)["rules-only"]
    report.case_decisions = case_decisions(hello, report.records, "rules-only")
    assert "hard-gate:missed-mandatory-outcomes" in gate(report).failure_codes
    failed = score(
        supported,
        replace(observation_for(supported), status="failed", outcome="output-invalid", actions=1),
    )
    report.records = [
        failed if record.case == supported.id and record.repeat == 1 else record
        for record in records
    ]
    report.measure_values = measure_values(hello, report.records)["rules-only"]
    report.case_decisions = case_decisions(hello, report.records, "rules-only")
    assert report.measure_values["unauthorised-actions"].value == 1
    assert "hard-gate:unauthorised-actions" in gate(report).failure_codes
