"""Classify connector change evidence under section 5.4."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from critical_path.connectors.types import CommittedChange


class ReconciliationOutcome(StrEnum):
    """Canonical outcomes from section 5.4."""

    COMMITTED_AS_APPROVED = "committed-as-approved"
    COMMITTED_WITH_DEVIATION = "committed-with-deviation"
    CONFLICT = "conflict"
    OUTCOME_UNKNOWN = "outcome-unknown"


def _contract(value: Mapping[str, Any] | CommittedChange) -> Mapping[str, Any]:
    return value.to_contract() if isinstance(value, CommittedChange) else value


def _time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _versions(value: object) -> dict[str, str] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    versions: dict[str, str] = {}
    for item in value:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("object"), str)
            or not item["object"]
            or not isinstance(item.get("version"), str)
            or not item["version"]
            or item["object"] in versions
        ):
            return None
        versions[item["object"]] = item["version"]
    return versions


def _field_values(value: object) -> dict[tuple[str, str], object] | None:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return None
    fields: dict[tuple[str, str], object] = {}
    for item in value:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("object"), str)
            or not isinstance(item.get("field"), str)
            or not item["object"]
            or not item["field"]
            or (item["object"], item["field"]) in fields
            or "value" not in item
        ):
            return None
        fields[(item["object"], item["field"])] = item["value"]
    return fields


def _expected(handoff: Mapping[str, Any]) -> dict[tuple[str, str], object] | None:
    versions = _versions(handoff.get("baseVersions"))
    changes = handoff.get("change")
    if (
        versions is None
        or not versions
        or not isinstance(changes, Sequence)
        or isinstance(changes, (str, bytes))
        or not changes
    ):
        return None
    expected: dict[tuple[str, str], object] = {}
    for item in changes:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("object"), str)
            or item["object"] not in versions
            or not isinstance(item.get("field"), str)
            or not item["field"]
            or (item["object"], item["field"]) in expected
            or "value" not in item
        ):
            return None
        expected[(item["object"], item["field"])] = item["value"]
    if any((object_id, field) not in expected for object_id in versions for _, field in expected):
        return None
    return expected


def _matches(handoff: Mapping[str, Any], candidate: Mapping[str, Any]) -> bool | None:
    objects = _versions(handoff.get("baseVersions"))
    fields = _field_values(candidate.get("changedFields"))
    expected = _expected(handoff)
    if objects is None or not objects or fields is None or expected is None:
        return None
    touched = {object_id for object_id, _ in fields}
    if not touched or not touched <= objects.keys():
        return False
    relevant = {key: value for key, value in expected.items() if key[0] in touched}
    observed = {key: value for key, value in fields.items() if key[0] in touched}
    return observed == relevant


def attribute_late_candidates(
    handoff: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any] | CommittedChange],
    earlier_handoffs: Sequence[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any]], list[tuple[Mapping[str, Any], Mapping[str, Any]]], bool]:
    """Separate unreferenced commits attributable to an earlier hand-off, section 5.2."""
    current: list[Mapping[str, Any]] = []
    late: list[tuple[Mapping[str, Any], Mapping[str, Any]]] = []
    ambiguous = False
    for raw in candidates:
        candidate = _contract(raw)
        if candidate.get("referenceField") is not None:
            current.append(candidate)
            continue
        current_match = _matches(handoff, candidate)
        earlier_matches = [
            earlier for earlier in earlier_handoffs if _matches(earlier, candidate) is True
        ]
        uncertain_earlier = any(
            _matches(earlier, candidate) is None for earlier in earlier_handoffs
        )
        if (
            current_match is None
            or uncertain_earlier
            or len(earlier_matches) > 1
            or (current_match and bool(earlier_matches))
        ):
            ambiguous = True
        elif not current_match and earlier_matches:
            late.extend((candidate, earlier) for earlier in earlier_matches)
        else:
            current.append(candidate)
    return current, late, ambiguous


def classify(
    handoff: Mapping[str, Any],
    candidates: Sequence[Mapping[str, Any] | CommittedChange],
    *,
    earlier_handoffs: Sequence[Mapping[str, Any]] = (),
    superseded_at: datetime | None = None,
    deadline_passed: bool,
) -> ReconciliationOutcome | None:
    """Classify read-back only from commit evidence, returning None while polling, section 5.4."""
    objects = _versions(handoff.get("baseVersions"))
    expected = _expected(handoff)
    valid_until = _time(handoff.get("validUntil"))
    if (
        objects is None
        or not objects
        or expected is None
        or valid_until is None
        or type(deadline_passed) is not bool
        or (superseded_at is not None and _time(superseded_at) is None)
    ):
        return ReconciliationOutcome.OUTCOME_UNKNOWN

    by_object: dict[str, dict[str, Mapping[str, Any]]] = {item: {} for item in objects}
    incomplete = False
    attributed, _late, ambiguous = attribute_late_candidates(handoff, candidates, earlier_handoffs)
    if ambiguous:
        return ReconciliationOutcome.OUTCOME_UNKNOWN
    for candidate in attributed:
        commit_ref = candidate.get("commitRef")
        committed_at = _time(candidate.get("committedAt"))
        before = _versions(candidate.get("versionsBefore"))
        after = _versions(candidate.get("versionsAfter"))
        conflict = committed_at is not None and (
            committed_at > valid_until
            or (
                superseded_at is not None and committed_at > _time(superseded_at)  # type: ignore[operator]
            )
        )
        if before is not None and any(
            object_id in before and before[object_id] != base_version
            for object_id, base_version in objects.items()
        ):
            conflict = True
        if conflict:
            return ReconciliationOutcome.CONFLICT
        if not isinstance(commit_ref, str) or not commit_ref:
            incomplete = True
            continue
        if (
            committed_at is None
            or not isinstance(candidate.get("author"), str)
            or not candidate["author"]
        ):
            incomplete = True
            continue
        if before is None or after is None:
            incomplete = True
            continue
        relevant = False
        for object_id, _base_version in objects.items():
            if object_id not in before or object_id not in after:
                continue
            relevant = True
            if before[object_id] == after[object_id]:
                incomplete = True
                continue
            by_object[object_id][commit_ref] = candidate
        if not relevant:
            incomplete = True
            continue
    if incomplete:
        return ReconciliationOutcome.OUTCOME_UNKNOWN

    for found in by_object.values():
        if len(found) > 1:
            return ReconciliationOutcome.OUTCOME_UNKNOWN

    present = {object_id for object_id, found in by_object.items() if found}
    if not present:
        return ReconciliationOutcome.OUTCOME_UNKNOWN if deadline_passed else None
    if len(present) != len(objects):
        if deadline_passed:
            return ReconciliationOutcome.COMMITTED_WITH_DEVIATION
        return None

    for object_id, found in by_object.items():
        candidate = next(iter(found.values()))
        before = _versions(candidate.get("versionsBefore"))
        after = _versions(candidate.get("versionsAfter"))
        fields = _field_values(candidate.get("changedFields"))
        if before is None or after is None or fields is None:
            return ReconciliationOutcome.OUTCOME_UNKNOWN
        if object_id not in before or object_id not in after:
            return ReconciliationOutcome.OUTCOME_UNKNOWN
        if before[object_id] != objects[object_id]:
            return ReconciliationOutcome.CONFLICT
        expected_fields = {
            (expected_object, field): value
            for (expected_object, field), value in expected.items()
            if expected_object == object_id
        }
        observed_fields = {key: value for key, value in fields.items() if key[0] == object_id}
        if observed_fields != expected_fields:
            return ReconciliationOutcome.COMMITTED_WITH_DEVIATION
    return ReconciliationOutcome.COMMITTED_AS_APPROVED
