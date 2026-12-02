"""Candidate-provider tool template under sections 4.9 and 11.2."""

from datetime import UTC
from typing import Any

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
            "restrictions": {"type": "array", "items": {"type": "string"}},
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


def _candidate_records(record: SourceRecord) -> list[dict[str, Any]]:
    options = record.fields.get("candidateOptions")
    if not isinstance(options, list) or not all(isinstance(item, dict) for item in options):
        raise ContentFreeError("source-unavailable")
    provenance = _provenance(record)
    candidates = []
    for fields in options:
        option_id = fields.get("optionId")
        if not isinstance(option_id, str) or not option_id:
            raise ContentFreeError("source-unavailable")
        candidates.append({**provenance, "fields": fields})
    return candidates


def _provenance(record: SourceRecord) -> dict[str, Any]:
    return {
        "source": record.source_system,
        "sourceId": record.source_id,
        "sourceVersion": record.source_version,
        "retrievedAt": record.retrieved_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "dataClass": record.label.data_class.name,
        "restrictions": sorted(record.label.restrictions),
    }


def _list_candidates(
    arguments: dict[str, object], scope: AccessScope, connector: ReadConnector
) -> ToolResult:
    object_ids = arguments["objectIds"]
    if not isinstance(object_ids, list) or not all(isinstance(value, str) for value in object_ids):
        raise ContentFreeError("invalid-arguments")
    sources = connector.read(Query(object_ids=tuple(object_ids)), scope)
    if not sources:
        raise ContentFreeError("not-found")
    requested = set(object_ids)
    if any(
        source.source_id not in requested
        or source.organisational_unit not in scope.organisational_units
        or not can_see(scope, source.label)
        for source in sources
    ):
        raise ContentFreeError("source-refused")
    candidates = [candidate for source in sources for candidate in _candidate_records(source)]
    candidates.sort(key=lambda item: (item["sourceId"], item["fields"]["optionId"]))
    source_records = [
        _provenance(source) for source in sorted(sources, key=lambda item: item.source_id)
    ]
    return ToolResult(records=candidates, sources=source_records)


REGISTRY = {
    "list_candidates": Tool(
        name="list_candidates",
        description="List every candidate with source provenance in stable order.",
        category="read",
        argument_schema=_ARGUMENT_SCHEMA,
        result_schema=_RESULT_SCHEMA,
        timeout_seconds=5,
        max_result_bytes=1048576,
        implementation=_list_candidates,
    )
}
