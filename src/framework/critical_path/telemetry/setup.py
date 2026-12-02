"""OpenTelemetry setup and service-side filtering from sections 6.7 and 15.4."""

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from opentelemetry import _logs, metrics, propagate, trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LogRecordProcessor, ReadWriteLogRecord
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.metrics.view import View
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Span, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.correlation import get_correlation
from critical_path.telemetry.exporters import (
    Filter,
    FilteringLogExporter,
    FilteringMetricExporter,
    FilteringSpanExporter,
)
from critical_path.telemetry.propagation import TraceparentPropagator


class _SpanCorrelation(SpanProcessor):
    def on_start(self, span: Span, parent_context: Context | None = None) -> None:
        correlation = get_correlation()
        if correlation:
            span.set_attribute("cp.correlation_id", correlation)


class _LogCorrelation(LogRecordProcessor):
    def on_emit(self, log_record: ReadWriteLogRecord) -> None:
        correlation = get_correlation()
        if correlation:
            log_record.log_record.attributes = {
                **(log_record.log_record.attributes or {}),
                "cp.correlation_id": correlation,
            }

    def shutdown(self) -> None:
        pass

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return True


@dataclass(frozen=True)
class Telemetry:
    """Providers and allowlist configured for a service (section 15.4)."""

    tracer_provider: TracerProvider
    meter_provider: MeterProvider
    logger_provider: LoggerProvider
    filtering: Filter


def configure(
    *,
    service_name: str,
    environment: str,
    zone: str,
    collector_endpoint: str,
    allowlist_path: str | Path,
) -> Telemetry:
    """Configure collector-only OTLP export and tracecontext propagation (section 6.7)."""
    for name in ("ENABLE_SENSITIVE_DATA", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"):
        if os.environ.get(name, "").strip().lower() in {"true", "1", "yes", "on"}:
            raise ValueError("Sensitive telemetry capture is not permitted")
    endpoint = urlsplit(collector_endpoint)
    if (
        endpoint.scheme not in {"http", "https"}
        or not endpoint.hostname
        or endpoint.username is not None
        or endpoint.password is not None
        or endpoint.query
        or endpoint.fragment
    ):
        raise ValueError("Invalid collector endpoint")
    allowlist = Allowlist(allowlist_path)
    resource_attributes = {
        "service.name": service_name,
        "deployment.environment.name": environment,
        "cp.zone": zone,
    }
    if not all(allowlist.allows(key, value) for key, value in resource_attributes.items()):
        raise ValueError("Invalid telemetry resource configuration")
    resource = Resource(resource_attributes)
    base = collector_endpoint.rstrip("/")
    disabled = os.environ.get("OTEL_SDK_DISABLED", "").lower() == "true"

    # The counter and its exporter share the meter provider. The reference is set
    # before the periodic reader can perform its first collection.
    class _Counter:
        counter: metrics.Counter

        def add(self, value: int) -> None:
            self.counter.add(value)

    counter = _Counter()
    filtering = Filter(allowlist, counter)
    readers = (
        []
        if disabled
        else [
            PeriodicExportingMetricReader(
                FilteringMetricExporter(
                    OTLPMetricExporter(endpoint=f"{base}/v1/metrics"), filtering
                )
            )
        ]
    )
    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=readers,
        views=[View(instrument_name="*", attribute_keys=set(allowlist.attributes))],
    )
    counter.counter = meter_provider.get_meter("critical_path").create_counter(
        "cp.telemetry.dropped"
    )
    tracer_provider = TracerProvider(resource=resource, meter_provider=meter_provider)
    tracer_provider.add_span_processor(_SpanCorrelation())
    if not disabled:
        tracer_provider.add_span_processor(
            BatchSpanProcessor(
                FilteringSpanExporter(OTLPSpanExporter(endpoint=f"{base}/v1/traces"), filtering)
            )
        )
    logger_provider = LoggerProvider(resource=resource, meter_provider=meter_provider)
    logger_provider.add_log_record_processor(_LogCorrelation())
    if not disabled:
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(
                FilteringLogExporter(OTLPLogExporter(endpoint=f"{base}/v1/logs"), filtering)
            )
        )
    propagate.set_global_textmap(TraceparentPropagator())
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(meter_provider)
    _logs.set_logger_provider(logger_provider)
    if (
        trace.get_tracer_provider() is not tracer_provider
        or metrics.get_meter_provider() is not meter_provider
        or _logs.get_logger_provider() is not logger_provider
    ):
        raise RuntimeError("Telemetry providers are already configured")
    return Telemetry(tracer_provider, meter_provider, logger_provider, filtering)
