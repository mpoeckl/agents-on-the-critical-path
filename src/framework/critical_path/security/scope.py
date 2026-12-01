"""Access scopes and label checks from section 4.13."""

from collections.abc import Iterable
from dataclasses import dataclass

from critical_path.security.labels import DataClass, Label
from critical_path.security.user_tokens import UserIdentity


@dataclass(frozen=True)
class AccessScope:
    """A caller's organisational units, clearance and restrictions."""

    organisational_units: frozenset[str]
    clearance: DataClass
    held_restrictions: frozenset[str]

    def __post_init__(self) -> None:
        """Keep scope attributes immutable from section 4.13."""
        if not isinstance(self.clearance, DataClass):
            raise TypeError("Clearance must be a DataClass")
        if not all(isinstance(item, str) and item for item in self.organisational_units):
            raise ValueError("Organisational units must be non-empty strings")
        if not all(isinstance(item, str) and item for item in self.held_restrictions):
            raise ValueError("Held restrictions must be non-empty strings")
        object.__setattr__(self, "organisational_units", frozenset(self.organisational_units))
        object.__setattr__(self, "held_restrictions", frozenset(self.held_restrictions))


def can_see(scope: AccessScope, label: Label) -> bool:
    """Check clearance and every required restriction from section 4.13."""
    return (
        scope.clearance >= label.data_class
        and label.restrictions <= scope.held_restrictions | scope.organisational_units
    )


def scope_from_identity(identity: UserIdentity) -> AccessScope:
    """Derive a person's scope from validated identity attributes under section 4.13."""
    attributes = identity.scope_attributes

    def values(name: str) -> frozenset[str]:
        value = attributes.get(name, ())
        if isinstance(value, str):
            value = (value,)
        if not isinstance(value, tuple) or not all(
            isinstance(item, str) and item for item in value
        ):
            raise ValueError("Invalid scope attribute")
        return frozenset(value)

    clearance = attributes.get("clearance", "DC1")
    if not isinstance(clearance, str) or clearance not in DataClass.__members__:
        raise ValueError("Invalid scope clearance")
    return AccessScope(values("unit"), DataClass[clearance], values("restrictions"))


def event_run_scope(eligible_approver_scopes: Iterable[AccessScope]) -> AccessScope:
    """Intersect eligible approver attributes for an event run under section 4.13."""
    scopes = tuple(eligible_approver_scopes)
    if not scopes:
        raise ValueError("At least one eligible approver scope is required")
    return AccessScope(
        organisational_units=frozenset.intersection(
            *(scope.organisational_units for scope in scopes)
        ),
        clearance=min(scope.clearance for scope in scopes),
        held_restrictions=frozenset.intersection(*(scope.held_restrictions for scope in scopes)),
    )
