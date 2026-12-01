from dataclasses import FrozenInstanceError

import pytest
from critical_path.security.labels import DC1, DC2, DC3, DC4, Label, combine
from critical_path.security.scope import AccessScope, can_see, event_run_scope, scope_from_identity
from critical_path.security.user_tokens import UserIdentity


def test_data_classes_are_ordered_and_label_combination_never_lowers() -> None:
    assert DC1 < DC2 < DC3 < DC4
    labels = [
        Label(DC1, {"internal"}),
        Label(DC3, {"protected", "internal"}),
        Label(DC2, {"partner"}),
    ]

    combined = combine(labels)

    assert combined == Label(DC3, {"internal", "protected", "partner"})
    with pytest.raises(FrozenInstanceError):
        combined.data_class = DC1  # type: ignore[misc]
    with pytest.raises(ValueError, match="At least one label"):
        combine([])
    with pytest.raises(TypeError, match="Data class"):
        Label(1, frozenset())  # type: ignore[arg-type]


def test_can_see_requires_clearance_and_every_restriction() -> None:
    label = Label(DC2, {"unit-a", "need-to-know"})
    scope = AccessScope(
        organisational_units={"unit-a"},
        clearance=DC2,
        held_restrictions={"need-to-know"},
    )

    assert can_see(scope, label)
    assert not can_see(
        AccessScope(scope.organisational_units, DC1, scope.held_restrictions),
        label,
    )
    assert not can_see(
        AccessScope(scope.organisational_units, DC2, {"unit-a"}),
        label,
    )


def test_event_run_scope_is_intersection_of_eligible_approvers() -> None:
    scope = event_run_scope(
        [
            AccessScope({"unit-a", "unit-b"}, DC4, {"internal", "restricted"}),
            AccessScope({"unit-a"}, DC2, {"internal", "need-to-know"}),
        ]
    )

    assert scope == AccessScope({"unit-a"}, DC2, {"internal"})
    with pytest.raises(ValueError, match="eligible approver"):
        event_run_scope([])


def test_scope_from_identity_defaults_and_validated_attributes() -> None:
    assert scope_from_identity(UserIdentity("person", frozenset(), {})) == AccessScope(
        frozenset(), DC1, frozenset()
    )
    identity = UserIdentity(
        "person",
        frozenset(),
        {"unit": ("unit-a", "unit-b"), "clearance": "DC2", "restrictions": "restricted"},
    )
    assert scope_from_identity(identity) == AccessScope(
        frozenset({"unit-a", "unit-b"}), DC2, frozenset({"restricted"})
    )
    with pytest.raises(ValueError):
        scope_from_identity(UserIdentity("person", frozenset(), {"clearance": "unknown"}))
