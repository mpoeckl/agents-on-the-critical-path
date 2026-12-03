"""Configuration selection and version reporting, sections 14.3 and 15.7."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from critical_path.core.clock import SystemClock
from evaluation_runner.gate import planned_runs
from evaluation_runner.model import (
    ConfigurationVersions,
    DecisionMethod,
    EvaluationSet,
    GateResult,
    Report,
    load_set,
)
from evaluation_runner.runner import SeedResult, _definition, run_set, write_report

ROOT = Path(__file__).resolve().parents[2]
SET_PATH = ROOT / "samples/hello-world/evaluation/hello-v1.yaml"


def _environment(**overrides: Any) -> SimpleNamespace:
    definitions = {
        ("hello-request", 1): SimpleNamespace(workflow="hello-request", version=1, agent=None),
        ("hello-request", 2): SimpleNamespace(
            workflow="hello-request", version=2, agent="hello-explorer@1"
        ),
        ("hello-request", 4): SimpleNamespace(
            workflow="hello-request", version=4, agent="hello-explorer@3"
        ),
        ("hello-request", 5): SimpleNamespace(
            workflow="hello-request", version=5, agent="hello-explorer@4"
        ),
        ("hello-request", 6): SimpleNamespace(
            workflow="hello-request", version=6, agent="hello-explorer@5"
        ),
    }
    return SimpleNamespace(
        definitions=overrides.get("definitions", definitions),
        agents=overrides.get("agents", {}),
        model_clients=overrides.get("model_clients", {}),
        tool_declarations={},
    )


def _report(versions: ConfigurationVersions, evaluation_set: EvaluationSet) -> Report:
    return Report(
        set=evaluation_set.id,
        version=evaluation_set.version,
        configuration="rules-only",
        configuration_versions=versions,
        planned_runs=[],
        records=[],
        measures=[],
        measure_values={},
        decision_method=DecisionMethod(method="minimum-share-per-case", share=1),
        case_decisions=[],
        gate_result=GateResult(passed=True, failure_codes=[]),
    )


def test_selects_rules_only_and_agent_workflow_versions() -> None:
    environment = _environment()

    assert _definition(environment, "rules-only").version == 1
    assert _definition(environment, "hello-explorer@1").version == 2
    assert _definition(environment, "hello-explorer@3").version == 4
    assert _definition(environment, "hello-explorer@4").version == 5
    assert _definition(environment, "hello-explorer@5").version == 6
    with pytest.raises(ValueError, match="refused:configuration"):
        _definition(environment, "unknown")


def test_planned_runs_are_limited_to_selected_configuration() -> None:
    evaluation_set = load_set(SET_PATH)

    plans = planned_runs(evaluation_set, "hello-explorer@5")

    assert len(plans) == 16
    assert {plan.configuration for plan in plans} == {"hello-explorer@5"}
    with pytest.raises(ValueError, match="refused:unknown-configuration"):
        planned_runs(evaluation_set, "unknown")


@pytest.mark.parametrize(
    ("configuration", "environment"),
    [
        ("unknown", _environment()),
        ("hello-explorer@1", _environment()),
        (
            "hello-explorer@1",
            _environment(agents={("hello-explorer", 1): SimpleNamespace(model_role="reasoning")}),
        ),
    ],
)
def test_invalid_configuration_is_refused_before_seeding(
    configuration: str, environment: object
) -> None:
    evaluation_set = load_set(SET_PATH)
    if configuration == "unknown":
        evaluation_set.configurations.append(configuration)
    seeded = False

    def seed(case: Any, repeat: int) -> SeedResult:
        nonlocal seeded
        seeded = True
        return SeedResult({}, "unit-test")

    with pytest.raises(ValueError):
        run_set(
            evaluation_set,
            configuration=configuration,
            environment=cast(Any, environment),
            seed=seed,
            clock=SystemClock(),
        )
    assert not seeded


def test_cleanup_runs_after_seed_failure() -> None:
    evaluation_set = load_set(SET_PATH)
    definition = SimpleNamespace(
        workflow="hello-request",
        version=1,
        agent=None,
        decision_type="hello-decision",
        trigger="org.example.exchange.candidate-event.v1",
        rule_sets=("hello-limits",),
    )
    environment = SimpleNamespace(
        definitions={("hello-request", 1): definition},
        decision_types={("hello-decision", 1): {"id": "hello-decision", "version": 1}},
        rule_sets={("hello-limits", "1.2.0"): {}},
    )
    cleaned: list[tuple[str, int]] = []

    def seed(case: Any, repeat: int) -> SeedResult:
        raise ValueError(f"failed seed: {case.id}:{repeat}")

    report = run_set(
        evaluation_set,
        configuration="rules-only",
        environment=environment,
        seed=seed,
        cleanup=lambda case, repeat: cleaned.append((case.id, repeat)),
        clock=SystemClock(),
    )

    assert len(report.records) == len(report.planned_runs) == 16
    assert all(record.status == "failed" for record in report.records)
    assert len(cleaned) == 16


def test_configuration_versions_are_written_only_when_set(tmp_path: Path) -> None:
    evaluation_set = load_set(SET_PATH)
    base = dict(
        decision_type="hello-decision@1",
        workflow="hello-request@1",
        rule_sets={"hello-limits": "1.2.0"},
    )
    reports = [
        (
            ConfigurationVersions(**base),
            {"decisionType", "workflow", "ruleSets"},
        ),
        (
            ConfigurationVersions(
                **base,
                agent="hello-explorer@1",
                prompt="hello-explorer-v1",
                model="reasoning:test-model",
            ),
            {
                "decisionType",
                "workflow",
                "ruleSets",
                "agent",
                "prompt",
                "model",
            },
        ),
    ]

    for index, (versions, expected_fields) in enumerate(reports):
        path = tmp_path / f"report-{index}.json"
        write_report(_report(versions, evaluation_set), path)
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert set(payload["configurationVersions"]) == expected_fields
