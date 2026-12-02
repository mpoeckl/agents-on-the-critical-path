"""Strict tool contracts for the gateway under sections 4.6 and 11.4."""

import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from critical_path.connectors.interfaces import ReadConnector
from critical_path.core.errors import ContentFreeError
from critical_path.security.scope import AccessScope
from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]


@dataclass(frozen=True)
class ToolResult:
    """Keep consumed source provenance separate from returned records under section 4.13."""

    records: list[dict[str, Any]]
    sources: list[dict[str, Any]]


ToolImplementation = Callable[[dict[str, object], AccessScope, ReadConnector], ToolResult]
_SOURCE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 1,
    "items": {
        "type": "object",
        "properties": {
            "source": {"type": "string", "minLength": 1},
            "sourceId": {"type": "string", "minLength": 1},
            "sourceVersion": {"type": "string", "minLength": 1},
            "retrievedAt": {"type": "string", "format": "date-time"},
            "dataClass": {"enum": ["DC1", "DC2", "DC3", "DC4"]},
            "restrictions": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "uniqueItems": True,
            },
        },
        "required": [
            "source",
            "sourceId",
            "sourceVersion",
            "retrievedAt",
            "dataClass",
            "restrictions",
        ],
        "additionalProperties": False,
    },
}
_ERRORS = {
    "source-unavailable",
    "source-refused",
    "not-found",
    "budget-exhausted",
    "invalid-arguments",
}


@dataclass(frozen=True)
class Tool:
    """Define a bounded, typed tool and validate its data under sections 4.6 and 11.4."""

    name: str
    description: str
    category: str
    argument_schema: dict[str, Any]
    result_schema: dict[str, Any]
    timeout_seconds: float
    max_result_bytes: int
    implementation: ToolImplementation
    argument_model_role: str | None = None

    def __post_init__(self) -> None:
        """Reject invalid tool declarations under sections 4.6 and 11.4."""
        if (
            not self.name
            or not self.description
            or self.category
            not in {"read", "retrieval", "calculation", "rule pre-check", "drafting"}
            or self.argument_schema.get("type") != "object"
            or self.argument_schema.get("additionalProperties") is not False
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
            or type(self.max_result_bytes) is not int
            or self.max_result_bytes <= 0
            or (
                self.argument_model_role is not None
                and (not isinstance(self.argument_model_role, str) or not self.argument_model_role)
            )
        ):
            raise ValueError("Invalid tool declaration")
        Draft202012Validator.check_schema(self.argument_schema)
        Draft202012Validator.check_schema(self.result_schema)

    def execute(
        self, arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
    ) -> ToolResult:
        """Validate arguments and bounded results, exposing only outcome codes under section 4.6."""
        if not Draft202012Validator(self.argument_schema).is_valid(arguments):
            raise ContentFreeError("invalid-arguments")
        try:
            result = self.implementation(arguments, scope, connector)
            if not isinstance(result, ToolResult) or not Draft202012Validator(
                self.result_schema, format_checker=FormatChecker()
            ).is_valid(result.records):
                raise ValueError
            if not Draft202012Validator(_SOURCE_SCHEMA, format_checker=FormatChecker()).is_valid(
                result.sources
            ):
                raise ValueError
            encoded = json.dumps(
                {"records": result.records, "sources": result.sources},
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
            if len(encoded) > self.max_result_bytes:
                raise ValueError
            return result
        except ContentFreeError as exc:
            code = exc.code if exc.code in _ERRORS else "source-unavailable"
            raise ContentFreeError(code) from None
        except Exception:
            raise ContentFreeError("source-unavailable") from None
