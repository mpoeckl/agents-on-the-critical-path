"""Content-free logging helper from section 6.7."""

from collections.abc import Mapping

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
