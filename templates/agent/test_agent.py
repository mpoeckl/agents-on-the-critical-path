"""Reusable agent checks under sections 4.5 and 11.3."""

from pathlib import Path

import pytest
from critical_path.agents.specifications import AgentSpecification, ToolManifests
from critical_path.models import ClientProfile, ModelRole, check_schema
from evaluation_runner.model import EvaluationSet, load_set
from jsonschema import Draft202012Validator


@pytest.fixture
def agent_specification() -> AgentSpecification:
    """Load one released specification under section 4.5."""
    raise NotImplementedError("Bind this fixture to the adopter's released agent.")


@pytest.fixture
def tool_manifests() -> ToolManifests:
    """Provide the closed tool categories and decision-right permissions."""
    raise NotImplementedError("Bind this fixture to the adopter's tool manifests.")


@pytest.fixture
def model_role(agent_specification: AgentSpecification) -> ModelRole:
    """Provide the configured role named by the agent specification."""
    raise NotImplementedError("Bind this fixture to the agent's zone-specific model role.")


@pytest.fixture
def client_profile(model_role: ModelRole) -> ClientProfile:
    """Provide the client profile of the configured model role under section 4.10."""
    raise NotImplementedError("Bind this fixture to the role's client profile.")


@pytest.fixture
def evaluation_sets_directory() -> Path:
    """Provide the adopter's evaluation sets under section 14.3."""
    raise NotImplementedError("Bind this fixture to the evaluation-set directory.")


@pytest.fixture
def evaluation_set(
    agent_specification: AgentSpecification, evaluation_sets_directory: Path
) -> EvaluationSet:
    """Load the evaluation set named by the agent under section 14.3."""
    path = evaluation_sets_directory / f"{agent_specification.evaluation_set}.yaml"
    return load_set(path)


class TestAgentContract:
    """Check the released specification, decision right, schema and evaluation set."""

    def test_specification_loads(self, agent_specification: AgentSpecification) -> None:
        assert agent_specification.agent
        assert agent_specification.version > 0

    def test_tool_manifest_stays_within_decision_right(
        self, agent_specification: AgentSpecification, tool_manifests: ToolManifests
    ) -> None:
        permitted = set(tool_manifests.decision_rights[agent_specification.decision_right])
        assert all(tool_manifests.tools[tool] in permitted for tool in agent_specification.tools)

    def test_output_schema_is_valid_for_the_model_role(
        self, agent_specification: AgentSpecification, client_profile: ClientProfile
    ) -> None:
        Draft202012Validator.check_schema(agent_specification.schema)
        assert set(agent_specification.output_schemas) == {"nomination", "explanation"}
        for schema in agent_specification.output_schemas.values():
            check_schema(schema, client_profile)

    def test_named_evaluation_set_loads(
        self, agent_specification: AgentSpecification, evaluation_set: EvaluationSet
    ) -> None:
        assert evaluation_set.id == agent_specification.evaluation_set
