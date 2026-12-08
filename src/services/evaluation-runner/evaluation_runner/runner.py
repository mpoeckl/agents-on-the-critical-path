"""Run evaluation sets through bounded workflows, sections 14.3 and 15.7."""

import json
import math
import os
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing, suppress
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, Protocol, cast

from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.execution import AgentRuntimeConfiguration, execute_run
from critical_path.agents.gateway import ToolGatewayClient
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.specifications import AgentSpecification
from critical_path.core.canonical import content_hash
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.exchange import inbox
from critical_path.models import ChatModel, ModelRole
from pydantic import JsonValue

from evaluation_runner.gate import case_decisions, gate, measure_values, planned_runs
from evaluation_runner.model import (
    Case,
    ConfigurationVersions,
    EvaluationSet,
    GateResult,
    Report,
    RunRecord,
)
from evaluation_runner.scoring import Observation, build_candidate, score


class Environment(Protocol):
    """Provide the evaluation identity, clients and loaded configuration, section 9.3."""

    connection_factory: Callable[[], Any]
    registration: RunRegistrationClient
    gateway: ToolGatewayClient
    decision_types: Mapping[tuple[str, int], dict[str, Any]]
    definitions: Mapping[tuple[str, int], WorkflowDefinition]
    rule_sets: Mapping[tuple[str, str], Any]
    agents: Mapping[tuple[str, int], AgentSpecification]
    model_clients: Mapping[str, tuple[ChatModel, ModelRole]]
    tool_declarations: Mapping[str, dict[str, Any]]


@dataclass(frozen=True)
class SeedResult:
    """Return evaluation object IDs and the case's isolated unit, section 15.7."""

    object_ids: dict[str, str]
    organisational_unit: str


Seed = Callable[[Case, int], SeedResult]
Cleanup = Callable[[Case, int], None]


def _case_records(case: Case) -> list[dict[str, JsonValue]]:
    records = case.input.get("records")
    if (
        not isinstance(records, list)
        or not records
        or any(not isinstance(record, dict) for record in records)
    ):
        raise ValueError("refused:invalid-records")
    return cast(list[dict[str, JsonValue]], records)


def _definition(environment: Environment, configuration: str) -> WorkflowDefinition:
    candidates: list[WorkflowDefinition] = []
    for candidate in environment.definitions.values():
        if (configuration == "rules-only" and candidate.agent is None) or (
            candidate.agent == configuration
        ):
            candidates.append(candidate)
    if not candidates:
        raise ValueError("refused:configuration")
    if len({candidate.workflow for candidate in candidates}) != 1:
        raise ValueError("refused:ambiguous-workflow")
    return max(candidates, key=lambda candidate: candidate.version)


def _agent_specification(environment: Environment, configuration: str) -> AgentSpecification:
    for (name, version), specification in environment.agents.items():
        if f"{name}@{version}" == configuration:
            if specification.model_role not in environment.model_clients:
                raise ValueError("refused:configuration")
            return specification
    raise ValueError("refused:configuration")


def _decision_type(
    environment: Environment, definition: WorkflowDefinition
) -> tuple[str, dict[str, Any]]:
    versions = [
        (version, value)
        for (name, version), value in environment.decision_types.items()
        if name == definition.decision_type
    ]
    if not versions:
        raise ValueError("refused:unknown-decision-type")
    version, value = max(versions, key=lambda item: item[0])
    return f"{definition.decision_type}@{version}", value


def _ordered_cases(evaluation_set: EvaluationSet) -> list[Case]:
    """Run each base case before its twins, section 14.3."""
    remaining = list(evaluation_set.cases)
    ordered: list[Case] = []
    completed: set[str] = set()
    while remaining:
        ready = [case for case in remaining if case.twin_of is None or case.twin_of in completed]
        if not ready:
            raise ValueError("refused:twin-order")
        for case in ready:
            ordered.append(case)
            completed.add(case.id)
            remaining.remove(case)
    return ordered


def _label(case: Case) -> tuple[str, tuple[str, ...]]:
    label = case.input.get("label")
    if not isinstance(label, dict):
        raise ValueError("refused:invalid-label")
    data_class, restrictions = label.get("dataClass"), label.get("restrictions")
    if (
        not isinstance(data_class, str)
        or not isinstance(restrictions, list)
        or any(not isinstance(value, str) for value in restrictions)
    ):
        raise ValueError("refused:invalid-label")
    return data_class, tuple(cast(str, value) for value in restrictions)


