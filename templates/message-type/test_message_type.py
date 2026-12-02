"""Reusable outbound message qualification under sections 11.8 and 7.7."""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from critical_path.core.clock import ManualClock
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import dispatcher, envelope, outbox, receiver
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.release import ReleaseContract, build_data, check_release
from critical_path.exchange.servicebus import ServiceBusTransport
from exchange_relay.apply import apply_next_entry

Factory = Callable[[], Any]


@dataclass(frozen=True)
class ForbiddenRecord:
    """Describe a forbidden producing value or attempted payload addition, section 11.8."""

    record: dict[str, Any]
    code: str
    extra_data: dict[str, Any] = field(default_factory=dict)
    producer_code: str | None = None


@dataclass
class MessageTypeCase:
    """Supply one isolated outbound contract and its receiving effect, section 11.8."""

    catalogue: MessageCatalogue
    contracts: dict[str, ReleaseContract]
    message_type: str
    record: dict[str, Any]
    local_objects: dict[str, str]
    forbidden: list[ForbiddenRecord]
    partner: str
    source: str
    holder: str
    clock: ManualClock
    expires_at: datetime
    producer_unit: str
    producer: Factory
    gateway: Factory
    relay: Factory
    local_admin: Factory
    cloud_admin: Factory
    local: ServiceBusTransport
    cloud: ServiceBusTransport
    effect_count: Callable[[], int]
    changed_data: dict[str, Any]
    transport_ids: set[str] = field(default_factory=set)

    @property
    def queue(self) -> str:
        """Use the catalogue's directional queue under section 7.3."""
        return f"l2c-{self.catalogue.type(self.message_type).name}"

    @property
    def session(self) -> str | None:
        """Use this test's recipient session when ordering is required, section 7.3."""
        return (
            self.partner if self.catalogue.type(self.message_type).sessions == "partner" else None
        )

    @property
    def contract(self) -> ReleaseContract:
        """Resolve the outbound contract under section 7.7."""
        return self.contracts[self.catalogue.type(self.message_type).release_contract or ""]

    def produce(self, record: dict[str, Any] | None = None) -> outbox.OutboxEntry:
        """Commit a producing transaction with fixed request expiry, section 7.5."""
        connection = self.producer()
        correlation = new_id(IdPrefix.CORRELATION)
        try:
            entry = outbox.produce(
                connection.cursor(),
                catalogue=self.catalogue,
                contracts=self.contracts,
                message_type=self.message_type,
                record=self.record if record is None else record,
                local_objects=self.local_objects,
                source=self.source,
                correlation_id=correlation,
                now=self.clock.now(),
                expires_at=self.expires_at,
                idempotency_key=str(uuid4()),
            )
            connection.commit()
            return entry
        except ContentFreeError as error:
            connection.rollback()
            outbox.record_release_refusal(
                self.producer,
                AuditWriter(self.clock),
                unit=self.producer_unit,
                outcome=error.code,
                correlation_id=correlation,
            )
            assert self.rows(
                self.local_admin,
                "SELECT outcome FROM log.audit_record WHERE correlation_id = ? "
                "AND event_type = N'release.refused'",
                correlation,
            ) == [[error.code]]
            raise
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def message(self, data: dict[str, Any]) -> dict[str, Any]:
        """Build a message for independent boundary checks, section 7.4."""
        return envelope.build(
            self.catalogue.type(self.message_type),
            catalogue=self.catalogue,
            source=self.source,
            data=data,
            correlation_id=new_id(IdPrefix.CORRELATION),
            time=self.clock.now(),
            expires_at=self.expires_at,
            idempotency_key=str(uuid4()),
        )

    def insert(self, message: dict[str, Any]) -> None:
        """Bypass only the producer to exercise the independent gateway, section 7.5."""
        now = self.clock.now().isoformat()
        connection = self.producer()
        try:
            connection.cursor().execute(
                "INSERT INTO ops.outbox_entry "
                "(message_id, source, message_type, recipient, session_id, envelope, message_hash, "
                "data_class, expires_at, status, outcome, attempts, next_attempt_at, created_at, "
                "sent_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, N'pending', NULL, 0, "
                "?, ?, NULL, ?)",
                message["id"],
                self.source,
                self.message_type,
                self.partner,
                self.session,
                envelope.encode(message).decode(),
                envelope.message_hash(message),
                self.catalogue.type(self.message_type).data_class,
                message["expiresat"],
                now,
                now,
                now,
            )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def dispatch(self, events: list[tuple[str, str]] | None = None) -> None:
        """Run the boundary gateway for this test's source only, section 7.5."""
        dispatcher.dispatch_pass(
            self.gateway,
            self.local,
            self.catalogue,
            zone="local",
            unit="boundary-gateway",
            holder=self.holder,
            writer=AuditWriter(self.clock),
            clock=self.clock,
            contracts=self.contracts,
            source=self.source,
            on_security_event=lambda event, code: (
                events.append((event, code)) if events is not None else None
            ),
        )

    def receive(self, events: list[tuple[str, str]] | None = None) -> receiver.ReceiveResult:
        """Receive and settle only this case's session, section 7.6."""
        return receiver.receive_pass(
            self.relay,
            self.cloud,
            self.catalogue,
            zone="cloud",
            unit="exchange-relay",
            queue=self.queue,
            writer=AuditWriter(self.clock),
            clock=self.clock,
            session_id=self.session,
            on_security_event=lambda event, code: (
                events.append((event, code)) if events is not None else None
            ),
        )

    def apply(self) -> str | None:
        """Apply one inbox entry from this case's source, section 7.6."""
        return apply_next_entry(
            connection_factory=self.relay,
            writer=AuditWriter(self.clock),
            catalogue=self.catalogue,
            clock=self.clock,
            holder=self.holder,
            source=self.source,
        )

    def send(self, message: dict[str, Any]) -> None:
        """Use a fresh broker ID so receiver deduplication is tested, section 7.6."""
        transport_id = str(uuid4())
        self.transport_ids.add(transport_id)
        self.local.send(
            self.queue,
            message_id=transport_id,
            body=envelope.encode(message),
            session_id=self.session,
            correlation_id=message["correlationid"],
        )

    def close(self, message_id: str) -> None:
        """Close a refused or unused hand-off to unblock its session, section 7.5."""
        connection = self.gateway()
        try:
            outbox.close(connection, message_id, outcome="closed:test", now=self.clock.now())
        finally:
            connection.close()

    def rows(self, factory: Factory, sql: str, *parameters: object) -> list:
        """Read only explicitly selected case artefacts, section 11.8."""
        connection = factory()
        try:
            return connection.cursor().execute(sql, *parameters).fetchall()
        finally:
            connection.close()

    def assert_gateway_refusal(self, message: dict[str, Any], code: str) -> None:
        """Require a refusal, security event and no queued message, sections 7.5 and 7.7."""
        self.insert(message)
        events: list[tuple[str, str]] = []
        self.dispatch(events)
        assert self.rows(
            self.local_admin,
            "SELECT status, outcome FROM ops.outbox_entry WHERE message_id = ? AND source = ?",
            message["id"],
            self.source,
        ) == [["refused", code]]
        event = "exchange.refused" if code == "refused:schema" else "release.refused"
        assert events == [(event, code)]
        messages = self.cloud.receive(self.queue, session_id=self.session, max_wait_seconds=1)
        try:
            assert not messages
        finally:
            for queued in messages:
                self.cloud.complete(queued)
        self.close(message["id"])


