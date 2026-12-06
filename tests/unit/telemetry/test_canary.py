"""Tests for the telemetry canary from section 9.10."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from critical_path.core.ids import IdPrefix, new_id
from critical_path.telemetry.allowlist import Allowlist
from critical_path.telemetry.canary import main
from critical_path.telemetry.exporters import (
    Filter,
    FilteringLogExporter,
    FilteringMetricExporter,
    FilteringSpanExporter,
)
from critical_path.telemetry.setup import Telemetry
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.sdk._logs import LoggerProvider
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    MetricsData,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST_PATH = ROOT / "config/telemetry/allowlist.yaml"
TOKEN = "canary." + "a" * 32


class _DropCounter:
    def add(self, value: int) -> None:
        self.value = getattr(self, "value", 0) + value


class _MemoryMetricExporter(MetricExporter):
    def __init__(self) -> None:
        super().__init__()
        self.data: MetricsData | None = None

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
    ) -> MetricExportResult:
        self.data = metrics_data
        return MetricExportResult.SUCCESS

    def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
        pass

    def force_flush(self, timeout_millis: float = 10000) -> bool:
        return True


def _telemetry() -> tuple[
    Telemetry,
    InMemorySpanExporter,
    InMemoryLogRecordExporter,
    _MemoryMetricExporter,
]:
    allowlist = Allowlist(ALLOWLIST_PATH)
    filtering = Filter(allowlist, _DropCounter())
    spans = InMemorySpanExporter()
    tracer_provider = TracerProvider(
        resource=Resource({"service.name": "telemetry-canary"}),
        shutdown_on_exit=False,
    )
    tracer_provider.add_span_processor(SimpleSpanProcessor(FilteringSpanExporter(spans, filtering)))
    logs = InMemoryLogRecordExporter()
    logger_provider = LoggerProvider(
        resource=Resource({"service.name": "telemetry-canary"}),
        shutdown_on_exit=False,
    )
    logger_provider.add_log_record_processor(
        SimpleLogRecordProcessor(FilteringLogExporter(logs, filtering))
    )
    metric_exporter = _MemoryMetricExporter()
    reader = PeriodicExportingMetricReader(
        FilteringMetricExporter(metric_exporter, filtering),
        export_interval_millis=600000,
    )
    meter_provider = MeterProvider(
        resource=Resource({"service.name": "telemetry-canary"}),
        metric_readers=[reader],
        shutdown_on_exit=False,
    )
    return (
        Telemetry(tracer_provider, meter_provider, logger_provider, filtering),
        spans,
        logs,
        metric_exporter,
    )


def _string_values(message: Any) -> Iterator[str]:
    for field, value in message.ListFields():
        if field.type == field.TYPE_STRING:
            if field.is_repeated:
                yield from value
            else:
                yield value
        elif field.type == field.TYPE_MESSAGE:
            values = value if field.is_repeated else (value,)
            for item in values:
                yield from _string_values(item)


def _proto_string_attributes(attributes: Any) -> dict[str, str]:
    return {attribute.key: attribute.value.string_value for attribute in attributes}


def test_refuses_outside_allowed_environments_without_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "production")
    monkeypatch.setattr(
        "critical_path.telemetry.canary.httpx.post",
        lambda *args, **kwargs: pytest.fail("network call on refused probe"),
    )

    assert main() == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "Telemetry canary is permitted only in tier-a or inner-loop.\n"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CANARY_TOKEN", "canary-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"),
        ("CANARY_TOKEN", "canary." + "A" * 32),
        ("CANARY_LIBRARY_RUN_ID", "case-" + "0" * 26),
        ("CANARY_RAW_RUN_ID", "run-invalid"),
    ],
)
def test_refuses_invalid_token_and_run_ids(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    value: str,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "inner-loop")
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        "critical_path.telemetry.canary.httpx.post",
        lambda *args, **kwargs: pytest.fail("network call on invalid settings"),
    )

    assert main() == 2
    assert capsys.readouterr().err == "Telemetry canary settings are invalid.\n"


def test_token_is_rejected_for_every_allowlisted_attribute_name() -> None:
    allowlist = Allowlist(ALLOWLIST_PATH)
    assert all(not allowlist.allows(name, TOKEN) for name in allowlist.attributes)


def test_https_raw_requests_use_configured_certificate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from critical_path.telemetry import canary

    calls: list[dict[str, Any]] = []

    class Response:
        status_code = 200

    def post(url: str, **kwargs: Any) -> Response:
        calls.append({"url": url, **kwargs})
        return Response()

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_CERTIFICATE", "/path/to/collector-ca.pem")
    monkeypatch.setattr(canary.httpx, "post", post)

    statuses = canary._post_raw(
        "https://collector.example",
        TOKEN,
        new_id(IdPrefix.RUN),
    )

    assert statuses == {"traces": 200, "logs": 200, "metrics": 200}
    assert len(calls) == 3
    assert all(call["verify"] == "/path/to/collector-ca.pem" for call in calls)
    assert all(call["headers"]["Content-Type"] == "application/x-protobuf" for call in calls)


def test_raw_metric_points_start_before_their_time() -> None:
    from critical_path.telemetry import canary

    request = ExportMetricsServiceRequest.FromString(
        canary._raw_requests(TOKEN, new_id(IdPrefix.RUN))["metrics"]
    )
    points = [
        point
        for resource in request.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        for point in metric.sum.data_points
    ]
    assert len(points) == 4
    assert all(0 < point.start_time_unix_nano < point.time_unix_nano for point in points)


def test_raw_requests_and_library_filter_controls(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    telemetry, spans, logs, metric_exporter = _telemetry()
    monkeypatch.setattr("critical_path.telemetry.canary.configure", lambda **kwargs: telemetry)
    library_run_id = new_id(IdPrefix.RUN)
    raw_run_id = new_id(IdPrefix.RUN)
    monkeypatch.setenv("DEPLOYMENT_ENVIRONMENT", "inner-loop")
    monkeypatch.setenv("DEPLOYMENT_ZONE", "local")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1")
    monkeypatch.setenv("TELEMETRY_ALLOWLIST_PATH", str(ALLOWLIST_PATH))
    monkeypatch.setenv("CANARY_TOKEN", TOKEN)
    monkeypatch.setenv("CANARY_LIBRARY_RUN_ID", library_run_id)
    monkeypatch.setenv("CANARY_RAW_RUN_ID", raw_run_id)

    requests: dict[str, tuple[str, bytes]] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers["Content-Length"])
            requests[self.path] = (self.headers["Content-Type"], self.rfile.read(length))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    endpoint = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", endpoint)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        assert main() == 0
    finally:
        server.shutdown()
        thread.join()
        server.server_close()

    output = capsys.readouterr()
    assert TOKEN in output.out and TOKEN in output.err
    result = json.loads(output.out.splitlines()[-1])
    assert set(result) == {"token", "libraryRunId", "rawRunId", "raw"}
    assert result["token"] == TOKEN
    assert result["libraryRunId"] == library_run_id
    assert result["rawRunId"] == raw_run_id
    assert result["raw"] == {"traces": 200, "logs": 200, "metrics": 200}
    assert set(requests) == {"/v1/traces", "/v1/logs", "/v1/metrics"}
    assert all(content_type == "application/x-protobuf" for content_type, _ in requests.values())

    trace_request = ExportTraceServiceRequest.FromString(requests["/v1/traces"][1])
    log_request = ExportLogsServiceRequest.FromString(requests["/v1/logs"][1])
    metric_request = ExportMetricsServiceRequest.FromString(requests["/v1/metrics"][1])
    assert TOKEN in list(_string_values(trace_request))
    assert TOKEN in list(_string_values(log_request))
    assert TOKEN in list(_string_values(metric_request))
    canary_span = trace_request.resource_spans[0].scope_spans[0].spans[0]
    canary_resource = trace_request.resource_spans[0].resource
    canary_scope = trace_request.resource_spans[0].scope_spans[0].scope
    assert _proto_string_attributes(canary_resource.attributes) == {
        TOKEN: TOKEN,
        "service.name": TOKEN,
    }
    assert canary_scope.name == TOKEN and canary_scope.version == TOKEN
    assert _proto_string_attributes(canary_scope.attributes) == {TOKEN: TOKEN}
    assert canary_span.name == TOKEN
    assert canary_span.status.message == TOKEN
    assert canary_span.trace_state == TOKEN
    assert _proto_string_attributes(canary_span.attributes) == {
        "cp.case_id": TOKEN,
        TOKEN: TOKEN,
        "url.full": f"https://example.invalid/{TOKEN}?query={TOKEN}",
        "db.query.text": TOKEN,
        "http.request.header.x-canary": TOKEN,
        "cp.count": TOKEN,
    }
    assert canary_span.events[0].name == TOKEN
    assert _proto_string_attributes(canary_span.events[0].attributes) == {
        TOKEN: TOKEN,
        "cp.case_id": TOKEN,
    }
    assert _proto_string_attributes(canary_span.events[1].attributes) == {
        "exception.type": "ValueError",
        "exception.message": TOKEN,
        "exception.stacktrace": TOKEN,
    }
    assert canary_span.links[0].trace_state == TOKEN
    assert _proto_string_attributes(canary_span.links[0].attributes) == {
        TOKEN: TOKEN,
        "cp.case_id": TOKEN,
    }
    canary_logs = log_request.resource_logs[0].scope_logs[0].log_records
    assert canary_logs[0].body.string_value == TOKEN
    assert canary_logs[0].severity_text == TOKEN
    assert canary_logs[0].event_name == TOKEN
    assert _proto_string_attributes(canary_logs[0].attributes) == {
        "cp.case_id": TOKEN,
        TOKEN: TOKEN,
        "url.full": f"https://example.invalid/{TOKEN}?query={TOKEN}",
    }
    assert canary_logs[1].body.kvlist_value.values[0].key == TOKEN
    assert canary_logs[1].body.kvlist_value.values[0].value.string_value == TOKEN
    assert _proto_string_attributes(canary_logs[1].attributes)["exception.message"] == TOKEN
    assert _proto_string_attributes(canary_logs[1].attributes)["exception.stacktrace"] == TOKEN
    assert metric_request.resource_metrics[0].scope_metrics[0].metrics[0].description == TOKEN
    assert (
        metric_request.resource_metrics[0]
        .scope_metrics[0]
        .metrics[0]
        .sum.data_points[0]
        .exemplars[0]
        .filtered_attributes[0]
        .key
        == TOKEN
    )
    assert (
        metric_request.resource_metrics[0]
        .scope_metrics[0]
        .metrics[1]
        .sum.data_points[0]
        .attributes[0]
        .value.string_value
        == TOKEN
    )
    metadata_metric = metric_request.resource_metrics[0].scope_metrics[0].metrics[2]
    assert metadata_metric.name == "cp.count"
    assert metadata_metric.description == TOKEN and metadata_metric.unit == TOKEN
    assert metadata_metric.sum.data_points[0].attributes[0].value.string_value == raw_run_id
    assert metadata_metric.sum.data_points[0].exemplars[0].filtered_attributes[0].key == TOKEN
    raw_control_span = trace_request.resource_spans[1].scope_spans[0].spans[0]
    assert raw_control_span.name == "cp.operation"
    assert raw_control_span.attributes[0].key == "cp.run_id"
    assert raw_control_span.attributes[0].value.string_value == raw_run_id
    raw_control_log = log_request.resource_logs[1].scope_logs[0].log_records[0]
    assert raw_control_log.body.string_value == "cp.event"
    assert raw_control_log.attributes[0].value.string_value == raw_run_id
    raw_control_metric = metric_request.resource_metrics[1].scope_metrics[0].metrics[0]
    assert raw_control_metric.name == "cp.count"
    assert raw_control_metric.sum.data_points[0].attributes[0].value.string_value == raw_run_id
    assert any(
        span.attributes.get("cp.run_id") == library_run_id for span in spans.get_finished_spans()
    )
    assert any(
        record.log_record.body == "cp.event"
        and record.log_record.attributes.get("cp.run_id") == library_run_id
        for record in logs.get_finished_logs()
    )
    assert metric_exporter.data is not None
    assert TOKEN not in str(spans.get_finished_spans())
    assert TOKEN not in str(logs.get_finished_logs())
    assert TOKEN not in str(metric_exporter.data)
    assert telemetry.filtering.counter.value > 0
    assert any(
        metric.name == "cp.count"
        and any(
            point.attributes.get("cp.run_id") == library_run_id for point in metric.data.data_points
        )
        for resource in metric_exporter.data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
    )
