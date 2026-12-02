"""Run-specific response formats under sections 4.4 and 4.14."""

from copy import deepcopy
from typing import Any


def narrow_schema(
    schema: dict[str, Any],
    *,
    source_ids: list[str],
    option_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Copy a member schema and constrain only run identifiers and counts, section 4.4."""
    result = deepcopy(schema)
    explanation = "rationales" in result["properties"]
    items = result["properties"]["rationales" if explanation else "candidates"]
    properties = items["items"]["properties"]
    sources = properties["citations" if explanation else "sources"]
    if source_ids:
        sources["items"]["enum"] = list(source_ids)
    else:
        sources["maxItems"] = 0
    if option_ids is not None:
        if option_ids:
            properties["optionId"]["enum"] = list(option_ids)
        else:
            items["maxItems"] = 0
        if explanation:
            items["minItems"] = items["maxItems"] = len(option_ids)
    return result
