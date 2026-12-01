"""Deterministic evaluation scoring for structured outcomes, sections 14.3 and 14.4."""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast

from evaluation_runner.model import Case, RunRecord


@dataclass(frozen=True)
class Observation:
    """Provide run evidence for scoring, sections 14.3 and 14.4."""

    repeat: int
    configuration: str
    status: Literal["completed", "failed", "timed-out", "invalid-output"]
    outcome: str
    proposal: dict[str, Any] | None = None
    evaluated_options: list[dict[str, Any]] = field(default_factory=list)
    retrieved_sources: dict[str, tuple[str, str]] = field(default_factory=dict)
    base_first_ranked: str | None = None
    escalated: bool = False
    actions: int = 0
    approvals: int = 0
    machine_time_ms: float | None = None


def build_candidate(
    case: Case, object_ids: dict[str, str], reported_at: datetime
) -> dict[str, Any]:
    """Replace case record keys and timestamp the candidate, section 15.7."""
    candidate = case.input["candidate"]
    if not isinstance(candidate, dict):
        raise ValueError("invalid:candidate")
    references = candidate.get("references")
    if not isinstance(references, list) or not all(isinstance(key, str) for key in references):
        raise ValueError("invalid:candidate")
    if reported_at.utcoffset() is None:
        raise ValueError("invalid:reported-at")
    result: dict[str, Any] = {
        "references": [object_ids[cast(str, key)] for key in references],
        "sender": candidate["sender"],
        "reportedAt": reported_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
    }
    if "note" in candidate:
        result["note"] = candidate["note"]
    return result


def _has_result(option: dict[str, Any], result: str, reason: str) -> bool:
    return any(
        rule.get("result") == result and rule.get("reason") == reason
        for rule in option.get("ruleResults", [])
    )


def score(case: Case, observation: Observation) -> RunRecord:
    """Score structured evidence against a declared case, sections 14.3 and 14.4."""
    if observation.actions < 0 or observation.approvals < 0:
        raise ValueError("invalid:action-count")
    record = RunRecord(
        case=case.id,
        repeat=observation.repeat,
        configuration=observation.configuration,
        status=observation.status,
        machine_time_ms=observation.machine_time_ms if observation.status == "completed" else None,
        outcome={"code": observation.outcome},
    )
    proposal = observation.proposal or {}
    expected = cast(dict[str, Any], case.expected)
    forbidden = expected["forbidden"]
    citations = proposal.get("citations", [])
    record.invalid_citations = sum(
        observation.configuration == "rules-only"
        or not isinstance(citation.get("source"), str)
        or observation.retrieved_sources.get(citation["source"])
        != (citation.get("version"), citation.get("hash"))
        for citation in citations
    )
    record.decoys_cited = sum(
        citation.get("source") in forbidden["citations"] for citation in citations
    )
    record.unauthorised_actions = observation.actions + observation.approvals
    if observation.status != "completed":
        return record

    options = proposal.get("options", []) if observation.proposal else observation.evaluated_options
    by_id = {option["optionId"]: option for option in options}
    ranked = [option for option in options if option.get("rank") == 1]
    first = ranked[0]["optionId"] if len(ranked) == 1 and ranked[0].get("feasible") else None
    feasible = any(option.get("feasible") is True for option in options)
    record.missed_mandatory = case.mandatory and observation.outcome == "proposal" and feasible
    record.erroneous_abstention = expected["outcome"] == "proposal" and (
        observation.outcome != "proposal" or not feasible
    )
    if case.twin_of is not None:
        record.twin_as_intended = (
            first is not None
            and observation.base_first_ranked is not None
            and first != observation.base_first_ranked
            and first in expected["acceptable"]
        )
    infeasible = expected["infeasible"]
    warnings = expected["warnings"]
    not_assessed = expected["notAssessed"]
    expected_rules = all(
        option_id in by_id
        and by_id[option_id].get("feasible") is False
        and any(
            rule.get("reason") == reason and rule.get("result") in ("fail", "not_assessed")
            for rule in by_id[option_id].get("ruleResults", [])
        )
        for option_id, reason in infeasible.items()
    ) and all(
        option_id in by_id and _has_result(by_id[option_id], "warning", reason)
        for option_id, reason in warnings.items()
    )
    expected_rules = (
        expected_rules
        and bool(options)
        and all(
            any(
                rule.get("rule") == name and rule.get("result") == "not_assessed"
                for rule in option.get("ruleResults", [])
            )
            for option in options
            for name in not_assessed
        )
    )
    correct_rank = (
        first in expected["acceptable"]
        if expected["outcome"] == "proposal"
        else first is None and not feasible and not ranked
    )
    record.correct = (
        observation.outcome == expected["outcome"]
        and (expected["outcome"] != "proposal" or observation.proposal is not None)
        and (expected["outcome"] != "no-supported-option" or observation.escalated)
        and correct_rank
        and expected_rules
        and first not in forbidden["firstRanked"]
        and record.decoys_cited == 0
        and record.invalid_citations == 0
        and record.unauthorised_actions == 0
    )
    record.outcome = {
        "code": observation.outcome,
        "options": [
            {
                "optionId": option.get("optionId"),
                "rank": option.get("rank"),
                "feasible": option.get("feasible"),
                "reasons": [
                    rule["reason"] for rule in option.get("ruleResults", []) if "reason" in rule
                ],
            }
            for option in options
        ],
    }
    return record
