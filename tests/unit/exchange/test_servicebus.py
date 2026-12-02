from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import Mock, patch

import pytest
from azure.servicebus import ServiceBusSessionFilter
from azure.servicebus.exceptions import (
    MessageLockLostError,
    OperationTimeoutError,
    SessionCannotBeLockedError,
    SessionLockLostError,
)
from critical_path.core.errors import ContentFreeError
from critical_path.exchange.servicebus import (
    ReceivedMessage,
    ServiceBusTransport,
    create_transport,
    credential_from_environment,
    transport_from_environment,
)


class FakeReceivedMessage:
    body = b"payload"
    message_id = "message-1"
    session_id = "session-1"
    correlation_id = "correlation-1"
    delivery_count = 1
    enqueued_time_utc = datetime(2026, 12, 1, tzinfo=UTC)


class FakeReceiver:
    def __init__(
        self,
        messages: list[FakeReceivedMessage] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.messages = messages or []
        self.error = error
        self.calls: list[str] = []

    def open(self) -> None:
        if isinstance(self.error, SessionCannotBeLockedError):
            raise self.error

    def __enter__(self) -> FakeReceiver:
        self.open()
        return self

    def receive_messages(self, **_: object) -> list[FakeReceivedMessage]:
        if self.error is not None:
            raise self.error
        return self.messages

    def complete_message(self, _: FakeReceivedMessage) -> None:
        self.calls.append("complete")

    def abandon_message(self, _: FakeReceivedMessage) -> None:
        self.calls.append("abandon")

    def dead_letter_message(self, _: FakeReceivedMessage, **__: str) -> None:
        self.calls.append("dead-letter")

    def close(self) -> None:
        self.calls.append("close")


class FakeClient:
    def __init__(self) -> None:
        self.send_calls = 0
        self.receive_calls: list[tuple[str, object]] = []
        self.receiver = FakeReceiver([FakeReceivedMessage()])
        self.error: Exception | None = None

    def get_queue_sender(self, _: str) -> Mock:
        self.send_calls += 1
        sender = Mock()
        sender.__enter__ = Mock(return_value=sender)
        sender.__exit__ = Mock(return_value=None)
        sender.send_messages.side_effect = self.error
        return sender

    def get_queue_receiver(self, queue: str, **kwargs: object) -> FakeReceiver:
        self.receive_calls.append((queue, kwargs.get("session_id")))
        if kwargs.get("session_id") is not None:
            return self.receiver
        return FakeReceiver(error=SessionCannotBeLockedError())

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("zone", "send_queue", "receive_queue", "wrong_send", "wrong_receive"),
    [
        ("local", "l2c-request", "c2l-report", "c2l-report", "l2c-request"),
        ("cloud", "c2l-report", "l2c-request", "l2c-request", "c2l-report"),
    ],
)
def test_zone_direction_guard(
    zone: str,
    send_queue: str,
    receive_queue: str,
    wrong_send: str,
    wrong_receive: str,
) -> None:
    client = FakeClient()
    transport = ServiceBusTransport(client, zone=zone)  # type: ignore[arg-type]

    with pytest.raises(ContentFreeError, match="refused:queue-direction"):
        transport.send(wrong_send, message_id="id", body=b"payload")
    with pytest.raises(ContentFreeError, match="refused:queue-direction"):
        transport.receive(wrong_receive)

    transport.send(send_queue, message_id="id", body=b"payload")
    assert transport.receive(receive_queue, session_id="session-1")
    assert client.send_calls == 1
    assert client.receive_calls == [(receive_queue, "session-1")]


def test_connection_string_requires_development_emulator_flag() -> None:
    with pytest.raises(ValueError, match="Invalid Service Bus connection configuration"):
        create_transport(
            zone="local",
            connection_string="Endpoint=sb://servicebus.example;SharedAccessKey=not-used",
        )


def test_create_transport_uses_bounded_retry_for_both_connection_modes() -> None:
    client = Mock()
    credential = Mock()
    with patch(
        "critical_path.exchange.servicebus.ServiceBusClient.from_connection_string",
        return_value=client,
    ) as from_connection_string:
        create_transport(
            zone="local",
            connection_string="Endpoint=sb://localhost;UseDevelopmentEmulator=true;",
        )
    from_connection_string.assert_called_once_with(
        "Endpoint=sb://localhost;UseDevelopmentEmulator=true;",
        retry_total=3,
    )

    with patch(
        "critical_path.exchange.servicebus.ServiceBusClient", return_value=client
    ) as factory:
        create_transport(
            zone="cloud",
            namespace="sample.servicebus.windows.net",
            credential=credential,
        )
    factory.assert_called_once_with(
        fully_qualified_namespace="sample.servicebus.windows.net",
        credential=credential,
        retry_total=3,
    )


