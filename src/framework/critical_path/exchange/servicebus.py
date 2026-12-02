"""Service Bus transport for the zone exchange under sections 7.2, 7.3 and 7.6."""

import os
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from azure.core.credentials import TokenCredential
from azure.identity import (
    CertificateCredential,
    ManagedIdentityCredential,
    WorkloadIdentityCredential,
)
from azure.servicebus import (
    NEXT_AVAILABLE_SESSION,
    ServiceBusClient,
    ServiceBusMessage,
    ServiceBusReceivedMessage,
    ServiceBusReceiveMode,
    ServiceBusReceiver,
    ServiceBusSessionFilter,
)
from azure.servicebus.exceptions import (
    MessageLockLostError,
    OperationTimeoutError,
    ServiceBusError,
    SessionCannotBeLockedError,
    SessionLockLostError,
)

from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code


@dataclass(frozen=True)
class ReceivedMessage:
    """Expose the message fields required by section 7.4 and retain its settlement handle."""

    queue: str
    body: bytes
    message_id: str | None
    session_id: str | None
    correlation_id: str | None
    delivery_count: int
    enqueued_at: datetime | None
    _receiver: ServiceBusReceiver = field(repr=False, compare=False)
    _message: ServiceBusReceivedMessage = field(repr=False, compare=False)


