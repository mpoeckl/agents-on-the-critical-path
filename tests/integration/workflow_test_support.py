"""Reusable in-process workflow services for section 15.7 integration cases."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import mssql_python
from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.execution import AgentRuntimeConfiguration
from critical_path.agents.gateway import ToolGatewayClient
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.specifications import AgentSpecification
from critical_path.models import ChatModel, ModelRole


@dataclass(frozen=True)
class WorkflowServices:
    """Bound workflow clients and releases for an integration-test identity."""

    registration: RunRegistrationClient
    gateway: ToolGatewayClient
    decision_types: dict[tuple[str, int], dict[str, Any]]
    rule_sets: dict[tuple[str, str], Any]
    definitions: dict[tuple[str, int], WorkflowDefinition]
    connection_factory: Callable[[], mssql_python.Connection]
    agents: dict[tuple[str, int], AgentSpecification]
    model_clients: dict[str, tuple[ChatModel, ModelRole]]
    tool_declarations: dict[str, dict[str, Any]]

    @property
    def agent_runtime(self) -> AgentRuntimeConfiguration:
        """Bind the host's agent dependencies under section 4.15."""
        return AgentRuntimeConfiguration(
            agents=self.agents,
            model_clients=self.model_clients,
            tool_declarations=self.tool_declarations,
        )