@pytest.mark.parametrize(
    ("zone", "environment", "constructor", "arguments", "keyword_arguments"),
    [
        (
            "local",
            {
                "EXCHANGE_TENANT_ID": "tenant",
                "EXCHANGE_CLIENT_ID": "client",
                "EXCHANGE_CERTIFICATE_PATH": "/certificate.pem",
            },
            "CertificateCredential",
            ("tenant", "client"),
            {"certificate_path": "/certificate.pem"},
        ),
        (
            "local",
            {
                "EXCHANGE_CREDENTIAL": "certificate",
                "EXCHANGE_TENANT_ID": "tenant",
                "EXCHANGE_CLIENT_ID": "client",
                "EXCHANGE_CERTIFICATE_PATH": "/certificate.pem",
            },
            "CertificateCredential",
            ("tenant", "client"),
            {"certificate_path": "/certificate.pem"},
        ),
        (
            "local",
            {
                "EXCHANGE_CREDENTIAL": "workload-identity",
                "EXCHANGE_TENANT_ID": "tenant",
                "EXCHANGE_CLIENT_ID": "client",
                "AZURE_FEDERATED_TOKEN_FILE": "/projected-token",
            },
            "WorkloadIdentityCredential",
            (),
            {
                "tenant_id": "tenant",
                "client_id": "client",
                "token_file_path": "/projected-token",
            },
        ),
        (
            "cloud",
            {"EXCHANGE_CLIENT_ID": "client", "EXCHANGE_CREDENTIAL": "ignored"},
            "ManagedIdentityCredential",
            (),
            {"client_id": "client"},
        ),
    ],
)
def test_zone_credentials(
    zone: str,
    environment: dict[str, str],
    constructor: str,
    arguments: tuple[str, ...],
    keyword_arguments: dict[str, str],
) -> None:
    with (
        patch.dict("os.environ", environment, clear=True),
        patch(f"critical_path.exchange.servicebus.{constructor}") as credential_factory,
    ):
        credential = credential_from_environment(zone)

    credential_factory.assert_called_once_with(*arguments, **keyword_arguments)
    assert credential is credential_factory.return_value


@pytest.mark.parametrize("mode", [None, "certificate", "workload-identity"])
@pytest.mark.parametrize("field", ["tenant", "client", "path"])
@pytest.mark.parametrize("value", [None, "", " \t\n"])
def test_local_credentials_reject_missing_or_blank_chosen_fields(
    mode: str | None, field: str, value: str | None
) -> None:
    environment = {
        "EXCHANGE_TENANT_ID": "tenant",
        "EXCHANGE_CLIENT_ID": "client",
        "EXCHANGE_CERTIFICATE_PATH": "/certificate.pem",
        "AZURE_FEDERATED_TOKEN_FILE": "/projected-token",
    }
    if mode is not None:
        environment["EXCHANGE_CREDENTIAL"] = mode
    variable = {
        "tenant": "EXCHANGE_TENANT_ID",
        "client": "EXCHANGE_CLIENT_ID",
        "path": (
            "AZURE_FEDERATED_TOKEN_FILE"
            if mode == "workload-identity"
            else "EXCHANGE_CERTIFICATE_PATH"
        ),
    }[field]
    if value is None:
        del environment[variable]
    else:
        environment[variable] = value
    with (
        patch.dict("os.environ", environment, clear=True),
        patch("critical_path.exchange.servicebus.CertificateCredential") as certificate,
        patch("critical_path.exchange.servicebus.WorkloadIdentityCredential") as workload,
        pytest.raises(ValueError) as error,
    ):
        credential_from_environment("local")

    assert str(error.value) == "Incomplete exchange identity configuration"
    certificate.assert_not_called()
    workload.assert_not_called()


@pytest.mark.parametrize("mode", ["", " \t\n", "sensitive-invalid-mode"])
def test_local_credentials_reject_unknown_selector_without_content(mode: str) -> None:
    with (
        patch.dict("os.environ", {"EXCHANGE_CREDENTIAL": mode}, clear=True),
        pytest.raises(ValueError) as error,
    ):
        credential_from_environment("local")

    assert str(error.value) == "Invalid exchange identity configuration"


def test_cloud_credentials_require_client_id() -> None:
    with (
        patch.dict("os.environ", {}, clear=True),
        pytest.raises(ValueError) as error,
    ):
        credential_from_environment("cloud")

    assert str(error.value) == "Incomplete exchange identity configuration"


@pytest.mark.parametrize(
    ("zone", "mode", "constructor"),
    [
        ("local", "certificate", "CertificateCredential"),
        ("local", "workload-identity", "WorkloadIdentityCredential"),
        ("cloud", "ignored", "ManagedIdentityCredential"),
    ],
)
def test_credential_constructor_errors_are_content_free(
    zone: str, mode: str, constructor: str
) -> None:
    environment = {
        "EXCHANGE_CREDENTIAL": mode,
        "EXCHANGE_TENANT_ID": "tenant",
        "EXCHANGE_CLIENT_ID": "client",
        "EXCHANGE_CERTIFICATE_PATH": "/certificate.pem",
        "AZURE_FEDERATED_TOKEN_FILE": "/projected-token",
    }
    with (
        patch.dict("os.environ", environment, clear=True),
        patch(
            f"critical_path.exchange.servicebus.{constructor}",
            side_effect=RuntimeError("sensitive exception text"),
        ),
        pytest.raises(ContentFreeError) as error,
    ):
        credential_from_environment(zone)

    assert error.value.code == "exchange-unavailable"
    assert str(error.value) == "exchange-unavailable {}"
    assert error.value.__suppress_context__


