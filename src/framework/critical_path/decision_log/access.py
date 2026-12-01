"""Caller-aware evidence access and proposal representations, sections 4.13 and 10.1."""

from copy import deepcopy
from typing import Any

from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import AccessScope, can_see


def evidence_visible(scope: AccessScope, item: Any | None) -> bool:
    """Check evidence existence, retention and current access attributes, sections 4.13 and 6.5."""
    if item is None:
        return False
    try:
        attributes = item.access_attributes
        if not isinstance(attributes, dict):
            return False
        restrictions = attributes.get("restrictions", [])
        unit = attributes.get("unit")
        if (
            not isinstance(restrictions, list)
            or not all(isinstance(value, str) and value for value in restrictions)
            or (unit is not None and (not isinstance(unit, str) or not unit))
        ):
            return False
        label = Label(
            DataClass[item.data_class],
            frozenset(restrictions),
        )
        return can_see(scope, label) and (unit is None or unit in scope.organisational_units)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def proposal_for_caller(
    proposal: dict[str, Any],
    scope: AccessScope,
    evidence_lookup: Any,
) -> dict[str, Any]:
    """Withhold labelled or source-restricted proposal elements under sections 4.13 and 4.14."""
    result = deepcopy(proposal)
    label_visible, withheld_refs, withheld_citations = proposal_visibility(
        proposal, scope, evidence_lookup
    )
    citations = proposal.get("citations", [])
    if not label_visible:
        result["options"] = [
            {"optionId": option["optionId"], "withheld": True}
            for option in proposal.get("options", [])
        ]
        result["citations"] = [{"withheld": True} for _ in citations]
        return result

    represented_citations = []
    for index, citation in enumerate(citations):
        if index in withheld_citations:
            represented_citations.append({"withheld": True})
        else:
            represented_citations.append(deepcopy(citation))
    result["citations"] = represented_citations

    for option in result.get("options", []):
        if not isinstance(option, dict):
            continue
        rationale = option.get("rationale")
        if isinstance(rationale, dict) and any(
            reference in withheld_refs
            for reference in rationale.get("citations", [])
            if isinstance(reference, str)
        ):
            option["rationale"] = {"withheld": True}
        values = option.get("values")
        if isinstance(values, list):
            option["values"] = [
                {"withheld": True}
                if isinstance(value, dict)
                and f"{value.get('source')}@{value.get('sourceVersion')}" in withheld_refs
                else value
                for value in values
            ]
    return result


def proposal_visibility(
    proposal: dict[str, Any],
    scope: AccessScope,
    evidence_lookup: Any,
) -> tuple[bool, set[str], set[int]]:
    """Return proposal-label visibility and withheld citation references, sections 4.13 and 4.14."""
    label_visible = _proposal_label_visible(proposal, scope)
    citations = proposal.get("citations", [])
    if not isinstance(citations, list):
        citations = []
    withheld_refs: set[str] = set()
    withheld_citations: set[int] = set()
    if not label_visible:
        return False, withheld_refs, set(range(len(citations)))

    for index, citation in enumerate(citations):
        if not isinstance(citation, dict) or not evidence_visible(
            scope, evidence_lookup(citation.get("hash"))
        ):
            withheld_citations.add(index)
            if not isinstance(citation, dict):
                continue
            source = citation.get("source")
            version = citation.get("version")
            if isinstance(source, str):
                withheld_refs.add(source)
                if isinstance(version, str):
                    withheld_refs.add(f"{source}@{version}")
    return True, withheld_refs, withheld_citations


def _proposal_label_visible(proposal: dict[str, Any], scope: AccessScope) -> bool:
    label_data = proposal.get("label")
    try:
        if not isinstance(label_data, dict):
            raise TypeError
        label = Label(
            DataClass[label_data["dataClass"]],
            frozenset(label_data["restrictions"]),
        )
        label_visible = can_see(scope, label)
    except (KeyError, TypeError, ValueError):
        label_visible = False
    return label_visible


def handoff_for_caller(
    handoff: dict[str, Any],
    proposal: dict[str, Any],
    scope: AccessScope,
    evidence_lookup: Any,
) -> dict[str, Any]:
    """Withhold hand-off values using proposal access, sections 4.13 and 10.1."""
    result = deepcopy(handoff)
    label_visible, withheld_refs, _ = proposal_visibility(proposal, scope, evidence_lookup)
    result["change"] = [
        {"object": item["object"], "field": item["field"], "withheld": True}
        if not label_visible or item.get("source") in withheld_refs
        else item
        for item in result.get("change", [])
    ]
    return result


def reconciliation_candidates_for_caller(
    candidates: list[dict[str, Any]],
    handoff: dict[str, Any],
    proposal: dict[str, Any],
    scope: AccessScope,
    evidence_lookup: Any,
) -> list[dict[str, Any]]:
    """Withhold committed values using hand-off visibility, section 10.1."""
    result = deepcopy(candidates)
    visible_handoff = handoff_for_caller(handoff, proposal, scope, evidence_lookup)
    hidden_fields = {
        (item.get("object"), item.get("field"))
        for item in visible_handoff.get("change", [])
        if isinstance(item, dict) and item.get("withheld") is True
    }
    label_visible = _proposal_label_visible(proposal, scope)
    for candidate in result:
        changed_fields = candidate.get("changedFields")
        if not isinstance(changed_fields, list):
            continue
        candidate["changedFields"] = [
            {"object": item["object"], "field": item["field"], "withheld": True}
            if isinstance(item, dict)
            and (not label_visible or (item.get("object"), item.get("field")) in hidden_fields)
            else item
            for item in changed_fields
        ]
    return result
