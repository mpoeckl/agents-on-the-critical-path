from copy import deepcopy
from pathlib import Path

import pytest
from critical_path.models import check_schema, load_profiles, request_schema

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


@pytest.mark.parametrize("keyword", ["if", "not"])
def test_check_schema_rejects_unsupported_keywords(keyword: str) -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")["chat-tools-structured-v1"]
    with pytest.raises(ValueError):
        check_schema({"type": "object", keyword: {}}, profile)


@pytest.mark.parametrize("keyword", ["minLength", "patternProperties"])
def test_check_schema_accepts_validation_keywords(keyword: str) -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")[
        "chat-tools-structured-completion-v1"
    ]
    check_schema({"type": "object", keyword: {}}, profile)


def test_check_schema_allows_validation_keywords_and_annotations() -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")[
        "chat-tools-structured-completion-v1"
    ]
    check_schema(
        {
            "type": "object",
            "minProperties": 1,
            "maxProperties": 3,
            "patternProperties": {},
            "unevaluatedProperties": False,
            "propertyNames": {"type": "string"},
            "properties": {
                "values": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 2,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 10,
                        "pattern": "x",
                        "format": "uri",
                    },
                    "contains": {"type": "string"},
                    "minContains": 1,
                    "maxContains": 2,
                    "unevaluatedItems": False,
                },
                "number": {
                    "type": "number",
                    "minimum": 1,
                    "maximum": 3,
                    "exclusiveMinimum": 0,
                    "exclusiveMaximum": 4,
                    "multipleOf": 0.5,
                },
            },
            "title": "Title",
            "examples": [],
            "$comment": "Comment",
            "default": {},
            "deprecated": True,
            "readOnly": True,
            "writeOnly": False,
        },
        profile,
    )


def test_request_schema_reduces_nested_validation_keywords_without_mutation() -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")[
        "chat-tools-structured-completion-v1"
    ]
    schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "maxLength": 4},
            "maxLength": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
            },
        },
        "$defs": {
            "nested": {
                "type": "object",
                "properties": {
                    "value": {
                        "type": "number",
                        "maximum": 5,
                        "exclusiveMinimum": 0,
                        "exclusiveMaximum": 10,
                    }
                },
                "additionalProperties": {"type": "string", "pattern": "x"},
                "anyOf": [
                    {"type": "string", "format": "uri"},
                    {"type": "null", "title": "Optional"},
                ],
            }
        },
        "required": ["pattern", "maxLength"],
        "enum": ["fixed"],
    }
    original = deepcopy(schema)

    reduced = request_schema(schema, profile)

    assert reduced == {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "maxLength": {"type": "array", "items": {"type": "string"}},
        },
        "$defs": {
            "nested": {
                "type": "object",
                "properties": {"value": {"type": "number"}},
                "additionalProperties": {"type": "string"},
                "anyOf": [{"type": "string"}, {"type": "null"}],
            }
        },
        "required": ["pattern", "maxLength"],
        "enum": ["fixed"],
    }
    assert schema == original


def test_request_schema_rejects_unsupported_shaping_keywords() -> None:
    profile = load_profiles(_ROOT / "config" / "models" / "profiles")[
        "chat-tools-structured-completion-v1"
    ]
    for keyword, value in (("not", {"type": "null"}), ("const", "value")):
        with pytest.raises(ValueError, match="Unsupported schema keyword"):
            request_schema({"type": "string", keyword: value}, profile)
