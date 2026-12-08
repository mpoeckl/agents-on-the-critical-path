"""Validate candidate events and open workflow cases under sections 4.11 and 7.6."""

import json
import logging
import math
from collections.abc import Callable, Mapping
from contextlib import ExitStack, closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from agent_framework import CheckpointStorage
from jsonschema import Draft202012Validator, FormatChecker  # type: ignore[import-untyped]
from referencing import Registry, Resource

from critical_path.agents.checkpoints import SqlCheckpointStorage
from critical_path.agents.definitions import WorkflowDefinition, active, reference
from critical_path.agents.execution import (
    AgentRuntimeConfiguration,
    _release_lock,
    _run_lock,
    execute_run,
    register_case,
)
from critical_path.agents.registration import RunRegistrationClient
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, accept_or_generate, is_generated_id, new_id
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events, switches
from critical_path.exchange import inbox

_LOGGER = logging.getLogger(__name__)


class _Connection(Protocol):
    autocommit: bool

    def cursor(self) -> Cursor: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


class _Gateway(Protocol):
    def validate(self, workflow: str, object_ids: list[str], sender: str) -> dict[str, Any]: ...

    def invoke(self, tool: str, arguments: dict[str, Any], *, run_token: str) -> dict[str, Any]: ...

    def rank(
        self, options: list[dict[str, Any]], records: list[dict[str, Any]], *, run_token: str
    ) -> dict[str, Any]: ...


def _validator(directory: str | Path) -> Any:
    root = Path(directory)
    common = json.loads((root / "common.schema.json").read_text())
    candidate = json.loads((root / "exchange" / "candidate-event.schema.json").read_text())
    registry = Registry().with_resource(common["$id"], Resource.from_contents(common))
    return Draft202012Validator(candidate, registry=registry, format_checker=FormatChecker())


def _audit(
    cursor: Cursor,
    writer: AuditWriter,
    entry: inbox.InboxEntry,
    definition: WorkflowDefinition,
    *,
    case_id: str | None = None,
    correlation_id: str | None = None,
    outcome: str = "invalid-message",
) -> None:
    valid = case_id is not None
    writer.append(
        cursor,
        AuditRecord(
            chain_id=case_id or "unit:workflow-host",
            event_type="candidate.validated" if valid else "candidate.rejected",
            zone="local",
            correlation_id=correlation_id
            or accept_or_generate(entry.message.get("correlationid"), IdPrefix.CORRELATION),
            case_id=case_id,
            actor={"type": "workload", "ref": "workflow-host"},
            versions={"workflow": reference(definition)},
            evidence=(),
            outcome="validated" if valid else outcome,
            message_id=(
                entry.message_id if is_generated_id(entry.message_id, IdPrefix.MESSAGE) else None
            ),
        ),
    )


def _validation_result(result: object, subjects: list[str]) -> tuple[bool, str]:
    if not isinstance(result, dict):
        raise ContentFreeError("validation-unavailable")
    if result.get("valid") is False:
        if set(result) == {"valid", "outcome"} and result["outcome"] in (
            "not-found",
            "sender-refused",
            "units-differ",
        ):
            return False, str(result["outcome"])
        raise ContentFreeError("validation-unavailable")
    objects = result.get("objects")
    if result.get("valid") is not True or set(result) != {"valid", "objects"}:
        raise ContentFreeError("validation-unavailable")
    if not isinstance(objects, list) or len(objects) != len(subjects):
        raise ContentFreeError("validation-unavailable")
    units: set[str] = set()
    for subject, item in zip(subjects, objects, strict=True):
        if (
            not isinstance(item, dict)
            or set(item) != {"objectId", "version", "organisationalUnit"}
            or item["objectId"] != subject
            or not isinstance(item["version"], str)
            or not item["version"]
            or not isinstance(item["organisationalUnit"], str)
            or not item["organisationalUnit"]
        ):
            raise ContentFreeError("validation-unavailable")
        units.add(item["organisationalUnit"])
    if len(units) != 1:
        raise ContentFreeError("validation-unavailable")
    return True, units.pop()