def test_transport_from_environment_rejects_incomplete_configuration() -> None:
    with (
        patch.dict("os.environ", {}, clear=True),
        pytest.raises(ValueError, match="Incomplete Service Bus configuration"),
    ):
        transport_from_environment("local")


def test_send_maps_client_errors_without_preserving_their_content() -> None:
    client = FakeClient()
    client.error = RuntimeError("sensitive exception text")
    transport = ServiceBusTransport(client, zone="local")  # type: ignore[arg-type]

    with pytest.raises(ContentFreeError) as error:
        transport.send("l2c-request", message_id="id", body=b"payload")

    assert error.value.code == "exchange-unavailable"
    assert "sensitive exception text" not in str(error.value)


def test_receive_maps_client_errors_and_uses_next_session_when_needed() -> None:
    client = FakeClient()
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]

    messages = transport.receive("l2c-request", max_wait_seconds=1)

    assert messages[0].body == b"payload"
    assert client.receive_calls == [
        ("l2c-request", None),
        ("l2c-request", ServiceBusSessionFilter.NEXT_AVAILABLE),
    ]
    assert transport.receive("l2c-request", max_wait_seconds=1)
    assert len(client.receive_calls) == 2

    client.receiver.error = RuntimeError("sensitive exception text")
    with pytest.raises(ContentFreeError, match="exchange-unavailable"):
        transport.receive("l2c-another-request", session_id="session-1")


def test_receive_returns_empty_when_no_session_is_available() -> None:
    client = FakeClient()
    client.receiver = FakeReceiver(error=SessionCannotBeLockedError())
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]

    assert transport.receive("l2c-request", max_wait_seconds=1) == []


def test_next_available_session_receiver_is_closed_when_empty() -> None:
    client = FakeClient()
    client.receiver = FakeReceiver()
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]

    assert transport.receive("l2c-request", max_wait_seconds=1) == []
    assert client.receiver.calls == ["close"]
    assert not transport._receivers
    assert not transport._next_session_receivers


def test_next_available_session_timeout_evicts_its_receiver() -> None:
    client = FakeClient()
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]
    messages = transport.receive("l2c-request", max_wait_seconds=1)
    receiver = messages[0]._receiver
    receiver.error = OperationTimeoutError()

    assert transport.receive("l2c-request", max_wait_seconds=1) == []
    assert receiver.calls[-1] == "close"
    assert not transport._receivers
    assert not transport._next_session_receivers


def test_settlement_session_lock_loss_evicts_the_cached_receiver() -> None:
    client = FakeClient()
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]
    messages = transport.receive("l2c-request", session_id="session-1")
    receiver = messages[0]._receiver
    receiver.complete_message = Mock(side_effect=SessionLockLostError())  # type: ignore[method-assign]

    with pytest.raises(ContentFreeError, match="lock-lost"):
        transport.complete(messages[0])

    assert receiver.calls[-1] == "close"
    assert not transport._receivers


@pytest.mark.parametrize("operation", ["complete", "abandon", "dead_letter"])
def test_settlement_maps_lock_lost(operation: str) -> None:
    client = FakeClient()
    receiver = FakeReceiver()
    message = ReceivedMessage(
        queue="l2c-request",
        body=b"payload",
        message_id="id",
        session_id=None,
        correlation_id=None,
        delivery_count=1,
        enqueued_at=None,
        _receiver=receiver,  # type: ignore[arg-type]
        _message=FakeReceivedMessage(),  # type: ignore[arg-type]
    )
    setattr(
        receiver,
        {
            "complete": "complete_message",
            "abandon": "abandon_message",
            "dead_letter": "dead_letter_message",
        }[operation],
        Mock(side_effect=MessageLockLostError()),
    )
    transport = ServiceBusTransport(client, zone="cloud")  # type: ignore[arg-type]

    with pytest.raises(ContentFreeError, match="lock-lost"):
        if operation == "complete":
            transport.complete(message)
        elif operation == "abandon":
            transport.abandon(message)
        else:
            transport.dead_letter(message, reason="refused:schema")


def test_dead_letter_reason_must_be_an_outcome_code() -> None:
    transport = ServiceBusTransport(FakeClient(), zone="cloud")  # type: ignore[arg-type]
    message = ReceivedMessage(
        queue="l2c-request",
        body=b"payload",
        message_id="id",
        session_id=None,
        correlation_id=None,
        delivery_count=1,
        enqueued_at=None,
        _receiver=FakeReceiver(),  # type: ignore[arg-type]
        _message=FakeReceivedMessage(),  # type: ignore[arg-type]
    )

    with pytest.raises(ValueError, match="Invalid dead-letter reason"):
        transport.dead_letter(message, reason="not a code")