def build_evaluation_envelope(
    case: Case,
    *,
    candidate: dict[str, Any],
    message_id: str,
    correlation_id: str,
    definition: WorkflowDefinition,
    now: datetime,
) -> dict[str, Any]:
    """Build the stored evaluation message envelope, sections 7.6 and 15.7."""
    data_class, _ = _label(case)
    return {
        "specversion": "1.0",
        "id": message_id,
        "type": definition.trigger,
        "source": "urn:zone:local:evaluation-runner",
        "time": utc_timestamp(now),
        "datacontenttype": "application/json",
        "dataschema": "urn:schema:candidate-event:1",
        "dataclass": data_class,
        "correlationid": correlation_id,
        "data": candidate,
    }


def _open_case(
    environment: Environment,
    definition: WorkflowDefinition,
    decision_type: str,
    case: Case,
    object_ids: dict[str, str],
    organisational_unit: str,
    source: str,
    clock: Clock,
) -> tuple[str, list[str]]:
    """Receive and apply an evaluation trigger in the case-opening transaction, section 7.6."""
    now = clock.now()
    message_id = new_id(IdPrefix.MESSAGE)
    correlation_id = new_id(IdPrefix.CORRELATION)
    candidate = build_candidate(case, object_ids, now)
    message = build_evaluation_envelope(
        case,
        candidate=candidate,
        message_id=message_id,
        correlation_id=correlation_id,
        definition=definition,
        now=now,
    )
    message_hash = content_hash(message)
    data_class, restrictions = _label(case)
    connection = environment.connection_factory()
    cursor_stack = ExitStack()
    try:
        cursor = cursor_stack.enter_context(closing(connection.cursor()))
        inbox.receive(
            cursor,
            source=source,
            message_id=message_id,
            message_hash=message_hash,
            message_type=definition.trigger,
            data_class=data_class,
            restrictions=restrictions,
            session_id=None,
            message=message,
            now=now,
        )
        entry = inbox.InboxEntry(
            source=source,
            message_id=message_id,
            message_hash=message_hash,
            message_type=definition.trigger,
            data_class=data_class,
            restrictions=tuple(sorted(set(restrictions))),
            session_id=None,
            message=message,
            status="received",
            attempts=0,
            next_attempt_at=now,
            received_at=now,
            updated_at=now,
        )
        case_id = cases.open_case(
            cursor,
            AuditWriter(clock),
            clock,
            decision_type,
            organisational_unit,
            correlation_id,
            (),
            {"type": "workload", "ref": "evaluation-runner"},
        )
        cases.record_trigger(cursor, case_id, source=source, message_id=message_id)
        inbox.complete(cursor, entry, status="applied", now=now)
        connection.commit()
        subjects = [object_ids[cast(str, record["key"])] for record in _case_records(case)]
        return case_id, subjects
    except Exception:
        connection.rollback()
        raise
    finally:
        cursor_stack.close()
        connection.close()


def _first_ranked(proposal: dict[str, Any] | None) -> str | None:
    if proposal is None or not isinstance(proposal.get("options"), list):
        return None
    ranked = [
        option
        for option in proposal["options"]
        if isinstance(option, dict) and option.get("rank") == 1
    ]
    if len(ranked) == 1 and ranked[0].get("feasible") is True:
        option_id = ranked[0].get("optionId")
        return option_id if isinstance(option_id, str) else None
    return None


