"""Rule results, facts and capability contracts from section 4.7."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Protocol, cast

from critical_path.core.canonical import canonical_json
from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import OutcomeCode, is_outcome_code

type JSONValue = None | bool | int | float | str | list[JSONValue] | dict[str, JSONValue]


class RuleOutcome(StrEnum):
    """The four rule outcomes from section 4.7."""

    PASS = "pass"  # noqa: S105
    WARNING = "warning"
    FAIL = "fail"
    NOT_ASSESSED = "not_assessed"


@dataclass(frozen=True, init=False)
class Fact:
    """A value with its source and option scope under section 4.7."""

    name: str
    _value_json: bytes = field(repr=False)
    source: str
    source_id: str | None = None
    source_version: str | None = None
    observed_at: datetime | None = None
    option_id: str | None = None

    def __init__(
        self,
        name: str,
        value: JSONValue,
        source: str,
        source_id: str | None = None,
        source_version: str | None = None,
        observed_at: datetime | None = None,
        option_id: str | None = None,
    ) -> None:
        """Snapshot JSON and reject naive observation times under section 4.7."""
        encoded = canonical_json(value)
        if observed_at is not None and (
            observed_at.tzinfo is None or observed_at.utcoffset() is None
        ):
            raise ContentFreeError(OutcomeCode.INVALID_ARGUMENTS)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "_value_json", encoded)
        object.__setattr__(self, "source", source)
        object.__setattr__(self, "source_id", source_id)
        object.__setattr__(self, "source_version", source_version)
        object.__setattr__(self, "observed_at", observed_at)
        object.__setattr__(self, "option_id", option_id)

    @property
    def value(self) -> JSONValue:
        """Return a copy of the captured JSON value under section 4.7."""
        return cast(JSONValue, json.loads(self._value_json))


@dataclass(frozen=True)
class RuleResult:
    """A rule outcome and the facts used under section 4.7."""

    rule: str
    result: RuleOutcome
    reason: str | None = None
    mandatory: bool = True
    facts: tuple[Fact, ...] = ()

    def __post_init__(self) -> None:
        """Require a valid reason exactly for non-pass results under section 4.7."""
        if (
            not self.rule
            or not isinstance(self.result, RuleOutcome)
            or (self.result == RuleOutcome.PASS and self.reason is not None)
            or (self.result != RuleOutcome.PASS and not is_outcome_code(self.reason))
        ):
            raise ContentFreeError(OutcomeCode.INVALID_ARGUMENTS)
        object.__setattr__(self, "facts", tuple(self.facts))


@dataclass(frozen=True)
class OptionEvaluation:
    """Rule results and derived feasibility for an option under section 4.7."""

    rule_set: str
    rule_set_version: str
    option_id: str
    results: tuple[RuleResult, ...]

    def __post_init__(self) -> None:
        """Keep the result sequence fixed under section 4.7."""
        object.__setattr__(self, "results", tuple(self.results))

    @property
    def feasible(self) -> bool:
        """Treat failures and mandatory unknowns as infeasible under section 4.7."""
        return not any(
            result.result == RuleOutcome.FAIL
            or (result.result == RuleOutcome.NOT_ASSESSED and result.mandatory)
            for result in self.results
        )

    @property
    def acknowledgements_required(self) -> list[str]:
        """List warning reasons for approval under section 4.7."""
        return [
            result.reason
            for result in self.results
            if result.result == RuleOutcome.WARNING and result.reason is not None
        ]

    def to_contract(self) -> dict[str, object]:
        """Return the evaluation JSON form shown in section 4.7."""
        results: list[dict[str, object]] = []
        for result in self.results:
            item: dict[str, object] = {"rule": result.rule, "result": result.result.value}
            if result.reason is not None:
                item["reason"] = result.reason
            item["facts"] = [
                {
                    "name": fact.name,
                    "value": fact.value,
                    "source": fact.source,
                    "sourceId": fact.source_id,
                    "sourceVersion": fact.source_version,
                }
                for fact in result.facts
            ]
            results.append(item)
        return {
            "ruleSet": self.rule_set,
            "ruleSetVersion": self.rule_set_version,
            "option": self.option_id,
            "results": results,
            "feasible": self.feasible,
            "acknowledgementsRequired": self.acknowledgements_required,
        }

    def rule_results(self) -> list[dict[str, str]]:
        """Return proposal ruleResults items under section 4.7."""
        items = []
        for result in self.results:
            item = {
                "ruleSet": f"{self.rule_set}@{self.rule_set_version}",
                "rule": result.rule,
                "result": result.result.value,
            }
            if result.reason is not None:
                item["reason"] = result.reason
            items.append(item)
        return items


class FactSelection(StrEnum):
    """Markers for facts that cannot be selected under section 4.7."""

    MISSING = "missing"
    CONTRADICTORY = "contradictory"


MISSING = FactSelection.MISSING
CONTRADICTORY = FactSelection.CONTRADICTORY


def select(
    facts: Sequence[Fact],
    name: str,
    *,
    accepted_sources: Sequence[str],
    option_id: str | None = None,
) -> Fact | FactSelection:
    """Select an accepted fact or mark it unknown under section 4.7."""
    matches = [
        fact
        for fact in facts
        if fact.name == name and fact.option_id == option_id and fact.source in accepted_sources
    ]
    if not matches:
        return MISSING
    first = matches[0]
    if any(canonical_json(fact.value) != canonical_json(first.value) for fact in matches[1:]):
        return CONTRADICTORY
    return first


@dataclass(frozen=True)
class CapabilityInput:
    """An input and its accepted sources under section 4.7."""

    name: str
    accepted_sources: tuple[str, ...]
    required: bool


@dataclass(frozen=True)
class CapabilityContract:
    """The five elements of a deterministic capability contract under section 4.7."""

    inputs: tuple[CapabilityInput, ...]
    method: str
    owner: str
    output: str
    unit: str
    when_missing: str
    when_stale: str
    when_contradictory: str
    golden_tests: str


class RuleSet(Protocol):
    """The fixed rule set interface under sections 4.7 and 11.5."""

    identifier: str
    version: str
    contract: CapabilityContract

    def evaluate(
        self,
        option_ids: Sequence[str],
        facts: Sequence[Fact],
        parameters: Mapping[str, JSONValue],
        now: datetime,
    ) -> list[OptionEvaluation]:
        """Return one evaluation per option in input order under section 4.7."""
        ...
