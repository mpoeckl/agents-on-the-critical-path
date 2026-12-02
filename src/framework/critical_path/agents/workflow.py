"""Rules-only and bounded-agent workflow steps under sections 4.4 and 4.9."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import perf_counter
from typing import TYPE_CHECKING, Any, Literal, Protocol

from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code
from critical_path.security.labels import DataClass, Label, combine

if TYPE_CHECKING:
    from critical_path.agents.agent_step import AgentStepPorts
    from critical_path.agents.explanation import ExcerptPort
    from critical_path.agents.specifications import AgentSpecification


class ToolPort(Protocol):
    """Invoke tools through the gateway under section 4.6."""

    def invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]: ...


class RulesPort(Protocol):
    """Evaluate and rank candidates under section 4.7."""

    def rank(
        self, options: list[dict[str, Any]], records: list[dict[str, Any]]
    ) -> dict[str, Any]: ...


class SnapshotPort(Protocol):
    """Store the labelled input snapshot under section 4.4."""

    def store(self, content: dict[str, Any], label: dict[str, Any]) -> str: ...


class SubmitPort(Protocol):
    """Submit a proposal to the decision service under section 4.4."""

    def submit(self, proposal: dict[str, Any]) -> dict[str, Any]: ...


class ActionPort(Protocol):
    """Request a non-binding action under sections 4.4 and 5.5."""

    def request(
        self, option_id: str, parameters: dict[str, Any], validity_seconds: int
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Ports:
    """Services available to the workflow under section 4.15."""

    tools: ToolPort
    rules: RulesPort
    snapshots: SnapshotPort
    submitter: SubmitPort
    actions: ActionPort | None = None
    agent: AgentStepPorts | None = None
    excerpts: ExcerptPort | None = None
    specification: AgentSpecification | None = None
    on_agent_failure: Literal["fallback", "escalate", "stop"] = "stop"


@dataclass(frozen=True)
class RunInput:
    """Identity and released configuration of a run under section 4.4."""

    run_id: str
    case_id: str
    subject_object_ids: list[str]
    workflow: WorkflowDefinition
    decision_type: str
    trigger: object = None
    run_started_at: str | None = None


@dataclass(frozen=True)
class TraceStep:
    """Content-free step trace under section 4.4."""

    name: str
    start: str
    duration_ms: float
    outcome: str
    evidence_hashes: list[str]


@dataclass(frozen=True)
class RunResult:
    """Outcome, trace and retrieved evidence of a run under section 4.4."""

    outcome: str
    proposal: dict[str, Any] | None
    input_snapshot_hash: str | None
    trace: list[TraceStep]
    retrieved: list[dict[str, Any]] = field(default_factory=list)
    excerpts: list[dict[str, Any]] = field(default_factory=list)
    fallback_cause: str | None = None


def initial_state(run_input: RunInput) -> dict[str, Any]:
    """Prepare a JSON-compatible message for the workflow under section 4.15."""
    state: dict[str, Any] = {
        "runId": run_input.run_id,
        "caseId": run_input.case_id,
        "objectIds": list(run_input.subject_object_ids),
        "decisionType": run_input.decision_type,
        "workflow": reference(run_input.workflow),
        "trace": [],
        "snapshotHash": None,
        "proposal": None,
        "outcome": None,
    }
    if run_input.workflow.agent is not None:
        state.update(
            runStartedAt=run_input.run_started_at or utc_timestamp(datetime.now(UTC)),
            trigger=deepcopy(run_input.trigger),
            budgetUse={"rounds": 0, "tokens": 0, "modelCalls": 0},
            retrieved=[],
            citations=[],
            searchComplete=True,
        )
    return state


def context(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Read and label the input snapshot under sections 4.4 and 4.13."""
    records: list[dict[str, Any]] = []
    hashes: list[str] = []
    for tool in definition.context_tools:
        try:
            result = ports.tools.invoke(tool, {"objectIds": list(state["objectIds"])})
        except ContentFreeError as error:
            if definition.agent is None or error.code != "budget-exhausted":
                raise
            state["budgetStop"] = "budget-exhausted"
            state["searchComplete"] = False
            state["_stepOutcome"] = "budget-exhausted"
            break
        if result["tool"] != tool:
            raise ContentFreeError("output-invalid")
        records.extend(result["records"])
        hashes.append(result["resultHash"])
    labels = [
        Label(DataClass[record["dataClass"]], frozenset(record["restrictions"]))
        for record in records
    ]
    label = combine(labels) if labels else Label(DataClass.DC1, frozenset())
    base_versions: dict[str, str] = {}
    for record in records:
        object_id, version = record["sourceId"], record["sourceVersion"]
        if object_id in state["objectIds"]:
            if object_id in base_versions and base_versions[object_id] != version:
                raise ContentFreeError("source-ambiguous")
            base_versions[object_id] = version
    snapshot_hash = ports.snapshots.store(
        {"records": records},
        {"dataClass": label.data_class.name, "restrictions": sorted(label.restrictions)},
    )
    state["records"] = records
    if definition.agent is not None:
        state["retrieved"] = deepcopy(records)
    state["snapshotHash"] = snapshot_hash
    state["baseVersions"] = [
        {"object": object_id, "version": version} for object_id, version in base_versions.items()
    ]
    hashes.append(snapshot_hash)
    return hashes


