"""Agent Framework execution of the standard workflow under section 4.15."""

from typing import Any

from agent_framework import (
    CheckpointStorage,
    Executor,
    Workflow,
    WorkflowBuilder,
    WorkflowContext,
    handler,
)

from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.agents.workflow import (
    STEPS,
    Ports,
    RunInput,
    RunResult,
    execute_step,
    initial_state,
    result_from_state,
)


class _StepExecutor(Executor):
    def __init__(self, step: Any, definition: WorkflowDefinition, ports: Ports) -> None:
        self._step = step
        self._definition = definition
        self._ports = ports
        super().__init__(id=step.__name__)

    @handler
    async def process(
        self, message: dict[str, Any], ctx: WorkflowContext[dict[str, Any], dict[str, Any]]
    ) -> None:
        execute_step(self._step, message, self._definition, self._ports)
        if message["outcome"] is None:
            await ctx.send_message(message)
        else:
            await ctx.yield_output(message)


def build_workflow(
    definition: WorkflowDefinition,
    ports: Ports,
    *,
    checkpoint_storage: CheckpointStorage | None = None,
) -> Workflow:
    """Connect the deterministic steps and checkpoint their messages under section 4.15."""
    executors = [_StepExecutor(step, definition, ports) for step in STEPS]
    builder = WorkflowBuilder(
        start_executor=executors[0],
        checkpoint_storage=checkpoint_storage,
        name=reference(definition),
        output_from="all",
    )
    for source, target in zip(executors, executors[1:], strict=False):
        builder.add_edge(source, target)
    return builder.build()


async def run(
    definition: WorkflowDefinition,
    run_input: RunInput,
    ports: Ports,
    *,
    checkpoint_storage: CheckpointStorage | None = None,
) -> RunResult:
    """Run the workflow to its terminal output under sections 4.4 and 4.15."""
    if definition != run_input.workflow:
        raise ValueError("Workflow definition does not match run input")
    workflow = build_workflow(definition, ports, checkpoint_storage=checkpoint_storage)
    stream = workflow.run(initial_state(run_input), stream=True)
    async for _ in stream:
        pass
    response = await stream.get_final_response()
    outputs = response.get_outputs()
    if len(outputs) != 1 or not isinstance(outputs[0], dict):
        raise RuntimeError("Workflow did not produce a terminal result")
    return result_from_state(outputs[0])
