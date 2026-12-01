"""Caller-aware evidence representations under sections 4.13 and 4.14."""

from types import SimpleNamespace
from typing import Any

from critical_path.decision_log.access import (
    evidence_visible,
    handoff_for_caller,
    proposal_for_caller,
    reconciliation_candidates_for_caller,
)
from critical_path.security.labels import DataClass
from critical_path.security.scope import AccessScope


def _item(
    *,
    data_class: str = "DC2",
    attributes: dict[str, Any] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        data_class=data_class,
        access_attributes=attributes or {"restrictions": []},
    )


def _proposal() -> dict[str, Any]:
    return {
        "decisionId": "dec-00000000000000000000000001",
        "runId": "run-00000000000000000000000001",
        "version": 1,
        "contentHash": "sha256:" + "0" * 64,
        "options": [
            {
                "optionId": "option-1",
                "rank": 1,
                "feasible": True,
                "values": [
                    {
                        "name": "amount",
                        "value": 4,
                        "origin": "calculated",
                        "source": "src:hidden",
                        "sourceVersion": "2",
                    }
                ],
                "ruleResults": [],
                "rationale": {
                    "text": "Hidden rationale",
                    "origin": "ai",
                    "citations": ["src:hidden@2"],
                },
            }
        ],
        "citations": [
            {
                "source": "src:hidden",
                "version": "2",
                "hash": "sha256:" + "1" * 64,
            }
        ],
        "inputSnapshot": {
            "hash": "sha256:" + "2" * 64,
            "baseVersions": [],
        },
        "rankingObjective": "lowest-cost",
        "versions": {"decisionType": "type@1", "workflow": "flow@1", "ruleSets": []},
        "searchComplete": True,
        "label": {"dataClass": "DC2", "restrictions": []},
    }


def test_evidence_visibility_checks_class_restrictions_and_unit() -> None:
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    assert evidence_visible(scope, _item(attributes={"restrictions": [], "unit": "unit-1"}))
    assert not evidence_visible(scope, _item(data_class="DC3"))
    assert not evidence_visible(
        scope, _item(attributes={"restrictions": ["restricted"], "unit": "unit-1"})
    )
    assert not evidence_visible(scope, _item(attributes={"restrictions": [], "unit": "unit-2"}))
    assert not evidence_visible(scope, None)


def test_proposal_withholds_citation_rationale_and_value_independently() -> None:
    proposal = _proposal()
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())
    result = proposal_for_caller(
        proposal,
        scope,
        lambda _hash: _item(data_class="DC3"),
    )

    assert result["contentHash"] == proposal["contentHash"]
    assert result["citations"] == [{"withheld": True}]
    assert result["options"][0]["rationale"] == {"withheld": True}
    assert result["options"][0]["values"] == [{"withheld": True}]
    assert proposal["options"][0]["rationale"]["text"] == "Hidden rationale"


def test_proposal_withholds_all_options_below_the_version_label() -> None:
    proposal = _proposal()
    proposal["label"] = {"dataClass": "DC3", "restrictions": []}
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = proposal_for_caller(proposal, scope, lambda _hash: _item())

    assert result["options"] == [{"optionId": "option-1", "withheld": True}]
    assert result["citations"] == [{"withheld": True}]
    assert result["contentHash"] == proposal["contentHash"]


def test_proposal_withholds_citation_when_its_evidence_is_hidden_without_references() -> None:
    proposal = _proposal()
    proposal["citations"] = [{"hash": "sha256:" + "3" * 64}]
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = proposal_for_caller(proposal, scope, lambda _hash: _item(data_class="DC3"))

    assert result["citations"] == [{"withheld": True}]


def test_handoff_withholds_changes_from_unavailable_citations() -> None:
    proposal = _proposal()
    handoff = {
        "change": [{"object": "record-1", "field": "amount", "value": 4, "source": "src:hidden"}]
    }
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = handoff_for_caller(handoff, proposal, scope, lambda _hash: _item(data_class="DC3"))

    assert result["change"] == [{"object": "record-1", "field": "amount", "withheld": True}]
    assert handoff["change"][0]["value"] == 4


def test_reconciliation_candidates_follow_handoff_visibility() -> None:
    proposal = _proposal()
    handoff = {
        "change": [{"object": "record-1", "field": "amount", "value": 4, "source": "src:hidden"}]
    }
    candidates = [
        {
            "changedFields": [
                {"object": "record-1", "field": "amount", "value": 5},
                {"object": "record-1", "field": "status", "value": "open"},
            ]
        }
    ]
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = reconciliation_candidates_for_caller(
        candidates, handoff, proposal, scope, lambda _hash: _item(data_class="DC3")
    )

    assert result[0]["changedFields"] == [
        {"object": "record-1", "field": "amount", "withheld": True},
        {"object": "record-1", "field": "status", "value": "open"},
    ]
    assert candidates[0]["changedFields"][0]["value"] == 5


def test_reconciliation_candidates_withhold_all_values_below_proposal_label() -> None:
    proposal = _proposal()
    proposal["label"] = {"dataClass": "DC3", "restrictions": []}
    handoff = {
        "change": [{"object": "record-1", "field": "amount", "value": 4, "source": "src:hidden"}]
    }
    candidates = [{"changedFields": [{"object": "record-1", "field": "status", "value": "open"}]}]
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = reconciliation_candidates_for_caller(
        candidates, handoff, proposal, scope, lambda _hash: _item()
    )

    assert result[0]["changedFields"] == [
        {"object": "record-1", "field": "status", "withheld": True}
    ]


def test_handoff_withholds_changes_below_the_proposal_label() -> None:
    proposal = _proposal()
    proposal["label"] = {"dataClass": "DC3", "restrictions": []}
    handoff = {
        "change": [{"object": "record-1", "field": "amount", "value": 4, "source": "src:hidden"}]
    }
    scope = AccessScope(frozenset({"unit-1"}), DataClass.DC2, frozenset())

    result = handoff_for_caller(handoff, proposal, scope, lambda _hash: _item())

    assert result["change"] == [{"object": "record-1", "field": "amount", "withheld": True}]
