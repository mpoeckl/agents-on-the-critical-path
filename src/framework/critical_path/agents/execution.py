"""Execute registered workflow runs under sections 4.4, 4.6 and 6.5."""

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import Any, Literal, Protocol, cast

from agent_framework import CheckpointStorage
from opentelemetry import metrics

from critical_path.actions import request_action
from critical_path.agents import runtime
from critical_path.agents.agent_step import AgentStepPorts
from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.specifications import AgentSpecification
from critical_path.agents.workflow import Ports, RunInput, RunResult
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord, chain_id_for
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import switches
from critical_path.models import ChatModel, ModelCallError, ModelRole, cost
from critical_path.security.labels import DataClass, Label, combine

_PASS_INTERVAL = timedelta(seconds=30)
_UNITS = frozenset({"workflow-host", "evaluation-runner"})
_LOGGER = logging.getLogger(__name__)
_VERSION_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}\Z")


def _record_model_run_metrics(
    role: ModelRole, decision_type: str, input_tokens: int, output_tokens: int
) -> None:
    """Record aggregate run use without case identifiers, section 6.7."""
    attributes = {"cp.model_role": role.name, "cp.decision_type": decision_type}
    meter = metrics.get_meter("critical_path.agents")
    meter.create_counter("cp.tokens", unit="{token}").add(input_tokens + output_tokens, attributes)
    meter.create_histogram("cp.cost", unit="USD").record(
        cost(role, input_tokens, output_tokens), attributes
    )


class _Connection(Protocol):
    def cursor(self) -> Any: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


class _Gateway(Protocol):
    def invoke(self, tool: str, arguments: dict[str, Any], *, run_token: str) -> dict[str, Any]: ...

    def rank(
        self,
        options: list[dict[str, Any]],
        records: list[dict[str, Any]],
        *,
        run_token: str,
    ) -> dict[str, Any]: ...


class _AgentGateway(Protocol):
    def invoke(
        self, tool: str, arguments: dict[str, Any], *, run_token: str, origin: str
    ) -> dict[str, Any]: ...


@dataclass(frozen=True)
class AgentRuntimeConfiguration:
    """Service-scoped agent dependencies for intake and resume under section 4.15."""

    agents: Mapping[tuple[str, int], AgentSpecification]
    model_clients: Mapping[str, tuple[ChatModel, ModelRole]]
    tool_declarations: Mapping[str, dict[str, Any]]
    on_agent_failure: Literal["fallback", "escalate", "stop"] | None = None

    def __post_init__(self) -> None:
        """Snapshot the mappings when constructing the service configuration."""
        object.__setattr__(self, "agents", MappingProxyType(dict(self.agents)))
        object.__setattr__(self, "model_clients", MappingProxyType(dict(self.model_clients)))
        object.__setattr__(
            self, "tool_declarations", MappingProxyType(deepcopy(dict(self.tool_declarations)))
        )


def register_case(
    cursor: Cursor,
    *,
    case_id: str,
    workflow: str,
    subjects: list[str],
    now: datetime,
) -> None:
    """Register a case for the run pass in the opening transaction, section 15.5."""
    cursor.execute(
        "INSERT INTO ops.workflow_case "
        "(case_id, workflow, subjects, next_check_at, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        case_id,
        workflow,
        json.dumps(subjects, ensure_ascii=False, separators=(",", ":")),
        utc_timestamp(now + _PASS_INTERVAL),
        utc_timestamp(now),
        utc_timestamp(now),
    )


def _idempotency_key(case_id: str, request_id: str | None) -> str:
    source = f"{case_id}\0{request_id or 'first-run'}".encode()
    return "workflow-host-" + hashlib.sha256(source).hexdigest()


def _current_decision_type(
    decision_types: Mapping[tuple[str, int], dict[str, Any]], identifier: str
) -> dict[str, Any]:
    matches = [value for (name, _), value in decision_types.items() if name == identifier]
    if not matches:
        raise ContentFreeError("registration-unavailable")
    return max(matches, key=lambda value: value["version"])