class ServiceBusTransport:
    """Send and receive messages in the direction assigned to one zone by section 7.12."""

    def __init__(self, client: ServiceBusClient, *, zone: str) -> None:
        """Bind one Service Bus client to the local or cloud queue direction."""
        if zone not in {"local", "cloud"}:
            raise ValueError("Invalid exchange zone")
        self._client = client
        self._zone = zone
        self._send_prefix = "l2c-" if zone == "local" else "c2l-"
        self._receive_prefix = "c2l-" if zone == "local" else "l2c-"
        self._receivers: dict[tuple[str, str | None], ServiceBusReceiver] = {}
        self._next_session_receivers: set[tuple[str, str | None]] = set()

    def send(
        self,
        queue: str,
        *,
        message_id: str,
        body: bytes,
        session_id: str | None = None,
        time_to_live: timedelta | None = None,
        correlation_id: str | None = None,
    ) -> None:
        """Send an outbox message with the Service Bus fields from sections 7.3 and 7.4."""
        self._check_direction(queue, self._send_prefix)
        try:
            message = ServiceBusMessage(
                body,
                message_id=message_id,
                session_id=session_id,
                time_to_live=time_to_live,
                correlation_id=correlation_id,
            )
            with self._client.get_queue_sender(queue) as sender:
                sender.send_messages(message)
        except Exception as error:
            raise _unavailable(error) from None

    def receive(
        self,
        queue: str,
        *,
        session_id: str | None = None,
        max_messages: int = 10,
        max_wait_seconds: float = 5.0,
    ) -> list[ReceivedMessage]:
        """Receive under peek-lock, selecting a session when required.

        Settle every message returned from a queue before receiving from that queue again.
        """
        self._check_direction(queue, self._receive_prefix)
        if max_messages < 1 or max_wait_seconds <= 0:
            raise ValueError("Invalid receive settings")
        key = (queue, session_id)
        receiver = self._receivers.get(key)
        try:
            if receiver is None:
                try:
                    receiver = self._new_receiver(queue, session_id, max_wait_seconds)
                except SessionCannotBeLockedError:
                    if session_id is not None:
                        raise
                except ServiceBusError as error:
                    if session_id is not None or not _session_required(error):
                        raise
            if receiver is None:
                return self._receive_next_session(
                    queue,
                    key,
                    max_messages=max_messages,
                    max_wait_seconds=max_wait_seconds,
                )
            try:
                messages = receiver.receive_messages(
                    max_message_count=max_messages,
                    max_wait_time=max_wait_seconds,
                )
            except SessionCannotBeLockedError:
                if session_id is not None:
                    raise
                receiver.close()
                self._receivers.pop(key, None)
                if key in self._next_session_receivers:
                    self._next_session_receivers.discard(key)
                    return []
                return self._receive_next_session(
                    queue,
                    key,
                    max_messages=max_messages,
                    max_wait_seconds=max_wait_seconds,
                )
            except OperationTimeoutError:
                if key not in self._next_session_receivers:
                    raise
                self._receivers.pop(key, None)
                self._next_session_receivers.discard(key)
                receiver.close()
                return []
            if key in self._next_session_receivers and not messages:
                self._receivers.pop(key, None)
                self._next_session_receivers.discard(key)
                receiver.close()
                return []
            self._receivers[key] = receiver
            return [_received_message(queue, receiver, message) for message in messages]
        except SessionLockLostError as error:
            if receiver is not None:
                self._invalidate_receiver(receiver)
            raise _unavailable(error) from None
        except ContentFreeError:
            raise
        except Exception as error:
            raise _unavailable(error) from None

    def complete(self, message: ReceivedMessage) -> None:
        """Complete a peek-locked message only after the caller has committed its receipt."""
        self._settle(message, "complete_message")

    def abandon(self, message: ReceivedMessage) -> None:
        """Release a message for redelivery under the retry behaviour of section 7.10."""
        self._settle(message, "abandon_message")

    def dead_letter(self, message: ReceivedMessage, *, reason: str) -> None:
        """Dead-letter with only the outcome code as its description under section 7.10."""
        if not is_outcome_code(reason):
            raise ValueError("Invalid dead-letter reason")
        self._settle(message, "dead_letter_message", reason=reason)

    def close(self) -> None:
        """Close all cached receivers and the client without retaining error content."""
        first_error: Exception | None = None
        for receiver in self._receivers.values():
            try:
                receiver.close()
            except Exception as error:
                first_error = first_error or error
        self._receivers.clear()
        self._next_session_receivers.clear()
        try:
            self._client.close()
        except Exception as error:
            first_error = first_error or error
        if first_error is not None:
            raise _unavailable(first_error) from None

    def _check_direction(self, queue: str, prefix: str) -> None:
        if not isinstance(queue, str) or not queue.startswith(prefix):
            raise ContentFreeError("refused:queue-direction")

    def _new_receiver(
        self,
        queue: str,
        session_id: str | ServiceBusSessionFilter | None,
        max_wait_seconds: float,
    ) -> ServiceBusReceiver:
        receiver = self._client.get_queue_receiver(
            queue,
            session_id=session_id,
            receive_mode=ServiceBusReceiveMode.PEEK_LOCK,
            max_wait_time=max_wait_seconds,
        )
        receiver.__enter__()
        return receiver

    def _receive_next_session(
        self,
        queue: str,
        key: tuple[str, str | None],
        *,
        max_messages: int,
        max_wait_seconds: float,
    ) -> list[ReceivedMessage]:
        receiver: ServiceBusReceiver | None = None
        try:
            receiver = self._new_receiver(queue, NEXT_AVAILABLE_SESSION, max_wait_seconds)
            messages = receiver.receive_messages(
                max_message_count=max_messages,
                max_wait_time=max_wait_seconds,
            )
        except (OperationTimeoutError, SessionCannotBeLockedError):
            if receiver is not None:
                receiver.close()
            return []
        except Exception:
            if receiver is not None:
                self._invalidate_receiver(receiver)
            raise
        if not messages:
            receiver.close()
            return []
        self._receivers[key] = receiver
        self._next_session_receivers.add(key)
        return [_received_message(queue, receiver, message) for message in messages]

    def _settle(self, message: ReceivedMessage, operation: str, **kwargs: Any) -> None:
        receiver = message._receiver
        try:
            getattr(receiver, operation)(message._message, **kwargs)
        except SessionLockLostError:
            self._invalidate_receiver(receiver)
            raise ContentFreeError("lock-lost") from None
        except MessageLockLostError:
            raise ContentFreeError("lock-lost") from None
        except Exception as error:
            raise _unavailable(error) from None

    def _invalidate_receiver(self, receiver: ServiceBusReceiver) -> None:
        for key, cached in tuple(self._receivers.items()):
            if cached is receiver:
                del self._receivers[key]
                self._next_session_receivers.discard(key)
        with suppress(Exception):
            receiver.close()