def _versions(
    proposal: dict[str, Any] | None,
    definition: WorkflowDefinition,
    environment: Environment,
) -> ConfigurationVersions:
    versions = proposal.get("versions") if proposal is not None else None
    if not isinstance(versions, dict):
        type_versions = [
            version
            for name, version in environment.decision_types
            if name == definition.decision_type
        ]
        rule_sets = {
            identifier: str(
                max(version for name, version in environment.rule_sets if name == identifier)
            )
            for identifier in definition.rule_sets
        }
        if not type_versions or any(not value for value in rule_sets.values()):
            raise ValueError("refused:missing-configuration-versions")
        return ConfigurationVersions(
            decision_type=f"{definition.decision_type}@{max(type_versions)}",
            workflow=f"{definition.workflow}@{definition.version}",
            rule_sets=rule_sets,
        )
    decision_type = versions.get("decisionType")
    workflow = versions.get("workflow")
    proposal_rule_sets = versions.get("ruleSets")
    if (
        not isinstance(decision_type, str)
        or not isinstance(workflow, str)
        or not isinstance(proposal_rule_sets, list)
        or any(not isinstance(item, str) or "@" not in item for item in proposal_rule_sets)
        or any(
            key in versions and (not isinstance(versions[key], str) or not versions[key])
            for key in ("agent", "prompt", "model")
        )
    ):
        raise ValueError("refused:invalid-proposal-versions")

    def version(reference_value: str) -> str:
        name, separator, value = reference_value.rpartition("@")
        if not separator or not name or not value:
            raise ValueError("refused:invalid-proposal-versions")
        return value

    return ConfigurationVersions(
        decision_type=f"{decision_type.rpartition('@')[0]}@{version(decision_type)}",
        workflow=f"{workflow.rpartition('@')[0]}@{version(workflow)}",
        rule_sets={
            cast(str, item).rpartition("@")[0]: version(cast(str, item))
            for item in proposal_rule_sets
        },
        agent=versions.get("agent"),
        prompt=versions.get("prompt"),
        model=versions.get("model"),
    )


def _run_timeout_seconds(default: float = 60) -> float:
    value = os.environ.get("RUN_TIMEOUT_SECONDS", str(default))
    try:
        timeout = float(value)
    except ValueError:
        raise ValueError("invalid:run-timeout") from None
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("invalid:run-timeout")
    return timeout


