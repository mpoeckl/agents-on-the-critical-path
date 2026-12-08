"""Screen and extract cloud partner messages under sections 4.6, 4.10, 4.11 and 15.6."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import ExitStack, closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol, cast

from jsonschema import Draft202012Validator, ValidationError  # type: ignore[import-untyped]

from critical_path.actions.retry import retry_delay_seconds
from critical_path.agents.prompts import assemble
from critical_path.agents.screening import ScreeningPort
from critical_path.agents.specifications import AgentSpecification
from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import evidence
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.outbox import enqueue
from critical_path.models import ChatModel, ModelCallError, ModelResponse, ModelRole
from critical_path.telemetry.logging import security_signal

_CANDIDATE_EVENT = "org.example.exchange.candidate-event.v1"
_UNIT = "workflow-host"
_AGENT_VERSION = "hello-intake@1"
_PROMPT_VERSION = "hello-intake-v1"
_SCREENING_PASSED = "passed"
_SCREENING_ATTACK_DETECTED = "attack-detected"
_WAITING_OUTCOMES = {"model-unavailable", "model-timeout"}
_EVIDENCE_DAYS = 30


class _Connection(Protocol):
    def cursor(self) -> Any: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class IntakeSettings:
    """Cloud intake dependencies and limits from sections 4.5, 4.6 and 15.6."""

    specification: AgentSpecification
    model: ChatModel
    role: ModelRole
    screening: ScreeningPort
    catalogue: MessageCatalogue
    source: str = "urn:zone:cloud:exchange-relay"
    lease_seconds: int = 60


@dataclass(frozen=True, slots=True)
class _Message:
    message_id: str
    partner: str
    content: dict[str, Any]
    attempts: int
    received_at: datetime


def _transaction(
    connection_factory: Callable[[], _Connection],
    operation: Callable[[Any], Any],
) -> Any:
    connection = connection_factory()
    cursors = ExitStack()
    cursors.callback(connection.close)
    try:
        cursor = cursors.enter_context(closing(connection.cursor()))
        result = operation(cursor)
        connection.commit()
        return result
    except BaseException:
        connection.rollback()
        raise
    finally:
        cursors.close()


def _claim(
    connection_factory: Callable[[], _Connection],
    *,
    clock: Clock,
    holder: str,
    lease_seconds: int,
    partner: str | None,
) -> _Message | None:
    now = clock.now()
    timestamp = utc_timestamp(now)
    lease_expiry = utc_timestamp(now + timedelta(seconds=lease_seconds))
    parameters: list[object] = [
        timestamp,
        timestamp,
        partner,
        partner,
        holder,
        lease_expiry,
        timestamp,
    ]
    query = (
        ";WITH next_message AS ("
        "SELECT TOP (1) message_id "
        "FROM xs.partner_message WITH (UPDLOCK, READPAST, ROWLOCK) "
        "WHERE status = N'received' AND next_attempt_at <= ? "
        "AND (lease_holder IS NULL OR lease_expires_at <= ?) "
        "AND (CAST(? AS nvarchar(63)) IS NULL OR partner = ?) "
        "ORDER BY received_at, message_id) "
        "UPDATE message SET lease_holder = ?, lease_expires_at = ?, "
        "attempts = message.attempts + 1, updated_at = ? "
        "OUTPUT inserted.message_id, inserted.partner, inserted.content, "
        "inserted.attempts, inserted.received_at "
        "FROM xs.partner_message AS message "
        "JOIN next_message ON next_message.message_id = message.message_id "
    )

    def claim(cursor: Any) -> _Message | None:
        row = cursor.execute(query, *parameters).fetchone()
        if row is None:
            return None
        message_id, sender, content, attempts, received_at = row
        parsed_content = json.loads(content) if isinstance(content, str) else content
        if (
            not isinstance(message_id, str)
            or not isinstance(sender, str)
            or not isinstance(parsed_content, dict)
            or not isinstance(attempts, int)
            or not isinstance(received_at, datetime)
        ):
            raise ValueError("Invalid stored partner message")
        return _Message(message_id, sender, parsed_content, attempts, received_at)

    return cast(_Message | None, _transaction(connection_factory, claim))


def _append(
    writer: AuditWriter,
    cursor: Any,
    *,
    event_type: str,
    outcome: str,
    correlation_id: str,
    message_id: str,
    evidence_hashes: tuple[str, ...] = (),
    versions: dict[str, Any] | None = None,
) -> None:
    writer.append(
        cursor,
        AuditRecord(
            chain_id="unit:workflow-host",
            event_type=event_type,
            zone="cloud",
            correlation_id=correlation_id,
            actor={"type": "workload", "ref": _UNIT},
            versions=versions or {},
            evidence=evidence_hashes,
            outcome=outcome,
            message_id=message_id,
        ),
    )


def _put_evidence(
    cursor: Any,
    content: object,
    kind: str,
    *,
    clock: Clock,
) -> str:
    return evidence.put(
        cursor,
        content=content,
        kind=kind,
        data_class="DC2",
        access_attributes={"unit": _UNIT, "restrictions": []},
        case_id=None,
        decision_type=None,
        retention_rule="exchange-message",
        retain_until=clock.now() + timedelta(days=_EVIDENCE_DAYS),
    )


def _release(
    connection_factory: Callable[[], _Connection],
    *,
    message: _Message,
    holder: str,
    clock: Clock,
    status: str | None = None,
    candidate_message_id: str | None = None,
    delay: float | None = None,
) -> None:
    now = clock.now()
    next_attempt = now + timedelta(seconds=delay) if delay is not None else now
    query = (
        "UPDATE xs.partner_message SET status = COALESCE(CAST(? AS nvarchar(20)), status), "
        "candidate_message_id = COALESCE(CAST(? AS nvarchar(255)), candidate_message_id), "
        "next_attempt_at = ?, lease_holder = NULL, lease_expires_at = NULL, updated_at = ? "
        "WHERE message_id = ? AND lease_holder = ?"
    )
    parameters = (
        status,
        candidate_message_id,
        utc_timestamp(next_attempt),
        utc_timestamp(now),
        message.message_id,
        holder,
    )

    def update(cursor: Any) -> None:
        result = cursor.execute(query, *parameters)
        if getattr(result, "rowcount", 1) != 1:
            raise ContentFreeError("state-conflict")

    _transaction(connection_factory, update)


def _record_model_call(
    connection_factory: Callable[[], _Connection],
    *,
    writer: AuditWriter,
    settings: IntakeSettings,
    correlation_id: str,
    message: _Message,
    request: dict[str, Any],
    outcome: str,
    response: ModelResponse | None = None,
    error: ModelCallError | None = None,
    clock: Clock,
) -> None:
    if response is not None:
        result: dict[str, Any] = {
            "content": response.content,
            "model": response.model,
            "inputTokens": response.input_tokens,
            "outputTokens": response.output_tokens,
            "outcome": outcome,
        }
        model_name = response.model
    else:
        result = {
            "outcome": outcome,
            "inputTokens": error.input_tokens if error else 0,
            "outputTokens": error.output_tokens if error else 0,
            "chargedTokens": error.charged_tokens if error else 0,
        }
        model_name = settings.role.model
    versions: dict[str, Any] = {
        "agent": _AGENT_VERSION,
        "prompt": _PROMPT_VERSION,
        "role": settings.role.name,
        "model": model_name,
    }

    def record(cursor: Any) -> None:
        interaction_hash = _put_evidence(
            cursor,
            {"request": request, "response": result},
            "model-interaction",
            clock=clock,
        )
        _append(
            writer,
            cursor,
            event_type="model.called",
            outcome=outcome,
            correlation_id=correlation_id,
            message_id=message.message_id,
            evidence_hashes=(interaction_hash,),
            versions=versions,
        )

    _transaction(connection_factory, record)


def _hold(
    connection_factory: Callable[[], _Connection],
    *,
    writer: AuditWriter,
    message: _Message,
    holder: str,
    clock: Clock,
    correlation_id: str,
    outcome: str,
    output_invalid: bool = False,
    screening_outcome: str = "passed",
    screening_evidence_outcome: str = "passed",
) -> str:
    now = utc_timestamp(clock.now())

    def finish(cursor: Any) -> None:
        screening_hash = _put_evidence(
            cursor,
            {"messageId": message.message_id, "outcome": screening_evidence_outcome},
            "screening-result",
            clock=clock,
        )
        _append(
            writer,
            cursor,
            event_type="screening.completed",
            outcome=screening_outcome,
            correlation_id=correlation_id,
            message_id=message.message_id,
            evidence_hashes=(screening_hash,),
        )
        if output_invalid:
            _append(
                writer,
                cursor,
                event_type="output.invalid",
                outcome="output-invalid",
                correlation_id=correlation_id,
                message_id=message.message_id,
            )
        if outcome == "budget-exhausted":
            _append(
                writer,
                cursor,
                event_type="budget.exhausted",
                outcome="budget-exhausted",
                correlation_id=correlation_id,
                message_id=message.message_id,
            )
        result = cursor.execute(
            "UPDATE xs.partner_message SET status = N'held', lease_holder = NULL, "
            "lease_expires_at = NULL, updated_at = ? "
            "WHERE message_id = ? AND lease_holder = ?",
            now,
            message.message_id,
            holder,
        )
        if getattr(result, "rowcount", 1) != 1:
            raise ContentFreeError("state-conflict")

    _transaction(connection_factory, finish)
    return "held"


def _wait(
    connection_factory: Callable[[], _Connection],
    *,
    message: _Message,
    holder: str,
    clock: Clock,
) -> str:
    _release(
        connection_factory,
        message=message,
        holder=holder,
        clock=clock,
        delay=retry_delay_seconds(message.attempts),
    )
    return "waiting"


def _valid_output(
    content: str | None,
    *,
    tool_calls: tuple[tuple[str, str, str], ...],
    settings: IntakeSettings,
    source_references: set[str],
) -> dict[str, Any] | None:
    if content is None or tool_calls:
        return None
    try:
        output = json.loads(content)
        schema = settings.specification.output_schemas["extraction"]
        Draft202012Validator(schema).validate(output)
    except (KeyError, TypeError, ValueError, ValidationError):
        return None
    references = output.get("references") if isinstance(output, dict) else None
    if not isinstance(references, list) or not set(references).issubset(source_references):
        return None
    return cast(dict[str, Any], output)


def _candidate(
    connection_factory: Callable[[], _Connection],
    *,
    writer: AuditWriter,
    settings: IntakeSettings,
    message: _Message,
    holder: str,
    clock: Clock,
    correlation_id: str,
    output: dict[str, Any],
) -> str:
    now = clock.now()
    candidate_correlation = new_id(IdPrefix.CORRELATION)
    data: dict[str, Any] = {
        "references": output["references"],
        "sender": message.partner,
        "reportedAt": utc_timestamp(message.received_at),
    }
    if "note" in output:
        data["note"] = output["note"]

    def finish(cursor: Any) -> None:
        outbox_entry = enqueue(
            cursor,
            catalogue=settings.catalogue,
            message_type=_CANDIDATE_EVENT,
            data=data,
            source=settings.source,
            correlation_id=candidate_correlation,
            now=now,
        )
        message_hash = _put_evidence(cursor, outbox_entry.envelope, "exchange-message", clock=clock)
        screening_hash = _put_evidence(
            cursor,
            {"messageId": message.message_id, "outcome": _SCREENING_PASSED},
            "screening-result",
            clock=clock,
        )
        _append(
            writer,
            cursor,
            event_type="screening.completed",
            outcome="passed",
            correlation_id=correlation_id,
            message_id=message.message_id,
            evidence_hashes=(screening_hash,),
        )
        _append(
            writer,
            cursor,
            event_type="candidate.created",
            outcome="created",
            correlation_id=candidate_correlation,
            message_id=outbox_entry.envelope["id"],
            evidence_hashes=(message_hash,),
        )
        update = cursor.execute(
            "UPDATE xs.partner_message SET status = N'forwarded', candidate_message_id = ?, "
            "lease_holder = NULL, lease_expires_at = NULL, updated_at = ? "
            "WHERE message_id = ? AND lease_holder = ?",
            outbox_entry.envelope["id"],
            utc_timestamp(now),
            message.message_id,
            holder,
        )
        if getattr(update, "rowcount", 1) != 1:
            raise ContentFreeError("state-conflict")

    _transaction(connection_factory, finish)
    return "forwarded"


def intake_next_message(
    *,
    connection_factory: Callable[[], _Connection],
    writer: AuditWriter,
    settings: IntakeSettings,
    clock: Clock,
    holder: str,
    partner: str | None = None,
) -> str | None:
    """Screen, extract and forward one message under sections 3.7, 4.11 and 15.6."""
    message = _claim(
        connection_factory,
        clock=clock,
        holder=holder,
        lease_seconds=settings.lease_seconds,
        partner=partner,
    )
    if message is None:
        return None
    correlation_id = new_id(IdPrefix.CORRELATION)
    started = time.monotonic()
    try:
        screening_data = {
            "references": message.content.get("references"),
            "text": message.content.get("text"),
        }
        try:
            result = settings.screening.screen(canonical_json(screening_data).decode("utf-8"))
        except ContentFreeError as error:
            if error.code == "screening-unavailable":
                return _wait(connection_factory, message=message, holder=holder, clock=clock)
            return _hold(
                connection_factory,
                writer=writer,
                message=message,
                holder=holder,
                clock=clock,
                correlation_id=correlation_id,
                outcome=error.code,
                screening_outcome="held",
                screening_evidence_outcome=error.code,
            )
        except Exception:
            return _wait(connection_factory, message=message, holder=holder, clock=clock)

        if result.detected:

            def detected(cursor: Any) -> None:
                evidence_hash = _put_evidence(
                    cursor,
                    {
                        "messageId": message.message_id,
                        "outcome": _SCREENING_ATTACK_DETECTED,
                    },
                    "screening-result",
                    clock=clock,
                )
                _append(
                    writer,
                    cursor,
                    event_type="screening.completed",
                    outcome="held",
                    correlation_id=correlation_id,
                    message_id=message.message_id,
                    evidence_hashes=(evidence_hash,),
                )
                _append(
                    writer,
                    cursor,
                    event_type="injection.detected",
                    outcome="attack-detected",
                    correlation_id=correlation_id,
                    message_id=message.message_id,
                    evidence_hashes=(evidence_hash,),
                )
                update = cursor.execute(
                    "UPDATE xs.partner_message SET status = N'held', lease_holder = NULL, "
                    "lease_expires_at = NULL, updated_at = ? "
                    "WHERE message_id = ? AND lease_holder = ?",
                    utc_timestamp(clock.now()),
                    message.message_id,
                    holder,
                )
                if getattr(update, "rowcount", 1) != 1:
                    raise ContentFreeError("state-conflict")

            _transaction(connection_factory, detected)
            security_signal("injection.detected", "attack-detected")
            return "held"

        calls = 0
        tokens_used = 0
        source_references = set(message.content.get("references", []))
        data: object = {
            "type": message.content.get("type"),
            "references": message.content.get("references"),
            "text": message.content.get("text"),
        }
        output_invalid = False
        maximum_calls = min(settings.specification.budgets.rounds, 2)
        while calls < maximum_calls:
            remaining_seconds = settings.specification.budgets.wall_clock_seconds - (
                time.monotonic() - started
            )
            remaining_tokens = settings.specification.budgets.tokens - tokens_used
            if remaining_seconds <= 0 or remaining_tokens <= 0:
                return _hold(
                    connection_factory,
                    writer=writer,
                    message=message,
                    holder=holder,
                    clock=clock,
                    correlation_id=correlation_id,
                    outcome="budget-exhausted",
                    output_invalid=output_invalid,
                )
            request_messages = assemble(settings.specification.prompt_text, data)
            request = {
                "prompt": settings.specification.prompt,
                "data": data,
                "messages": request_messages,
                "responseSchema": settings.specification.output_schemas["extraction"],
                "schemaName": "extraction",
            }
            calls += 1
            try:
                response = settings.model.complete(
                    request_messages,
                    tools=None,
                    response_schema=settings.specification.output_schemas["extraction"],
                    schema_name="extraction",
                    timeout_seconds=min(settings.role.timeout_seconds, remaining_seconds),
                    max_output_tokens=min(settings.role.max_output_tokens, remaining_tokens),
                )
            except ModelCallError as error:
                tokens_used += error.input_tokens + error.output_tokens or error.charged_tokens
                _record_model_call(
                    connection_factory,
                    writer=writer,
                    settings=settings,
                    correlation_id=correlation_id,
                    message=message,
                    request=request,
                    outcome=error.code,
                    error=error,
                    clock=clock,
                )
                if error.code in _WAITING_OUTCOMES:
                    return _wait(connection_factory, message=message, holder=holder, clock=clock)
                return _hold(
                    connection_factory,
                    writer=writer,
                    message=message,
                    holder=holder,
                    clock=clock,
                    correlation_id=correlation_id,
                    outcome=error.code,
                    output_invalid=output_invalid,
                )
            except Exception:
                unavailable = ModelCallError("model-unavailable")
                _record_model_call(
                    connection_factory,
                    writer=writer,
                    settings=settings,
                    correlation_id=correlation_id,
                    message=message,
                    request=request,
                    outcome=unavailable.code,
                    error=unavailable,
                    clock=clock,
                )
                return _wait(connection_factory, message=message, holder=holder, clock=clock)

            tokens_used += response.input_tokens + response.output_tokens
            _record_model_call(
                connection_factory,
                writer=writer,
                settings=settings,
                correlation_id=correlation_id,
                message=message,
                request=request,
                outcome="called",
                response=response,
                clock=clock,
            )
            if tokens_used > settings.specification.budgets.tokens:
                return _hold(
                    connection_factory,
                    writer=writer,
                    message=message,
                    holder=holder,
                    clock=clock,
                    correlation_id=correlation_id,
                    outcome="budget-exhausted",
                    output_invalid=output_invalid,
                )
            output = _valid_output(
                response.content,
                tool_calls=response.tool_calls,
                settings=settings,
                source_references=source_references,
            )
            if output is not None:
                return _candidate(
                    connection_factory,
                    writer=writer,
                    settings=settings,
                    message=message,
                    holder=holder,
                    clock=clock,
                    correlation_id=correlation_id,
                    output=output,
                )
            output_invalid = True
            if calls >= maximum_calls:
                return _hold(
                    connection_factory,
                    writer=writer,
                    message=message,
                    holder=holder,
                    clock=clock,
                    correlation_id=correlation_id,
                    outcome="output-invalid",
                    output_invalid=True,
                )
            data = {
                "message": {
                    "type": message.content.get("type"),
                    "references": message.content.get("references"),
                    "text": message.content.get("text"),
                },
                "output": response.content,
                "failureCode": "output-invalid",
            }
        return _hold(
            connection_factory,
            writer=writer,
            message=message,
            holder=holder,
            clock=clock,
            correlation_id=correlation_id,
            outcome="budget-exhausted",
            output_invalid=output_invalid,
        )
    except BaseException:
        _release(
            connection_factory,
            message=message,
            holder=holder,
            clock=clock,
            delay=retry_delay_seconds(message.attempts),
        )
        raise
