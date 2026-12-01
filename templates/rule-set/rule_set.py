"""Compose a released rule set from generic blocks under section 11.5."""

import math
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from critical_path.rules.blocks import Freshness, input_freshness, threshold
from critical_path.rules.model import (
    CapabilityContract,
    Fact,
    JSONValue,
    OptionEvaluation,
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


class TemplateRuleSet:
    """Evaluate an upper limit and input freshness under sections 4.7 and 11.5."""

    def __init__(self, release: RuleSetRelease) -> None:
        """Bind the implementation to one released contract and version."""
        self.identifier = release.identifier
        self.version = release.version
        self.contract: CapabilityContract = release.contract
        self._mandatory = {rule.identifier: rule.mandatory for rule in release.rules}
        if set(self._mandatory) != {"within-limit", "input-fresh"}:
            raise ValueError("Invalid rule definitions")
        self._validate(release.parameters)

    @staticmethod
    def _validate(parameters: Mapping[str, JSONValue]) -> _Parameters:
        """Validate configured limits and source-age bounds under section 4.7."""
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

    @staticmethod
    def _observation_time(value: object) -> datetime | None:
        """Read a timezone-aware observation time from an input value, section 4.7."""
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (ValueError, OverflowError):
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(UTC)

    def evaluate(
        self,
        option_ids: Sequence[str],
        facts: Sequence[Fact],
        parameters: Mapping[str, JSONValue],
        now: datetime,
    ) -> list[OptionEvaluation]:
        """Return deterministic results for each option under section 4.7."""
        config = self._validate(parameters)
        freshness = Freshness(
            now, {source: timedelta(seconds=age) for source, age in config.max_age_seconds.items()}
        )
        fresh = config.input_fresh
        fresh_facts = [
            Fact(
                fact.name,
                fact.value,
                fact.source,
                fact.source_id,
                fact.source_version,
                fact.observed_at or self._observation_time(fact.value),
                fact.option_id,
            )
            for fact in facts
            if fact.option_id is None
            and fact.name in fresh.names
            and fact.source in fresh.accepted_sources.get(fact.name, [])
        ]
        fresh_result = input_freshness(
            fresh_facts,
            "input-fresh",
            names=fresh.names,
            accepted_sources=fresh.accepted_sources,
            freshness=freshness,
            mandatory=self._mandatory["input-fresh"],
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
                    RuleResult(
                        fresh_result.rule,
                        fresh_result.result,
                        fresh_result.reason,
                        fresh_result.mandatory,
                        fresh_result.facts,
                    ),
                ),
            )
            for option_id in option_ids
        ]
