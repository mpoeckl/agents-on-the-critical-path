"""Approver eligibility under sections 4.13, 5.2 and 5.8."""

from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import access, evidence
from critical_path.decision_log._database import Cursor
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import can_see, scope_from_identity
from critical_path.security.user_tokens import UserIdentity


def is_requester(cursor: Cursor, case_id: str, object_id: str, kind: str) -> bool:
    """Check whether a person requested the case under section 5.2."""
    row = cursor.execute(
        "SELECT TOP (1) directory_object_id FROM ops.case_requester "
        "WHERE case_id = ? AND directory_object_id = ? AND kind = ?",
        case_id,
        object_id,
        kind,
    ).fetchone()
    return row is not None


def eligible(
    cursor: Cursor,
    identity: UserIdentity,
    *,
    case_id: str,
    organisational_unit: str,
    label: Label,
    decision_type: dict[str, object],
    role: str,
    cited_hashes: tuple[str, ...],
) -> bool:
    """Check every role, scope, mapping and segregation condition in sections 4.13 and 5.8."""
    if not identity.object_id or role not in identity.app_roles:
        return False
    try:
        mapping = decision_type["approverMapping"]
        segregation = decision_type["segregationOfDuties"]
        if not isinstance(mapping, dict) or not isinstance(segregation, dict):
            return False
        attributes = mapping["attributes"]
        restrictions = mapping["restrictions"]
        required_clearance = mapping["clearance"]
        if (
            not isinstance(attributes, list)
            or not all(isinstance(item, str) for item in attributes)
            or not isinstance(restrictions, list)
            or not all(isinstance(item, str) and item for item in restrictions)
            or not isinstance(required_clearance, str)
        ):
            return False
        if any(attribute not in {"unit", "clearance"} for attribute in attributes):
            return False
        scope = scope_from_identity(identity)
        if not can_see(scope, label) or any(
            not access.evidence_visible(scope, evidence.get(cursor, hash_value))
            for hash_value in cited_hashes
        ):
            return False
        if scope.clearance < DataClass[required_clearance]:
            return False
        if not set(restrictions) <= scope.held_restrictions:
            return False
        if "unit" in attributes and organisational_unit not in scope.organisational_units:
            return False
        if "clearance" in attributes and not can_see(scope, label):
            return False
        if segregation.get("excludeCaseOpener") and is_requester(
            cursor, case_id, identity.object_id, "opener"
        ):
            return False
        if segregation.get("excludeTriggerSupplier") and is_requester(
            cursor, case_id, identity.object_id, "trigger"
        ):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    except ContentFreeError:
        return False
    return True
