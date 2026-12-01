"""Register a bounded tool with strict schemas under section 11.4."""

from typing import Any

from critical_path.connectors.interfaces import ReadConnector
from critical_path.security.scope import AccessScope
from tool_gateway.tools import Tool, ToolResult

_ARGUMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sourceIds": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "maxItems": 10,
            "uniqueItems": True,
        }
    },
    "required": ["sourceIds"],
    "additionalProperties": False,
}
_RESULT_SCHEMA: dict[str, Any] = {
    "type": "array",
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
            "fields": {"type": "object"},
        },
        "required": [
            "source",
            "sourceId",
            "sourceVersion",
            "retrievedAt",
            "dataClass",
            "restrictions",
            "fields",
        ],
        "additionalProperties": False,
    },
}


def _read_example(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> ToolResult:
    """Replace with a scoped connector-host read under sections 4.6 and 11.4."""
    raise NotImplementedError


EXAMPLE_TOOL = Tool(
    name="example_read",
    description="Read example records; returned facts do not establish feasibility.",
    category="read",
    argument_schema=_ARGUMENT_SCHEMA,
    result_schema=_RESULT_SCHEMA,
    timeout_seconds=5,
    max_result_bytes=1048576,
    implementation=_read_example,
)

REGISTRY = {EXAMPLE_TOOL.name: EXAMPLE_TOOL}
