"""Check Tier 0 SQL ledger and emulator behaviour (sections 12.4 and 15.2)."""

from collections.abc import Callable
from datetime import timedelta
from time import sleep
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient, ServiceBusMessage, ServiceBusSubQueue

pytestmark = pytest.mark.integration
QUEUE = "l2c-inner-loop-check"
PARTNER_REQUEST_QUEUE = "l2c-partner-request"
NOTIFICATION_REQUEST_QUEUE = "l2c-notification-request"
EXCHANGE_QUEUES = (
    QUEUE,
    PARTNER_REQUEST_QUEUE,
    "c2l-partner-report",
    NOTIFICATION_REQUEST_QUEUE,
    "c2l-candidate-event",
)


def _drain_queue(client: ServiceBusClient, queue: str) -> None:
    for sub_queue in (None, ServiceBusSubQueue.DEAD_LETTER):
        with client.get_queue_receiver(queue, sub_queue=sub_queue, max_wait_time=1) as receiver:
            while messages := receiver.receive_messages(max_message_count=100, max_wait_time=1):
                for message in messages:
                    receiver.complete_message(message)


def test_sql_server_version(sql_connections: Callable[[], mssql_python.Connection]) -> None:
    """Use SQL Server 2025 for Tier 0 (sections 12.4 and 15.2)."""
    connection = sql_connections()
    row = connection.cursor().execute("SELECT SERVERPROPERTY('ProductMajorVersion')").fetchone()
    assert int(row[0]) == 17


def test_append_only_ledger(sql_connections: Callable[[], mssql_python.Connection]) -> None:
    """Preserve ledger records and identify the writer (section 15.2)."""
    connection = sql_connections()
    cursor = connection.cursor()
    cursor.execute(
        "CREATE TABLE ledger_check (id int NOT NULL) WITH (LEDGER = ON (APPEND_ONLY = ON))"
    )
    cursor.execute("INSERT INTO ledger_check (id) VALUES (1)")
    connection.commit()
    for statement in ("UPDATE ledger_check SET id = 2", "DELETE FROM ledger_check"):
        with pytest.raises(mssql_python.Error):
            cursor.execute(statement)
        connection.rollback()
    row = cursor.execute(
        "SELECT t.principal_name FROM ledger_check AS l "
        "JOIN sys.database_ledger_transactions AS t "
        "ON t.transaction_id = l.ledger_start_transaction_id WHERE l.id = 1"
    ).fetchone()
    assert row is not None
    assert row[0] == "sa"


def test_emulator_message(inner_loop_settings: dict[str, str]) -> None:
    """Send and receive a message through the emulator (section 12.4)."""
    message_id = uuid4().hex
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        _drain_queue(client, QUEUE)
        with client.get_queue_sender(QUEUE) as sender:
            sender.send_messages(ServiceBusMessage("inner-loop-check", message_id=message_id))
        with client.get_queue_receiver(QUEUE, max_wait_time=5) as receiver:
            messages = receiver.receive_messages(max_message_count=1, max_wait_time=5)
            assert len(messages) == 1
            assert messages[0].message_id == message_id
            receiver.complete_message(messages[0])


def test_emulator_duplicate_detection(inner_loop_settings: dict[str, str]) -> None:
    """Discard a repeated message ID inside the detection window (section 15.7)."""
    message_id = uuid4().hex
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        _drain_queue(client, QUEUE)
        with client.get_queue_sender(QUEUE) as sender:
            sender.send_messages(ServiceBusMessage("inner-loop-check", message_id=message_id))
            sender.send_messages(ServiceBusMessage("inner-loop-check", message_id=message_id))
        with client.get_queue_receiver(QUEUE, max_wait_time=5) as receiver:
            messages = receiver.receive_messages(max_message_count=2, max_wait_time=5)
            for message in messages:
                receiver.complete_message(message)
            assert len(messages) == 1
            assert messages[0].message_id == message_id
            assert not receiver.receive_messages(max_message_count=1, max_wait_time=3)


def test_exchange_queues_exist(inner_loop_settings: dict[str, str]) -> None:
    """Create receivers and peek on every exchange queue (section 15.2)."""
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        for queue in EXCHANGE_QUEUES:
            receiver_options = (
                {"session_id": f"peek-{uuid4().hex}"}
                if queue in {PARTNER_REQUEST_QUEUE, "c2l-partner-report"}
                else {}
            )
            with client.get_queue_receiver(queue, **receiver_options) as receiver:
                receiver.peek_messages(max_message_count=1)


