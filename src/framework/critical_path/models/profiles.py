"""Model client profiles from sections 4.10 and 15.4."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from critical_path.core.configuration import load_yaml


@dataclass(frozen=True)
class ClientProfile:
    """Endpoint capabilities declared by a model profile under section 4.10."""

    name: str
    operation: str
    schema_subset: frozenset[str]
    parallel_tool_calls: bool
    output_limit_parameter: str | None
    dimensions_parameter: bool = False


def load_profiles(directory: str | Path) -> dict[str, ClientProfile]:
    """Load endpoint capability profiles from section 4.10 configuration."""
    profiles: dict[str, ClientProfile] = {}
    for path in sorted(Path(directory).glob("*.yaml")):
        raw = load_yaml(path)
        if not isinstance(raw, dict):
            raise ValueError("Invalid model profile")
        allowed = {
            "profile",
            "operation",
            "schemaSubset",
            "parallelToolCalls",
            "outputLimitParameter",
            "dimensionsParameter",
        }
        if set(raw) - allowed or not isinstance(raw.get("profile"), str) or not raw["profile"]:
            raise ValueError("Invalid model profile")
        operation = raw.get("operation")
        if operation not in {"chat-tools-structured", "embeddings"}:
            raise ValueError("Invalid model profile")
        schema_subset = raw.get("schemaSubset", [])
        if not isinstance(schema_subset, list) or any(
            not isinstance(item, str) for item in schema_subset
        ):
            raise ValueError("Invalid model profile")
        parallel = raw.get("parallelToolCalls", False)
        output_limit = raw.get("outputLimitParameter")
        dimensions_parameter = raw.get("dimensionsParameter", False)
        if (
            not isinstance(parallel, bool)
            or not isinstance(dimensions_parameter, bool)
            or (output_limit is not None and not isinstance(output_limit, str))
        ):
            raise ValueError("Invalid model profile")
        profile = ClientProfile(
            name=raw["profile"],
            operation=operation,
            schema_subset=frozenset(schema_subset),
            parallel_tool_calls=parallel,
            output_limit_parameter=output_limit,
            dimensions_parameter=dimensions_parameter,
        )
        if profile.name in profiles:
            raise ValueError("Duplicate model profile")
        profiles[profile.name] = profile
    return profiles


def check_schema(schema: dict[str, Any], profile: ClientProfile) -> None:
    """Reject schema keywords unsupported by the endpoint under section 4.10."""
    if not isinstance(schema, dict):
        raise ValueError("Invalid schema")
    for keyword, value in schema.items():
        if keyword not in profile.schema_subset:
            raise ValueError("Unsupported schema keyword")
        if keyword in {"properties", "$defs"}:
            if not isinstance(value, dict):
                raise ValueError("Invalid schema")
            for nested in value.values():
                check_schema(nested, profile)
        elif keyword == "items":
            if isinstance(value, dict):
                check_schema(value, profile)
            elif isinstance(value, list):
                for nested in value:
                    check_schema(nested, profile)
        elif keyword == "additionalProperties" and isinstance(value, dict):
            check_schema(value, profile)
        elif keyword == "anyOf":
            if not isinstance(value, list):
                raise ValueError("Invalid schema")
            for nested in value:
                check_schema(nested, profile)
