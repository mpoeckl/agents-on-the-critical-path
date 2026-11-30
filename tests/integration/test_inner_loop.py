"""Check Tier 0 SQL ledger and emulator behaviour (sections 12.4 and 15.2)."""

from collections.abc import Callable
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient, ServiceBusMessage

pytestmark = pytest.mark.integration
QUEUE = "l2c-inner-loop-check"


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
