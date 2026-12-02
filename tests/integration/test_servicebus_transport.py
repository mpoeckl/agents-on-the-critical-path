"""Verify the Tier 0 exchange transport against the emulator (sections 7 and 12.4)."""

from collections.abc import Callable
from datetime import timedelta
from time import sleep
from unittest.mock import Mock
from uuid import uuid4

import pytest
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from critical_path.core.errors import ContentFreeError
from critical_path.exchange.servicebus import ServiceBusTransport

from tests.integration.exchange_test_support import (
    drain_queue,
    new_partner,
    new_source,
    receive_own,
)

pytestmark = pytest.mark.integration
REQUEST_QUEUE = "l2c-partner-request"
REPORT_QUEUE = "c2l-partner-report"
NOTIFICATION_QUEUE = "l2c-notification-request"


def test_send_receive_and_complete(
    exchange_transport: Callable[[str], ServiceBusTransport],
) -> None:
    """Preserve the Service Bus envelope fields through a peek-lock receipt."""
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    message_id = uuid4().hex
    session_id = new_partner()
    correlation_id = new_source("local")
    body = b'{"value":"request"}'

    local.send(
        REQUEST_QUEUE,
        message_id=message_id,
        body=body,
        session_id=session_id,
        correlation_id=correlation_id,
    )
    messages = cloud.receive(REQUEST_QUEUE, session_id=session_id, max_wait_seconds=5)
    try:
        assert len(messages) == 1
        message = messages[0]
        assert message.queue == REQUEST_QUEUE
        assert message.body == body
        assert message.message_id == message_id
        assert message.session_id == session_id
        assert message.correlation_id == correlation_id
        cloud.complete(message)
        messages.clear()
        assert not cloud.receive(REQUEST_QUEUE, session_id=session_id, max_wait_seconds=1)
    finally:
        for message in messages:
            cloud.complete(message)
    outbound_id = uuid4().hex
    outbound_session = new_partner()
    cloud.send(
        REPORT_QUEUE,
        message_id=outbound_id,
        body=body,
        session_id=outbound_session,
        correlation_id=correlation_id,
    )
    inbound = local.receive(REPORT_QUEUE, session_id=outbound_session, max_wait_seconds=5)
    try:
        assert len(inbound) == 1
        assert inbound[0].message_id == outbound_id
        assert inbound[0].body == body
        assert inbound[0].session_id == outbound_session
        assert inbound[0].correlation_id == correlation_id
    finally:
        for message in inbound:
            local.complete(message)


def test_next_available_session_advances_after_session_is_empty(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
) -> None:
    """Release an empty automatic session so other partners can be received."""
    drain_queue(inner_loop_settings["servicebus"], REPORT_QUEUE)
    cloud = exchange_transport("cloud")
    local = exchange_transport("local")
    session_ids = (new_partner(), new_partner())
    message_ids = [uuid4().hex for _ in session_ids]

    for session_id, message_id in zip(session_ids, message_ids, strict=True):
        cloud.send(
            REPORT_QUEUE,
            message_id=message_id,
            body=b'{"value":"report"}',
            session_id=session_id,
        )

    received_ids: set[str] = set()
    for _ in range(4):
        messages = local.receive(REPORT_QUEUE, max_wait_seconds=2)
        for message in messages:
            try:
                assert message.message_id in message_ids
            finally:
                local.complete(message)
            received_ids.add(message.message_id or "")
    assert received_ids == set(message_ids)


def test_duplicate_message_id_is_delivered_once(
    exchange_transport: Callable[[str], ServiceBusTransport],
) -> None:
    """Use Service Bus duplicate detection under section 7.3."""
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    message_id = uuid4().hex
    session_id = new_partner()

    for _ in range(2):
        local.send(
            REQUEST_QUEUE,
            message_id=message_id,
            body=b"duplicate",
            session_id=session_id,
        )
    receive_own(
        cloud,
        REQUEST_QUEUE,
        message_ids=[message_id],
        session_id=session_id,
    )
    assert not cloud.receive(REQUEST_QUEUE, session_id=session_id, max_wait_seconds=2)


