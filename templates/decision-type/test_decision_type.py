"""Reusable decision-type checks for section 11.9."""

from datetime import UTC, datetime
from typing import Any

import pytest
from critical_path.decisions.proposals import requirements
from critical_path.decisions.reconciliation import ReconciliationOutcome, classify
from critical_path.decisions.routing import eligible
from critical_path.security.labels import DataClass, Label
from critical_path.security.user_tokens import UserIdentity


@pytest.fixture
def decision_type() -> dict[str, Any]:
    """Supply the adopter's loaded decision type under section 11.9."""
    raise NotImplementedError("Bind this fixture to the adopter's released decision type.")


class RequesterCursor:
    """Answer requester checks for one synthetic person under section 5.2."""

    def __init__(self, requester_kind: str | None = None) -> None:
        self.requester_kind = requester_kind
        self.query_kind: str | None = None

    def execute(self, query: str, *parameters: object) -> "RequesterCursor":
        self.query_kind = str(parameters[-1])
        return self

    def fetchone(self) -> tuple[str] | None:
        return ("person-1",) if self.query_kind == self.requester_kind else None


def _identity(decision_type: dict[str, Any]) -> UserIdentity:
    roles = {decision_type["approverMapping"]["role"]}
    roles.update(item["role"] for item in decision_type["approverMapping"]["consents"])
    return UserIdentity(
        "person-1",
        frozenset(roles),
        {"unit": ("unit-1",), "clearance": "DC2", "restrictions": ()},
    )


def _candidate(
    handoff: dict[str, Any],
    *,
    value: object | None = None,
    before: str = "base-1",
    committed_at: str = "2026-12-01T10:00:00Z",
) -> dict[str, Any]:
    change = handoff["change"][0]
    return {
        "commitRef": "commit-1",
        "committedAt": committed_at,
        "author": "committer-1",
        "changedFields": [
            {
                "object": change["object"],
                "field": change["field"],
                "value": change["value"] if value is None else value,
            }
        ],
        "versionsBefore": [{"object": change["object"], "version": before}],
        "versionsAfter": [{"object": change["object"], "version": "base-2"}],
    }


class TestDecisionTypeContract:
    """Exercise routing, expiry and reconciliation for an adopter release."""

    def test_requirements_cover_each_feasible_option_only(
        self, decision_type: dict[str, Any]
    ) -> None:
        """Resolve approvers and mapped consent roles per feasible option, section 5.8."""
        mapping = decision_type["approverMapping"]
        consent_mappings = mapping["consents"]
        mapped_reasons = {item["ruleReason"] for item in consent_mappings}
        reasons = sorted(mapped_reasons) or ["unmapped-reason"]
        proposal = {
            "options": [
                {
                    "optionId": "option-a",
                    "feasible": True,
                    "ruleResults": [{"reason": reason} for reason in reasons],
                },
                {"optionId": "option-b", "feasible": True, "ruleResults": []},
                {
                    "optionId": "option-c",
                    "feasible": False,
                    "ruleResults": [{"reason": reason} for reason in reasons],
                },
            ]
        }
        approvals, consents = requirements(proposal, decision_type, "unit-1")
        assert [item["optionId"] for item in approvals] == ["option-a", "option-b"]
        assert all(item["role"] == mapping["role"] for item in approvals)
        expected_consents = [
            {"optionId": "option-a", "role": role, "scope": "unit-1"}
            for role in sorted({item["role"] for item in consent_mappings})
        ]
        assert consents == expected_consents

    def test_segregation_excludes_both_requester_roles(self, decision_type: dict[str, Any]) -> None:
        """Refuse the case opener and trigger supplier under sections 5.2 and 5.8."""
        segregation = decision_type["segregationOfDuties"]
        assert segregation["excludeCaseOpener"] is True
        assert segregation["excludeTriggerSupplier"] is True
        arguments = {
            "case_id": "case-1",
            "organisational_unit": "unit-1",
            "label": Label(DataClass.DC1, frozenset()),
            "decision_type": decision_type,
            "role": decision_type["approverMapping"]["role"],
            "cited_hashes": (),
        }
        for kind in ("opener", "trigger"):
            assert not eligible(
                RequesterCursor(kind),
                _identity(decision_type),
                **arguments,  # type: ignore[arg-type]
            )
        assert eligible(
            RequesterCursor(),
            _identity(decision_type),
            **arguments,  # type: ignore[arg-type]
        )

    def test_expiry_durations_are_positive_and_ordered(self, decision_type: dict[str, Any]) -> None:
        """Keep approvals within the decision deadline and read-back beyond hand-off validity."""
        assert decision_type["deadlineSeconds"] > 0
        assert 0 < decision_type["approvalValiditySeconds"] <= decision_type["deadlineSeconds"]
        assert decision_type["handoffValiditySeconds"] > 0
        assert decision_type["readBack"]["pollingIntervalSeconds"] > 0
        assert (
            decision_type["readBack"]["deadlineSeconds"] > decision_type["handoffValiditySeconds"]
        )

    def test_reconciliation_classifies_template_handoff(
        self, decision_type: dict[str, Any]
    ) -> None:
        """Classify synthetic read-back evidence from the configured hand-off template."""
        option = {field["optionValue"]: 7 for field in decision_type["handoffTemplate"]}
        handoff = {
            "handoffId": "handoff-1",
            "baseVersions": [{"object": "record-1", "version": "base-1"}],
            "change": [
                {
                    "object": "record-1",
                    "field": field["field"],
                    "value": option[field["optionValue"]],
                    **({"unit": field["unit"]} if "unit" in field else {}),
                }
                for field in decision_type["handoffTemplate"]
            ],
            "validUntil": "2026-12-01T12:00:00Z",
        }
        assert (
            classify(handoff, [_candidate(handoff)], deadline_passed=False)
            is ReconciliationOutcome.COMMITTED_AS_APPROVED
        )
        assert (
            classify(handoff, [_candidate(handoff, value=8)], deadline_passed=False)
            is ReconciliationOutcome.COMMITTED_WITH_DEVIATION
        )
        assert (
            classify(handoff, [_candidate(handoff, before="changed-base")], deadline_passed=False)
            is ReconciliationOutcome.CONFLICT
        )
        assert (
            classify(
                handoff,
                [_candidate(handoff)],
                superseded_at=datetime(2026, 12, 1, 9, tzinfo=UTC),
                deadline_passed=False,
            )
            is ReconciliationOutcome.CONFLICT
        )
        assert classify(handoff, [], deadline_passed=True) is ReconciliationOutcome.OUTCOME_UNKNOWN
