"""Sample read tools backed by the connector host under sections 4.6 and 15.5."""

from datetime import UTC
from typing import Any, cast

from critical_path.connectors.interfaces import ReadConnector
from critical_path.connectors.types import Query, SourceRecord
from critical_path.core.errors import ContentFreeError
from critical_path.security.scope import AccessScope, can_see

from tool_gateway.tools import Tool, ToolResult

_ARGUMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "objectIds": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "maxItems": 10,
            "uniqueItems": True,
        }
    },
    "required": ["objectIds"],
    "additionalProperties": False,
}
_EFFORT_ARGUMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "objectIds": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "maxItems": 10,
            "uniqueItems": True,
        },
        "optionIds": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "maxItems": 10,
            "uniqueItems": True,
        },
    },
    "required": ["objectIds", "optionIds"],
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


def _read(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> list[SourceRecord]:
    object_ids = cast(list[str], arguments["objectIds"])
    records = connector.read(Query(object_ids=tuple(object_ids)), scope)
    requested = set(object_ids)
    if not records:
        raise ContentFreeError("not-found")
    if any(
        record.source_id not in requested
        or record.organisational_unit not in scope.organisational_units
        or not can_see(scope, record.label)
        for record in records
    ):
        raise ContentFreeError("source-refused")
    return sorted(records, key=lambda record: record.source_id)


def _source(record: SourceRecord) -> dict[str, Any]:
    return {
        "source": record.source_system,
        "sourceId": record.source_id,
        "sourceVersion": record.source_version,
        "retrievedAt": record.retrieved_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "dataClass": record.label.data_class.name,
        "restrictions": sorted(record.label.restrictions),
    }


def _record(record: SourceRecord, fields: dict[str, Any]) -> dict[str, Any]:
    return {**_source(record), "fields": fields}


def _reference(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> ToolResult:
    records = _read(arguments, scope, connector)
    return ToolResult(
        records=[_record(record, record.fields) for record in records],
        sources=[_source(record) for record in records],
    )


def _options(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> ToolResult:
    result: list[dict[str, Any]] = []
    sources = _read(arguments, scope, connector)
    for record in sources:
        options = record.fields.get("options")
        if not isinstance(options, list):
            raise ContentFreeError("source-unavailable")
        for option in options:
            if (
                not isinstance(option, dict)
                or not isinstance(option.get("optionId"), str)
                or not option["optionId"]
                or "effortHours" not in option
            ):
                raise ContentFreeError("source-unavailable")
            result.append(
                _record(
                    record,
                    {"optionId": option["optionId"], "effortHours": option["effortHours"]},
                )
            )
    return ToolResult(
        records=sorted(result, key=lambda item: (item["sourceId"], item["fields"]["optionId"])),
        sources=[_source(record) for record in sources],
    )


def _estimate_effort(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> ToolResult:
    sources = _read(arguments, scope, connector)
    requested = set(cast(list[str], arguments["optionIds"]))
    result: list[dict[str, Any]] = []
    for record in sources:
        options = record.fields.get("options")
        if not isinstance(options, list):
            raise ContentFreeError("source-unavailable")
        for option in options:
            if (
                not isinstance(option, dict)
                or not isinstance(option.get("optionId"), str)
                or not option["optionId"]
                or "effortHours" not in option
            ):
                raise ContentFreeError("source-unavailable")
            if option["optionId"] in requested:
                result.append(
                    _record(
                        record,
                        {"optionId": option["optionId"], "effortHours": option["effortHours"]},
                    )
                )
    if not result:
        raise ContentFreeError("not-found")
    return ToolResult(
        records=sorted(result, key=lambda item: (item["sourceId"], item["fields"]["optionId"])),
        sources=[_source(record) for record in sources],
    )


REGISTRY = {
    "get_reference_record": Tool(
        name="get_reference_record",
        description="Read sample reference records; their content does not establish feasibility.",
        category="read",
        argument_schema=_ARGUMENT_SCHEMA,
        result_schema=_RESULT_SCHEMA,
        timeout_seconds=5,
        max_result_bytes=1048576,
        implementation=_reference,
    ),
    "list_hello_options": Tool(
        name="list_hello_options",
        description="List sample catalogue options; inclusion does not establish feasibility.",
        category="read",
        argument_schema=_ARGUMENT_SCHEMA,
        result_schema=_RESULT_SCHEMA,
        timeout_seconds=5,
        max_result_bytes=1048576,
        implementation=_options,
    ),
    "estimate_effort": Tool(
        name="estimate_effort",
        description=(
            "Estimate effort for named catalogue options; this does not establish feasibility."
        ),
        category="calculation",
        argument_schema=_EFFORT_ARGUMENT_SCHEMA,
        result_schema=_RESULT_SCHEMA,
        timeout_seconds=5,
        max_result_bytes=1048576,
        implementation=_estimate_effort,
    ),
}
