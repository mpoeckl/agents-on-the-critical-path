"""Prompt and tool declaration assembly under sections 4.6 and 4.11."""

from copy import deepcopy
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]

from critical_path.agents.specifications import AgentSpecification
from critical_path.core.canonical import canonical_json
from critical_path.core.configuration import load_yaml
from critical_path.models import ClientProfile, check_schema

_REPAIR_CHECKS = {
    "schema": "The output does not match the response format.",
    "unknown-option": "Nominate only option IDs that the data lists.",
    "candidate-not-nominated": (
        "Nominate every candidate of the request, one entry for each, also the candidates "
        "that you expect to fail a rule; the failed checks name the candidates that are missing."
    ),
    "evaluated-option": (
        "In a second round, nominate only options that were not evaluated before; "
        "an empty list of candidates is a valid answer."
    ),
    "source-not-retrieved": "Name only source IDs of records returned in this run, copied exactly.",
    "rationale-set": "Give exactly one rationale for each option of the data.",
    "number-in-text": (
        "Write no number in a text; refer to a value only as {{value:<name>}} "
        "with the name of one of that option's values."
    ),
    "unknown-value": "Refer only to value names that the option lists.",
    "citation-not-retrieved": (
        "Cite only source IDs of records returned in this run, copied exactly, "
        "without prefixes or suffixes."
    ),
}


def failed_checks_outcome(checks: list[dict[str, str]]) -> str:
    """Keep citation-only failures distinct from invalid output under section 4.4."""
    return (
        "citations-failed"
        if checks and all(check["code"] == "citation-not-retrieved" for check in checks)
        else "output-invalid"
    )


def repair_message(output: object, checks: list[dict[str, str]]) -> dict[str, str]:
    """Keep fixed repair instructions apart from untrusted output under section 4.11."""
    codes = dict.fromkeys(check["code"] for check in checks)
    text = "The previous output failed the listed checks.\n"
    text += "\n".join(_REPAIR_CHECKS[code] for code in codes)
    text += "\nReturn the complete corrected output in the same format.\n"
    return {
        "role": "user",
        "content": text
        + _data_element(
            {"output": output, "outcome": failed_checks_outcome(checks), "failedChecks": checks}
        ),
    }


def _data_element(value: object) -> str:
    """Encode untrusted JSON inside a closed data element under section 4.11."""
    content = canonical_json(value).decode("utf-8")
    content = content.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return f"<data>{content}</data>"


def assemble(prompt_text: str, data: object) -> list[dict[str, str]]:
    """Keep instructions in the system message and data in an escaped element under section 4.11."""
    return [
        {"role": "system", "content": prompt_text},
        {"role": "user", "content": _data_element(data)},
    ]


def tool_result(call_id: str, result: object) -> dict[str, str]:
    """Return a tool result as delimited data under section 4.6."""
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": _data_element(result),
    }


def _strict_tool_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Adapt optional properties to the model endpoint's strict schema subset."""
    result = deepcopy(schema)

    def visit(value: object) -> None:
        if isinstance(value, dict):
            value.pop("uniqueItems", None)
            properties = value.get("properties")
            if isinstance(properties, dict):
                value["required"] = list(properties)
            for nested in value.values():
                visit(nested)
        elif isinstance(value, list):
            for nested in value:
                visit(nested)

    visit(result)
    return result


def load_tool_declarations(
    path: str | Path, profile: ClientProfile | None = None
) -> dict[str, dict[str, Any]]:
    """Load strict manifest tool declarations under sections 4.6 and 11.4."""
    try:
        raw = load_yaml(path)
        if not isinstance(raw, dict) or set(raw) != {"tools"} or not isinstance(raw["tools"], dict):
            raise ValueError
        if set(raw["tools"]) != {
            "get_reference_record",
            "search_guidance",
            "estimate_effort",
        }:
            raise ValueError
        result: dict[str, dict[str, Any]] = {}
        for name, declaration in raw["tools"].items():
            if (
                not isinstance(name, str)
                or not isinstance(declaration, dict)
                or set(declaration) != {"description", "parameters"}
                or not isinstance(declaration["description"], str)
                or not declaration["description"].strip()
            ):
                raise ValueError
            schema = declaration["parameters"]
            if (
                not isinstance(schema, dict)
                or schema.get("type") != "object"
                or schema.get("additionalProperties") is not False
            ):
                raise ValueError
            properties = schema.get("properties")
            required = schema.get("required")
            if (
                not isinstance(properties, dict)
                or not isinstance(required, list)
                or any(not isinstance(item, str) for item in required)
                or len(required) != len(set(required))
                or not set(required).issubset(properties)
            ):
                raise ValueError
            Draft202012Validator.check_schema(schema)
            if profile is not None:
                check_schema(_strict_tool_schema(schema), profile)
            result[name] = {
                "description": declaration["description"],
                "parameters": schema,
            }
        return result
    except (OSError, UnicodeDecodeError, SchemaError, TypeError, ValueError):
        raise ValueError("Invalid tool declarations") from None


def declarations(
    specification: AgentSpecification, declarations_by_name: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    """Expose only the specification manifest as OpenAI function declarations under section 4.6."""
    result: list[dict[str, Any]] = []
    for name in specification.tools:
        declaration = declarations_by_name.get(name)
        if declaration is None:
            raise ValueError("Invalid tool declarations")
        parameters = _strict_tool_schema(declaration["parameters"])
        result.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": declaration["description"],
                    "parameters": parameters,
                    "strict": True,
                },
            }
        )
    return result