def candidates(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Nominate every provider record with calculated values under section 4.9."""
    result = ports.tools.invoke(
        definition.candidate_provider, {"objectIds": list(state["objectIds"])}
    )
    if result["tool"] != definition.candidate_provider:
        raise ContentFreeError("output-invalid")
    state["candidateRecords"] = result["records"]
    state["options"] = [
        {
            "optionId": record["fields"]["optionId"],
            "values": [
                {
                    "name": name,
                    "value": value,
                    "origin": "calculated",
                    "source": definition.candidate_provider,
                    "sourceVersion": record["sourceVersion"],
                }
                for name, value in record["fields"].items()
                if name != "optionId"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
                and (not isinstance(value, float) or math.isfinite(value))
            ],
        }
        for record in result["records"]
    ]
    return [result["resultHash"]]


def rank(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Use authoritative evaluation and ranking under sections 4.4 and 4.7."""
    options = [
        {"optionId": option["optionId"], "values": deepcopy(option["values"])}
        for option in state["options"]
    ]
    for option, record in zip(options, state["candidateRecords"], strict=True):
        for value in option["values"]:
            value["retrievedAt"] = record["retrievedAt"]
    answer = ports.rules.rank(options, deepcopy(state["records"]))
    evaluations = {item["optionId"]: item for item in answer["evaluations"]}
    ranking = {item["optionId"]: item for item in answer["ranking"]}
    ids = [option["optionId"] for option in state["options"]]
    if (
        len(set(ids)) != len(ids)
        or len(evaluations) != len(answer["evaluations"])
        or len(ranking) != len(answer["ranking"])
        or set(ids) != set(evaluations)
        or set(ids) != set(ranking)
    ):
        raise ContentFreeError("output-invalid")
    for option in state["options"]:
        evaluation = evaluations[option["optionId"]]
        position = ranking[option["optionId"]]
        option.update(
            feasible=evaluation["feasible"],
            rank=position["rank"],
            ruleResults=evaluation["ruleResults"],
        )
        if not option["feasible"]:
            option["reason"] = position["reason"]
        else:
            option.pop("reason", None)
    state["rankingObjective"] = answer["rankingObjective"]
    state["ruleSets"] = answer["ruleSets"]
    return []


def _agent_configuration(
    definition: WorkflowDefinition, ports: Ports
) -> tuple[AgentSpecification, AgentStepPorts]:
    if (
        ports.agent is None
        or ports.specification is None
        or ports.excerpts is None
        or definition.agent != f"{ports.specification.agent}@{ports.specification.version}"
        or ports.on_agent_failure not in {"fallback", "escalate", "stop"}
    ):
        raise ContentFreeError("output-invalid")
    return ports.specification, ports.agent


def _bind_agent_state(state: dict[str, Any], agent: AgentStepPorts) -> None:
    bind = getattr(agent.model, "bind_state", None)
    if bind is not None:
        bind(state)


def _record_model(state: dict[str, Any], agent: AgentStepPorts, hashes: list[str]) -> None:
    model_for = getattr(agent.model, "model_for", None)
    if hashes and model_for is not None:
        model = model_for(hashes[-1])
        if isinstance(model, str) and model:
            state["model"] = model


def explore(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Explore and nominate provider-backed options under section 4.4."""
    from critical_path.agents.agent_step import explore as agent_explore

    if state.get("budgetStop") == "budget-exhausted":
        state["candidateRecords"] = []
        state["options"] = []
        return []
    specification, agent = _agent_configuration(definition, ports)
    _bind_agent_state(state, agent)
    hashes = agent_explore(state, definition, specification, agent, data=state["trigger"])
    _record_model(state, agent, hashes)
    return hashes


def second_round(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Evaluate additional nominations only on a defined trigger under section 4.4."""
    from critical_path.agents.agent_step import second_round as agent_second_round

    if state.get("agentFallback") or state.get("agentEscalated"):
        return []
    specification, agent = _agent_configuration(definition, ports)
    _bind_agent_state(state, agent)
    before = len(state["options"])
    hashes = agent_second_round(state, definition, specification, agent)
    if len(state["options"]) != before:
        rank(state, definition, ports)
        _record_model(state, agent, hashes)
    return hashes


def explain(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Name each deterministic rule result using a fixed template under section 4.9."""
    for option in state["options"]:
        parts = [
            f"{item['rule']}: {item['result']}"
            + (f" ({item['reason']})" if "reason" in item else "")
            for item in option["ruleResults"]
        ]
        option["rationale"] = {
            "text": "; ".join(parts) or "No rule results",
            "origin": "calculated",
            "citations": [],
        }
    return []


def agent_explain(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Explain the authoritative ranking with citations under sections 4.4 and 4.14."""
    from critical_path.agents.explanation import explain_with_agent

    if state.get("agentFallback") or state.get("agentEscalated"):
        return explain(state, definition, ports)
    specification, agent = _agent_configuration(definition, ports)
    _bind_agent_state(state, agent)
    if ports.excerpts is None:
        raise ContentFreeError("output-invalid")
    hashes = explain_with_agent(state, definition, specification, agent, excerpts=ports.excerpts)
    if state.get("budgetStop") == "budget-exhausted":
        state["_stepOutcome"] = "budget-exhausted"
    elif any(option.get("rationale", {}).get("origin") == "ai" for option in state["options"]):
        _record_model(state, agent, hashes)
    return hashes


def validate(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Reject ungrounded values and non-calculated origins under sections 4.4 and 4.14."""
    if definition.agent is not None:
        from critical_path.agents.explanation import validate_agent_options

        validate_agent_options(state, definition)
    else:
        _validate_options(state, definition, rationale=True)
    return []


def _validate_options(
    state: dict[str, Any], definition: WorkflowDefinition, *, rationale: bool
) -> None:
    if (
        not isinstance(state["rankingObjective"], str)
        or not state["rankingObjective"]
        or not isinstance(state["ruleSets"], list)
        or any(not isinstance(item, str) or not item for item in state["ruleSets"])
    ):
        raise ContentFreeError("output-invalid")
    for option in state["options"]:
        if (
            not isinstance(option["optionId"], str)
            or not option["optionId"]
            or not isinstance(option["feasible"], bool)
            or (
                option["feasible"]
                and (
                    not isinstance(option["rank"], int)
                    or isinstance(option["rank"], bool)
                    or option["rank"] < 1
                )
            )
            or (
                not option["feasible"]
                and (option["rank"] is not None or not is_outcome_code(option["reason"]))
            )
            or not isinstance(option["ruleResults"], list)
        ):
            raise ContentFreeError("output-invalid")
        for rule in option["ruleResults"]:
            if (
                not isinstance(rule, dict)
                or set(rule) - {"ruleSet", "rule", "result", "reason"}
                or not isinstance(rule.get("ruleSet"), str)
                or not rule["ruleSet"]
                or not isinstance(rule.get("rule"), str)
                or not rule["rule"]
                or rule.get("result") not in {"pass", "warning", "fail", "not_assessed"}
                or (rule["result"] != "pass" and not is_outcome_code(rule.get("reason")))
                or ("reason" in rule and not is_outcome_code(rule["reason"]))
            ):
                raise ContentFreeError("output-invalid")
        matching = [
            record
            for record in state["candidateRecords"]
            if record["fields"]["optionId"] == option["optionId"]
        ]
        if len(matching) != 1:
            raise ContentFreeError("output-invalid")
        record = matching[0]
        for value in option["values"]:
            number = value["value"]
            if (
                value["origin"] != "calculated"
                or value["source"] != definition.candidate_provider
                or value["sourceVersion"] != record["sourceVersion"]
                or value["name"] == "optionId"
                or value["name"] not in record["fields"]
                or isinstance(number, bool)
                or not isinstance(number, (int, float))
                or (isinstance(number, float) and not math.isfinite(number))
                or number != record["fields"][value["name"]]
                or isinstance(record["fields"][value["name"]], bool)
            ):
                raise ContentFreeError("output-invalid")
        if rationale and (
            not isinstance(option["rationale"]["text"], str)
            or not option["rationale"]["text"]
            or option["rationale"]["origin"] != "calculated"
            or option["rationale"]["citations"] != []
        ):
            raise ContentFreeError("output-invalid")


def act(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Request the first-ranked action only after the limits pass, sections 4.4 and 5.5."""
    action = definition.action
    if action is None:
        return []
    if ports.actions is None:
        state["_stepOutcome"] = "actions-disabled"
        return []
    _validate_options(state, definition, rationale=False)
    feasible = [option for option in state["options"] if option["feasible"]]
    if not feasible:
        state["_stepOutcome"] = "no-ranked-option"
        return []
    first = [option for option in feasible if option["rank"] == 1]
    if not first:
        state["_stepOutcome"] = "no-ranked-option"
        return []
    if len(first) > 1:
        raise ContentFreeError("output-invalid")
    option = first[0]
    limits = action.limits_rule_set
    if not isinstance(limits, str) or not limits:
        state["_stepOutcome"] = "limits-not-passed"
        return []
    references = [
        item
        for item in state["ruleSets"]
        if item == limits or ("@" not in limits and item.startswith(limits + "@"))
    ]
    if len(references) != 1:
        state["_stepOutcome"] = "limits-not-passed"
        return []
    results = [rule for rule in option["ruleResults"] if rule["ruleSet"] == references[0]]
    if not results or any(rule["result"] != "pass" for rule in results):
        state["_stepOutcome"] = "limits-not-passed"
        return []
    values = {value["name"]: value["value"] for value in option["values"]}
    if len(values) != len(option["values"]):
        raise ContentFreeError("output-invalid")
    try:
        parameters = {name: values[source] for name, source in action.parameters.items()}
    except KeyError:
        raise ContentFreeError("output-invalid") from None
    response = ports.actions.request(option["optionId"], parameters, action.validity_seconds)
    if (
        not isinstance(response, dict)
        or (
            response.get("outcome") == "requested"
            and (not isinstance(response.get("actionId"), str) or not response["actionId"])
        )
        or response.get("outcome") not in {"requested", "r3-off"}
    ):
        raise ContentFreeError("output-invalid")
    state["_stepOutcome"] = response["outcome"]
    return []


def submit(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Submit even an unsupported proposal for escalation under section 4.4."""
    proposal = {
        "options": state["options"],
        "citations": state.get("citations", []),
        "inputSnapshot": {"hash": state["snapshotHash"], "baseVersions": state["baseVersions"]},
        "rankingObjective": state["rankingObjective"],
        "versions": {
            "decisionType": state["decisionType"],
            "workflow": reference(definition),
            "ruleSets": state["ruleSets"],
        },
        "searchComplete": state.get("searchComplete", True),
    }
    if definition.agent is not None:
        specification, _ = _agent_configuration(definition, ports)
        proposal["versions"]["agent"] = definition.agent
        proposal["versions"]["prompt"] = specification.prompt
        if state.get("model"):
            proposal["versions"]["model"] = state["model"]
    state["proposal"] = ports.submitter.submit(proposal)
    state["outcome"] = (
        ("proposal" if proposal["searchComplete"] else "proposal-incomplete")
        if any(option["feasible"] for option in state["options"])
        else "no-supported-option"
    )
    return []


STEPS = (context, candidates, rank, act, explain, validate, submit)
AGENT_STEPS = (context, explore, rank, second_round, act, agent_explain, validate, submit)


def steps(definition: WorkflowDefinition) -> tuple[Any, ...]:
    """Include the optional act step only for configured workflows under section 4.4."""
    selected = AGENT_STEPS if definition.agent is not None else STEPS
    if definition.action is not None:
        return selected
    return tuple(step for step in selected if step != act)


def _agent_failure(
    step: Any, state: dict[str, Any], definition: WorkflowDefinition, ports: Ports, code: str
) -> None:
    if code == "budget-exhausted":
        state["searchComplete"] = False
        if step == explore:
            state["options"] = []
            state["candidateRecords"] = []
        if step == agent_explain:
            explain(state, definition, ports)
            state["citations"] = []
        return
    if ports.on_agent_failure == "stop":
        state["outcome"] = code
        return
    if ports.on_agent_failure == "escalate":
        state["agentEscalated"] = True
        state["searchComplete"] = False
        state["options"] = []
        state["candidateRecords"] = []
        state["citations"] = []
        state.pop("model", None)
        return
    if ports.on_agent_failure != "fallback":
        raise ContentFreeError("output-invalid")
    state["fallbackCause"] = code
    state["agentFallback"] = True
    state["citations"] = []
    if step == agent_explain:
        explain(state, definition, ports)
        return
    state.pop("model", None)
    if state.get("agentCandidatePoolLoaded"):
        state["options"] = deepcopy(state["agentCandidateOptions"])
        state["candidateRecords"] = deepcopy(state["agentCandidateRecords"])
    else:
        try:
            candidates(state, definition, ports)
        except ContentFreeError as error:
            if error.code != "budget-exhausted":
                raise
            state["budgetStop"] = "budget-exhausted"
            state["searchComplete"] = False
            if step == explore:
                state["options"] = []
                state["candidateRecords"] = []
            return
    if step == second_round:
        rank(state, definition, ports)


def execute_step(
    step: Any, state: dict[str, Any], definition: WorkflowDefinition, ports: Ports
) -> None:
    """Record a content-free trace and stop on port errors under section 4.4."""
    start = utc_timestamp(datetime.now(UTC))
    clock = perf_counter()
    hashes: list[str] = []
    outcome = "ok"
    previous = (
        (deepcopy(state.get("options", [])), deepcopy(state.get("candidateRecords", [])))
        if step == second_round
        else None
    )
    try:
        hashes = step(state, definition, ports)
        outcome = state.pop("_stepOutcome", "ok")
    except ContentFreeError as exc:
        from critical_path.agents.agent_step import AgentStepFailed

        outcome = exc.code
        if isinstance(exc, AgentStepFailed) and step in {explore, second_round, agent_explain}:
            if previous is not None:
                state["options"], state["candidateRecords"] = previous
            try:
                _agent_failure(step, state, definition, ports, outcome)
            except ContentFreeError as failure:
                state["outcome"] = failure.code
            except (KeyError, TypeError, ValueError, IndexError):
                state["outcome"] = "output-invalid"
        else:
            state["outcome"] = outcome
    except (KeyError, TypeError, ValueError, IndexError):
        outcome = "output-invalid"
        state["outcome"] = outcome
    state["trace"].append(
        {
            "name": "explain" if step == agent_explain else step.__name__,
            "start": start,
            "duration_ms": (perf_counter() - clock) * 1000,
            "outcome": outcome,
            "evidence_hashes": hashes,
        }
    )


def result_from_state(state: dict[str, Any]) -> RunResult:
    """Return the terminal outcome and trace under section 4.4."""
    retrieved = [
        {"source": record["sourceId"], "version": record["sourceVersion"]}
        for record in state.get("retrieved", [])
        if isinstance(record, dict)
        and isinstance(record.get("sourceId"), str)
        and isinstance(record.get("sourceVersion"), str)
    ]
    return RunResult(
        outcome=state["outcome"],
        proposal=state["proposal"],
        input_snapshot_hash=state["snapshotHash"],
        trace=[TraceStep(**item) for item in state["trace"]],
        retrieved=retrieved,
        excerpts=[
            {"source": citation["source"], "hash": citation["hash"]}
            for citation in state.get("citations", [])
        ],
        fallback_cause=state.get("fallbackCause"),
    )


def run_steps(run_input: RunInput, ports: Ports) -> RunResult:
    """Run the same plain steps without Agent Framework under section 4.9."""
    state = initial_state(run_input)
    for step in steps(run_input.workflow):
        execute_step(step, state, run_input.workflow, ports)
        if state["outcome"] is not None:
            break
    return result_from_state(state)
