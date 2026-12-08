import math
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from boundary_gateway.app import _dead_letter_alert as boundary_dead_letter_alert
from boundary_gateway.app import _security_event as boundary_security_event
from critical_path.agents.execution import _record_model_run_metrics
from critical_path.core.canonical import canonical_json
from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.exchange.outbox import record_release_refusal
from critical_path.models import (
    ModelCallError,
    create_chat_model,
    create_embedding_model,
    load_model_roles,
    load_profiles,
)
from critical_path.models import client as model_client
from critical_path.telemetry import logging as telemetry_logging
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
from critical_path.telemetry.logging import log, operations_alert, security_signal
from critical_path.telemetry.setup import _LogCorrelation, _SpanCorrelation, configure
from exchange_relay.app import _dead_letter_alert as relay_dead_letter_alert
from exchange_relay.app import _security_event as relay_security_event
from opentelemetry import baggage, propagate
from opentelemetry._logs import SeverityNumber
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

from tests.model_double import Content, Refusal, ScriptedModel

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = ROOT / "config/telemetry/allowlist.yaml"
MODELS = ROOT / "config/models"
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
    assert allowlist.allows("cp.model", "test-model")
    assert allowlist.allows("cp.model", "test-model-first")
    assert allowlist.allows("cp.model", "test-model-second")
    assert allowlist.allows("cp.model", "qwen2.5:7b-instruct")
    assert allowlist.allows("cp.model", "all-minilm:22m")
    assert allowlist.allows("cp.prompt", "hello-explorer-v1")
    assert allowlist.allows("cp.decision_type", "hello-decision")
    assert allowlist.allows("cp.outcome", "called")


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


def test_security_and_operations_signals_are_content_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    exporter = InMemoryLogRecordExporter()
    provider = LoggerProvider(shutdown_on_exit=False)
    provider.add_log_record_processor(_LogCorrelation())
    provider.add_log_record_processor(SimpleLogRecordProcessor(exporter))
    monkeypatch.setattr(telemetry_logging._logs, "get_logger", provider.get_logger)
    correlation_token = set_correlation(new_id(IdPrefix.CORRELATION))

    def assert_one(call: Callable[[], None], expected: dict[str, str]) -> None:
        before = len(exporter.get_finished_logs())
        call()
        records = exporter.get_finished_logs()
        assert len(records) == before + 1
        record = records[-1].log_record
        assert record.severity_number == SeverityNumber.WARN
        assert record.body == "cp.event"
        assert dict(record.attributes or {}) == expected

    class _Connection:
        class _Cursor:
            def close(self) -> None:
                pass

        def cursor(self) -> _Cursor:
            return self._Cursor()

        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

        def close(self) -> None:
            pass

    class _Writer:
        def append(self, cursor: object, record: object) -> None:
            pass

    calls: list[tuple[Callable[[], None], dict[str, str]]] = [
        (
            lambda: security_signal("exchange.refused", "refused:envelope"),
            {"cp.event_type": "exchange.refused", "cp.outcome": "refused:envelope"},
        ),
        (
            lambda: operations_alert("exchange.dead-lettered"),
            {"cp.event_type": "exchange.dead-lettered"},
        ),
        (
            lambda: relay_security_event("exchange.refused", "refused:envelope"),
            {"cp.event_type": "exchange.refused", "cp.outcome": "refused:envelope"},
        ),
        (
            lambda: boundary_security_event("exchange.refused", "refused:envelope"),
            {"cp.event_type": "exchange.refused", "cp.outcome": "refused:envelope"},
        ),
        (
            relay_dead_letter_alert,
            {"cp.event_type": "exchange.dead-lettered"},
        ),
        (
            boundary_dead_letter_alert,
            {"cp.event_type": "exchange.dead-lettered"},
        ),
        (
            lambda: record_release_refusal(
                _Connection,
                _Writer(),  # type: ignore[arg-type]
                unit="workflow-host",
                outcome="refused:release-recipient",
                correlation_id=new_id(IdPrefix.CORRELATION),
            ),
            {"cp.event_type": "release.refused", "cp.outcome": "refused:release-recipient"},
        ),
    ]
    try:
        for call, expected in calls:
            assert_one(call, expected)
    finally:
        reset_correlation(correlation_token)
        provider.shutdown()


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


