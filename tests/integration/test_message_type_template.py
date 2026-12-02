"""Bind section 11.8's reusable message tests to the sample partner request."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import mssql_python
import pytest
from azure.servicebus import ServiceBusClient, ServiceBusSubQueue
from azure.servicebus.exceptions import OperationTimeoutError, SessionCannotBeLockedError
from critical_path.core.clock import ManualClock
from critical_path.core.ids import IdPrefix, new_id
from critical_path.exchange import dispatcher, inbox
from critical_path.exchange.release import build_data
from critical_path.exchange.servicebus import ServiceBusTransport

from tests.integration.exchange_config_support import exchange_configuration
from tests.integration.exchange_test_support import new_partner, new_source

pytestmark = pytest.mark.integration
path = Path(__file__).resolve().parents[2] / "templates/message-type/test_message_type.py"
spec = importlib.util.spec_from_file_location("message_type_template_tests", path)
assert spec is not None and spec.loader is not None
template = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = template
spec.loader.exec_module(template)

Factory = Callable[[], mssql_python.Connection]
Connections = dict[str, Factory]
Case = template.MessageTypeCase


def _finish_outbox(case: Case) -> None:  # type: ignore[valid-type]
    for (message_id,) in case.rows(
        case.local_admin,
        "SELECT message_id FROM ops.outbox_entry WHERE source = ? "
        "AND status IN (N'pending', N'refused')",
        case.source,
    ):
        case.close(message_id)


def _finish_inbox(case: Case) -> None:  # type: ignore[valid-type]
    connection = case.relay()
    try:
        now = case.clock.now() + timedelta(days=1)
        while entry := inbox.claim(connection, holder=case.holder, source=case.source, now=now):
            inbox.complete(connection.cursor(), entry, status="rejected", now=now)
            connection.commit()
    finally:
        connection.close()


def _release_inbox_lease(case: Case) -> None:  # type: ignore[valid-type]
    connection = case.cloud_admin()
    try:
        connection.cursor().execute("DELETE FROM ops.inbox_lease WHERE holder = ?", case.holder)
        connection.commit()
    finally:
        connection.close()


def _settle_messages(case: Case, connection_string: str) -> None:  # type: ignore[valid-type]
    ids = case.transport_ids | {
        row[0]
        for row in case.rows(
            case.local_admin,
            "SELECT message_id FROM ops.outbox_entry WHERE source = ?",
            case.source,
        )
    }
    case.local.close()
    case.cloud.close()
    with ServiceBusClient.from_connection_string(connection_string) as client:
        for subqueue in (None, ServiceBusSubQueue.DEAD_LETTER):
            try:
                with client.get_queue_receiver(
                    case.queue,
                    session_id=case.session if subqueue is None else None,
                    sub_queue=subqueue,
                    max_wait_time=1,
                ) as receiver:
                    unrelated = []
                    try:
                        while messages := receiver.receive_messages(
                            max_message_count=100, max_wait_time=1
                        ):
                            for message in messages:
                                if str(message.message_id) in ids:
                                    receiver.complete_message(message)
                                else:
                                    unrelated.append(message)
                    finally:
                        for message in unrelated:
                            receiver.abandon_message(message)
            except (OperationTimeoutError, SessionCannotBeLockedError):
                pass


@pytest.fixture
def message_type_case(
    tmp_path: Path,
    inner_loop_settings: dict[str, str],
    exchange_transport: Callable[[str], ServiceBusTransport],
    unit_sql_connections: Connections,
    cloud_sql_connections: Connections,
    sql_connections: Factory,
    cloud_admin_sql_connections: Factory,
) -> Iterator[Case]:  # type: ignore[valid-type]
    """Provide private partitions and finalise every hand-off under section 11.8."""
    config = exchange_configuration(tmp_path, partner=new_partner())
    clock = ManualClock(datetime.now(UTC).replace(microsecond=0))
    reference = new_id(IdPrefix.REFERENCE)
    record = {
        "request": {
            "requestRef": reference,
            "partner": config.partner,
            "code": "C-12",
            "quantity": 2,
            "dueDate": (clock.now() + timedelta(days=1)).date().isoformat(),
        }
    }
    extra = deepcopy(record)
    extra["request"]["note"] = "unreleased free text"
    forbidden = [
        template.ForbiddenRecord(
            extra, "refused:release-field", extra_data={"note": "unreleased free text"}
        )
    ]
    for name, value, producer_code in (
        ("quantity", 101, None),
        ("code", "NOT-RELEASED", None),
        ("dueDate", (clock.now() + timedelta(days=31)).date().isoformat(), None),
        ("partner", new_partner(), "refused:release-reference"),
    ):
        variant = deepcopy(record)
        variant["request"][name] = value
        code = "refused:release-recipient" if name == "partner" else "refused:release-value"
        forbidden.append(template.ForbiddenRecord(variant, code, producer_code=producer_code))
    source = new_source("local")
    case = Case(
        catalogue=config.catalogue,
        contracts=config.contracts,
        message_type="org.example.exchange.partner-request.v1",
        record=record,
        local_objects={reference: new_id(IdPrefix.ACTION)},
        forbidden=forbidden,
        partner=config.partner,
        source=source,
        holder=f"message-type-{uuid4().hex}",
        clock=clock,
        expires_at=clock.now() + timedelta(minutes=5),
        producer_unit="workflow-host",
        producer=unit_sql_connections["workflow-host"],
        gateway=unit_sql_connections["boundary-gateway"],
        relay=cloud_sql_connections["exchange-relay"],
        local_admin=sql_connections,
        cloud_admin=cloud_admin_sql_connections,
        local=exchange_transport("local"),
        cloud=exchange_transport("cloud"),
        effect_count=lambda: 0,
        changed_data={},
    )
    case.effect_count = lambda: int(
        case.rows(
            case.relay,
            "SELECT COUNT(*) FROM xs.partner_request WHERE message_id IN "
            "(SELECT message_id FROM ops.inbox_entry WHERE source = ?)",
            case.source,
        )[0][0]
    )
    case.changed_data = dict(build_data(case.contract, record), value=3)
    try:
        yield case
    finally:
        with ExitStack() as cleanup:
            cleanup.callback(_release_inbox_lease, case)
            cleanup.callback(_finish_inbox, case)
            cleanup.callback(_finish_outbox, case)
            cleanup.callback(dispatcher.release_lease, case.gateway, case.holder)
            cleanup.callback(_settle_messages, case, inner_loop_settings["servicebus"])


class TestSampleMessageTypeContract(template.TestMessageTypeContract):  # type: ignore[misc, valid-type]
    """Run all reusable section 11.8 checks against partner-request."""

    @pytest.mark.parametrize("request_minutes", [5, 60])
    @pytest.mark.parametrize("stage", ["dispatch", "receive", "apply"])
    def test_expired_request(
        self, message_type_case: Case, stage: str, request_minutes: int
    ) -> None:  # type: ignore[valid-type]
        """Qualify short and long request deadlines with the reusable test, section 11.8."""
        message_type_case.expires_at = message_type_case.clock.now() + timedelta(
            minutes=request_minutes
        )
        super().test_expired_request(message_type_case, stage)


def test_cleanup_reaches_own_dead_letters(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unrelated dead letters must not hide this test's messages, section 11.8."""
    case = MagicMock(transport_ids={"own"})
    case.rows.return_value = []
    unrelated = [MagicMock(message_id=f"unrelated-{number}") for number in range(100)]
    own = MagicMock(message_id="own")
    active = MagicMock()
    active.receive_messages.return_value = []
    dead_letters = MagicMock()
    dead_letters.receive_messages.side_effect = [unrelated, [own], []]
    client = MagicMock()
    client.get_queue_receiver.side_effect = [active, dead_letters]
    active.__enter__.return_value = active
    dead_letters.__enter__.return_value = dead_letters
    factory = MagicMock()
    factory.from_connection_string.return_value.__enter__.return_value = client
    monkeypatch.setattr(sys.modules[__name__], "ServiceBusClient", factory)

    _settle_messages(case, "unused")

    dead_letters.complete_message.assert_called_once_with(own)
    assert dead_letters.abandon_message.call_count == len(unrelated)
