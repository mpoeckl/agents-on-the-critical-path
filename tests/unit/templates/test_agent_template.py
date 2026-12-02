"""Bind the agent template checks to hello-explorer and its evaluation set."""

import importlib.util
import sys
from pathlib import Path

import pytest
from critical_path.agents.specifications import (
    AgentSpecification,
    ToolManifests,
    load_agent_specifications,
    load_tool_manifests,
)
from critical_path.models import ClientProfile, ModelRole, load_model_roles, load_profiles
from evaluation_runner.model import EvaluationSet, load_set

ROOT = Path(__file__).resolve().parents[3]
path = ROOT / "templates/agent/test_agent.py"
spec = importlib.util.spec_from_file_location("agent_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)

AGENT_SPECIFICATIONS = load_agent_specifications(
    ROOT / "config/agents",
    contracts_directory=ROOT / "contracts/agents",
    manifests=load_tool_manifests(ROOT / "config/tools/manifests.yaml"),
    profiles=load_profiles(ROOT / "config/models/profiles"),
    roles=load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop"),
)
TOOL_MANIFESTS = load_tool_manifests(ROOT / "config/tools/manifests.yaml")
PROFILES = load_profiles(ROOT / "config/models/profiles")
ROLES = load_model_roles(ROOT / "config/models", zone="local", environment="inner-loop")


@pytest.fixture
def agent_specification() -> AgentSpecification:
    """Provide the released hello-explorer specification under section 4.5."""
    return AGENT_SPECIFICATIONS[("hello-explorer", 1)]


@pytest.fixture
def tool_manifests() -> ToolManifests:
    """Provide the released tool manifest under section 4.6."""
    return TOOL_MANIFESTS


@pytest.fixture
def model_role(agent_specification: AgentSpecification) -> ModelRole:
    """Provide the local-inner-loop reasoning role named by hello-explorer."""
    return ROLES[agent_specification.model_role]


@pytest.fixture
def client_profile(model_role: ModelRole) -> ClientProfile:
    """Provide the role's structured-chat client profile."""
    return PROFILES[model_role.profile]


@pytest.fixture
def evaluation_sets_directory() -> Path:
    """Provide the sample evaluation set for hello-explorer."""
    return ROOT / "samples/hello-world/evaluation"


@pytest.fixture
def evaluation_set(
    agent_specification: AgentSpecification, evaluation_sets_directory: Path
) -> EvaluationSet:
    """Load the evaluation set named by hello-explorer."""
    return load_set(evaluation_sets_directory / f"{agent_specification.evaluation_set}.yaml")


class TestHelloExplorerAgentContract(template.TestAgentContract):
    """Apply the reusable agent checks to hello-explorer."""