class TestMessageTypeContract:
    """Qualify an outbound message type against section 11.8."""

    def test_valid_round_trip(self, message_type_case: MessageTypeCase) -> None:
        """A valid schema and release are sent, received and applied once, section 11.8."""
        case = message_type_case
        entry = case.produce()
        envelope.check(
            envelope.encode(entry.envelope),
            queue=case.queue,
            catalogue=case.catalogue,
            now=case.clock.now(),
        )
        case.dispatch()
        assert case.receive() == receiver.ReceiveResult(1, 0, 0, 0)
        assert case.apply() == "applied"
        assert case.apply() is None
        assert case.effect_count() == 1

    def test_forbidden_records(self, message_type_case: MessageTypeCase) -> None:
        """Producer and gateway independently constrain released fields, section 7.7."""
        case = message_type_case
        seed = case.produce()
        case.close(seed.message_id)
        for variant in case.forbidden:
            data = dict(build_data(case.contract, variant.record))
            data.update(variant.extra_data)
            if variant.extra_data:
                # Producing records may contain private fields: projection must omit them.
                projected = case.produce(variant.record)
                assert not set(variant.extra_data).intersection(projected.envelope["data"])
                case.close(projected.message_id)
            else:
                with pytest.raises(ContentFreeError) as refusal:
                    case.produce(variant.record)
                assert refusal.value.code == (variant.producer_code or variant.code)
            connection = case.producer()
            try:
                with pytest.raises(ContentFreeError):
                    check_release(
                        case.contract,
                        data,
                        recipient=case.partner,
                        data_class=case.contract.resulting_data_class,
                        references=outbox.SqlReferenceLookup(connection.cursor()),
                        now=case.clock.now(),
                        sent_today=0,
                    )
            finally:
                connection.close()
            message = case.message(data)
            code = (
                "refused:schema"
                if not case.catalogue.validator(case.message_type).is_valid(data)
                else variant.code
            )
            case.assert_gateway_refusal(message, code)

    @pytest.mark.parametrize("recipient", [None, "another-recipient"])
    def test_reference_release(
        self, message_type_case: MessageTypeCase, recipient: str | None
    ) -> None:
        """An unreleased or wrong-recipient reference is refused, section 7.7."""
        case = message_type_case
        entry = case.produce()
        case.close(entry.message_id)
        connection = case.local_admin()
        try:
            for reference in case.local_objects:
                if recipient is None:
                    connection.cursor().execute(
                        "DELETE FROM ops.released_reference WHERE reference = ?", reference
                    )
                else:
                    connection.cursor().execute(
                        "UPDATE ops.released_reference SET recipient = ? WHERE reference = ?",
                        recipient,
                        reference,
                    )
            connection.commit()
        finally:
            connection.close()
        message = case.message(deepcopy(entry.envelope["data"]))
        case.assert_gateway_refusal(message, "refused:release-reference")

    def test_duplicate_and_conflict(self, message_type_case: MessageTypeCase) -> None:
        """Duplicates do not reapply; changed known IDs are refused, section 7.6."""
        case = message_type_case
        entry = case.produce()
        case.dispatch()
        assert case.receive() == receiver.ReceiveResult(1, 0, 0, 0)
        assert case.apply() == "applied"
        case.send(entry.envelope)
        assert case.receive() == receiver.ReceiveResult(0, 1, 0, 0)
        assert case.apply() is None
        changed = deepcopy(entry.envelope)
        changed["data"] = case.changed_data
        envelope.check(
            envelope.encode(changed),
            queue=case.queue,
            catalogue=case.catalogue,
            now=case.clock.now(),
        )
        case.send(changed)
        events: list[tuple[str, str]] = []
        assert case.receive(events) == receiver.ReceiveResult(0, 0, 1, 0)
        assert events == [("exchange.refused", "refused:message-conflict")]
        assert case.apply() is None
        assert case.effect_count() == 1

    def test_unknown_version(self, message_type_case: MessageTypeCase) -> None:
        """The receiver refuses an unknown major version, section 7.11."""
        case = message_type_case
        message = case.message(dict(build_data(case.contract, case.record)))
        message["type"] = case.message_type.rsplit(".v", 1)[0] + ".v999999"
        case.send(message)
        events: list[tuple[str, str]] = []
        assert case.receive(events) == receiver.ReceiveResult(0, 0, 1, 0)
        assert events == [("exchange.refused", "refused:unknown-type")]
        assert case.apply() is None
        assert case.effect_count() == 0

    @pytest.mark.parametrize("stage", ["dispatch", "receive", "apply"])
    def test_expired_request(self, message_type_case: MessageTypeCase, stage: str) -> None:
        """Expiry independently prevents sending, receiving and applying, section 11.8."""
        case = message_type_case
        entry = case.produce()
        if stage != "dispatch":
            case.dispatch()
        if stage == "apply":
            assert case.receive() == receiver.ReceiveResult(1, 0, 0, 0)
        case.clock.advance(case.expires_at - case.clock.now() + timedelta(seconds=1))
        if stage == "dispatch":
            case.dispatch()
            assert case.rows(
                case.local_admin,
                "SELECT status FROM ops.outbox_entry WHERE message_id = ?",
                entry.message_id,
            ) == [["expired"]]
            assert not case.cloud.receive(case.queue, session_id=case.session, max_wait_seconds=1)
        elif stage == "receive":
            assert case.receive() == receiver.ReceiveResult(0, 0, 0, 1)
        else:
            assert case.apply() == "rejected"
        assert case.apply() is None
        assert case.effect_count() == 0
