"""Approver eligibility tests under sections 4.13, 5.2 and 5.8."""

from typing import Any

import pytest
from critical_path.decisions.routing import eligible
from critical_path.security.labels import DataClass, Label
from critical_path.security.user_tokens import UserIdentity

BASE_CONFIG: dict[str, Any] = {
    "approverMapping": {
        "role": "Approver",
        "attributes": ["unit", "clearance"],
        "clearance": "DC2",
        "restrictions": ["restricted"],
    },
    "segregationOfDuties": {
        "excludeCaseOpener": True,
        "excludeTriggerSupplier": True,
    },
}


class RequesterCursor:
    def __init__(self, requester: str | None = None, requester_kind: str | None = None) -> None:
        self.requester = requester
        self.requester_kind = requester_kind
        self.kind: str | None = None

    def execute(self, query: str, *parameters: object) -> "RequesterCursor":
        self.kind = str(parameters[-1])
        return self

    def fetchone(self) -> tuple[str] | None:
        if self.requester and self.requester_kind == self.kind and self.requester == "person-1":
            return (self.requester,)
        return None


def person(
    *,
    roles: frozenset[str] = frozenset({"Approver"}),
    units: tuple[str, ...] = ("unit-1",),
    clearance: str = "DC3",
    restrictions: tuple[str, ...] = ("restricted",),
) -> UserIdentity:
    return UserIdentity(
        "person-1",
        roles,
        {
            "unit": units,
            "clearance": clearance,
            "restrictions": restrictions,
        },
    )


def check(
    identity: UserIdentity,
    *,
    cursor: RequesterCursor | None = None,
    config: dict[str, Any] | None = None,
    cited_hashes: tuple[str, ...] = (),
) -> bool:
    return eligible(
        cursor or RequesterCursor(),
        identity,  # type: ignore[arg-type]
        case_id="case-1",
        organisational_unit="unit-1",
        label=Label(DataClass.DC2, frozenset({"restricted"})),
        decision_type=config or BASE_CONFIG,
        role="Approver",
        cited_hashes=cited_hashes,
    )


def test_eligibility_requires_role_unit_clearance_and_restrictions() -> None:
    assert check(person())
    assert not check(person(roles=frozenset({"Reader"})))
    assert not check(person(units=("unit-2",)))
    assert not check(person(clearance="DC1"))
    assert not check(person(restrictions=()))


@pytest.mark.parametrize("attribute", ["unknown", ""])
def test_unknown_mapping_attribute_is_not_eligible(attribute: str) -> None:
    mapping = {**BASE_CONFIG["approverMapping"], "attributes": [attribute]}
    config = {**BASE_CONFIG, "approverMapping": mapping}
    assert not check(person(), config=config)


@pytest.mark.parametrize("kind", ["opener", "trigger"])
def test_segregation_excludes_case_requesters(kind: str) -> None:
    assert not check(person(), cursor=RequesterCursor("person-1", kind))


def test_attributes_can_be_disabled_but_mapping_clearance_and_restrictions_still_apply() -> None:
    config = {
        **BASE_CONFIG,
        "approverMapping": {**BASE_CONFIG["approverMapping"], "attributes": []},
    }
    assert check(person(units=(), clearance="DC2", restrictions=("restricted",)), config=config)


def test_eligibility_requires_visibility_of_every_cited_evidence_item() -> None:
    assert check(person(), cited_hashes=())
    assert not check(person(), cited_hashes=("sha256:" + "1" * 64,))
