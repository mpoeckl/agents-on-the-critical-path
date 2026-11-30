from pathlib import Path

import pytest
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.correlation import (
    accept_correlation,
    get_correlation,
    inject_correlation,
    reset_correlation,
    set_correlation,
)
from critical_path.telemetry.exporters import (
    Filter,
    FilteringLogExporter,
    FilteringMetricExporter,
    FilteringSpanExporter,
)
from critical_path.telemetry.logging import log
from critical_path.telemetry.setup import _LogCorrelation, _SpanCorrelation, configure
from opentelemetry import baggage, propagate
from opentelemetry.context import Context
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    InMemoryMetricReader,
    MetricExporter,
    MetricExportResult,
    MetricsData,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Status, StatusCode

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = ROOT / "config/telemetry/allowlist.yaml"
CANARY = "CANARY-secret?private=content"


@pytest.fixture
def filtering() -> tuple[Filter, InMemoryMetricReader]:
    reader = InMemoryMetricReader()
    meter = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    counter = meter.get_meter("test").create_counter("cp.telemetry.dropped")
    return Filter(Allowlist(ALLOWLIST), counter), reader


def test_allowlist_formats_and_catalogue() -> None:
    allowlist = Allowlist(ALLOWLIST)
    assert allowlist.allows("cp.event_type", "model.called")
    assert not allowlist.allows("cp.event_type", "not.catalogued")
    assert allowlist.allows("cp.correlation_id", new_id(IdPrefix.CORRELATION))
    assert not allowlist.allows("cp.correlation_id", new_id(IdPrefix.CASE))
    assert allowlist.allows("http.route", "/healthz")
    assert not allowlist.allows("http.route", "/healthz?query=CANARY")
    assert allowlist.allows("http.response.status_code", 200)
    assert not allowlist.allows("http.response.status_code", True)
    assert not allowlist.allows("cp.cost", float("nan"))
    assert not allowlist.allows("cp.count", 10**400)
    assert not allowlist.allows("cp.outcome", "sensitive-private-content")
    assert not allowlist.allows("cp.model", "https://example.test/private")
    assert not allowlist.allows("cp.prompt", "sensitive-private-content")


def test_filtered_spans_and_logs(filtering: tuple[Filter, InMemoryMetricReader]) -> None:
    policy, reader = filtering
    spans = InMemorySpanExporter()
    logs = InMemoryLogRecordExporter()
    resource = Resource({"service.name": "workflow-host", "secret": CANARY})
    tracer_provider = TracerProvider(resource=resource, shutdown_on_exit=False)
    tracer_provider.add_span_processor(_SpanCorrelation())
    tracer_provider.add_span_processor(SimpleSpanProcessor(FilteringSpanExporter(spans, policy)))
    logger_provider = LoggerProvider(resource=resource, shutdown_on_exit=False)
    logger_provider.add_log_record_processor(_LogCorrelation())
    logger_provider.add_log_record_processor(
        SimpleLogRecordProcessor(FilteringLogExporter(logs, policy))
    )
    token = set_correlation(CANARY)
    try:
        correlation = get_correlation()
        assert is_generated_id(correlation, IdPrefix.CORRELATION)
        with tracer_provider.get_tracer(CANARY).start_as_current_span(CANARY) as span:
            span.set_attribute("http.route", f"/healthz?token={CANARY}")
            span.set_attribute("cp.event_type", "model.called")
            span.set_attribute("unknown", CANARY)
            span.add_event(CANARY, {"unknown": CANARY})
            span.record_exception(ValueError(CANARY))
            span.set_status(Status(StatusCode.ERROR, CANARY))
            logger_provider.get_logger(CANARY).emit(
                body=CANARY,
                attributes={"cp.event_type": "tool.called", "url.full": CANARY},
                event_name=CANARY,
                exception=ValueError(CANARY),
            )
            log(logger_provider, policy, "cp.event", {"cp.event_type": "model.called"})
    finally:
        reset_correlation(token)
    exported_span = spans.get_finished_spans()[0]
    exported_logs = logs.get_finished_logs()
    assert CANARY not in exported_span.to_json()
    assert CANARY not in str(exported_logs)
    assert exported_span.name == "cp.telemetry.unlisted"
    assert exported_span.status.description is None
    assert exported_span.attributes["cp.correlation_id"] == correlation
    assert exported_span.attributes["cp.event_type"] == "model.called"
    assert len(exported_span.events) == 1
    assert exported_span.events[0].attributes == {"error.type": "ValueError"}
    assert exported_logs[0].log_record.body == "cp.telemetry.unlisted"
    assert exported_logs[0].log_record.attributes["cp.correlation_id"] == correlation
    assert exported_logs[0].log_record.attributes["error.type"] == "ValueError"
    assert exported_logs[1].log_record.body == "cp.event"
    assert exported_logs[1].log_record.attributes["cp.event_type"] == "model.called"
    data = reader.get_metrics_data()
    assert data is not None
    assert data.resource_metrics[0].scope_metrics[0].metrics[0].data.data_points[0].value > 0


