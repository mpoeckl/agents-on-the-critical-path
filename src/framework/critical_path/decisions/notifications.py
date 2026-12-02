"""Notification requests and release refusals under sections 7.1, 7.5 and 7.8."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from opentelemetry import _logs
from opentelemetry._logs import SeverityNumber

from critical_path.core.clock import parse_utc_timestamp, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.exchange import outbox
from critical_path.exchange.catalogue import MessageCatalogue
from critical_path.exchange.release import ReleaseContract


@dataclass(frozen=True, slots=True)
class NotificationSettings:
    """Provide the producer's release configuration under section 7.5."""

    catalogue: MessageCatalogue
    contracts: Mapping[str, ReleaseContract]
    source: str


def request_notification(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    settings: NotificationSettings,
    decision_id: str,
    decision_type: Mapping[str, Any],
    deadline: datetime,
    correlation_id: str,
    now: datetime,
) -> str | None:
    """Release a notification or record its refusal under sections 7.1, 7.5 and 7.8."""
    cursor.execute("SAVE TRANSACTION notification_request")
    try:
        entry = outbox.produce(
            cursor,
            catalogue=settings.catalogue,
            contracts=settings.contracts,
            message_type="org.example.exchange.notification-request.v1",
            record={
                "decision": {
                    "decisionId": decision_id,
                    "approverRole": decision_type["approverMapping"]["role"],
                    "deadline": utc_timestamp(deadline),
                    "notificationRecipient": "notification-service",
                }
            },
            local_objects={decision_id: decision_id},
            source=settings.source,
            correlation_id=correlation_id,
            now=now,
            expires_at=parse_utc_timestamp(utc_timestamp(deadline)),
        )
    except ContentFreeError as error:
        if error.code == "refused:database-error":
            raise
        cursor.execute("ROLLBACK TRANSACTION notification_request")
        writer.append(
            cursor,
            AuditRecord(
                chain_id="unit:decision-service",
                event_type="release.refused",
                zone="local",
                correlation_id=correlation_id,
                actor={"type": "workload", "ref": "decision-service"},
                versions={},
                evidence=(),
                outcome=error.code,
            ),
        )
        _logs.get_logger("critical_path").emit(
            severity_number=SeverityNumber.WARN,
            body="cp.event",
            attributes={"cp.event_type": "release.refused", "cp.correlation_id": correlation_id},
        )
        return None
    return entry.message_id
