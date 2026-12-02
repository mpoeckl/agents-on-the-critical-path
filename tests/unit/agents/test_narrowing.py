"""Run-specific schema tests under sections 4.4 and 4.14."""

from copy import deepcopy

import pytest
from critical_path.agents.narrowing import narrow_schema
from critical_path.models import check_schema

from tests.unit.agents.test_agent_step import PROFILES, SPECIFICATION


@pytest.mark.parametrize("kind", ["nomination", "explanation"])
@pytest.mark.parametrize("identifiers", [[], ["option-a", "option-b"]])
def test_narrowed_schema_constrains_identifiers_and_counts(kind, identifiers) -> None:
    schema = SPECIFICATION.output_schemas[kind]
    original = deepcopy(schema)
    result = narrow_schema(schema, source_ids=identifiers, option_ids=identifiers)

    check_schema(result, PROFILES["chat-tools-structured-v1"])
    assert schema == original
    items = result["properties"]["candidates" if kind == "nomination" else "rationales"]
    properties = items["items"]["properties"]
    sources = properties["sources" if kind == "nomination" else "citations"]
    if identifiers:
        assert properties["optionId"]["enum"] == identifiers
        assert sources["items"]["enum"] == identifiers
    else:
        assert sources["maxItems"] == 0
        assert "enum" not in sources["items"]
        assert "enum" not in properties["optionId"]
        assert items["maxItems"] == 0
    if kind == "explanation":
        assert items["minItems"] == items["maxItems"] == len(identifiers)


def test_first_nomination_keeps_option_pattern() -> None:
    schema = SPECIFICATION.output_schemas["nomination"]
    result = narrow_schema(schema, source_ids=["source-case"])
    check_schema(result, PROFILES["chat-tools-structured-v1"])
    assert (
        result["properties"]["candidates"]["items"]["properties"]["optionId"]
        == schema["properties"]["candidates"]["items"]["properties"]["optionId"]
    )