def test_model_call_span_contains_only_allowlisted_metadata(
    monkeypatch: pytest.MonkeyPatch,
    filtering: tuple[Filter, InMemoryMetricReader],
) -> None:
    spans = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(FilteringSpanExporter(spans, filtering[0])))
    monkeypatch.setattr(model_client.trace, "get_tracer", provider.get_tracer)
    roles = load_model_roles(MODELS, zone="local", environment="inner-loop")
    profiles = load_profiles(MODELS / "profiles")
    role = replace(roles["reasoning"], input_price_per_million=2, output_price_per_million=4)
    scripted = ScriptedModel()
    scripted.queue(Content(CANARY), Refusal())
    model = create_chat_model(
        role,
        profiles["chat-tools-structured-v1"],
        http_client=scripted.client(),
    )

    model.complete(
        [{"role": "user", "content": CANARY}],
        timeout_seconds=5,
        max_output_tokens=20,
    )
    with pytest.raises(ModelCallError, match="model-refused"):
        model.complete(
            [{"role": "user", "content": CANARY}],
            timeout_seconds=5,
            max_output_tokens=20,
        )

    finished = spans.get_finished_spans()
    span = finished[0]
    assert span.name == "cp.model.call"
    assert span.attributes["cp.model_role"] == "reasoning"
    assert span.attributes["cp.model"] == "test-model"
    assert span.attributes["cp.tokens"] == 15
    assert span.attributes["cp.cost"] == pytest.approx(36 / 1_000_000)
    assert span.attributes["cp.outcome"] == "called"
    assert span.attributes["cp.duration"] >= 0
    assert CANARY not in span.to_json()
    assert finished[1].attributes["cp.outcome"] == "model-refused"
    assert finished[1].attributes["cp.cost"] == pytest.approx(36 / 1_000_000)
    assert CANARY not in finished[1].to_json()


def test_embedding_call_span_contains_no_text(
    monkeypatch: pytest.MonkeyPatch,
    filtering: tuple[Filter, InMemoryMetricReader],
) -> None:
    scripted = ScriptedModel()
    spans = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(FilteringSpanExporter(spans, filtering[0])))
    monkeypatch.setattr(model_client.trace, "get_tracer", provider.get_tracer)
    role = load_model_roles(MODELS, zone="local", environment="inner-loop")["embedding"]
    profiles = load_profiles(MODELS / "profiles")
    model = create_embedding_model(
        role,
        profiles[role.profile],
        http_client=scripted.client(),
    )

    model.embed([CANARY])

    span = spans.get_finished_spans()[0]
    assert span.name == "cp.model.call"
    assert span.attributes["cp.model_role"] == "embedding"
    assert span.attributes["cp.model"] == "test-model"
    assert span.attributes["cp.tokens"] == 1
    assert span.attributes["cp.outcome"] == "called"
    assert CANARY not in span.to_json()


def test_timed_out_model_call_prices_input_and_output_estimates_separately(
    monkeypatch: pytest.MonkeyPatch,
    filtering: tuple[Filter, InMemoryMetricReader],
) -> None:
    spans = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(FilteringSpanExporter(spans, filtering[0])))
    monkeypatch.setattr(model_client.trace, "get_tracer", provider.get_tracer)
    roles = load_model_roles(MODELS, zone="local", environment="inner-loop")
    profiles = load_profiles(MODELS / "profiles")
    role = replace(roles["reasoning"], input_price_per_million=2, output_price_per_million=4)

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("endpoint details", request=request)

    model = create_chat_model(
        role,
        profiles["chat-tools-structured-v1"],
        http_client=httpx.Client(transport=httpx.MockTransport(timeout)),
    )
    messages = [{"role": "user", "content": CANARY}]
    input_tokens = math.ceil(
        len(canonical_json({"messages": messages, "tools": None}).decode("utf-8")) / 4
    )
    output_tokens = 20

    with pytest.raises(ModelCallError, match="model-timeout"):
        model.complete(messages, timeout_seconds=5, max_output_tokens=output_tokens)

    span = spans.get_finished_spans()[0]
    assert span.attributes["cp.tokens"] == input_tokens + output_tokens
    assert span.attributes["cp.cost"] == pytest.approx(
        (input_tokens * 2 + output_tokens * 4) / 1_000_000
    )
    assert span.attributes["cp.outcome"] == "model-timeout"
    assert CANARY not in span.to_json()


def test_agent_run_metrics_are_aggregated_without_case_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import critical_path.agents.execution as execution

    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    monkeypatch.setattr(execution.metrics, "get_meter", provider.get_meter)
    role = load_model_roles(MODELS, zone="local", environment="inner-loop")["reasoning"]

    _record_model_run_metrics(role, "hello-decision", 120, 3)

    data = reader.get_metrics_data()
    assert data is not None
    metrics_by_name = {
        metric.name: metric
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    }
    token_point = metrics_by_name["cp.tokens"].data.data_points[0]
    cost_point = metrics_by_name["cp.cost"].data.data_points[0]
    expected_attributes = {"cp.model_role": "reasoning", "cp.decision_type": "hello-decision"}
    assert token_point.value == 123
    assert token_point.attributes == expected_attributes
    assert cost_point.sum == 0
    assert cost_point.attributes == expected_attributes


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
