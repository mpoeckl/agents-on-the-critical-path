"""Content-free logging helper from section 6.7."""

from collections.abc import Mapping
from contextvars import Context

from opentelemetry import _logs
from opentelemetry._logs import SeverityNumber
from opentelemetry.sdk._logs import LoggerProvider

from critical_path.telemetry.exporters import Filter


def log(
    provider: LoggerProvider,
    filtering: Filter,
    code: str,
    fields: Mapping[str, object] | None = None,
    severity: SeverityNumber = SeverityNumber.INFO,
) -> None:
    """Emit a fixed log code with allowlisted fields only (section 6.7)."""
    if code not in filtering.allowlist.log_bodies:
        filtering.drop()
        code = "cp.telemetry.unlisted"
    provider.get_logger("critical_path").emit(
        severity_number=severity,
        body=code,
        attributes=filtering.attributes(fields),
    )


def security_signal(event_type: str, outcome: str) -> None:
    """Emit a content-free security signal for a refusal or screening hold (sections 7.1, 6.7)."""
    _emit_signal({"cp.event_type": event_type, "cp.outcome": outcome})


def operations_alert(event_type: str) -> None:
    """Emit a content-free operations alert (sections 6.7 and 9.8)."""
    _emit_signal({"cp.event_type": event_type})


def _emit_signal(attributes: Mapping[str, str]) -> None:
    Context().run(
        lambda: _logs.get_logger("critical_path").emit(
            severity_number=SeverityNumber.WARN,
            body="cp.event",
            attributes=attributes,
        )
    )