def _current_type(
    decision_types: Mapping[tuple[str, int], dict[str, Any]], identifier: str
) -> dict[str, Any]:
    matches = [item for (name, _), item in decision_types.items() if name == identifier]
    if not matches:
        raise ContentFreeError("registration-unavailable")
    return max(matches, key=lambda item: item["version"])


def _existing_case(
    cursor: Cursor, definition: WorkflowDefinition, subjects: list[str]
) -> tuple[str, str] | None:
    rows = cursor.execute(
        "SELECT w.case_id, w.subjects FROM ops.workflow_case AS w "
        "JOIN ops.[case] AS c ON c.case_id = w.case_id "
        "WHERE w.workflow = ? AND c.state <> 'Closed' ORDER BY w.case_id",
        definition.workflow,
    ).fetchall()
    for case_id, encoded in rows:
        stored = json.loads(str(encoded))
        if isinstance(stored, list) and set(stored) == set(subjects):
            case = cursor.execute(
                "SELECT correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) "
                "WHERE case_id = ? AND state <> 'Closed'",
                case_id,
            ).fetchone()
            if case is not None:
                return str(case_id), str(case[0])
    return None


def process_next_entry(
    *,
    connection_factory: Callable[[], _Connection],
    registration: RunRegistrationClient,
    gateway: _Gateway,
    definitions: Mapping[tuple[str, int], WorkflowDefinition],
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    clock: Clock,
    holder: str,
    agent_runtime: AgentRuntimeConfiguration | None = None,
    source: str | None = None,
    contracts_directory: str | Path = "contracts",
    checkpoint_storage_factory: Callable[[str, str], CheckpointStorage] | None = None,
) -> str | None:
    """Apply one inbox entry and start a new candidate run after commit, sections 4.11 and 7.6."""
    latest: dict[str, WorkflowDefinition] = {}
    for candidate_definition in definitions.values():
        old = latest.get(candidate_definition.workflow)
        if old is None or old.version < candidate_definition.version:
            latest[candidate_definition.workflow] = candidate_definition
    candidate_validator = _validator(contracts_directory)
    connection = connection_factory()
    cursor_stack = ExitStack()
    try:
        message_types = {
            item.trigger
            for item in latest.values()
            if switches.get(
                cursor_stack.enter_context(closing(connection.cursor())),
                _current_type(decision_types, item.decision_type),
            ).intake
        }
        message_types.add("connector-change")
        connection.rollback()
        entry = inbox.claim(
            connection, holder=holder, now=clock.now(), source=source, message_types=message_types
        )
        if entry is None:
            return None
        writer = AuditWriter(clock)
        try:
            if entry.message_type == "connector-change":
                message = entry.message
                object_id = message.get("objectId")
                version = message.get("versionAfter")
                if (
                    not isinstance(object_id, str)
                    or not object_id
                    or not isinstance(version, str)
                    or not version
                ):
                    raise ContentFreeError("validation-unavailable")
                if "referenceField" in message:
                    if (
                        not isinstance(message["referenceField"], str)
                        or not message["referenceField"]
                    ):
                        raise ContentFreeError("validation-unavailable")
                    outcome = "handoff-commit"
                else:
                    registration.report_object_changes({object_id: version})
                    outcome = "reported"
                cursor = cursor_stack.enter_context(closing(connection.cursor()))
                writer.append(
                    cursor,
                    AuditRecord(
                        chain_id="unit:workflow-host",
                        event_type="signal.received",
                        zone="local",
                        correlation_id=new_id(IdPrefix.CORRELATION),
                        actor={"type": "workload", "ref": "workflow-host"},
                        versions={},
                        evidence=(),
                        outcome=outcome,
                    ),
                )
                inbox.complete(cursor, entry, status="applied", now=clock.now())
                connection.commit()
                return "applied"
            definition = active(definitions, entry.message_type)
            if definition is None:
                raise ContentFreeError("validation-unavailable")
            decision_type = _current_type(decision_types, definition.decision_type)
            state = switches.get(
                cursor_stack.enter_context(closing(connection.cursor())), decision_type
            )
            connection.rollback()
            if not state.intake:
                inbox.release(connection, entry, holder=holder)
                return None

            message = entry.message
            if not candidate_validator.is_valid(message.get("data")):
                cursor = cursor_stack.enter_context(closing(connection.cursor()))
                _audit(cursor, writer, entry, definition)
                inbox.complete(cursor, entry, status="rejected", now=clock.now())
                connection.commit()
                return "rejected"

            data = message["data"]
            subjects = data["references"]
            try:
                answer = gateway.validate(reference(definition), subjects, data["sender"])
            except ContentFreeError as error:
                if error.code != "validation":
                    raise
                validated, result = False, "invalid-message"
            else:
                validated, result = _validation_result(answer, subjects)
            cursor = cursor_stack.enter_context(closing(connection.cursor()))
            state = switches.get(cursor, decision_type, lock=True)
            if not state.intake:
                connection.rollback()
                inbox.release(connection, entry, holder=holder)
                return None
            if not validated:
                _audit(cursor, writer, entry, definition, outcome=result)
                inbox.complete(cursor, entry, status="rejected", now=clock.now())
                connection.commit()
                return "rejected"

            reported = datetime.fromisoformat(data["reportedAt"].replace("Z", "+00:00"))
            watermarks: dict[str, Any] = {}
            for subject in sorted(subjects):
                row = cursor.execute(
                    "SELECT reported_at FROM ops.object_watermark WITH (UPDLOCK, HOLDLOCK) "
                    "WHERE object_id = ?",
                    subject,
                ).fetchone()
                watermarks[subject] = row[0] if row is not None else None
            if any(value is not None and value >= reported for value in watermarks.values()):
                _audit(cursor, writer, entry, definition, outcome="stale")
                inbox.complete(cursor, entry, status="rejected", now=clock.now())
                connection.commit()
                return "rejected"
            timestamp = utc_timestamp(clock.now())
            precise_reported = reported.isoformat(timespec="microseconds")
            for subject, previous in watermarks.items():
                if previous is None:
                    cursor.execute(
                        "INSERT INTO ops.object_watermark (object_id, reported_at, updated_at) "
                        "VALUES (?, ?, ?)",
                        subject,
                        precise_reported,
                        timestamp,
                    )
                else:
                    cursor.execute(
                        "UPDATE ops.object_watermark SET reported_at = ?, updated_at = ? "
                        "WHERE object_id = ?",
                        precise_reported,
                        timestamp,
                        subject,
                    )
            existing = _existing_case(cursor, definition, subjects)
            opened = existing is None
            if existing is None:
                correlation_id = accept_or_generate(
                    message.get("correlationid"), IdPrefix.CORRELATION
                )
                case_id = cases.open_case(
                    cursor,
                    writer,
                    clock,
                    f"{decision_type['id']}@{decision_type['version']}",
                    result,
                    correlation_id,
                    (),
                    {"type": "workload", "ref": "workflow-host"},
                )
                cases.record_trigger(
                    cursor, case_id, source=entry.source, message_id=entry.message_id
                )
                register_case(
                    cursor,
                    case_id=case_id,
                    workflow=definition.workflow,
                    subjects=subjects,
                    now=clock.now(),
                )
            else:
                case_id, correlation_id = existing
                cursor.execute(
                    "UPDATE ops.[case] SET updated_at = ? WHERE case_id = ?", timestamp, case_id
                )
                events.record(
                    cursor,
                    writer,
                    AuditRecord(
                        chain_id=case_id,
                        event_type="case.updated",
                        zone="local",
                        correlation_id=correlation_id,
                        case_id=case_id,
                        actor={"type": "workload", "ref": "workflow-host"},
                        versions={},
                        evidence=(),
                        outcome="updated",
                    ),
                    unit="workflow-host",
                )
            _audit(
                cursor, writer, entry, definition, case_id=case_id, correlation_id=correlation_id
            )
            inbox.complete(cursor, entry, status="applied", now=clock.now())
            connection.commit()
        except Exception:
            connection.rollback()
            return inbox.fail(
                connection, entry, writer=writer, unit="workflow-host", now=clock.now()
            )
    finally:
        cursor_stack.close()
        connection.close()

    if opened and case_id is not None:
        storage_factory = checkpoint_storage_factory or (
            lambda run_id, workflow: SqlCheckpointStorage(
                connection_factory, run_id=run_id, workflow=workflow
            )
        )
        execute_run(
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
            checkpoint_storage_factory=storage_factory,
        )
    return "applied"