class _MetricSink(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.data: MetricsData | None = None

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: object
    ) -> MetricExportResult:
        self.data = metrics_data
        return MetricExportResult.SUCCESS

    def shutdown(self, timeout_millis: float = 30000, **kwargs: object) -> None:
        pass

    def force_flush(self, timeout_millis: float = 10000) -> bool:
        return True


def test_metric_export_filter(filtering: tuple[Filter, InMemoryMetricReader]) -> None:
    policy, _ = filtering
    reader = InMemoryMetricReader()
    provider = MeterProvider(
        metric_readers=[reader], resource=Resource({"secret": CANARY}), shutdown_on_exit=False
    )
    meter = provider.get_meter(CANARY)
    meter.create_counter("cp.count", description=CANARY, unit=CANARY).add(
        1, {"cp.zone": "local", "http.route": f"/?{CANARY}", "unknown": CANARY}
    )
    meter.create_counter("cp.count", description=CANARY, unit=CANARY).add(2, {"cp.zone": "local"})
    meter.create_counter("canary.unlisted").add(1)
    data = reader.get_metrics_data()
    assert data is not None
    sink = _MetricSink()
    FilteringMetricExporter(sink, policy).export(data)
    assert sink.data is not None
    assert CANARY not in str(sink.data)
    result = sink.data.resource_metrics[0].scope_metrics[0].metrics
    assert len(result) == 1
    assert result[0].data.data_points[0].attributes == {"cp.zone": "local"}
    assert result[0].data.data_points[0].value == 2
    assert len(result[0].data.data_points) == 1


def test_correlation_header_is_validated() -> None:
    correlation = new_id(IdPrefix.CORRELATION)
    token = accept_correlation({"x-correlation-id": correlation})
    try:
        carrier: dict[str, str] = {}
        inject_correlation(carrier)
        assert carrier == {"x-correlation-id": correlation}
    finally:
        reset_correlation(token)
    token = accept_correlation({"x-correlation-id": CANARY})
    try:
        assert is_generated_id(get_correlation(), IdPrefix.CORRELATION)
        assert get_correlation() != CANARY
    finally:
        reset_correlation(token)


@pytest.mark.parametrize(
    "name",
    ["ENABLE_SENSITIVE_DATA", "OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT"],
)
@pytest.mark.parametrize("value", ["true", "1", "YES", "On"])
def test_sensitive_capture_refused(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match="Sensitive telemetry"):
        configure(
            service_name="workflow-host",
            environment="test",
            zone="local",
            collector_endpoint="http://localhost:4318",
            allowlist_path=ALLOWLIST,
        )


def test_setup_does_not_propagate_baggage() -> None:
    configured = configure(
        service_name="workflow-host",
        environment="test",
        zone="local",
        collector_endpoint="http://localhost:4318",
        allowlist_path=ALLOWLIST,
    )
    try:
        context = baggage.set_baggage("private", CANARY, context=Context())
        carrier: dict[str, str] = {}
        propagate.inject(carrier, context=context)
        assert "baggage" not in carrier
        extracted = propagate.extract({"baggage": f"private={CANARY}"})
        assert not baggage.get_all(extracted)
        extracted = propagate.extract(
            {
                "traceparent": "00-0123456789abcdef0123456789abcdef-0123456789abcdef-01",
                "tracestate": "private=sensitive-content",
            }
        )
        carrier = {}
        propagate.inject(carrier, context=extracted)
        assert "traceparent" in carrier
        assert "tracestate" not in carrier
    finally:
        configured.tracer_provider.shutdown()
        configured.logger_provider.shutdown()
        configured.meter_provider.shutdown()
