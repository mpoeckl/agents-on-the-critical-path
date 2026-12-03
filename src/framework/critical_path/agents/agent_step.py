"""Bounded model exploration and nomination under sections 4.4, 4.6 and 4.12."""

import json
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, ValidationError  # type: ignore[import-untyped]

from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.narrowing import narrow_schema
from critical_path.agents.prompts import (
    assemble,
    declarations,
    failed_checks_outcome,
    repair_message,
    tool_result,
)
from critical_path.agents.specifications import AgentSpecification
from critical_path.agents.workflow import Ports, candidates
from critical_path.core.clock import parse_utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.models import ModelCallError, ModelRole

_REPEATED_CALL_OUTCOME = "repeated-call"


class ModelPort(Protocol):
    """Make bounded model requests under sections 4.10 and 4.12."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None,
        response_schema: dict[str, Any] | None,
        schema_name: str,
        timeout_seconds: float,
        max_output_tokens: int,
    ) -> dict[str, Any]: ...


class AgentToolPort(Protocol):
    """Forward model-proposed and workflow tool calls through the gateway under section 4.6."""

    def invoke_proposed(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]: ...

    def invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class SwitchPort(Protocol):
    """Read the agent-step switch before each model call under section 15.4."""

    def agent_step_on(self) -> bool: ...


class AgentRecordPort(Protocol):
    """Record content-free workflow-side agent events under section 4.6."""

    def record(self, event_type: str, outcome: str) -> None: ...


@dataclass(frozen=True)
class AgentStepPorts:
    """Ports used by the bounded agent step under section 4.15."""

    model: ModelPort
    tools: AgentToolPort
    switch: SwitchPort
    records: AgentRecordPort
    role: ModelRole
    tool_declarations: dict[str, dict[str, Any]]


class AgentStepFailed(ContentFreeError):  # noqa: N818
    """Stop an agent step with a content-free outcome under section 4.10."""


def _budget_use(state: dict[str, Any]) -> dict[str, int]:
    use = state.setdefault("budgetUse", {"rounds": 0, "tokens": 0, "modelCalls": 0})
    if not isinstance(use, dict):
        raise AgentStepFailed("output-invalid")
    for key in ("rounds", "tokens", "modelCalls"):
        value = use.get(key, 0)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise AgentStepFailed("output-invalid")
        use[key] = value
    return use


def _mark_budget_stop(state: dict[str, Any], ports: AgentStepPorts) -> None:
    if state.get("budgetStop") != "budget-exhausted":
        state["budgetStop"] = "budget-exhausted"
        ports.records.record("budget.exhausted", "budget-exhausted")


def _set_budget_stop(state: dict[str, Any]) -> None:
    state["budgetStop"] = "budget-exhausted"


def _budget_stop(state: dict[str, Any], ports: AgentStepPorts) -> None:
    _mark_budget_stop(state, ports)
    raise AgentStepFailed("budget-exhausted")


def _tool_calls_used(state: dict[str, Any], definition: WorkflowDefinition) -> int:
    value = state.setdefault("toolCallsUsed", len(definition.context_tools))
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise AgentStepFailed("output-invalid")
    state["toolCallsUsed"] = max(value, len(definition.context_tools))
    return int(state["toolCallsUsed"])


def _before_model_call(
    state: dict[str, Any],
    specification: AgentSpecification,
    ports: AgentStepPorts,
    definition: WorkflowDefinition,
    *,
    opens_round: bool = True,
) -> tuple[float, int]:
    if not ports.switch.agent_step_on():
        raise AgentStepFailed("agent-step-off")
    if state.get("budgetStop") == "budget-exhausted":
        raise AgentStepFailed("budget-exhausted")
    use = _budget_use(state)
    if use["tokens"] >= specification.budgets.tokens:
        _budget_stop(state, ports)
    if opens_round and not state.get("agentRoundActive"):
        if use["rounds"] >= specification.budgets.rounds:
            _budget_stop(state, ports)
        use["rounds"] += 1
        state["agentRoundActive"] = True
    try:
        start = parse_utc_timestamp(state["runStartedAt"])
    except (KeyError, TypeError, ValueError):
        raise AgentStepFailed("output-invalid") from None
    remaining = (
        start + timedelta(seconds=specification.budgets.wall_clock_seconds) - datetime.now(UTC)
    ).total_seconds()
    if remaining <= 0:
        _budget_stop(state, ports)
    use["modelCalls"] += 1
    return remaining, min(
        ports.role.max_output_tokens, specification.budgets.tokens - use["tokens"]
    )


def _call_model(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None,
    response_schema: dict[str, Any] | None = None,
    schema_name: str = "nomination",
    opens_round: bool = True,
) -> dict[str, Any]:
    timeout, max_output_tokens = _before_model_call(
        state, specification, ports, definition, opens_round=opens_round
    )
    use = _budget_use(state)
    try:
        response = ports.model.complete(
            messages,
            tools=tools,
            response_schema=response_schema,
            schema_name=schema_name,
            timeout_seconds=timeout,
            max_output_tokens=max_output_tokens,
        )
    except ModelCallError as error:
        use["tokens"] += error.charged_tokens
        raise AgentStepFailed(error.code) from None
    if not isinstance(response, dict):
        raise AgentStepFailed("model-unavailable")
    input_tokens = response.get("inputTokens")
    output_tokens = response.get("outputTokens")
    if (
        not isinstance(input_tokens, int)
        or isinstance(input_tokens, bool)
        or input_tokens < 0
        or not isinstance(output_tokens, int)
        or isinstance(output_tokens, bool)
        or output_tokens < 0
    ):
        raise AgentStepFailed("model-unavailable")
    use["tokens"] += input_tokens + output_tokens
    if use["tokens"] > specification.budgets.tokens:
        _budget_stop(state, ports)
    if (
        not isinstance(response.get("toolCalls"), list)
        or not isinstance(response.get("interactionHash"), str)
        or not response["interactionHash"]
        or not isinstance(response.get("model"), str)
    ):
        raise AgentStepFailed("model-unavailable")
    return response


def _tool_call_messages(response: dict[str, Any]) -> dict[str, Any]:
    calls = response["toolCalls"]
    if not calls:
        return {"role": "assistant", "content": response.get("content")}
    formatted = []
    for call in calls:
        if (
            not isinstance(call, dict)
            or not isinstance(call.get("id"), str)
            or not call["id"]
            or not isinstance(call.get("name"), str)
            or not isinstance(call.get("arguments"), str)
        ):
            raise AgentStepFailed("model-rejected")
        formatted.append(
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
        )
    return {"role": "assistant", "content": None, "tool_calls": formatted}


def _add_sources(state: dict[str, Any], records: object) -> None:
    if not isinstance(records, list):
        return
    source_ids = state.setdefault("agentSourceIds", [])
    retrieved = state.setdefault("retrieved", [])
    if not isinstance(source_ids, list) or not isinstance(retrieved, list):
        raise AgentStepFailed("output-invalid")
    for record in records:
        if not isinstance(record, dict):
            continue
        if isinstance(record.get("sourceId"), str) and record["sourceId"] not in source_ids:
            source_ids.append(record["sourceId"])
        if not any(
            isinstance(existing, dict)
            and existing.get("sourceId") == record.get("sourceId")
            and existing.get("sourceVersion") == record.get("sourceVersion")
            and existing.get("fields") == record.get("fields")
            for existing in retrieved
        ):
            retrieved.append(deepcopy(record))


def _invoke_proposed(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    ports: AgentStepPorts,
    tool: str,
    arguments_text: str,
) -> dict[str, Any]:
    try:
        arguments = json.loads(arguments_text)
    except (json.JSONDecodeError, TypeError):
        return {"outcome": "invalid-arguments"}
    if not isinstance(arguments, dict):
        return {"outcome": "invalid-arguments"}
    state["toolCallsUsed"] = _tool_calls_used(state, definition) + 1
    try:
        result = ports.tools.invoke_proposed(tool, arguments)
    except ContentFreeError as error:
        if error.code == "budget-exhausted":
            _set_budget_stop(state)
        return {"outcome": error.code}
    if not isinstance(result, dict):
        return {"outcome": "tools-unavailable"}
    outcome = result.get("outcome")
    if isinstance(outcome, str):
        if outcome == "budget-exhausted":
            _set_budget_stop(state)
        return {"outcome": outcome}
    records = result.get("records")
    if not isinstance(records, list):
        return {"outcome": "tools-unavailable"}
    _add_sources(state, records)
    return {"records": records}


def _do_exploration(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
    messages: list[dict[str, Any]],
    tool_declarations: list[dict[str, Any]],
    interaction_hashes: list[str],
) -> None:
    seen: set[tuple[str, str]] = set()
    while True:
        used = _tool_calls_used(state, definition)
        if used >= specification.budgets.tool_calls - 1:
            return
        response = _call_model(
            state,
            definition,
            specification,
            ports,
            messages,
            tools=tool_declarations,
            response_schema=None,
        )
        interaction_hashes.append(response["interactionHash"])
        calls = response["toolCalls"]
        if not calls:
            return
        assistant_message = _tool_call_messages(response)
        keys: list[tuple[str, str] | None] = []
        for call in calls:
            try:
                arguments = json.loads(call["arguments"])
            except (json.JSONDecodeError, TypeError):
                keys.append(None)
                continue
            keys.append(
                (call["name"], json.dumps(arguments, sort_keys=True, separators=(",", ":")))
                if isinstance(arguments, dict)
                else None
            )
        if all(key is not None and key in seen for key in keys):
            return
        messages.append(assistant_message)
        for index, call in enumerate(calls):
            if (
                not isinstance(call, dict)
                or not isinstance(call.get("id"), str)
                or not isinstance(call.get("name"), str)
                or not isinstance(call.get("arguments"), str)
            ):
                raise AgentStepFailed("model-rejected")
            key = keys[index]
            if key is not None and key in seen:
                result = {"outcome": _REPEATED_CALL_OUTCOME}
            else:
                result = _invoke_proposed(state, definition, ports, call["name"], call["arguments"])
                if key is not None:
                    seen.add(key)
            messages.append(tool_result(call["id"], result))
            if state.get("budgetStop") == "budget-exhausted":
                for remaining_call, remaining_key in zip(
                    calls[index + 1 :], keys[index + 1 :], strict=True
                ):
                    if isinstance(remaining_call, dict) and isinstance(
                        remaining_call.get("id"), str
                    ):
                        messages.append(
                            tool_result(
                                remaining_call["id"],
                                {
                                    "outcome": (
                                        _REPEATED_CALL_OUTCOME
                                        if remaining_key is not None and remaining_key in seen
                                        else "budget-exhausted"
                                    )
                                },
                            )
                        )
                raise AgentStepFailed("budget-exhausted")
            if _tool_calls_used(state, definition) >= specification.budgets.tool_calls - 1:
                for remaining_call, remaining_key in zip(
                    calls[index + 1 :], keys[index + 1 :], strict=True
                ):
                    if isinstance(remaining_call, dict) and isinstance(
                        remaining_call.get("id"), str
                    ):
                        messages.append(
                            tool_result(
                                remaining_call["id"],
                                {
                                    "outcome": (
                                        _REPEATED_CALL_OUTCOME
                                        if remaining_key is not None and remaining_key in seen
                                        else "budget-exhausted"
                                    )
                                },
                            )
                        )
                return


def _parse_nomination(
    content: object,
    specification: AgentSpecification,
    valid_sources: list[str],
    valid_options: set[str] | None,
    excluded_options: set[str] | None = None,
) -> list[dict[str, Any]] | None:
    if nomination_checks(content, specification, valid_sources, valid_options, excluded_options):
        return None
    return cast(list[dict[str, Any]], json.loads(cast(str, content))["candidates"])


def nomination_checks(
    content: object,
    specification: AgentSpecification,
    valid_sources: list[str],
    valid_options: set[str] | None,
    excluded_options: set[str] | None = None,
    *,
    require_complete: bool = False,
) -> list[dict[str, str]]:
    """Report nomination failures without trusting output instructions under section 4.4."""
    if not isinstance(content, str):
        return [{"code": "schema"}]
    try:
        answer = json.loads(content)
        Draft202012Validator(specification.output_schemas["nomination"]).validate(answer)
    except (json.JSONDecodeError, TypeError, ValidationError):
        return [{"code": "schema"}]
    candidates_raw = answer["candidates"]
    option_ids = [candidate["optionId"] for candidate in candidates_raw]
    if len(set(option_ids)) != len(option_ids):
        return [{"code": "schema"}]
    checks = []
    for item in candidates_raw:
        option_id = item["optionId"]
        if any(source not in valid_sources for source in item["sources"]):
            checks.append({"code": "source-not-retrieved", "optionId": option_id})
        if excluded_options and option_id in excluded_options:
            checks.append({"code": "evaluated-option", "optionId": option_id})
        if valid_options is not None and option_id not in valid_options:
            checks.append({"code": "unknown-option", "optionId": option_id})
    if require_complete and valid_options is not None:
        nominated_options = set(option_ids)
        checks.extend(
            {"code": "candidate-not-nominated", "optionId": option_id}
            for option_id in sorted(valid_options - nominated_options - (excluded_options or set()))
        )
    return checks


def _nomination_call(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
    messages: list[dict[str, Any]],
    interaction_hashes: list[str],
    data: object | None = None,
    *,
    load_candidates: bool,
    excluded_options: set[str] | None = None,
) -> list[dict[str, Any]]:
    if data is not None:
        messages.append({"role": "user", "content": assemble("", data)[1]["content"]})
    for attempt in range(2):
        valid_sources = state.setdefault("agentSourceIds", [])
        if not isinstance(valid_sources, list):
            raise AgentStepFailed("output-invalid")
        if (
            load_candidates
            and state.get("agentCandidatePoolLoaded") is not True
            and _tool_calls_used(state, definition) >= specification.budgets.tool_calls
        ):
            _budget_stop(state, ports)
        response = _call_model(
            state,
            definition,
            specification,
            ports,
            messages,
            tools=None,
            response_schema=narrow_schema(
                specification.output_schemas["nomination"],
                source_ids=valid_sources,
                option_ids=(
                    sorted(_candidate_option_ids(state) - (excluded_options or set()))
                    if not load_candidates
                    or (
                        specification.nomination_coverage == "complete"
                        and state.get("agentCandidatePoolLoaded") is True
                    )
                    else None
                ),
            ),
            schema_name="nomination",
        )
        interaction_hashes.append(response["interactionHash"])
        checks = nomination_checks(
            response.get("content"),
            specification,
            valid_sources,
            None,
            excluded_options,
        )
        valid_options: set[str] | None = None
        if not checks:
            if load_candidates:
                _load_candidate_pool(state, definition, specification, ports)
            valid_options = _candidate_option_ids(state)
            checks = nomination_checks(
                response.get("content"),
                specification,
                valid_sources,
                valid_options,
                excluded_options,
                require_complete=specification.nomination_coverage == "complete",
            )
        if not checks:
            return cast(list[dict[str, Any]], json.loads(response["content"])["candidates"])
        if attempt == 1:
            failure = failed_checks_outcome(checks)
            ports.records.record("output.invalid", failure)
            raise AgentStepFailed(failure)
        messages.append(repair_message(response.get("content"), checks))
    raise AgentStepFailed("output-invalid")


def _load_candidate_pool(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
) -> None:
    if state.get("agentCandidatePoolLoaded") is True:
        return
    if _tool_calls_used(state, definition) >= specification.budgets.tool_calls:
        _budget_stop(state, ports)
    state["toolCallsUsed"] = _tool_calls_used(state, definition) + 1
    try:
        candidates(state, definition, cast(Ports, _WorkflowPorts(ports.tools)))
    except ContentFreeError as error:
        if error.code == "budget-exhausted":
            _set_budget_stop(state)
        raise AgentStepFailed(error.code) from None
    state["agentCandidateRecords"] = deepcopy(state["candidateRecords"])
    state["agentCandidateOptions"] = deepcopy(state["options"])
    state["agentCandidatePoolLoaded"] = True
    _add_sources(state, state["candidateRecords"])


class _WorkflowPorts:
    """Expose the gateway tool port to the standard candidate-provider step."""

    def __init__(self, tools: AgentToolPort) -> None:
        self.tools = tools


def _candidate_option_ids(state: dict[str, Any]) -> set[str]:
    pool = state.get("agentCandidateOptions")
    if not isinstance(pool, list):
        raise AgentStepFailed("output-invalid")
    option_ids = [item.get("optionId") for item in pool if isinstance(item, dict)]
    if len(option_ids) != len(pool) or any(not isinstance(item, str) for item in option_ids):
        raise AgentStepFailed("output-invalid")
    if len(set(option_ids)) != len(option_ids):
        raise AgentStepFailed("output-invalid")
    return {str(option_id) for option_id in option_ids}


def _apply_nominations(
    state: dict[str, Any], option_ids: list[str], *, append: bool = False
) -> None:
    pool_records = state["agentCandidateRecords"]
    pool_options = state["agentCandidateOptions"]
    records_by_id = {
        record["fields"]["optionId"]: record
        for record in pool_records
        if isinstance(record, dict)
        and isinstance(record.get("fields"), dict)
        and isinstance(record["fields"].get("optionId"), str)
    }
    options_by_id = {option["optionId"]: option for option in pool_options}
    try:
        selected_records = [records_by_id[option_id] for option_id in option_ids]
        selected_options = [options_by_id[option_id] for option_id in option_ids]
    except KeyError:
        raise AgentStepFailed("output-invalid") from None
    if append:
        state["candidateRecords"].extend(deepcopy(selected_records))
        state["options"].extend(deepcopy(selected_options))
    else:
        state["candidateRecords"] = deepcopy(selected_records)
        state["options"] = deepcopy(selected_options)


def explore(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
    *,
    data: object,
) -> list[str]:
    """Explore with manifest tools and nominate options under sections 4.4 and 4.6."""
    _add_sources(state, state.get("records"))
    if isinstance(data, dict):
        first_data = {
            **data,
            "records": state.get("records", []),
            "objectIds": state.get("objectIds", []),
        }
    else:
        first_data = {
            "records": state.get("records", []),
            "objectIds": state.get("objectIds", []),
            "trigger": data,
        }
    messages = assemble(specification.prompt_text, first_data)
    configured_tools = declarations(specification, ports.tool_declarations)
    interaction_hashes: list[str] = []
    _do_exploration(
        state, definition, specification, ports, messages, configured_tools, interaction_hashes
    )
    nominations = _nomination_call(
        state,
        definition,
        specification,
        ports,
        messages,
        interaction_hashes,
        load_candidates=True,
    )
    _apply_nominations(state, [item["optionId"] for item in nominations])
    state["agentNominations"] = deepcopy(nominations)
    state["agentRoundActive"] = False
    return interaction_hashes


def second_round(
    state: dict[str, Any],
    definition: WorkflowDefinition,
    specification: AgentSpecification,
    ports: AgentStepPorts,
) -> list[str]:
    """Nominate on the configured trigger and enforce round budgets, sections 4.4 and 4.12."""
    evaluated_options = state.get("options", [])
    budget_use = state.get("budgetUse")
    rounds_used = budget_use.get("rounds", 0) if isinstance(budget_use, dict) else 0
    if (
        "no_feasible_option" not in specification.second_round_triggers
        or not isinstance(evaluated_options, list)
        or not evaluated_options
        or any(
            not isinstance(option, dict) or option.get("feasible") is not False
            for option in evaluated_options
        )
        or state.get("budgetStop") is not None
        or not isinstance(rounds_used, int)
        or isinstance(rounds_used, bool)
    ):
        return []
    excluded_options = {
        option["optionId"]
        for option in evaluated_options
        if isinstance(option, dict) and isinstance(option.get("optionId"), str)
    }
    if not (_candidate_option_ids(state) - excluded_options):
        state["agentRoundActive"] = False
        return []
    if rounds_used >= specification.budgets.rounds:
        _budget_stop(state, ports)
    rule_results = [
        {
            "optionId": option.get("optionId"),
            "feasible": option.get("feasible"),
            "reasonCodes": [
                result.get("reason")
                for result in option.get("ruleResults", [])
                if isinstance(result, dict) and isinstance(result.get("reason"), str)
            ],
        }
        for option in state.get("options", [])
        if isinstance(option, dict)
    ]
    messages = assemble(
        specification.prompt_text,
        {
            "records": state.get("records", []),
            "objectIds": state.get("objectIds", []),
            "evaluatedOptions": rule_results,
        },
    )
    interaction_hashes: list[str] = []
    nominations = _nomination_call(
        state,
        definition,
        specification,
        ports,
        messages,
        interaction_hashes,
        load_candidates=False,
        excluded_options=excluded_options,
    )
    _apply_nominations(
        state,
        [item["optionId"] for item in nominations],
        append=True,
    )
    saved_nominations = state.setdefault("agentNominations", [])
    if not isinstance(saved_nominations, list):
        raise AgentStepFailed("output-invalid")
    saved_nominations.extend(deepcopy(nominations))
    state["agentRoundActive"] = False
    return interaction_hashes
