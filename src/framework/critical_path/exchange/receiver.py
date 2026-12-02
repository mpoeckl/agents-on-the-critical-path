"""Receive and record exchange messages under sections 7.1, 7.6 and 7.9."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from critical_path.core.canonical import digest
from critical_path.core.clock import Clock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.decision_log._database import Connection, Cursor, database_error
from critical_path.decision_log.evidence import put
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import inbox
from critical_path.exchange.catalogue import MessageCatalogue, MessageType
from critical_path.exchange.envelope import CheckedMessage, EnvelopeRefused, check
from critical_path.exchange.servicebus import ReceivedMessage, ServiceBusTransport


@dataclass(frozen=True, slots=True)
class ReceiveResult:
    """Count receipt outcomes for one receive pass under section 7.6."""

    received: int
    duplicates: int
    refused: int
    expired: int


_UNIT_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,62}$")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _parsed_envelope(body: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(body, object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _identifier(envelope: dict[str, Any] | None, name: str, prefix: IdPrefix) -> str | None:
    if envelope is None:
        return None
    value = envelope.get(name)
    return value if is_generated_id(value, prefix) else None


def _record(
    *,
    unit: str,
    zone: str,
    event_type: str,
    correlation_id: str | None,
    outcome: str,
    message_id: str | None = None,
    evidence: tuple[str, ...] = (),
) -> AuditRecord:
    return AuditRecord(
        chain_id=f"unit:{unit}",
        event_type=event_type,
        zone=zone,
        correlation_id=correlation_id or new_id(IdPrefix.CORRELATION),
        actor={"type": "workload", "ref": unit},
        versions={},
        evidence=evidence,
        outcome=outcome,
        message_id=message_id,
    )


def _transaction(
    connection_factory: Callable[[], Connection],
    operation: Callable[[Cursor], Any],
) -> Any:
    try:
        connection = connection_factory()
    except ContentFreeError:
        raise
    except Exception:
        raise ContentFreeError("exchange-unavailable") from None
    try:
        result = operation(connection.cursor())
        connection.commit()
        return result
    except Exception as error:
        with suppress(Exception):
            connection.rollback()
        if isinstance(error, ContentFreeError):
            raise
        refusal = database_error(error)
        if refusal is not None:
            raise refusal from None
        raise ContentFreeError("exchange-unavailable") from None
    finally:
        close = getattr(connection, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                raise ContentFreeError("exchange-unavailable") from None


def _raise_security_event(
    *,
    connection_factory: Callable[[], Connection],
    transport: ServiceBusTransport,
    message: ReceivedMessage,
    writer: AuditWriter,
    unit: str,
    zone: str,
    code: str,
    on_security_event: Callable[[str, str], None] | None,
) -> None:
    envelope = _parsed_envelope(message.body)
    _transaction(
        connection_factory,
        lambda cursor: writer.append(
            cursor,
            _record(
                unit=unit,
                zone=zone,
                event_type="exchange.refused",
                correlation_id=_identifier(envelope, "correlationid", IdPrefix.CORRELATION),
                outcome=code,
                message_id=_identifier(envelope, "id", IdPrefix.MESSAGE),
                evidence=(digest(message.body),),
            ),
        ),
    )
    event_error: ContentFreeError | None = None
    if on_security_event is not None:
        try:
            on_security_event("exchange.refused", code)
        except ContentFreeError as error:
            event_error = error
        except Exception:
            event_error = ContentFreeError("exchange-unavailable")
    try:
        transport.dead_letter(message, reason=code)
    except ContentFreeError:
        raise
    except Exception:
        raise ContentFreeError("exchange-unavailable") from None
    if event_error is not None:
        raise event_error


def _expired(envelope: dict[str, Any], now: datetime) -> bool:
    expiry = envelope.get("expiresat")
    if not isinstance(expiry, str):
        return False
    return datetime.fromisoformat(expiry[:-1] + "+00:00") <= now


def receive_pass(
    connection_factory: Callable[[], Connection],
    transport: ServiceBusTransport,
    catalogue: MessageCatalogue,
    *,
    zone: str,
    unit: str,
    queue: str,
    writer: AuditWriter,
    clock: Clock,
    session_id: str | None = None,
    max_messages: int = 10,
    future_tolerance_seconds: int = 300,
    evidence_days: int = 30,
    on_security_event: Callable[[str, str], None] | None = None,
) -> ReceiveResult:
    """Validate, receipt and settle a receive batch under section 7.6."""
    expected_unit = {"local": "boundary-gateway", "cloud": "exchange-relay"}.get(zone)
    if (
        expected_unit != unit
        or _UNIT_PATTERN.fullmatch(unit) is None
        or type(max_messages) is not int
        or max_messages < 1
        or type(future_tolerance_seconds) is not int
        or future_tolerance_seconds < 0
        or type(evidence_days) is not int
        or evidence_days < 0
    ):
        raise ContentFreeError("refused:invalid-arguments")
    try:
        messages = transport.receive(
            queue,
            session_id=session_id,
            max_messages=max_messages,
        )
    except ContentFreeError:
        raise
    except Exception:
        raise ContentFreeError("exchange-unavailable") from None

    received = duplicates = refused = expired = 0
    for message in messages:
        now = clock.now()
        try:
            checked = check(
                message.body,
                queue=queue,
                catalogue=catalogue,
                now=now,
                future_tolerance_seconds=future_tolerance_seconds,
            )
        except EnvelopeRefused as error:
            _raise_security_event(
                connection_factory=connection_factory,
                transport=transport,
                message=message,
                writer=writer,
                unit=unit,
                zone=zone,
                code=error.code,
                on_security_event=on_security_event,
            )
            refused += 1
            continue
        except ContentFreeError:
            raise
        except Exception:
            raise ContentFreeError("exchange-unavailable") from None

        envelope = checked.envelope
        message_id = _identifier(envelope, "id", IdPrefix.MESSAGE)
        correlation_id = _identifier(envelope, "correlationid", IdPrefix.CORRELATION)
        if checked.message_type.request and _expired(envelope, now):

            def expired_receipt(
                cursor: Cursor,
                *,
                correlation_id: str | None = correlation_id,
                message_id: str | None = message_id,
            ) -> AuditRecord:
                return writer.append(
                    cursor,
                    _record(
                        unit=unit,
                        zone=zone,
                        event_type="exchange.expired",
                        correlation_id=correlation_id,
                        outcome="expired",
                        message_id=message_id,
                    ),
                )

            _transaction(connection_factory, expired_receipt)
            try:
                transport.complete(message)
            except ContentFreeError:
                raise
            except Exception:
                raise ContentFreeError("exchange-unavailable") from None
            expired += 1
            continue

        message_type = checked.message_type

        def receipt(
            cursor: Cursor,
            *,
            envelope: dict[str, Any] = envelope,
            checked: CheckedMessage = checked,
            message_type: MessageType = message_type,
            message: ReceivedMessage = message,
            now: datetime = now,
            correlation_id: str | None = correlation_id,
            message_id: str | None = message_id,
        ) -> str:
            outcome = inbox.receive(
                cursor,
                source=envelope["source"],
                message_id=envelope["id"],
                message_hash=checked.hash,
                message_type=envelope["type"],
                data_class=message_type.data_class,
                restrictions=message_type.restrictions,
                session_id=message.session_id,
                message=envelope,
                now=now,
            )
            if outcome == "received":
                evidence_hash = put(
                    cursor,
                    content=envelope,
                    kind="exchange-message",
                    data_class=message_type.data_class,
                    access_attributes={
                        "unit": unit,
                        "restrictions": list(message_type.restrictions),
                    },
                    case_id=None,
                    decision_type=None,
                    retention_rule="exchange-message",
                    retain_until=now + timedelta(days=evidence_days),
                )
                writer.append(
                    cursor,
                    _record(
                        unit=unit,
                        zone=zone,
                        event_type="exchange.received",
                        correlation_id=correlation_id,
                        outcome="received",
                        message_id=message_id,
                        evidence=(evidence_hash,),
                    ),
                )
            else:
                writer.append(
                    cursor,
                    _record(
                        unit=unit,
                        zone=zone,
                        event_type="exchange.duplicate",
                        correlation_id=correlation_id,
                        outcome="duplicate",
                        message_id=message_id,
                    ),
                )
            return outcome

        try:
            outcome = _transaction(connection_factory, receipt)
        except ContentFreeError as error:
            if error.code != "refused:message-conflict":
                raise
            _raise_security_event(
                connection_factory=connection_factory,
                transport=transport,
                message=message,
                writer=writer,
                unit=unit,
                zone=zone,
                code=error.code,
                on_security_event=on_security_event,
            )
            refused += 1
            continue
        try:
            transport.complete(message)
        except ContentFreeError:
            raise
        except Exception:
            raise ContentFreeError("exchange-unavailable") from None
        if outcome == "received":
            received += 1
        else:
            duplicates += 1

    return ReceiveResult(received, duplicates, refused, expired)
