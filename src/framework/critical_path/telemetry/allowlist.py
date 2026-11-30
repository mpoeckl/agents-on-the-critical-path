"""Field and value validation for telemetry under section 6.7."""

import math
import re
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]


class Allowlist:
    """Validate the configured signal codes and attribute formats (section 6.7)."""

    def __init__(self, path: str | Path) -> None:
        with Path(path).open(encoding="utf-8") as file:
            data = yaml.safe_load(file)
        if not isinstance(data, dict) or set(data) != {
            "span_names",
            "log_bodies",
            "event_names",
            "metric_names",
            "attributes",
        }:
            raise ValueError("Invalid telemetry allowlist")
        for key in ("span_names", "log_bodies", "event_names", "metric_names"):
            values = data[key]
            if (
                not isinstance(values, list)
                or not values
                or any(not isinstance(value, str) or not value for value in values)
            ):
                raise ValueError("Invalid telemetry codes")
        self.span_names = frozenset(data["span_names"])
        self.log_bodies = frozenset(data["log_bodies"])
        self.event_names = frozenset(data["event_names"])
        self.metric_names = frozenset(data["metric_names"])
        if (
            "cp.telemetry.unlisted" not in self.span_names
            or ("cp.telemetry.unlisted" not in self.log_bodies)
            or "cp.telemetry.dropped" not in self.metric_names
        ):
            raise ValueError("Missing telemetry fallback codes")
        attributes = data["attributes"]
        if not isinstance(attributes, dict) or not attributes:
            raise ValueError("Invalid telemetry attributes")
        self.attributes: dict[str, dict[str, Any]] = {}
        for name, rule in attributes.items():
            if not isinstance(name, str) or not isinstance(rule, dict):
                raise ValueError("Invalid telemetry attribute")
            kind = rule.get("type")
            if kind not in {"string", "integer", "number"}:
                raise ValueError("Invalid telemetry attribute type")
            if kind == "string":
                if set(rule) not in ({"type", "pattern"}, {"type", "values"}):
                    raise ValueError("Invalid string format")
                if "pattern" in rule:
                    pattern = rule["pattern"]
                    if (
                        not isinstance(pattern, str)
                        or not pattern.startswith("^")
                        or not pattern.endswith("$")
                    ):
                        raise ValueError("Invalid string pattern")
                    try:
                        re.compile(pattern)
                    except re.error:
                        raise ValueError("Invalid string pattern") from None
                elif not isinstance(rule["values"], list) or any(
                    not isinstance(value, str) for value in rule["values"]
                ):
                    raise ValueError("Invalid string values")
            elif set(rule) - {"type", "minimum", "maximum"} or any(
                type(rule[k]) not in (int, float) or not math.isfinite(rule[k])
                for k in ("minimum", "maximum")
                if k in rule
            ):
                raise ValueError("Invalid numeric format")
            if "minimum" in rule and "maximum" in rule and rule["minimum"] > rule["maximum"]:
                raise ValueError("Invalid numeric range")
            self.attributes[name] = rule

    def allows(self, name: str, value: object) -> bool:
        """Check an attribute's type and format under section 6.7."""
        rule = self.attributes.get(name)
        if rule is None:
            return False
        kind = rule["type"]
        if kind == "string":
            if not isinstance(value, str):
                return False
            if "pattern" in rule:
                return re.fullmatch(rule["pattern"], value) is not None
            return value in rule["values"]
        if type(value) not in ((int,) if kind == "integer" else (int, float)):
            return False
        try:
            return (
                math.isfinite(value)  # type: ignore[arg-type]
                and value >= rule.get("minimum", 0)
                and value <= rule.get("maximum", float("inf"))
            )
        except OverflowError:
            return False
