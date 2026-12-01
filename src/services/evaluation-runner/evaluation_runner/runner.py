"""Run evaluation sets through the rules-only workflow, sections 14.3 and 15.7."""

import json
import math
import os
from collections.abc import Callable, Mapping
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, Protocol, cast

from critical_path.agents.definitions import WorkflowDefinition
from critical_path.agents.execution import execute_run
from critical_path.agents.gateway import ToolGatewayClient
from critical_path.agents.registration import RunRegistrationClient
from critical_path.core.canonical import content_hash
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.exchange import inbox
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


Seed = Callable[[Case, int], dict[str, str]]


def _case_records(case: Case) -> list[dict[str, JsonValue]]:
    records = case.input.get("records")
    if (
        not isinstance(records, list)
        or not records
        or any(not isinstance(record, dict) for record in records)
    ):
        raise ValueError("refused:invalid-records")
    return cast(list[dict[str, JsonValue]], records)


def _definition(environment: Environment) -> WorkflowDefinition:
    definitions: dict[str, WorkflowDefinition] = {}
    for candidate in environment.definitions.values():
        previous = definitions.get(candidate.workflow)
        if previous is None or candidate.version > previous.version:
            definitions[candidate.workflow] = candidate
    if len(definitions) != 1:
        raise ValueError("refused:ambiguous-workflow")
    return next(iter(definitions.values()))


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


def _organisation(case: Case) -> str:
    records = _case_records(case)
    if any(
        not isinstance(record.get("key"), str)
        or not isinstance(record.get("organisationalUnit"), str)
        for record in records
    ):
        raise ValueError("refused:invalid-organisational-unit")
    units = {cast(str, record["organisationalUnit"]) for record in records}
    if len(units) != 1:
        raise ValueError("refused:invalid-organisational-unit")
    return next(iter(units))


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
    source = "urn:evaluation-runner:hello-v1@1"
    message_hash = content_hash(message)
    data_class, restrictions = _label(case)
    connection = environment.connection_factory()
    try:
        cursor = connection.cursor()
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
            _organisation(case),
            correlation_id,
            (),
            {"type": "system", "ref": "evaluation-runner"},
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
    )


def _run_timeout_seconds() -> float:
    value = os.environ.get("RUN_TIMEOUT_SECONDS", "60")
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
) -> Report:
    """Run every planned hello-v1 case without actions or hand-offs, sections 14.3 and 15.7."""
    if configuration != "rules-only" or evaluation_set.configurations != [configuration]:
        raise ValueError("refused:unsupported-configuration")
    definition = _definition(environment)
    decision_type, _ = _decision_type(environment, definition)
    timeout = _run_timeout_seconds()
    plans = planned_runs(evaluation_set)
    records: list[RunRecord] = []
    proposals: dict[tuple[str, int], dict[str, Any] | None] = {}
    configuration_versions: ConfigurationVersions | None = None

    for case in _ordered_cases(evaluation_set):
        for repeat in range(1, evaluation_set.repeats + 1):
            proposal: dict[str, Any] | None = None
            outcome = "failed"
            status: Literal["completed", "failed", "timed-out", "invalid-output"] = "failed"
            machine_time_ms: float | None = None
            base_first = (
                _first_ranked(proposals.get((case.twin_of, repeat)))
                if case.twin_of is not None
                else None
            )
            try:
                object_ids = seed(case, repeat)
                case_id, subjects = _open_case(
                    environment, definition, decision_type, case, object_ids, clock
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
                    )
                    outcome = result.outcome
                    proposal = result.proposal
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
