"""Support isolated Service Bus exchange tests in the Tier 0 emulator."""

from time import monotonic
from uuid import uuid4

from azure.servicebus import NEXT_AVAILABLE_SESSION, ServiceBusClient, ServiceBusSubQueue
from azure.servicebus.exceptions import (
    OperationTimeoutError,
    ServiceBusError,
    SessionCannotBeLockedError,
)
from critical_path.exchange.servicebus import ServiceBusTransport

_DRAINED_QUEUES: set[str] = set()


def new_partner() -> str:
    """Return a unique partner partition for section 7.3 session tests."""
    return f"partner-{uuid4().hex}"


def new_source(zone: str) -> str:
    """Return a unique test source partition for section 7.4 message tests."""
    return f"urn:zone:{zone}:test-{uuid4().hex}"


def drain_queue(connection_string: str, queue: str) -> None:
    """Complete active and dead-letter messages before a sessionless queue test."""
    with ServiceBusClient.from_connection_string(connection_string, retry_total=3) as client:
        for sub_queue in (None, ServiceBusSubQueue.DEAD_LETTER):
            try:
                with client.get_queue_receiver(
                    queue,
                    sub_queue=sub_queue,
                    max_wait_time=1,
                ) as receiver:
                    while messages := receiver.receive_messages(
                        max_message_count=100,
                        max_wait_time=1,
                    ):
                        for message in messages:
                            receiver.complete_message(message)
            except (ServiceBusError, SessionCannotBeLockedError):
                _drain_sessions(client, queue, sub_queue)
    _DRAINED_QUEUES.add(queue)


def receive_own(
    transport: ServiceBusTransport,
    queue: str,
    *,
    message_ids: set[str] | tuple[str, ...] | list[str],
    session_id: str | None = None,
    wait_seconds: float = 10.0,
) -> None:
    """Complete only named messages, using a drained queue or the test's own session."""
    if session_id is None and queue not in _DRAINED_QUEUES:
        raise ValueError("Drain a sessionless queue before receiving test messages")
    pending = set(message_ids)
    deadline = monotonic() + wait_seconds
    while pending and (remaining := deadline - monotonic()) > 0:
        messages = transport.receive(
            queue,
            session_id=session_id,
            max_messages=10,
            max_wait_seconds=remaining,
        )
        for message in messages:
            if message.message_id in pending:
                transport.complete(message)
                pending.remove(message.message_id)
            else:
                transport.abandon(message)
    if pending:
        raise TimeoutError("Expected exchange messages were not received")
    if session_id is None:
        _DRAINED_QUEUES.discard(queue)


def _drain_sessions(
    client: ServiceBusClient,
    queue: str,
    sub_queue: ServiceBusSubQueue | None,
) -> None:
    while True:
        try:
            with client.get_queue_receiver(
                queue,
                sub_queue=sub_queue,
                session_id=NEXT_AVAILABLE_SESSION,
                max_wait_time=1,
            ) as receiver:
                messages = receiver.receive_messages(max_message_count=100, max_wait_time=1)
                for message in messages:
                    receiver.complete_message(message)
        except (OperationTimeoutError, SessionCannotBeLockedError):
            return
        if not messages:
            return
