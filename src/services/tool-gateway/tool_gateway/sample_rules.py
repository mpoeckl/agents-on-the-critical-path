"""Released hello-world rules composed from section 4.7 building blocks."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from critical_path.rules.blocks import Freshness, input_freshness, threshold
from critical_path.rules.model import (
    CapabilityContract,
    Fact,
    JSONValue,
    OptionEvaluation,
    RuleOutcome,
    RuleResult,
)
from critical_path.rules.releases import RuleSetRelease
from pydantic import BaseModel, ConfigDict, Field


class _ThresholdParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    accepted_sources: dict[str, list[str]] = Field(alias="acceptedSources")
    upper: float
    warning_band: float = Field(ge=0, alias="warningBand")
    unit: str


class _FreshParameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[str]
    accepted_sources: dict[str, list[str]] = Field(alias="acceptedSources")


class _Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_age_seconds: dict[str, int] = Field(alias="maxAgeSeconds")
    within_limit: _ThresholdParameters = Field(alias="withinLimit")
    input_fresh: _FreshParameters = Field(alias="inputFresh")


class HelloLimits:
    """Evaluate the released hello-limits rules under section 4.7."""

    def __init__(self, release: RuleSetRelease) -> None:
        """Bind the rule set to one immutable release."""
        self.identifier = release.identifier
        self.version = release.version
        self.contract: CapabilityContract = release.contract
        self._mandatory = {rule.identifier: rule.mandatory for rule in release.rules}
        if set(self._mandatory) != {"within-limit", "input-fresh"}:
            raise ValueError("Invalid rule definitions")
        self._validate(release.parameters)

    @staticmethod
    def _validate(parameters: Mapping[str, JSONValue]) -> _Parameters:
        config = _Parameters.model_validate(parameters)
        if (
            not config.within_limit.name
            or not config.within_limit.unit
            or not config.within_limit.accepted_sources.get(config.within_limit.name)
            or not config.input_fresh.names
            or any(
                not config.input_fresh.accepted_sources.get(name)
                for name in config.input_fresh.names
            )
            or any(age < 0 for age in config.max_age_seconds.values())
            or any(
                source not in config.max_age_seconds
                for name in config.input_fresh.names
                for source in config.input_fresh.accepted_sources[name]
            )
            or not math.isfinite(config.within_limit.upper)
            or not math.isfinite(config.within_limit.warning_band)
        ):
            raise ValueError("Invalid rule parameters")
        try:
            for age in config.max_age_seconds.values():
                timedelta(seconds=age)
        except OverflowError:
            raise ValueError("Invalid rule parameters") from None
        return config

    def evaluate(
        self,
        option_ids: Sequence[str],
        facts: Sequence[Fact],
        parameters: Mapping[str, JSONValue],
        now: datetime,
    ) -> list[OptionEvaluation]:
        """Assess each option and every sample record under section 4.7."""
        config = self._validate(parameters)
        freshness = Freshness(
            now, {source: timedelta(seconds=age) for source, age in config.max_age_seconds.items()}
        )
        fresh = config.input_fresh
        # Each record is independent: distinct confirmation times are not contradictory.
        accepted_sources = {
            source for name in fresh.names for source in fresh.accepted_sources.get(name, [])
        }
        record_groups: dict[tuple[str, str | None], list[Fact]] = {}
        for fact in facts:
            if fact.option_id is None and fact.source in accepted_sources:
                record_groups.setdefault((fact.source, fact.source_id), []).append(fact)

        fresh_results: list[RuleResult] = []
        for record_facts in record_groups.values():
            confirmations = []
            for fact in record_facts:
                if fact.name not in fresh.names:
                    continue
                try:
                    if not isinstance(fact.value, str):
                        raise ValueError
                    observed = datetime.fromisoformat(fact.value.replace("Z", "+00:00"))
                    if observed.tzinfo is None or observed.utcoffset() is None:
                        raise ValueError
                    observed = observed.astimezone(UTC)
                except (ValueError, OverflowError):
                    observed = None
                confirmations.append(
                    Fact(
                        fact.name,
                        fact.value,
                        fact.source,
                        fact.source_id,
                        fact.source_version,
                        observed,
                    )
                )
            if confirmations:
                fresh_results.append(
                    input_freshness(
                        confirmations,
                        "input-fresh",
                        names=fresh.names,
                        accepted_sources=fresh.accepted_sources,
                        freshness=freshness,
                        mandatory=self._mandatory["input-fresh"],
                    )
                )
            else:
                fresh_results.append(
                    RuleResult(
                        "input-fresh",
                        RuleOutcome.NOT_ASSESSED,
                        "input-missing",
                        self._mandatory["input-fresh"],
                        tuple(record_facts),
                    )
                )
        if not fresh_results:
            fresh_results.append(
                RuleResult(
                    "input-fresh",
                    RuleOutcome.NOT_ASSESSED,
                    "input-missing",
                    self._mandatory["input-fresh"],
                )
            )
        failure = next(
            (item for item in fresh_results if item.reason == "input-missing"),
            next((item for item in fresh_results if item.result != RuleOutcome.PASS), None),
        )
        if failure is None:
            fresh_result = RuleResult(
                "input-fresh",
                RuleOutcome.PASS,
                mandatory=self._mandatory["input-fresh"],
                facts=tuple(fact for group in record_groups.values() for fact in group),
            )
        else:
            fresh_result = replace(
                failure,
                facts=tuple(fact for group in record_groups.values() for fact in group),
            )
        limit = config.within_limit
        return [
            OptionEvaluation(
                self.identifier,
                self.version,
                option_id,
                (
                    threshold(
                        facts,
                        "within-limit",
                        name=limit.name,
                        accepted_sources=limit.accepted_sources,
                        unit=limit.unit,
                        freshness=freshness,
                        upper=limit.upper,
                        warning_band=limit.warning_band,
                        option_id=option_id,
                        mandatory=self._mandatory["within-limit"],
                    ),
                    fresh_result,
                ),
            )
            for option_id in option_ids
        ]


REGISTRY = {"hello-limits": HelloLimits}
