from pathlib import Path

import pytest
from critical_path.models import check_schema, load_profiles

_ROOT = Path(__file__).resolve().parents[3]


def test_loads_profiles() -> None:
    profiles = load_profiles(_ROOT / "config" / "models" / "profiles")
    assert profiles["chat-tools-structured-v1"].parallel_tool_calls is False
    assert profiles["embeddings-v1"].operation == "embeddings"
    assert profiles["embeddings-v1"].dimensions_parameter is False
    azure = profiles["chat-tools-structured-completion-v1"]
    assert azure.output_limit_parameter == "max_completion_tokens"
    check_schema(
        {
            "type": "object",
            "properties": {"result": {"anyOf": [{"type": "string"}, {"type": "null"}]}},
            "required": ["result"],
            "additionalProperties": False,
            "$defs": {"value": {"type": "string"}},
        },
        azure,
    )
    with pytest.raises(ValueError):
        check_schema({"type": "string", "minLength": 1}, azure)


def test_loads_dimensions_parameter_from_profile(tmp_path: Path) -> None:
    (tmp_path / "dimensions.yaml").write_text(
        "profile: dimensions\noperation: embeddings\ndimensionsParameter: true\n",
        encoding="utf-8",
    )
    assert load_profiles(tmp_path)["dimensions"].dimensions_parameter is True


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