def resume_unfinished(
    *,
    connection_factory: Callable[[], _Connection],
    registration: RunRegistrationClient,
    gateway: _Gateway,
    definitions: Mapping[tuple[str, int], WorkflowDefinition],
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    clock: Clock,
    agent_runtime: AgentRuntimeConfiguration | None = None,
    resume_after_seconds: float = 60,
    checkpoint_storage_factory: Callable[[str, str], CheckpointStorage] | None = None,
) -> int:
    """Resume abandoned checkpointed runs under their active workflow, sections 4.15 and 11.2."""
    if not math.isfinite(resume_after_seconds) or resume_after_seconds < 0:
        raise ContentFreeError("refused:invalid-arguments")
    cutoff = utc_timestamp(clock.now() - timedelta(seconds=resume_after_seconds))
    eligible = (
        " FROM ops.run AS r JOIN ops.workflow_case AS wc ON wc.case_id = r.case_id "
        "CROSS APPLY (SELECT TOP (1) created_at FROM ops.workflow_checkpoint "
        "WHERE run_id = r.run_id ORDER BY sequence DESC) AS cp "
        "WHERE cp.created_at < ? AND NOT EXISTS "
        "(SELECT 1 FROM ops.run_outcome AS o WHERE o.run_id = r.run_id)"
    )
    connection = connection_factory()
    try:
        with closing(connection.cursor()) as cursor:
            rows = cursor.execute("SELECT r.run_id" + eligible, cutoff).fetchall()
    finally:
        connection.close()

    resumed = 0
    for row in rows:
        run_id = str(row[0])
        lock = _run_lock(connection_factory, run_id)
        if lock is None:
            continue
        try:
            connection = connection_factory()
            try:
                # The worker may have finished or saved a newer checkpoint since the scan.
                with closing(connection.cursor()) as cursor:
                    current = cursor.execute(
                        "SELECT r.case_id, wc.workflow, wc.subjects"
                        + eligible
                        + " AND r.run_id = ?",
                        utc_timestamp(clock.now() - timedelta(seconds=resume_after_seconds)),
                        run_id,
                    ).fetchone()
            finally:
                connection.close()
            if current is None:
                continue
            versions = [item for (name, _), item in definitions.items() if name == str(current[1])]
            if not versions:
                continue
            definition = max(versions, key=lambda item: item.version)
            subjects = json.loads(str(current[2]))
            if not isinstance(subjects, list) or any(
                not isinstance(subject, str) or not subject for subject in subjects
            ):
                raise ContentFreeError("refused:database-error")
            try:
                token = registration.renew_token(run_id)
            except ContentFreeError as error:
                if error.code != "state-conflict":
                    raise
                # A submitted proposal cannot receive another token; submission is idempotent.
                token = ""
            storage_factory = checkpoint_storage_factory or (
                lambda run_id, workflow: SqlCheckpointStorage(
                    connection_factory, run_id=run_id, workflow=workflow
                )
            )
            execute_run(
                unit="workflow-host",
                connection_factory=connection_factory,
                registration=registration,
                gateway=gateway,
                definition=definition,
                decision_types=decision_types,
                case_id=str(current[0]),
                subjects=subjects,
                clock=clock,
                agent_runtime=agent_runtime,
                checkpoint_storage_factory=storage_factory,
                _resume_run_id=run_id,
                _resume_token=token,
            )
            resumed += 1
        except Exception as error:
            _LOGGER.warning("Workflow recovery failed: %s", type(error).__name__)
        finally:
            _release_lock(lock, run_id)
    return resumed
