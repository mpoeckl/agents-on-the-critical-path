import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from critical_path.core.errors import ContentFreeError
from critical_path.rules.model import (
    CONTRADICTORY,
    MISSING,
    Fact,
    OptionEvaluation,
    RuleOutcome,
    RuleResult,
    select,
)
from jsonschema import Draft202012Validator
from referencing import Registry, Resource


@pytest.mark.parametrize(
    ("outcome", "reason", "mandatory", "feasible", "acknowledgements"),
    [
        (RuleOutcome.PASS, None, True, True, []),
        (RuleOutcome.WARNING, "near-limit", True, True, ["near-limit"]),
        (RuleOutcome.FAIL, "over-limit", False, False, []),
        (RuleOutcome.NOT_ASSESSED, "input-missing", True, False, []),
        (RuleOutcome.NOT_ASSESSED, "input-missing", False, True, []),
    ],
)
def test_feasibility(outcome, reason, mandatory, feasible, acknowledgements):
    evaluation = OptionEvaluation(
        "rules", "1.0", "opt", [RuleResult("r", outcome, reason, mandatory)]
    )
    assert evaluation.feasible is feasible
    assert evaluation.acknowledgements_required == acknowledgements


def test_contract_example_and_proposal_schema():
    fact = Fact("value", 104, "sample-record", "R-17", "7")
    evaluation = OptionEvaluation(
        "hello-limits",
        "1.2.0",
        "OPT-2",
        [RuleResult("within-limit", RuleOutcome.WARNING, "near-limit", facts=(fact,))],
    )
    assert evaluation.to_contract() == {
        "ruleSet": "hello-limits",
        "ruleSetVersion": "1.2.0",
        "option": "OPT-2",
        "results": [
            {
                "rule": "within-limit",
                "result": "warning",
                "reason": "near-limit",
                "facts": [
                    {
                        "name": "value",
                        "value": 104,
                        "source": "sample-record",
                        "sourceId": "R-17",
                        "sourceVersion": "7",
                    }
                ],
            }
        ],
        "feasible": True,
        "acknowledgementsRequired": ["near-limit"],
    }
    root = Path(__file__).resolve().parents[3]
    proposal = json.loads((root / "contracts/decision/proposal-version.schema.json").read_text())
    common = json.loads((root / "contracts/common.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    validator = Draft202012Validator(proposal["$defs"]["ruleResult"], registry=registry)
    for result in evaluation.rule_results():
        validator.validate(result)
    passing = OptionEvaluation("set", "1.0", "o", [RuleResult("r", RuleOutcome.PASS)])
    assert "reason" not in passing.rule_results()[0]
    validator.validate(passing.rule_results()[0])


def test_select_scopes_sources_and_contradictions():
    facts = [
        Fact("value", 1, "accepted", option_id="a"),
        Fact("value", 1, "other", option_id="a"),
        Fact("value", 2, "accepted", option_id="b"),
    ]
    assert select(facts, "value", accepted_sources=["accepted"], option_id="a") == facts[0]
    assert select(facts, "value", accepted_sources=["unknown"], option_id="a") == MISSING
    assert select(facts, "value", accepted_sources=["accepted"]) == MISSING
    assert (
        select(
            [*facts, Fact("value", 2, "accepted", option_id="a")],
            "value",
            accepted_sources=["accepted"],
            option_id="a",
        )
        == CONTRADICTORY
    )
    assert (
        select([Fact("v", True, "s"), Fact("v", 1, "s")], "v", accepted_sources=["s"])
        == CONTRADICTORY
    )


def test_invalid_model_values_are_content_free():
    with pytest.raises(ContentFreeError):
        Fact("x", 1, "s", observed_at=datetime(2026, 1, 1))
    assert Fact("x", 1, "s", observed_at=datetime(2026, 1, 1, tzinfo=UTC))
    for outcome, reason in [(RuleOutcome.PASS, "wrong"), (RuleOutcome.FAIL, None)]:
        with pytest.raises(ContentFreeError):
            RuleResult("r", outcome, reason)


def test_fact_snapshots_mutable_values():
    value = [{"kind": "permit"}]
    fact = Fact("evidence", value, "records")
    result = RuleResult("r", RuleOutcome.PASS, facts=(fact,))
    value.clear()
    copied_value = fact.value
    assert isinstance(copied_value, list)
    copied_value.clear()
    evaluation = OptionEvaluation("rules", "1.0", "option", [result])
    contract = evaluation.to_contract()
    contract_facts = contract["results"][0]["facts"]
    assert contract_facts[0]["value"] == [{"kind": "permit"}]
    contract_facts[0]["value"].clear()
    assert fact.value == [{"kind": "permit"}]
