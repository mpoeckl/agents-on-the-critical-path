from pathlib import Path

import pytest
from critical_path.models import check_schema, load_profiles

_ROOT = Path(__file__).resolve().parents[3]


def test_loads_profiles() -> None:
    profiles = load_profiles(_ROOT / "config" / "models" / "profiles")
    assert profiles["chat-tools-structured-v1"].parallel_tool_calls is False
    assert profiles["embeddings-v1"].operation == "embeddings"


def test_check_schema_accepts_nested_agent_schema() -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")["chat-tools-structured-v1"]
    schema = {
        "type": "object",
        "properties": {
            "result": {
                "anyOf": [
                    {"type": "string", "minLength": 1},
                    {"type": "object", "properties": {"value": {"type": "number"}}},
                ]
            }
        },
        "required": ["result"],
        "additionalProperties": False,
    }
    check_schema(schema, profile)


@pytest.mark.parametrize("keyword", ["patternProperties", "if"])
def test_check_schema_rejects_unsupported_keywords(keyword: str) -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")["chat-tools-structured-v1"]
    with pytest.raises(ValueError):
        check_schema({"type": "object", keyword: {}}, profile)