def test_abandon_redelivers_and_dead_letter_keeps_reason(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
) -> None:
    """Settle own-session messages and verify delivery count and dead-letter reason."""
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")

    session_id = new_partner()
    message_id = uuid4().hex
    local.send(REQUEST_QUEUE, message_id=message_id, body=b"retry", session_id=session_id)
    first = cloud.receive(REQUEST_QUEUE, session_id=session_id, max_wait_seconds=5)
    try:
        assert len(first) == 1
        first_delivery_count = first[0].delivery_count
        cloud.abandon(first[0])
    except Exception:
        for message in first:
            cloud.complete(message)
        raise

    redelivery = cloud.receive(REQUEST_QUEUE, session_id=session_id, max_wait_seconds=5)
    try:
        assert len(redelivery) == 1
        assert redelivery[0].message_id == message_id
        assert redelivery[0].delivery_count > first_delivery_count
        cloud.complete(redelivery[0])
        redelivery.clear()
    finally:
        for message in redelivery:
            cloud.complete(message)

    dead_letter_id = uuid4().hex
    drain_queue(inner_loop_settings["servicebus"], NOTIFICATION_QUEUE)
    local.send(
        NOTIFICATION_QUEUE,
        message_id=dead_letter_id,
        body=b"refused",
    )
    messages = cloud.receive(NOTIFICATION_QUEUE, max_wait_seconds=5)
    try:
        assert len(messages) == 1
        cloud.dead_letter(messages[0], reason="refused:schema")
        messages.clear()
    finally:
        for message in messages:
            cloud.complete(message)
    with (
        ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client,
        client.get_queue_receiver(
            NOTIFICATION_QUEUE,
            sub_queue=ServiceBusSubQueue.DEAD_LETTER,
            max_wait_time=5,
        ) as receiver,
    ):
        dead_letters = receiver.receive_messages(max_message_count=10, max_wait_time=5)
        try:
            matching = [message for message in dead_letters if message.message_id == dead_letter_id]
            assert len(matching) == 1
            assert matching[0].dead_letter_reason == "refused:schema"
        finally:
            for message in dead_letters:
                receiver.complete_message(message)


def test_message_expires_and_dead_letter_is_settled(
    exchange_transport: Callable[[str], ServiceBusTransport],
    inner_loop_settings: dict[str, str],
) -> None:
    """Apply the sent TTL and settle its expired dead-letter under section 7.3."""
    connection_string = inner_loop_settings["servicebus"]
    drain_queue(connection_string, NOTIFICATION_QUEUE)
    local = exchange_transport("local")
    cloud = exchange_transport("cloud")
    message_id = uuid4().hex
    local.send(
        NOTIFICATION_QUEUE,
        message_id=message_id,
        body=b"short-lived",
        time_to_live=timedelta(seconds=1),
    )

    sleep(3)
    active_messages = cloud.receive(NOTIFICATION_QUEUE, max_wait_seconds=3)
    try:
        assert not active_messages
    finally:
        for message in active_messages:
            cloud.complete(message)
    with (
        ServiceBusClient.from_connection_string(connection_string) as client,
        client.get_queue_receiver(
            NOTIFICATION_QUEUE,
            sub_queue=ServiceBusSubQueue.DEAD_LETTER,
            max_wait_time=5,
        ) as receiver,
    ):
        dead_letters = receiver.receive_messages(max_message_count=10, max_wait_time=5)
        matching = [message for message in dead_letters if message.message_id == message_id]
        try:
            assert len(matching) == 1
        finally:
            for message in dead_letters:
                receiver.complete_message(message)


def test_direction_guard_does_not_call_service_bus() -> None:
    """Refuse cross-direction calls before the SDK is invoked (section 7.12)."""
    client = Mock(spec=ServiceBusClient)
    local = ServiceBusTransport(client, zone="local")
    cloud = ServiceBusTransport(client, zone="cloud")

    for transport, queue in (
        (local, "c2l-candidate-event"),
        (cloud, "l2c-partner-request"),
    ):
        with pytest.raises(ContentFreeError, match="refused:queue-direction"):
            transport.send(queue, message_id="id", body=b"payload")
    for transport, queue in (
        (local, "l2c-partner-request"),
        (cloud, "c2l-candidate-event"),
    ):
        with pytest.raises(ContentFreeError, match="refused:queue-direction"):
            transport.receive(queue)
    client.get_queue_sender.assert_not_called()
    client.get_queue_receiver.assert_not_called()