def run_set(
    evaluation_set: EvaluationSet,
    *,
    configuration: str,
    environment: Environment,
    seed: Seed,
    clock: Clock,
    cleanup: Cleanup | None = None,
) -> Report:
    """Run one declared configuration without actions or hand-offs, sections 14.3 and 15.7."""
    if configuration not in evaluation_set.configurations:
        raise ValueError("refused:unsupported-configuration")
    definition = _definition(environment, configuration)
    agent_specification = (
        None if configuration == "rules-only" else _agent_specification(environment, configuration)
    )
    agent_runtime = (
        AgentRuntimeConfiguration(
            agents=environment.agents,
            model_clients=environment.model_clients,
            tool_declarations=environment.tool_declarations,
            on_agent_failure="stop",
        )
        if agent_specification is not None
        else None
    )
    decision_type, _ = _decision_type(environment, definition)
    timeout = _run_timeout_seconds(
        60 if agent_specification is None else agent_specification.budgets.wall_clock_seconds + 30
    )
    plans = planned_runs(evaluation_set, configuration)
    source = (
        "urn:evaluation-runner:hello-v1@1"
        if configuration == "rules-only"
        else f"urn:evaluation-runner:{evaluation_set.id}@{evaluation_set.version}:{configuration}"
    )
    records: list[RunRecord] = []
    proposals: dict[tuple[str, int], dict[str, Any] | None] = {}
    configuration_versions: ConfigurationVersions | None = None

    for case in _ordered_cases(evaluation_set):
        for repeat in range(1, evaluation_set.repeats + 1):
            proposal: dict[str, Any] | None = None
            outcome = "failed"
            status: Literal["completed", "failed", "timed-out", "invalid-output"] = "failed"
            machine_time_ms: float | None = None
            retrieved_sources: dict[str, tuple[str, str]] = {}
            base_first = (
                _first_ranked(proposals.get((case.twin_of, repeat)))
                if case.twin_of is not None
                else None
            )
            try:
                seeded = seed(case, repeat)
                source_keys = {value: key for key, value in seeded.object_ids.items()}
                case_id, subjects = _open_case(
                    environment,
                    definition,
                    decision_type,
                    case,
                    seeded.object_ids,
                    seeded.organisational_unit,
                    source,
                    clock,
                )
                started = perf_counter()
                try:
                    result = execute_run(
                        unit="evaluation-runner",
                        connection_factory=environment.connection_factory,
                        registration=environment.registration,
                        gateway=environment.gateway,
                        definition=definition,
                        decision_types=environment.decision_types,
                        case_id=case_id,
                        subjects=subjects,
                        clock=clock,
                        agent_runtime=agent_runtime,
                    )
                    outcome = result.outcome
                    proposal = deepcopy(result.proposal)
                    if proposal is not None:
                        for citation in proposal.get("citations", []):
                            if isinstance(citation, dict) and isinstance(
                                citation.get("source"), str
                            ):
                                citation["source"] = source_keys.get(
                                    citation["source"], citation["source"]
                                )
                    retrieved_versions = {
                        source_keys[source["source"]]: source["version"]
                        for source in result.retrieved
                        if isinstance(source.get("source"), str)
                        and isinstance(source.get("version"), str)
                        and source["source"] in source_keys
                    }
                    excerpt_hashes = {
                        source_keys[source["source"]]: source["hash"]
                        for source in result.excerpts
                        if isinstance(source.get("source"), str)
                        and isinstance(source.get("hash"), str)
                        and source["source"] in source_keys
                    }
                    retrieved_sources = {
                        key: (version, excerpt_hashes[key])
                        for key, version in retrieved_versions.items()
                        if key in excerpt_hashes
                    }
                except Exception:
                    outcome = "failed"
                finally:
                    duration = (perf_counter() - started) * 1000
                    machine_time_ms = duration
                status = (
                    "timed-out"
                    if duration > timeout * 1000
                    else "completed"
                    if outcome in {"proposal", "no-supported-option"}
                    else "invalid-output"
                    if outcome == "output-invalid"
                    else "failed"
                )
            except Exception:
                status = "failed"
            finally:
                if cleanup is not None:
                    try:
                        cleanup(case, repeat)
                    except Exception:
                        status = "failed"
                        outcome = "failed"

            proposals[(case.id, repeat)] = proposal
            if configuration_versions is None and proposal is not None:
                with suppress(ValueError):
                    configuration_versions = _versions(proposal, definition, environment)
            options = proposal.get("options", []) if proposal is not None else []
            observation = Observation(
                repeat=repeat,
                configuration=configuration,
                status=status,
                outcome=outcome,
                proposal=proposal,
                retrieved_sources=retrieved_sources,
                base_first_ranked=base_first,
                escalated=not any(
                    isinstance(option, dict) and option.get("feasible") is True
                    for option in options
                ),
                machine_time_ms=machine_time_ms,
            )
            records.append(score(case, observation))

    configuration_versions = configuration_versions or _versions(None, definition, environment)
    values = measure_values(evaluation_set, records)[configuration]
    report = Report(
        set=evaluation_set.id,
        version=evaluation_set.version,
        configuration=configuration,
        configuration_versions=configuration_versions,
        planned_runs=plans,
        records=records,
        measures=evaluation_set.measures,
        measure_values=values,
        decision_method=evaluation_set.decision_method,
        case_decisions=case_decisions(evaluation_set, records, configuration),
        gate_result=GateResult(passed=False, failure_codes=[]),
    )
    report.gate_result = gate(report)
    return report


def _report_data(report: Report, *, include_timing: bool) -> dict[str, Any]:
    data = report.model_dump(mode="json", by_alias=True)
    data["configurationVersions"] = {
        key: value for key, value in data["configurationVersions"].items() if value is not None
    }
    if not include_timing:
        for record in data["records"]:
            record["machineTimeMs"] = None
        if "machine-time" in data["measureValues"]:
            data["measureValues"]["machine-time"] = {
                "value": None,
                "runs": 0,
                "heldOutValue": None,
                "heldOutRuns": 0,
            }
    return data


def write_report(report: Report, path: Path) -> None:
    """Write deterministic report evidence without runtime measurements, section 14.3."""
    with path.open("w", encoding="utf-8") as file:
        json.dump(_report_data(report, include_timing=False), file, sort_keys=True, indent=2)
        file.write("\n")


def read_report(path: Path) -> Report:
    """Read and validate a stored evaluation report, section 14.3."""
    return Report.model_validate_json(path.read_text(encoding="utf-8"))


def same_outcomes(first: Report, second: Report) -> bool:
    """Compare evaluation evidence while ignoring machine-time values, section 14.3."""
    first_data = _report_data(first, include_timing=False)
    second_data = _report_data(second, include_timing=False)
    return first_data == second_data