def create_transport(
    *,
    zone: str,
    connection_string: str | None = None,
    namespace: str | None = None,
    credential: TokenCredential | None = None,
) -> ServiceBusTransport:
    """Create an emulator or Entra-authenticated client under sections 7.2 and 7.12."""
    if zone not in {"local", "cloud"}:
        raise ValueError("Invalid exchange zone")
    if connection_string is not None:
        if not any(
            part.strip().casefold() == "usedevelopmentemulator=true"
            for part in connection_string.split(";")
        ):
            raise ValueError("Invalid Service Bus connection configuration")
        try:
            client = ServiceBusClient.from_connection_string(
                connection_string,
                retry_total=3,
            )
        except Exception as error:
            raise _unavailable(error) from None
    else:
        if not namespace or not namespace.strip() or credential is None:
            raise ValueError("Incomplete Service Bus configuration")
        try:
            client = ServiceBusClient(
                fully_qualified_namespace=namespace,
                credential=credential,
                retry_total=3,
            )
        except Exception as error:
            raise _unavailable(error) from None
    return ServiceBusTransport(client, zone=zone)


def credential_from_environment(zone: str) -> TokenCredential:
    """Build the zone identity under section 7.12, section 12.5 and ADR-0013."""
    if zone == "local":
        mode = os.environ.get("EXCHANGE_CREDENTIAL", "certificate")
        if mode not in {"certificate", "workload-identity"}:
            raise ValueError("Invalid exchange identity configuration")
        path_variable = (
            "EXCHANGE_CERTIFICATE_PATH" if mode == "certificate" else "AZURE_FEDERATED_TOKEN_FILE"
        )
        try:
            tenant_id = os.environ["EXCHANGE_TENANT_ID"]
            client_id = os.environ["EXCHANGE_CLIENT_ID"]
            credential_path = os.environ[path_variable]
        except KeyError:
            raise ValueError("Incomplete exchange identity configuration") from None
        if not all(value.strip() for value in (tenant_id, client_id, credential_path)):
            raise ValueError("Incomplete exchange identity configuration")
        try:
            if mode == "workload-identity":
                return WorkloadIdentityCredential(
                    tenant_id=tenant_id,
                    client_id=client_id,
                    token_file_path=credential_path,
                )
            return CertificateCredential(
                tenant_id,
                client_id,
                certificate_path=credential_path,
            )
        except Exception:
            raise ContentFreeError("exchange-unavailable") from None
    if zone == "cloud":
        try:
            client_id = os.environ["EXCHANGE_CLIENT_ID"]
        except KeyError:
            raise ValueError("Incomplete exchange identity configuration") from None
        try:
            return ManagedIdentityCredential(client_id=client_id)
        except Exception:
            raise ContentFreeError("exchange-unavailable") from None
    raise ValueError("Invalid exchange zone")


def transport_from_environment(zone: str) -> ServiceBusTransport:
    """Create the configured zone transport for the emulator or Azure Service Bus."""
    connection_string = os.environ.get("SERVICEBUS_CONNECTION_STRING")
    if connection_string:
        return create_transport(zone=zone, connection_string=connection_string)
    namespace = os.environ.get("SERVICEBUS_NAMESPACE")
    if not namespace:
        raise ValueError("Incomplete Service Bus configuration")
    return create_transport(
        zone=zone,
        namespace=namespace,
        credential=credential_from_environment(zone),
    )


def _received_message(
    queue: str,
    receiver: ServiceBusReceiver,
    message: ServiceBusReceivedMessage,
) -> ReceivedMessage:
    body = message.body
    if isinstance(body, bytes):
        body_bytes = body
    elif isinstance(body, str):
        body_bytes = body.encode()
    else:
        body_bytes = b"".join(body)
    return ReceivedMessage(
        queue=queue,
        body=body_bytes,
        message_id=message.message_id,
        session_id=message.session_id,
        correlation_id=message.correlation_id,
        delivery_count=message.delivery_count or 0,
        enqueued_at=message.enqueued_time_utc,
        _receiver=receiver,
        _message=message,
    )


def _unavailable(error: Exception) -> ContentFreeError:
    del error
    return ContentFreeError("exchange-unavailable")


def _session_required(error: ServiceBusError) -> bool:
    inner_exception = error.inner_exception
    return getattr(inner_exception, "condition", None) in {
        "amqp:not-allowed",
        b"amqp:not-allowed",
    }
