"""Deterministic rules-only workflow steps under sections 4.4 and 4.9."""

import math
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Protocol

from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code
from critical_path.security.labels import DataClass, Label, combine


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


@dataclass(frozen=True)
class RunInput:
    """Identity and released configuration of a run under section 4.4."""

    run_id: str
    case_id: str
    subject_object_ids: list[str]
    workflow: WorkflowDefinition
    decision_type: str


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
    """Outcome and trace of a rules-only run under section 4.4."""

    outcome: str
    proposal: dict[str, Any] | None
    input_snapshot_hash: str | None
    trace: list[TraceStep]


def initial_state(run_input: RunInput) -> dict[str, Any]:
    """Prepare a JSON-compatible message for the workflow under section 4.15."""
    return {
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


def context(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Read and label the input snapshot under sections 4.4 and 4.13."""
    records: list[dict[str, Any]] = []
    hashes: list[str] = []
    for tool in definition.context_tools:
        result = ports.tools.invoke(tool, {"objectIds": list(state["objectIds"])})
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
    options = deepcopy(state["options"])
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
    state["rankingObjective"] = answer["rankingObjective"]
    state["ruleSets"] = answer["ruleSets"]
    return []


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


def validate(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Reject ungrounded values and non-calculated origins under sections 4.4 and 4.14."""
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
        "citations": [],
        "inputSnapshot": {"hash": state["snapshotHash"], "baseVersions": state["baseVersions"]},
        "rankingObjective": state["rankingObjective"],
        "versions": {
            "decisionType": state["decisionType"],
            "workflow": reference(definition),
            "ruleSets": state["ruleSets"],
        },
        "searchComplete": True,
    }
    state["proposal"] = ports.submitter.submit(proposal)
    state["outcome"] = (
        "proposal"
        if any(option["feasible"] for option in state["options"])
        else "no-supported-option"
    )
    return []


STEPS = (context, candidates, rank, act, explain, validate, submit)


def steps(definition: WorkflowDefinition) -> tuple[Any, ...]:
    """Include the optional act step only for configured workflows under section 4.4."""
    return STEPS if definition.action is not None else tuple(step for step in STEPS if step != act)


def execute_step(
    step: Any, state: dict[str, Any], definition: WorkflowDefinition, ports: Ports
) -> None:
    """Record a content-free trace and stop on port errors under section 4.4."""
    start = utc_timestamp(datetime.now(UTC))
    clock = perf_counter()
    hashes: list[str] = []
    outcome = "ok"
    try:
        hashes = step(state, definition, ports)
        outcome = state.pop("_stepOutcome", "ok")
    except ContentFreeError as exc:
        outcome = exc.code
        state["outcome"] = outcome
    except (KeyError, TypeError, ValueError, IndexError):
        outcome = "output-invalid"
        state["outcome"] = outcome
    state["trace"].append(
        {
            "name": step.__name__,
            "start": start,
            "duration_ms": (perf_counter() - clock) * 1000,
            "outcome": outcome,
            "evidence_hashes": hashes,
        }
    )


def result_from_state(state: dict[str, Any]) -> RunResult:
    """Return the terminal outcome and trace under section 4.4."""
    return RunResult(
        outcome=state["outcome"],
        proposal=state["proposal"],
        input_snapshot_hash=state["snapshotHash"],
        trace=[TraceStep(**item) for item in state["trace"]],
    )


def run_steps(run_input: RunInput, ports: Ports) -> RunResult:
    """Run the same plain steps without Agent Framework under section 4.9."""
    state = initial_state(run_input)
    for step in steps(run_input.workflow):
        execute_step(step, state, run_input.workflow, ports)
        if state["outcome"] is not None:
            break
    return result_from_state(state)
