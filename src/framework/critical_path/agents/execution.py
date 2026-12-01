"""Execute registered workflow runs under sections 4.4, 4.6 and 6.5."""

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Protocol

from agent_framework import CheckpointStorage

from critical_path.actions import request_action
from critical_path.agents import runtime
from critical_path.agents.definitions import WorkflowDefinition, reference
from critical_path.agents.outcomes import record_outcome
from critical_path.agents.registration import RunRegistrationClient
from critical_path.agents.workflow import Ports, RunInput, RunResult
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import switches

_PASS_INTERVAL = timedelta(seconds=30)
_UNITS = frozenset({"workflow-host", "evaluation-runner"})
_LOGGER = logging.getLogger(__name__)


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
        row = (
            connection.cursor()
            .execute(
                "DECLARE @result int; "
                "EXEC @result = sys.sp_getapplock @Resource = ?, @LockMode = 'Exclusive', "
                "@LockOwner = 'Session', @LockTimeout = 0; SELECT @result",
                "critical-path-run:" + run_id,
            )
            .fetchone()
        )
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
        connection.cursor().execute(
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
    request_id: str | None = None,
    checkpoint_storage_factory: Callable[[str, str], CheckpointStorage] | None = None,
    _resume_run_id: str | None = None,
    _resume_token: str | None = None,
) -> RunResult:
    """Execute and record a new or already locked resumed run, sections 4.4 and 6.6."""
    if unit not in _UNITS:
        raise ContentFreeError("refused:invalid-arguments")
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
            completed = (
                outcome_connection.cursor()
                .execute("SELECT outcome FROM ops.run_outcome WHERE run_id = ?", run_id)
                .fetchone()
            )
        finally:
            outcome_connection.close()
        if completed is not None:
            return _empty_result(str(completed[0]))

        case_connection = connection_factory()
        try:
            case = (
                case_connection.cursor()
                .execute(
                    "SELECT organisational_unit, correlation_id FROM ops.[case] WHERE case_id = ?",
                    case_id,
                )
                .fetchone()
            )
            if case is None:
                raise ContentFreeError("not-found")
            organisational_unit = str(case[0])
            correlation_id = str(case[1])
        finally:
            case_connection.close()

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

        class _Rules:
            def rank(
                self, options: list[dict[str, Any]], records: list[dict[str, Any]]
            ) -> dict[str, Any]:
                return with_token(lambda current: gateway.rank(options, records, run_token=current))

        class _Snapshots:
            def store(self, content: dict[str, Any], label: dict[str, Any]) -> str:
                retention = decision_type["retention"]
                days = retention.get("kinds", {}).get("input-snapshot", retention["days"])
                connection = connection_factory()
                try:
                    result = evidence.put(
                        connection.cursor(),
                        content=content,
                        kind="input-snapshot",
                        data_class=label["dataClass"],
                        access_attributes={
                            "unit": organisational_unit,
                            "restrictions": label["restrictions"],
                        },
                        case_id=case_id,
                        decision_type=decision_type["id"],
                        retention_rule=retention["rule"],
                        retain_until=clock.now() + timedelta(days=days),
                    )
                    connection.commit()
                    return result
                except BaseException:
                    connection.rollback()
                    raise
                finally:
                    connection.close()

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
                    cursor = connection.cursor()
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
                        if request_id is not None or _resume_run_id is not None:
                            existing = cursor.execute(
                                "SELECT action_id FROM ops.action_request "
                                "WHERE run_id = ? AND option_id = ? AND action_type = ?",
                                run_id,
                                option_id,
                                action.action_type,
                            ).fetchone()
                            if existing is None:
                                raise ContentFreeError("state-conflict")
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
        )
        ports = Ports(
            _Tools(),
            _Rules(),
            _Snapshots(),
            _Submitter(),
            actions=(
                _Actions() if unit == "workflow-host" and definition.action is not None else None
            ),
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
        decision_id = (
            result.proposal.get("decisionId")
            if isinstance(result.proposal, dict)
            and isinstance(result.proposal.get("decisionId"), str)
            else None
        )
        outcome_connection = connection_factory()
        try:
            record_outcome(
                outcome_connection.cursor(),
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
        cases = connection.cursor().execute(query, *parameters).fetchall()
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
                has_runs = (
                    connection.cursor()
                    .execute("SELECT TOP (1) run_id FROM ops.run WHERE case_id = ?", case_id)
                    .fetchone()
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
                connection.cursor().execute(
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