def test_emulator_sessions_preserve_partner_order(
    inner_loop_settings: dict[str, str],
) -> None:
    """Deliver ordered partner messages only to their session (section 7.3)."""
    session_id = f"partner-{uuid4().hex}"
    other_session_id = f"other-{uuid4().hex}"
    message_ids = [uuid4().hex, uuid4().hex]
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        with client.get_queue_sender(PARTNER_REQUEST_QUEUE) as sender:
            sender.send_messages(
                [
                    ServiceBusMessage(
                        "partner-request", message_id=message_ids[0], session_id=session_id
                    ),
                    ServiceBusMessage(
                        "partner-request", message_id=message_ids[1], session_id=session_id
                    ),
                ]
            )
        with client.get_queue_receiver(
            PARTNER_REQUEST_QUEUE, session_id=other_session_id, max_wait_time=2
        ) as receiver:
            other_messages = receiver.receive_messages(max_message_count=10, max_wait_time=2)
            for message in other_messages:
                receiver.complete_message(message)
        with client.get_queue_receiver(
            PARTNER_REQUEST_QUEUE, session_id=session_id, max_wait_time=5
        ) as receiver:
            messages = receiver.receive_messages(max_message_count=10, max_wait_time=5)
            received_ids = [message.message_id for message in messages]
            for message in messages:
                receiver.complete_message(message)
        assert not other_messages
        assert received_ids == message_ids


def test_emulator_expires_and_dead_letters_ttl_message(
    inner_loop_settings: dict[str, str],
) -> None:
    """Expire a short-lived request to the dead-letter sub-queue (section 7.3)."""
    message_id = uuid4().hex
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        _drain_queue(client, NOTIFICATION_REQUEST_QUEUE)
        with client.get_queue_sender(NOTIFICATION_REQUEST_QUEUE) as sender:
            sender.send_messages(
                ServiceBusMessage(
                    "notification-request",
                    message_id=message_id,
                    time_to_live=timedelta(seconds=1),
                )
            )
        sleep(3)
        with client.get_queue_receiver(NOTIFICATION_REQUEST_QUEUE, max_wait_time=3) as receiver:
            active_messages = receiver.receive_messages(max_message_count=10, max_wait_time=3)
            for message in active_messages:
                receiver.complete_message(message)
        with client.get_queue_receiver(
            NOTIFICATION_REQUEST_QUEUE,
            sub_queue=ServiceBusSubQueue.DEAD_LETTER,
            max_wait_time=5,
        ) as receiver:
            dead_letters = receiver.receive_messages(max_message_count=10, max_wait_time=5)
            expired_ids = [message.message_id for message in dead_letters]
            for message in dead_letters:
                receiver.complete_message(message)
        assert not any(message.message_id == message_id for message in active_messages)
        assert message_id in expired_ids


def test_emulator_dead_letters_with_reason(inner_loop_settings: dict[str, str]) -> None:
    """Retain a receiver dead-letter reason on the dead-letter sub-queue (section 7.3)."""
    message_id = uuid4().hex
    with ServiceBusClient.from_connection_string(inner_loop_settings["servicebus"]) as client:
        _drain_queue(client, NOTIFICATION_REQUEST_QUEUE)
        with client.get_queue_sender(NOTIFICATION_REQUEST_QUEUE) as sender:
            sender.send_messages(ServiceBusMessage("notification-request", message_id=message_id))
        with client.get_queue_receiver(NOTIFICATION_REQUEST_QUEUE, max_wait_time=5) as receiver:
            messages = receiver.receive_messages(max_message_count=1, max_wait_time=5)
            assert len(messages) == 1
            receiver.dead_letter_message(messages[0], reason="refused:schema")
        with client.get_queue_receiver(
            NOTIFICATION_REQUEST_QUEUE,
            sub_queue=ServiceBusSubQueue.DEAD_LETTER,
            max_wait_time=5,
        ) as receiver:
            dead_letters = receiver.receive_messages(max_message_count=10, max_wait_time=5)
            reasons = {message.message_id: message.dead_letter_reason for message in dead_letters}
            for message in dead_letters:
                receiver.complete_message(message)
        assert reasons[message_id] == "refused:schema"
