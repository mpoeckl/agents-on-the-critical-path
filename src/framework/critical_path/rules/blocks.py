"""Generic deterministic rule building blocks from section 4.7."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import OutcomeCode
from critical_path.rules.model import (
    CONTRADICTORY,
    MISSING,
    Fact,
    RuleOutcome,
    RuleResult,
    select,
)


@dataclass(frozen=True)
class Freshness:
    """Source age limits and evaluation time for every block under section 4.7."""

    now: datetime
    max_age_by_source: Mapping[str, timedelta]

    def __post_init__(self) -> None:
        """Reject invalid freshness configuration under section 4.7."""
        if (
            self.now.tzinfo is None
            or self.now.utcoffset() is None
            or any(age < timedelta(0) for age in self.max_age_by_source.values())
        ):
            raise ContentFreeError(OutcomeCode.INVALID_ARGUMENTS)


def _result(
    rule: str, outcome: RuleOutcome, reason: str | None, facts: Sequence[Fact], mandatory: bool
) -> RuleResult:
    return RuleResult(rule, outcome, reason, mandatory, tuple(facts))


def _inputs(
    facts: Sequence[Fact],
    names: Sequence[str],
    accepted_sources: Mapping[str, Sequence[str]],
    option_id: str | None,
    freshness: Freshness,
    rule: str,
    mandatory: bool,
    input_options: Mapping[str, str | None] | None = None,
) -> tuple[list[Fact], RuleResult | None]:
    selected: list[Fact] = []
    missing = False
    contradictory = False
    for name in names:
        scope = input_options.get(name, option_id) if input_options is not None else option_id
        sources = accepted_sources.get(name, ())
        fact = select(facts, name, accepted_sources=sources, option_id=scope)
        if fact == CONTRADICTORY:
            contradictory = True
            selected.extend(
                f for f in facts if f.name == name and f.option_id == scope and f.source in sources
            )
        elif fact == MISSING:
            missing = True
        elif isinstance(fact, Fact):
            selected.append(fact)
    if contradictory:
        return selected, _result(
            rule, RuleOutcome.NOT_ASSESSED, "input-contradictory", selected, mandatory
        )
    if missing or any(fact.value is None for fact in selected):
        return selected, _result(
            rule, RuleOutcome.NOT_ASSESSED, "input-missing", selected, mandatory
        )
    observations = [
        fact
        for fact in facts
        if fact.name in names
        and fact.option_id
        == (input_options.get(fact.name, option_id) if input_options is not None else option_id)
        and fact.source in accepted_sources.get(fact.name, ())
    ]
    for fact in observations:
        age_limit = freshness.max_age_by_source.get(fact.source)
        if age_limit is None:
            continue
        if fact.observed_at is None or fact.observed_at > freshness.now:
            return selected, _result(
                rule, RuleOutcome.NOT_ASSESSED, "input-missing", observations, mandatory
            )
        if freshness.now - fact.observed_at > age_limit:
            return selected, _result(
                rule, RuleOutcome.NOT_ASSESSED, "input-stale", observations, mandatory
            )
    return selected, None


def _date(value: object) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _invalid() -> None:
    raise ContentFreeError(OutcomeCode.INVALID_ARGUMENTS)


def threshold(
    facts: Sequence[Fact],
    rule: str,
    *,
    name: str,
    accepted_sources: Mapping[str, Sequence[str]],
    unit: str,
    freshness: Freshness,
    lower: float | None = None,
    upper: float | None = None,
    warning_band: float = 0,
    option_id: str | None = None,
    mandatory: bool = True,
) -> RuleResult:
    """Check inclusive limits and their inner warning bands under section 4.7."""
    if (
        not unit
        or (lower is None and upper is None)
        or any(not math.isfinite(x) for x in (lower, upper, warning_band) if x is not None)
        or warning_band < 0
        or (lower is not None and upper is not None and lower > upper)
    ):
        _invalid()
    used, unknown = _inputs(facts, [name], accepted_sources, option_id, freshness, rule, mandatory)
    if unknown:
        return unknown
    value = used[0].value
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
    if lower is not None and value < lower:
        return _result(rule, RuleOutcome.FAIL, "below-limit", used, mandatory)
    if upper is not None and value > upper:
        return _result(rule, RuleOutcome.FAIL, "over-limit", used, mandatory)
    if warning_band > 0 and (
        (lower is not None and value <= lower + warning_band)
        or (upper is not None and value >= upper - warning_band)
    ):
        return _result(rule, RuleOutcome.WARNING, "near-limit", used, mandatory)
    return _result(rule, RuleOutcome.PASS, None, used, mandatory)


def date_window(
    facts: Sequence[Fact],
    rule: str,
    *,
    name: str,
    accepted_sources: Mapping[str, Sequence[str]],
    start: date,
    end: date,
    freshness: Freshness,
    tolerance: timedelta = timedelta(0),
    option_id: str | None = None,
    mandatory: bool = True,
) -> RuleResult:
    """Check inclusive window and outside tolerance under section 4.7."""
    if start > end or tolerance < timedelta(0):
        _invalid()
    used, unknown = _inputs(facts, [name], accepted_sources, option_id, freshness, rule, mandatory)
    if unknown:
        return unknown
    value = _date(used[0].value)
    if value is None:
        return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
    if start <= value <= end:
        return _result(rule, RuleOutcome.PASS, None, used, mandatory)
    distance = start - value if value < start else value - end
    if distance <= tolerance:
        return _result(rule, RuleOutcome.WARNING, "window-tolerance", used, mandatory)
    return _result(rule, RuleOutcome.FAIL, "outside-window", used, mandatory)


def date_order(
    facts: Sequence[Fact],
    rule: str,
    *,
    earlier: str,
    later: str,
    accepted_sources: Mapping[str, Sequence[str]],
    minimum_gap: int,
    freshness: Freshness,
    non_working_dates: set[date] | frozenset[date] | None = None,
    option_id: str | None = None,
    input_options: Mapping[str, str | None] | None = None,
    mandatory: bool = True,
) -> RuleResult:
    """Check order and gap under section 4.7, counting days after the earlier date."""
    if minimum_gap < 0:
        _invalid()
    used, unknown = _inputs(
        facts,
        [earlier, later],
        accepted_sources,
        option_id,
        freshness,
        rule,
        mandatory,
        input_options,
    )
    if unknown:
        return unknown
    first, second = (_date(fact.value) for fact in used)
    if first is None or second is None:
        return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
    if first >= second:
        return _result(rule, RuleOutcome.FAIL, "order-violated", used, mandatory)
    gap = (second - first).days
    if non_working_dates is not None:
        gap -= sum(first < day <= second for day in non_working_dates)
    if gap < minimum_gap:
        return _result(rule, RuleOutcome.FAIL, "gap-too-small", used, mandatory)
    return _result(rule, RuleOutcome.PASS, None, used, mandatory)


def required_evidence(
    facts: Sequence[Fact],
    rule: str,
    *,
    evidence: str,
    relevant_date: str,
    accepted_sources: Mapping[str, Sequence[str]],
    required_kinds: Sequence[str],
    freshness: Freshness,
    option_id: str | None = None,
    input_options: Mapping[str, str | None] | None = None,
    mandatory: bool = True,
) -> RuleResult:
    """Check each kind on an inclusive date interval under section 4.7.

    Evidence is a JSON list with kind, validFrom and validUntil fields.
    """
    used, unknown = _inputs(
        facts,
        [evidence, relevant_date],
        accepted_sources,
        option_id,
        freshness,
        rule,
        mandatory,
        input_options,
    )
    if unknown:
        return unknown
    items, when = used[0].value, _date(used[1].value)
    if not isinstance(items, list) or when is None:
        return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
    parsed: list[tuple[str, date, date]] = []
    for item in items:
        if not isinstance(item, dict):
            return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
        kind = item.get("kind")
        if not isinstance(kind, str):
            return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
        valid_from, valid_until = _date(item.get("validFrom")), _date(item.get("validUntil"))
        if valid_from is None or valid_until is None or valid_from > valid_until:
            return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
        parsed.append((kind, valid_from, valid_until))
    for kind in required_kinds:
        matches = [(start, end) for k, start, end in parsed if k == kind]
        if not matches:
            return _result(rule, RuleOutcome.FAIL, "evidence-missing", used, mandatory)
        if not any(start <= when <= end for start, end in matches):
            return _result(rule, RuleOutcome.FAIL, "evidence-invalid", used, mandatory)
    return _result(rule, RuleOutcome.PASS, None, used, mandatory)


def allowed_values(
    facts: Sequence[Fact],
    rule: str,
    *,
    name: str,
    accepted_sources: Mapping[str, Sequence[str]],
    list_reference: str,
    list_version: str,
    freshness: Freshness,
    allowed: Sequence[str] | None = None,
    denied: Sequence[str] | None = None,
    option_id: str | None = None,
    mandatory: bool = True,
) -> RuleResult:
    """Check an exact value against a versioned allow or deny list under section 4.7."""
    if not list_reference or not list_version or (allowed is None) == (denied is None):
        _invalid()
    used, unknown = _inputs(facts, [name], accepted_sources, option_id, freshness, rule, mandatory)
    if unknown:
        return unknown
    value = used[0].value
    if not isinstance(value, str):
        return _result(rule, RuleOutcome.NOT_ASSESSED, "input-missing", used, mandatory)
    if allowed is not None and value not in allowed:
        return _result(rule, RuleOutcome.FAIL, "value-not-allowed", used, mandatory)
    if denied is not None and value in denied:
        return _result(rule, RuleOutcome.FAIL, "value-denied", used, mandatory)
    return _result(rule, RuleOutcome.PASS, None, used, mandatory)


def input_freshness(
    facts: Sequence[Fact],
    rule: str,
    *,
    names: Sequence[str],
    accepted_sources: Mapping[str, Sequence[str]],
    freshness: Freshness,
    option_id: str | None = None,
    mandatory: bool = True,
    input_options: Mapping[str, str | None] | None = None,
) -> RuleResult:
    """Check every required input against its source age limit under section 4.7.

    Input options override the default option scope by fact name; None means the case.
    """
    if any(
        source not in freshness.max_age_by_source
        for name in names
        for source in accepted_sources.get(name, ())
    ):
        raise ContentFreeError("refused:invalid-arguments")
    used, unknown = _inputs(
        facts, names, accepted_sources, option_id, freshness, rule, mandatory, input_options
    )
    return unknown or _result(rule, RuleOutcome.PASS, None, used, mandatory)
