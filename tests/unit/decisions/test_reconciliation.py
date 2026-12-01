from critical_path.decisions.reconciliation import (
    ReconciliationOutcome,
    attribute_late_candidates,
    classify,
)

HANDOFF = {
    "handoffId": "ho-1",
    "baseVersions": [{"object": "record:1", "version": "7"}],
    "change": [{"object": "record:1", "field": "plannedEffort", "value": 6}],
    "validUntil": "2026-11-30T18:00:00Z",
}
CANDIDATE = {
    "commitRef": "record:1@8",
    "committedAt": "2026-11-30T15:00:00Z",
    "author": "committer",
    "changedFields": [{"object": "record:1", "field": "plannedEffort", "value": 6}],
    "versionsBefore": [{"object": "record:1", "version": "7"}],
    "versionsAfter": [{"object": "record:1", "version": "8"}],
}


def test_classifies_approved_change_and_deviation() -> None:
    assert classify(HANDOFF, [CANDIDATE], deadline_passed=False) == (
        ReconciliationOutcome.COMMITTED_AS_APPROVED
    )
    deviation = {
        **CANDIDATE,
        "changedFields": [{"object": "record:1", "field": "plannedEffort", "value": 8}],
    }
    assert classify(HANDOFF, [deviation], deadline_passed=False) == (
        ReconciliationOutcome.COMMITTED_WITH_DEVIATION
    )


def test_conflict_precedes_other_classification() -> None:
    changed_base = {**CANDIDATE, "versionsBefore": [{"object": "record:1", "version": "6"}]}
    late = {**CANDIDATE, "committedAt": "2026-11-30T19:00:00Z"}
    assert (
        classify(HANDOFF, [changed_base], deadline_passed=False) == ReconciliationOutcome.CONFLICT
    )
    assert classify(HANDOFF, [late], deadline_passed=False) == ReconciliationOutcome.CONFLICT
    assert (
        classify(
            HANDOFF,
            [
                {key: value for key, value in CANDIDATE.items() if key != "author"},
                changed_base,
            ],
            deadline_passed=False,
        )
        == ReconciliationOutcome.CONFLICT
    )


def test_unknown_requires_deadline_for_no_candidate_and_incomplete_evidence() -> None:
    assert classify(HANDOFF, [], deadline_passed=False) is None
    assert classify(HANDOFF, [], deadline_passed=True) == ReconciliationOutcome.OUTCOME_UNKNOWN
    missing_author = {key: value for key, value in CANDIDATE.items() if key != "author"}
    assert classify(HANDOFF, [missing_author], deadline_passed=False) == (
        ReconciliationOutcome.OUTCOME_UNKNOWN
    )


def test_multiple_candidates_are_unknown_and_partial_commit_is_deviation() -> None:
    second = {
        **CANDIDATE,
        "commitRef": "record:1@9",
        "versionsAfter": [{"object": "record:1", "version": "9"}],
    }
    assert classify(HANDOFF, [CANDIDATE, second], deadline_passed=True) == (
        ReconciliationOutcome.OUTCOME_UNKNOWN
    )
    two_objects = {
        **HANDOFF,
        "baseVersions": [
            {"object": "record:1", "version": "7"},
            {"object": "record:2", "version": "4"},
        ],
        "change": [
            {"object": "record:1", "field": "plannedEffort", "value": 6},
            {"object": "record:2", "field": "plannedEffort", "value": 6},
        ],
    }
    assert classify(two_objects, [CANDIDATE], deadline_passed=True) == (
        ReconciliationOutcome.COMMITTED_WITH_DEVIATION
    )


def test_candidate_matching_an_earlier_handoff_is_a_conflict_without_reference() -> None:
    earlier = HANDOFF
    current = {
        **HANDOFF,
        "change": [{"object": "record:1", "field": "plannedEffort", "value": 8}],
    }
    assert classify(current, [CANDIDATE], earlier_handoffs=[earlier], deadline_passed=False) is None
    assert (
        classify(
            {**HANDOFF},
            [CANDIDATE],
            earlier_handoffs=[earlier],
            deadline_passed=False,
        )
        == ReconciliationOutcome.OUTCOME_UNKNOWN
    )


def test_late_candidate_is_removed_or_marked_ambiguous() -> None:
    earlier = HANDOFF
    current = {
        **HANDOFF,
        "change": [{"object": "record:1", "field": "plannedEffort", "value": 8}],
    }
    candidates, late, ambiguous = attribute_late_candidates(current, [CANDIDATE], [earlier])
    assert candidates == []
    assert late == [(CANDIDATE, earlier)]
    assert not ambiguous

    overlapping = {
        **current,
        "change": [{"object": "record:1", "field": "plannedEffort", "value": 6}],
    }
    candidates, late, ambiguous = attribute_late_candidates(overlapping, [CANDIDATE], [earlier])
    assert candidates == []
    assert late == []
    assert ambiguous


def test_classification_is_per_object_and_ignores_fields_of_other_objects() -> None:
    handoff = {
        **HANDOFF,
        "baseVersions": [
            {"object": "record:1", "version": "7"},
            {"object": "record:2", "version": "3"},
        ],
        "change": [
            {"object": "record:1", "field": "plannedEffort", "value": 6},
            {"object": "record:2", "field": "plannedEffort", "value": 9},
        ],
    }
    first = {
        **CANDIDATE,
        "changedFields": [{"object": "record:1", "field": "plannedEffort", "value": 6}],
        "versionsBefore": [{"object": "record:1", "version": "7"}],
        "versionsAfter": [{"object": "record:1", "version": "8"}],
    }
    second = {
        **CANDIDATE,
        "commitRef": "record:2@4",
        "changedFields": [{"object": "record:2", "field": "plannedEffort", "value": 9}],
        "versionsBefore": [{"object": "record:2", "version": "3"}],
        "versionsAfter": [{"object": "record:2", "version": "4"}],
    }
    assert classify(handoff, [first], deadline_passed=True) == (
        ReconciliationOutcome.COMMITTED_WITH_DEVIATION
    )
    assert classify(handoff, [first, second], deadline_passed=True) == (
        ReconciliationOutcome.COMMITTED_AS_APPROVED
    )
    unexpected_field = {
        **first,
        "changedFields": [
            {"object": "record:1", "field": "plannedEffort", "value": 6},
            {"object": "record:1", "field": "unexpected", "value": 1},
        ],
    }
    assert classify(handoff, [unexpected_field, second], deadline_passed=True) == (
        ReconciliationOutcome.COMMITTED_WITH_DEVIATION
    )
