"""Deterministic rules-only workflow steps under sections 4.4 and 4.9."""

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Protocol

from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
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


@dataclass(frozen=True)
class Ports:
    """Services available to the workflow under section 4.15."""

    tools: ToolPort
    rules: RulesPort
    snapshots: SnapshotPort
    submitter: SubmitPort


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
        records.extend(result["records"])
        hashes.append(result["resultHash"])
    labels = [
        Label(DataClass[record["dataClass"]], frozenset(record["restrictions"]))
        for record in records
    ]
    label = combine(labels) if labels else Label(DataClass.DC1, frozenset())
    snapshot_hash = ports.snapshots.store(
        {"records": records},
        {"dataClass": label.data_class.name, "restrictions": sorted(label.restrictions)},
    )
    state["records"] = records
    state["snapshotHash"] = snapshot_hash
    state["baseVersions"] = [
        {"object": record["sourceId"], "version": record["sourceVersion"]}
        for record in records
        if record["sourceId"] in state["objectIds"]
    ]
    hashes.append(snapshot_hash)
    return hashes


def candidates(state: dict[str, Any], definition: WorkflowDefinition, ports: Ports) -> list[str]:
    """Nominate every provider record with calculated values under section 4.9."""
    result = ports.tools.invoke(
        definition.candidate_provider, {"objectIds": list(state["objectIds"])}
    )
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
    answer = ports.rules.rank(state["options"], state["records"])
    evaluations = {item["optionId"]: item for item in answer["evaluations"]}
    ranking = {item["optionId"]: item for item in answer["ranking"]}
    ids = [option["optionId"] for option in state["options"]]
    if (
        not ids
        or len(set(ids)) != len(ids)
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
    for option in state["options"]:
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
                or number != record["fields"][value["name"]]
                or isinstance(record["fields"][value["name"]], bool)
            ):
                raise ContentFreeError("output-invalid")
        if option["rationale"]["origin"] != "calculated" or option["rationale"]["citations"]:
            raise ContentFreeError("output-invalid")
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


STEPS = (context, candidates, rank, explain, validate, submit)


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
    except ContentFreeError as exc:
        outcome = exc.code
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
    for step in STEPS:
        execute_step(step, state, run_input.workflow, ports)
        if state["outcome"] is not None:
            break
    return result_from_state(state)