def _run_lock(connection_factory: Callable[[], _Connection], run_id: str) -> _Connection | None:
    connection = connection_factory()
    try:
        with closing(connection.cursor()) as cursor:
            row = cursor.execute(
                "DECLARE @result int; "
                "EXEC @result = sys.sp_getapplock @Resource = ?, @LockMode = 'Exclusive', "
                "@LockOwner = 'Session', @LockTimeout = 0; SELECT @result",
                "critical-path-run:" + run_id,
            ).fetchone()
        if row is None or not isinstance(row[0], int):
            raise RuntimeError("Run lock unavailable")
        if row[0] < 0:
            connection.close()
            return None
        return connection
    except BaseException:
        connection.close()
        raise


def _release_lock(connection: _Connection, run_id: str) -> None:
    try:
        with closing(connection.cursor()) as cursor:
            cursor.execute(
                "EXEC sys.sp_releaseapplock @Resource = ?, @LockOwner = 'Session'",
                "critical-path-run:" + run_id,
            )
    finally:
        connection.close()


def _empty_result(outcome: str) -> RunResult:
    return RunResult(outcome=outcome, proposal=None, input_snapshot_hash=None, trace=[])


def execute_run(
    *,
    unit: str,
    connection_factory: Callable[[], _Connection],
    registration: RunRegistrationClient,
    gateway: _Gateway,
    definition: WorkflowDefinition,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    case_id: str,
    subjects: list[str],
    clock: Clock,
    agent_runtime: AgentRuntimeConfiguration | None = None,
    request_id: str | None = None,
    checkpoint_storage_factory: Callable[[str, str], CheckpointStorage] | None = None,
    _resume_run_id: str | None = None,
    _resume_token: str | None = None,
) -> RunResult:
    """Execute and record a new or already locked resumed run, sections 4.4 and 6.6."""
    if unit not in _UNITS:
        raise ContentFreeError("refused:invalid-arguments")
    agents = agent_runtime.agents if agent_runtime is not None else {}
    model_clients = agent_runtime.model_clients if agent_runtime is not None else {}
    tool_declarations = (
        deepcopy(dict(agent_runtime.tool_declarations)) if agent_runtime is not None else {}
    )
    on_agent_failure = agent_runtime.on_agent_failure if agent_runtime is not None else None
    specification = None
    if definition.agent is not None:
        specification = next(
            (
                value
                for (name, version), value in agents.items()
                if f"{name}@{version}" == definition.agent
            ),
            None,
        )
        if specification is None or specification.model_role not in model_clients:
            raise ContentFreeError("refused:configuration")
    decision_type = _current_decision_type(decision_types, definition.decision_type)
    type_reference = f"{decision_type['id']}@{decision_type['version']}"
    if _resume_run_id is not None:
        if _resume_token is None or checkpoint_storage_factory is None:
            raise ContentFreeError("refused:invalid-arguments")
        run_id, run_token = _resume_run_id, _resume_token
        lock_connection = None
    else:
        try:
            run_id, run_token = registration.open_run(
                case_id=case_id,
                decision_type=type_reference,
                workflow=reference(definition),
                request_id=request_id,
                idempotency_key=_idempotency_key(case_id, request_id),
            )
        except ContentFreeError as error:
            if error.code in {
                "refused:suspended",
                "state-conflict",
                "registration-unavailable",
                "request-in-progress",
            }:
                return _empty_result(error.code)
            raise

        lock_connection = _run_lock(connection_factory, run_id)
        if lock_connection is None:
            return _empty_result("run-in-progress")

    try:
        outcome_connection = connection_factory()
        try:
            with closing(outcome_connection.cursor()) as cursor:
                completed = cursor.execute(
                    "SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id
                ).fetchone()
        finally:
            outcome_connection.close()
        if completed is not None:
            return _empty_result(str(completed[0]))

        case_connection = connection_factory()
        try:
            with closing(case_connection.cursor()) as cursor:
                case = cursor.execute(
                    "SELECT organisational_unit, correlation_id FROM ops.[case] WHERE case_id = ?",
                    case_id,
                ).fetchone()
            if case is None:
                raise ContentFreeError("not-found")
            organisational_unit = str(case[0])
            correlation_id = str(case[1])
        finally:
            case_connection.close()

        trigger: object = None
        trigger_label = Label(DataClass.DC1, frozenset())
        run_started_at = None
        if specification is not None:
            connection = connection_factory()
            try:
                with closing(connection.cursor()) as cursor:
                    run = cursor.execute(
                        "SELECT started_at FROM ops.run WHERE run_id = ?", run_id
                    ).fetchone()
                    if run is None or not isinstance(run[0], datetime):
                        raise ContentFreeError("refused:database-error")
                    run_started_at = utc_timestamp(run[0])
                    row = cursor.execute(
                        "SELECT i.message, i.data_class, i.restrictions "
                        "FROM ops.case_trigger AS t JOIN ops.inbox_entry AS i "
                        "ON i.source = t.source AND i.message_id = t.message_id "
                        "WHERE t.case_id = ?",
                        case_id,
                    ).fetchone()
                    if row is not None:
                        try:
                            message = json.loads(str(row[0]))
                            data = message["data"]
                            trigger = {key: data[key] for key in ("sender", "note") if key in data}
                            trigger_label = Label(
                                DataClass[str(row[1])], frozenset(json.loads(str(row[2])))
                            )
                        except (KeyError, TypeError, ValueError):
                            raise ContentFreeError("refused:database-error") from None
            finally:
                connection.close()

        token = [run_token]

        def with_token(call: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
            if not token[0]:
                raise RuntimeError("Run token unavailable")
            try:
                return call(token[0])
            except ContentFreeError as error:
                if error.code != "authentication-failed":
                    raise
            token[0] = registration.renew_token(run_id)
            return call(token[0])

        class _Tools:
            def invoke(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                return with_token(
                    lambda current: gateway.invoke(tool, arguments, run_token=current)
                )

            def invoke_proposed(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
                return with_token(
                    lambda current: cast(_AgentGateway, gateway).invoke(
                        tool, arguments, run_token=current, origin="agent"
                    )
                )

        class _Rules:
            def rank(
                self, options: list[dict[str, Any]], records: list[dict[str, Any]]
            ) -> dict[str, Any]:
                return with_token(lambda current: gateway.rank(options, records, run_token=current))

        def store_evidence(cursor: Cursor, content: object, label: Label, kind: str) -> str:
            retention = decision_type["retention"]
            days = retention.get("kinds", {}).get(kind, retention["days"])
            return evidence.put(
                cursor,
                content=content,
                kind=kind,
                data_class=label.data_class.name,
                access_attributes={
                    "unit": organisational_unit,
                    "restrictions": sorted(label.restrictions),
                },
                case_id=case_id,
                decision_type=decision_type["id"],
                retention_rule=retention["rule"],
                retain_until=clock.now() + timedelta(days=days),
            )

        def label_for(value: dict[str, Any]) -> Label:
            return Label(DataClass[value["dataClass"]], frozenset(value["restrictions"]))

        class _Snapshots:
            def store(self, content: object, label: dict[str, Any]) -> str:
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        result = store_evidence(
                            cursor,
                            content,
                            combine([trigger_label, label_for(label)]),
                            "input-snapshot",
                        )
                    connection.commit()
                    return result
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()

        class _Excerpts:
            def store(self, content: object, label: dict[str, Any]) -> str:
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        result = store_evidence(cursor, content, label_for(label), "cited-excerpt")
                    connection.commit()
                    return result
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()

        def audit(
            cursor: Cursor,
            event_type: str,
            outcome: str,
            *,
            evidence_hashes: tuple[str, ...] = (),
            versions: dict[str, Any] | None = None,
        ) -> None:
            AuditWriter(clock).append(
                cursor,
                AuditRecord(
                    chain_id=chain_id_for(None, None, case_id, unit),
                    event_type=event_type,
                    zone="local",
                    correlation_id=correlation_id,
                    actor={"type": "workload", "ref": unit},
                    versions={"decisionType": type_reference, "workflow": reference(definition)}
                    | (versions or {}),
                    evidence=evidence_hashes,
                    outcome=outcome,
                    case_id=case_id,
                    run_id=run_id,
                ),
            )

        class _Records:
            def record(self, event_type: str, outcome: str) -> None:
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        audit(cursor, event_type, outcome)
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()

        class _Switch:
            def agent_step_on(self) -> bool:
                if unit == "evaluation-runner":
                    return True
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        return switches.get(cursor, decision_type).agent_step
                finally:
                    connection.close()

        class _Model:
            def __init__(self, client: ChatModel, role: ModelRole) -> None:
                self.client = client
                self.role = role
                self.state: dict[str, Any] = {}
                self.models: dict[str, str] = {}

            def bind_state(self, state: dict[str, Any]) -> None:
                self.state = state

            def model_for(self, interaction_hash: str) -> str | None:
                return self.models.get(interaction_hash)

            def complete(
                self,
                messages: list[dict[str, Any]],
                *,
                tools: list[dict[str, Any]] | None,
                response_schema: dict[str, Any] | None,
                schema_name: str,
                timeout_seconds: float,
                max_output_tokens: int,
            ) -> dict[str, Any]:
                labels = [trigger_label]
                try:
                    labels.extend(label_for(record) for record in self.state.get("retrieved", []))
                    label = combine(labels)
                except (KeyError, TypeError, ValueError):
                    raise ModelCallError("output-invalid") from None
                if label.data_class.name not in self.role.data_classes:
                    raise ModelCallError("refused:data-class")
                request = {
                    "prompt": specification.prompt if specification else "",
                    "messages": messages,
                    "tools": tools,
                    "responseSchema": response_schema,
                    "schemaName": schema_name,
                }
                failure: ModelCallError | None = None
                try:
                    response = self.client.complete(
                        messages,
                        tools=tools,
                        response_schema=response_schema,
                        schema_name=schema_name,
                        timeout_seconds=timeout_seconds,
                        max_output_tokens=max_output_tokens,
                    )
                    model_reference = f"{self.role.name}:{response.model}"
                    if (
                        not isinstance(response.model, str)
                        or _VERSION_REFERENCE.fullmatch(model_reference) is None
                    ):
                        raise ModelCallError(
                            "model-unavailable", response.input_tokens + response.output_tokens
                        )
                    model_usage["input"] += response.input_tokens
                    model_usage["output"] += response.output_tokens
                    result: dict[str, Any] = {
                        "content": response.content,
                        "toolCalls": [
                            {"id": call[0], "name": call[1], "arguments": call[2]}
                            for call in response.tool_calls
                        ],
                        "finishReason": response.finish_reason,
                        "model": response.model,
                        "inputTokens": response.input_tokens,
                        "outputTokens": response.output_tokens,
                    }
                    outcome = "called"
                except ModelCallError as error:
                    failure = error
                    outcome = error.code
                    model_usage["input"] += (
                        error.input_tokens
                        if error.input_tokens + error.output_tokens
                        else error.charged_tokens
                    )
                    model_usage["output"] += error.output_tokens
                    result = {"outcome": error.code, "chargedTokens": error.charged_tokens}
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        interaction_hash = store_evidence(
                            cursor,
                            {"request": request, "response": result},
                            label,
                            "model-interaction",
                        )
                        versions: dict[str, Any] = {
                            "agent": definition.agent,
                            "prompt": specification.prompt if specification else "",
                        }
                        reference_model = f"{self.role.name}:{result.get('model', self.role.model)}"
                        if _VERSION_REFERENCE.fullmatch(reference_model) is not None:
                            versions["model"] = reference_model
                        audit(
                            cursor,
                            "model.called",
                            outcome,
                            evidence_hashes=(interaction_hash,),
                            versions=versions,
                        )
                        if failure is None and result["model"] != self.role.reported_model:
                            audit(cursor, "model.changed", "model-changed", versions=versions)
                    connection.commit()
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()
                if failure is not None:
                    raise failure
                result["interactionHash"] = interaction_hash
                self.models[interaction_hash] = f"{self.role.name}:{result['model']}"
                return result

        class _Submitter:
            def submit(self, proposal: dict[str, Any]) -> dict[str, Any]:
                return registration.submit(run_id, proposal)

        class _Actions:
            def request(
                self, option_id: str, parameters: dict[str, Any], validity_seconds: int
            ) -> dict[str, Any]:
                action = definition.action
                if unit != "workflow-host" or action is None:
                    return {"outcome": "r3-off"}
                connection = connection_factory()
                try:
                    with closing(connection.cursor()) as cursor:
                        case = cursor.execute(
                            "SELECT state FROM ops.[case] WITH (HOLDLOCK) WHERE case_id = ?",
                            case_id,
                        ).fetchone()
                        if case is None:
                            raise ContentFreeError("not-found")
                        if case[0] == "Closed":
                            raise ContentFreeError("state-conflict")
                        result: dict[str, Any] = {"outcome": "r3-off"}
                        enabled = switches.get(cursor, decision_type, lock=True).r3
                        if (
                            enabled
                            and decision_type["r3"]["allowed"]
                            and decision_type["maximumDecisionRight"] == "R3"
                        ):
                            requested = request_action(
                                cursor,
                                AuditWriter(clock),
                                run_id=run_id,
                                option_id=option_id,
                                action_type=action.action_type,
                                parameters=parameters,
                                expires_at=clock.now() + timedelta(seconds=validity_seconds),
                                clock=clock,
                                correlation_id=correlation_id,
                            )
                            result = {"outcome": "requested", "actionId": requested.action_id}
                    connection.commit()
                    return result
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()

        storage = (
            checkpoint_storage_factory(run_id, reference(definition))
            if checkpoint_storage_factory is not None
            else None
        )
        run_input = RunInput(
            run_id=run_id,
            case_id=case_id,
            subject_object_ids=subjects,
            workflow=definition,
            decision_type=type_reference,
            trigger=trigger,
            run_started_at=run_started_at,
        )
        agent_ports = None
        model_role: ModelRole | None = None
        model_usage = {"input": 0, "output": 0}
        if specification is not None:
            client, role = model_clients[specification.model_role]
            model_role = role
            agent_ports = AgentStepPorts(
                model=_Model(client, role),
                tools=_Tools(),
                switch=_Switch(),
                records=_Records(),
                role=role,
                tool_declarations=tool_declarations or {},
            )
        ports = Ports(
            _Tools(),
            _Rules(),
            _Snapshots(),
            _Submitter(),
            actions=(
                _Actions() if unit == "workflow-host" and definition.action is not None else None
            ),
            agent=agent_ports,
            specification=specification,
            excerpts=_Excerpts() if specification is not None else None,
            on_agent_failure=on_agent_failure
            or ("fallback" if decision_type.get("rulesOnlyFallback") else "escalate"),
        )
        try:
            if _resume_run_id is not None:
                if storage is None:
                    raise RuntimeError("Checkpoint storage unavailable")
                result = asyncio.run(
                    runtime.resume(
                        definition,
                        run_input,
                        ports,
                        checkpoint_storage=storage,
                    )
                )
            else:
                result = asyncio.run(
                    runtime.run(
                        definition,
                        run_input,
                        ports,
                        checkpoint_storage=storage,
                    )
                )
        except ContentFreeError as error:
            result = _empty_result(error.code)
        if model_role is not None:
            _record_model_run_metrics(
                model_role,
                str(decision_type["id"]),
                model_usage["input"],
                model_usage["output"],
            )
        decision_id = (
            result.proposal.get("decisionId")
            if isinstance(result.proposal, dict)
            and isinstance(result.proposal.get("decisionId"), str)
            else None
        )
        outcome_connection = connection_factory()
        try:
            with closing(outcome_connection.cursor()) as cursor:
                record_outcome(
                    cursor,
                    AuditWriter(clock),
                    clock,
                    unit=unit,
                    run_id=run_id,
                    case_id=case_id,
                    decision_id=decision_id,
                    decision_type=type_reference,
                    workflow=reference(definition),
                    outcome=result.outcome,
                    input_snapshot_hash=result.input_snapshot_hash,
                    trace=result.trace,
                    fallback_cause=result.fallback_cause,
                )
            outcome_connection.commit()
        except ContentFreeError as error:
            outcome_connection.rollback()
            if error.code != "state-conflict":
                raise
        except BaseException:
            outcome_connection.rollback()
            raise
        finally:
            outcome_connection.close()
        return result
    finally:
        if lock_connection is not None:
            _release_lock(lock_connection, run_id)


def process_run_requests(
    *,
    connection_factory: Callable[[], _Connection],
    registration: RunRegistrationClient,
    gateway: _Gateway,
    definitions: Mapping[tuple[str, int], WorkflowDefinition],
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    clock: Clock,
    agent_runtime: AgentRuntimeConfiguration | None = None,
    limit: int = 20,
    case_ids: list[str] | None = None,
    checkpoint_storage_factory: Callable[[str, str], CheckpointStorage] | None = None,
) -> int:
    """Execute due requests only for workflow-host cases under section 10.7."""
    if type(limit) is not int or limit < 1:
        raise ContentFreeError("refused:invalid-arguments")
    connection = connection_factory()
    try:
        query = (
            "SELECT TOP (?) wc.case_id, wc.workflow, wc.subjects "
            "FROM ops.workflow_case AS wc JOIN ops.[case] AS c ON c.case_id = wc.case_id "
            "WHERE c.state <> 'Closed'"
        )
        parameters: list[Any] = [limit]
        if case_ids is not None:
            if not case_ids:
                return 0
            query += " AND wc.case_id IN (" + ", ".join("?" for _ in case_ids) + ")"
            parameters.extend(case_ids)
        else:
            query += " AND wc.next_check_at <= ?"
            parameters.append(utc_timestamp(clock.now()))
        query += " ORDER BY wc.next_check_at, wc.case_id"
        with closing(connection.cursor()) as cursor:
            cases = cursor.execute(query, *parameters).fetchall()
    finally:
        connection.close()

    executed = 0
    for row in cases:
        case_id, workflow_name = str(row[0]), str(row[1])
        try:
            try:
                subjects = json.loads(str(row[2]))
            except (ValueError, TypeError):
                raise ContentFreeError("refused:database-error") from None
            if not isinstance(subjects, list) or any(
                not isinstance(subject, str) or not subject for subject in subjects
            ):
                raise ContentFreeError("refused:database-error")
            versions = [
                definition for (name, _), definition in definitions.items() if name == workflow_name
            ]
            if not versions:
                continue
            definition = max(versions, key=lambda item: item.version)
            requests = registration.open_requests(case_id)
            connection = connection_factory()
            try:
                with closing(connection.cursor()) as cursor:
                    has_runs = (
                        cursor.execute(
                            "SELECT TOP (1) run_id FROM ops.run WHERE case_id = ?", case_id
                        ).fetchone()
                        is not None
                    )
            finally:
                connection.close()
            if not has_runs:
                result = execute_run(
                    unit="workflow-host",
                    connection_factory=connection_factory,
                    registration=registration,
                    gateway=gateway,
                    definition=definition,
                    decision_types=decision_types,
                    case_id=case_id,
                    subjects=subjects,
                    clock=clock,
                    agent_runtime=agent_runtime,
                    checkpoint_storage_factory=checkpoint_storage_factory,
                )
                if result.outcome != "run-in-progress" and result.outcome not in {
                    "refused:suspended",
                    "state-conflict",
                    "registration-unavailable",
                    "request-in-progress",
                }:
                    executed += 1
            for request in requests:
                request_id = request.get("requestId")
                if not isinstance(request_id, str) or not request_id:
                    continue
                result = execute_run(
                    unit="workflow-host",
                    connection_factory=connection_factory,
                    registration=registration,
                    gateway=gateway,
                    definition=definition,
                    decision_types=decision_types,
                    case_id=case_id,
                    subjects=subjects,
                    clock=clock,
                    agent_runtime=agent_runtime,
                    request_id=request_id,
                    checkpoint_storage_factory=checkpoint_storage_factory,
                )
                if result.outcome != "run-in-progress" and result.outcome not in {
                    "refused:suspended",
                    "state-conflict",
                    "registration-unavailable",
                    "request-in-progress",
                }:
                    executed += 1
        except ContentFreeError as error:
            _LOGGER.warning("Run requests case failed: %s", error.code)
        finally:
            connection = connection_factory()
            try:
                next_check_at = utc_timestamp(clock.now() + _PASS_INTERVAL)
                with closing(connection.cursor()) as cursor:
                    cursor.execute(
                        "UPDATE ops.workflow_case SET next_check_at = ?, updated_at = ? "
                        "WHERE case_id = ?",
                        next_check_at,
                        utc_timestamp(clock.now()),
                        case_id,
                    )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
            finally:
                connection.close()
    return executed
