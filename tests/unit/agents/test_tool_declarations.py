"""Keep configured tool schemas and categories aligned with the gateway registry."""

from pathlib import Path
from typing import cast

import yaml
from critical_path.agents.specifications import load_tool_manifests
from critical_path.models import EmbeddingModel, load_model_roles
from tool_gateway.retrieval import make_search_guidance
from tool_gateway.sample_tools import REGISTRY as SAMPLE_TOOLS

ROOT = Path(__file__).resolve().parents[3]


def test_tool_declarations_and_manifests_match_gateway_registry() -> None:
    config = ROOT / "config" / "tools"
    roles = load_model_roles(
        ROOT / "config" / "models", zone="local", environment="inner-loop"
    )
    registry = {
        **SAMPLE_TOOLS,
        "search_guidance": make_search_guidance(
            lambda: None, cast(EmbeddingModel, object()), roles["embedding"]
        ),
    }
    declarations = yaml.safe_load((config / "declarations.yaml").read_text(encoding="utf-8"))[
        "tools"
    ]
    manifests = load_tool_manifests(config / "manifests.yaml")

    assert set(declarations) == set(registry) - {"list_hello_options"}
    assert {
        name: declaration["parameters"] for name, declaration in declarations.items()
    } == {name: registry[name].argument_schema for name in declarations}
    assert manifests.tools == {name: tool.category for name, tool in registry.items()}
