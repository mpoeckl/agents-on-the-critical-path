"""Resume checkpoints only when their workflow version matches, under section 4.15."""

from typing import Any

from agent_framework import (
    CheckpointStorage,
    Executor,
    Workflow,
    WorkflowBuilder,
    WorkflowCheckpoint,
    WorkflowContext,
    handler,
)

from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.agents.workflow import (
    Ports,
    RunInput,
    RunResult,
    execute_step,
    initial_state,
    result_from_state,
    steps,
)

_TERMINAL_STATE = "critical_path_terminal_result"


class _CheckpointGuard:
    def __init__(self, storage: CheckpointStorage) -> None:
        self.storage = storage
        self.failed = False

    def __getattr__(self, name: str) -> Any:
        return getattr(self.storage, name)

    async def save(self, checkpoint: WorkflowCheckpoint) -> str:
        if not self.failed:
            try:
                return await self.storage.save(checkpoint)
            except Exception:
                self.failed = True
        return checkpoint.checkpoint_id

    def check(self) -> None:
        if self.failed:
            raise RuntimeError("Checkpoint persistence failed")


class _StepExecutor(Executor):
    def __init__(
        self,
        step: Any,
        definition: WorkflowDefinition,
        ports: Ports,
        guard: _CheckpointGuard | None,
    ) -> None:
        self._step = step
        self._definition = definition
        self._ports = ports
        self._guard = guard
        super().__init__(id=step.__name__)

    @handler
    async def process(
        self, message: dict[str, Any], ctx: WorkflowContext[dict[str, Any], dict[str, Any]]
    ) -> None:
        if self._guard is not None:
            self._guard.check()
        execute_step(self._step, message, self._definition, self._ports)
        if message["outcome"] is None:
            await ctx.send_message(message)
        else:
            ctx.set_state(_TERMINAL_STATE, message)
            await ctx.yield_output(message)


def build_workflow(
    definition: WorkflowDefinition,
    ports: Ports,
    *,
    checkpoint_storage: CheckpointStorage | None = None,
) -> Workflow:
    """Connect the deterministic steps and checkpoint their messages under section 4.15."""
    guard = (
        checkpoint_storage
        if isinstance(checkpoint_storage, _CheckpointGuard)
        else _CheckpointGuard(checkpoint_storage)
        if checkpoint_storage is not None
        else None
    )
    executors = [_StepExecutor(step, definition, ports, guard) for step in steps(definition)]
    builder = WorkflowBuilder(
        start_executor=executors[0],
        checkpoint_storage=guard,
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
    if getattr(checkpoint_storage, "run_id", run_input.run_id) != run_input.run_id:
        raise ValueError("Checkpoint storage does not match run input")
    if getattr(checkpoint_storage, "workflow", reference(definition)) != reference(definition):
        raise ValueError("Checkpoint storage does not match workflow definition")
    return await _execute(definition, run_input, ports, checkpoint_storage, None)


async def resume(
    definition: WorkflowDefinition,
    run_input: RunInput,
    ports: Ports,
    *,
    checkpoint_storage: CheckpointStorage,
) -> RunResult:
    """Resume the run's latest checkpoint only under its own workflow version, section 4.15."""
    if definition != run_input.workflow:
        raise ValueError("Workflow definition does not match run input")
    if getattr(checkpoint_storage, "run_id", run_input.run_id) != run_input.run_id:
        raise ValueError("Checkpoint storage does not match run input")
    latest_for_run = getattr(checkpoint_storage, "latest_for_run", None)
    if latest_for_run is None:
        raise ValueError("Checkpoint storage is not run-scoped")
    try:
        latest = await latest_for_run()
    except Exception:
        raise RuntimeError("Checkpoint retrieval failed") from None
    if latest is None:
        return await run(definition, run_input, ports, checkpoint_storage=checkpoint_storage)
    checkpoint, stored_workflow = latest
    if stored_workflow != reference(definition) or checkpoint.workflow_name != stored_workflow:
        return RunResult(
            outcome="workflow-version-changed",
            proposal=None,
            input_snapshot_hash=None,
            trace=[],
        )
    if getattr(checkpoint_storage, "workflow", reference(definition)) != reference(definition):
        raise ValueError("Checkpoint storage does not match workflow definition")
    if _TERMINAL_STATE in checkpoint.state:
        terminal = checkpoint.state[_TERMINAL_STATE]
        if not isinstance(terminal, dict):
            raise RuntimeError("Invalid terminal checkpoint")
        if terminal.get("runId") != run_input.run_id:
            raise RuntimeError("Checkpoint does not match run input")
        return result_from_state(terminal)
    return await _execute(
        definition, run_input, ports, checkpoint_storage, checkpoint.checkpoint_id
    )


async def _execute(
    definition: WorkflowDefinition,
    run_input: RunInput,
    ports: Ports,
    checkpoint_storage: CheckpointStorage | None,
    checkpoint_id: str | None,
) -> RunResult:
    guard = _CheckpointGuard(checkpoint_storage) if checkpoint_storage is not None else None
    workflow = build_workflow(definition, ports, checkpoint_storage=guard)
    stream = (
        workflow.run(checkpoint_id=checkpoint_id, stream=True)
        if checkpoint_id is not None
        else workflow.run(initial_state(run_input), stream=True)
    )
    async for _ in stream:
        pass
    if guard is not None:
        guard.check()
    response = await stream.get_final_response()
    outputs = response.get_outputs()
    if len(outputs) != 1 or not isinstance(outputs[0], dict):
        raise RuntimeError("Workflow did not produce a terminal result")
    return result_from_state(outputs[0])
