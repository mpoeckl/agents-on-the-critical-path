"""Exercise telemetry filtering from sections 6.7 and 9.10."""

import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from opentelemetry._logs import SeverityNumber
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import ExportMetricsServiceRequest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import (
    AnyValue,
    InstrumentationScope,
    KeyValue,
    KeyValueList,
)
from opentelemetry.proto.logs.v1.logs_pb2 import (
    SEVERITY_NUMBER_ERROR,
    LogRecord,
    ResourceLogs,
    ScopeLogs,
)
from opentelemetry.proto.metrics.v1.metrics_pb2 import (
    AGGREGATION_TEMPORALITY_CUMULATIVE,
    Exemplar,
    Metric,
    NumberDataPoint,
    ResourceMetrics,
    ScopeMetrics,
    Sum,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import ResourceSpans, ScopeSpans, Span
from opentelemetry.proto.trace.v1.trace_pb2 import Status as ProtoStatus
from opentelemetry.trace import Link, SpanContext, Status, StatusCode, TraceFlags, TraceState

from critical_path.core.ids import IdPrefix, is_generated_id, new_id
from critical_path.telemetry.logging import log
from critical_path.telemetry.setup import Telemetry, configure

_TOKEN = re.compile(r"^canary\.[0-9a-f]{32}$")
_GATE_MESSAGE = "Telemetry canary is permitted only in tier-a or inner-loop."
_INVALID_MESSAGE = "Telemetry canary settings are invalid."
_FAILED_MESSAGE = "Telemetry canary failed."
_ALLOWLIST_DEFAULT = Path("config/telemetry/allowlist.yaml")
_ENDPOINT_DEFAULT = "http://127.0.0.1:4318"
# The export pipeline converts cumulative sums to delta and sends the first point of a series
# only when its start time is known and earlier than its time, so the raw metric points start
# one second before their time, as the points of an SDK counter do.
_RAW_METRIC_START_OFFSET_NANOSECONDS = 1_000_000_000


def _attribute(name: str, value: str | int) -> KeyValue:
    if isinstance(value, int):
        return KeyValue(key=name, value=AnyValue(int_value=value))
    return KeyValue(key=name, value=AnyValue(string_value=value))


def _resource(token: str) -> Resource:
    return Resource(
        attributes=[
            _attribute(token, token),
            _attribute("service.name", token),
        ]
    )


def _raw_requests(token: str, run_id: str) -> dict[str, bytes]:
    """Build raw OTLP/HTTP protobuf bodies for every canary field in section 9.10."""
    now = time.time_ns()
    metric_start = now - _RAW_METRIC_START_OFFSET_NANOSECONDS
    trace_id = secrets.token_bytes(16)
    span_id = secrets.token_bytes(8)
    link_trace_id = secrets.token_bytes(16)
    link_span_id = secrets.token_bytes(8)
    scope = InstrumentationScope(
        name=token,
        version=token,
        attributes=[_attribute(token, token)],
    )
    trace_canary = Span(
        trace_id=trace_id,
        span_id=span_id,
        trace_state=token,
        name=token,
        start_time_unix_nano=now,
        end_time_unix_nano=now + 1,
        attributes=[
            _attribute("cp.case_id", token),
            _attribute(token, token),
            _attribute("url.full", f"https://example.invalid/{token}?query={token}"),
            _attribute("db.query.text", token),
            _attribute("http.request.header.x-canary", token),
            _attribute("cp.count", token),
        ],
        events=[
            Span.Event(
                time_unix_nano=now,
                name=token,
                attributes=[_attribute(token, token), _attribute("cp.case_id", token)],
            ),
            Span.Event(
                time_unix_nano=now,
                name="exception",
                attributes=[
                    _attribute("exception.type", "ValueError"),
                    _attribute("exception.message", token),
                    _attribute("exception.stacktrace", token),
                ],
            ),
        ],
        links=[
            Span.Link(
                trace_id=link_trace_id,
                span_id=link_span_id,
                trace_state=token,
                attributes=[_attribute(token, token), _attribute("cp.case_id", token)],
            )
        ],
        status=ProtoStatus(code=ProtoStatus.STATUS_CODE_ERROR, message=token),
    )
    trace_control = Span(
        trace_id=secrets.token_bytes(16),
        span_id=secrets.token_bytes(8),
        name="cp.operation",
        start_time_unix_nano=now,
        end_time_unix_nano=now + 1,
        attributes=[_attribute("cp.run_id", run_id)],
        status=ProtoStatus(code=ProtoStatus.STATUS_CODE_OK),
    )
    traces = ExportTraceServiceRequest(
        resource_spans=[
            ResourceSpans(
                resource=_resource(token),
                scope_spans=[ScopeSpans(scope=scope, spans=[trace_canary])],
            ),
            ResourceSpans(
                resource=Resource(attributes=[_attribute("service.name", "telemetry-canary")]),
                scope_spans=[
                    ScopeSpans(
                        scope=InstrumentationScope(name="critical_path"),
                        spans=[trace_control],
                    )
                ],
            ),
        ]
    )

    log_attributes = [
        _attribute("cp.case_id", token),
        _attribute(token, token),
        _attribute("url.full", f"https://example.invalid/{token}?query={token}"),
    ]
    map_body = AnyValue(
        kvlist_value=KeyValueList(
            values=[_attribute(token, token), _attribute("cp.case_id", token)]
        )
    )
    logs = ExportLogsServiceRequest(
        resource_logs=[
            ResourceLogs(
                resource=_resource(token),
                scope_logs=[
                    ScopeLogs(
                        scope=scope,
                        log_records=[
                            LogRecord(
                                time_unix_nano=now,
                                observed_time_unix_nano=now,
                                severity_number=SEVERITY_NUMBER_ERROR,
                                severity_text=token,
                                body=AnyValue(string_value=token),
                                event_name=token,
                                attributes=log_attributes,
                            ),
                            LogRecord(
                                time_unix_nano=now,
                                observed_time_unix_nano=now,
                                body=map_body,
                                attributes=[
                                    *log_attributes,
                                    _attribute("exception.message", token),
                                    _attribute("exception.stacktrace", token),
                                ],
                            ),
                        ],
                    )
                ],
            ),
            ResourceLogs(
                resource=Resource(attributes=[_attribute("service.name", "telemetry-canary")]),
                scope_logs=[
                    ScopeLogs(
                        scope=InstrumentationScope(name="critical_path"),
                        log_records=[
                            LogRecord(
                                time_unix_nano=now,
                                observed_time_unix_nano=now,
                                body=AnyValue(string_value="cp.event"),
                                attributes=[
                                    _attribute("cp.run_id", run_id),
                                    _attribute("cp.event_type", "run.started"),
                                ],
                            )
                        ],
                    )
                ],
            ),
        ]
    )

    exemplar = Exemplar(
        filtered_attributes=[_attribute(token, token)],
        time_unix_nano=now,
        span_id=span_id,
        trace_id=trace_id,
        as_int=1,
    )
    metric_canary = Metric(
        name=token,
        description=token,
        unit=token,
        sum=Sum(
            data_points=[
                NumberDataPoint(
                    start_time_unix_nano=metric_start,
                    time_unix_nano=now,
                    as_int=1,
                    attributes=[_attribute("cp.case_id", token), _attribute(token, token)],
                    exemplars=[exemplar],
                )
            ],
            aggregation_temporality=AGGREGATION_TEMPORALITY_CUMULATIVE,
            is_monotonic=True,
        ),
    )
    metric_with_bad_value = Metric(
        name="cp.count",
        sum=Sum(
            data_points=[
                NumberDataPoint(
                    start_time_unix_nano=metric_start,
                    time_unix_nano=now,
                    as_int=1,
                    attributes=[_attribute("cp.count", token)],
                )
            ],
            aggregation_temporality=AGGREGATION_TEMPORALITY_CUMULATIVE,
            is_monotonic=True,
        ),
    )
    metric_metadata = Metric(
        name="cp.count",
        description=token,
        unit=token,
        sum=Sum(
            data_points=[
                NumberDataPoint(
                    start_time_unix_nano=metric_start,
                    time_unix_nano=now,
                    as_int=1,
                    attributes=[_attribute("cp.run_id", run_id)],
                    exemplars=[exemplar],
                )
            ],
            aggregation_temporality=AGGREGATION_TEMPORALITY_CUMULATIVE,
            is_monotonic=True,
        ),
    )
    metric_control = Metric(
        name="cp.count",
        sum=Sum(
            data_points=[
                NumberDataPoint(
                    start_time_unix_nano=metric_start,
                    time_unix_nano=now,
                    as_int=1,
                    attributes=[_attribute("cp.run_id", run_id)],
                )
            ],
            aggregation_temporality=AGGREGATION_TEMPORALITY_CUMULATIVE,
            is_monotonic=True,
        ),
    )
    metrics_request = ExportMetricsServiceRequest(
        resource_metrics=[
            ResourceMetrics(
                resource=_resource(token),
                scope_metrics=[
                    ScopeMetrics(
                        scope=scope,
                        metrics=[
                            metric_canary,
                            metric_with_bad_value,
                            metric_metadata,
                        ],
                    )
                ],
            ),
            ResourceMetrics(
                resource=Resource(attributes=[_attribute("service.name", "telemetry-canary")]),
                scope_metrics=[
                    ScopeMetrics(
                        scope=InstrumentationScope(name="critical_path"),
                        metrics=[metric_control],
                    )
                ],
            ),
        ]
    )
    return {
        "traces": traces.SerializeToString(),
        "logs": logs.SerializeToString(),
        "metrics": metrics_request.SerializeToString(),
    }


def _emit_library(telemetry: Telemetry, token: str, run_id: str) -> None:
    """Send canary fields and positive controls through the section 6.7 filter."""
    tracer = telemetry.tracer_provider.get_tracer(token)
    linked_context = SpanContext(
        trace_id=int.from_bytes(secrets.token_bytes(16), "big"),
        span_id=int.from_bytes(secrets.token_bytes(8), "big"),
        is_remote=False,
        trace_flags=TraceFlags(1),
        trace_state=TraceState([("canary", token)]),
    )
    with tracer.start_as_current_span(token) as span:
        span.set_attribute("cp.case_id", token)
        span.set_attribute("unlisted", token)
        span.set_attribute("url.full", f"https://example.invalid/{token}?query={token}")
        span.set_attribute("db.query.text", token)
        span.set_attribute("http.request.header.x-canary", token)
        span.add_event(token, {"cp.case_id": token, "unlisted": token})
        span.add_event("exception", {"exception.type": "ValueError", "exception.message": token})
        span.record_exception(ValueError(token))
        span.set_status(Status(StatusCode.ERROR, token))
    with tracer.start_as_current_span("cp.operation") as span:
        span.set_attribute("cp.case_id", token)
        span.set_status(Status(StatusCode.ERROR, token))
    with tracer.start_as_current_span(
        "cp.operation",
        links=[Link(linked_context, {"cp.case_id": token})],
    ) as span:
        span.set_attribute("cp.run_id", run_id)
    logger = telemetry.logger_provider.get_logger("critical_path")
    log(telemetry.logger_provider, telemetry.filtering, token, {"cp.case_id": token})
    logger.emit(
        severity_number=SeverityNumber.ERROR,
        severity_text=token,
        body=token,
        event_name=token,
        attributes={"cp.case_id": token, "unlisted": token},
        exception=ValueError(token),
    )
    log(
        telemetry.logger_provider,
        telemetry.filtering,
        "cp.event",
        {"cp.run_id": run_id, "cp.event_type": "run.started"},
    )
    meter = telemetry.meter_provider.get_meter("critical_path")
    meter.create_counter(token).add(1, {"cp.case_id": token})
    meter.create_counter("cp.count").add(1, {"cp.case_id": token})
    meter.create_counter("cp.count").add(1, {"cp.run_id": run_id})


def _post_raw(endpoint: str, token: str, run_id: str) -> dict[str, int | None]:
    """Send raw protobuf OTLP/HTTP requests without using the service filter."""
    parsed = urlsplit(endpoint)
    certificate = os.environ.get("OTEL_EXPORTER_OTLP_CERTIFICATE")
    verify: str | bool = certificate if parsed.scheme == "https" and certificate else True
    result: dict[str, int | None] = {}
    for signal, body in _raw_requests(token, run_id).items():
        try:
            response = httpx.post(
                f"{endpoint.rstrip('/')}/v1/{signal}",
                content=body,
                headers={"Content-Type": "application/x-protobuf"},
                timeout=10,
                verify=verify,
            )
            result[signal] = response.status_code
        except httpx.HTTPError:
            result[signal] = None
    return result


def _settings() -> tuple[str, str, str]:
    token = os.environ.get("CANARY_TOKEN") or f"canary.{secrets.token_hex(16)}"
    library_run_id = os.environ.get("CANARY_LIBRARY_RUN_ID") or new_id(IdPrefix.RUN)
    raw_run_id = os.environ.get("CANARY_RAW_RUN_ID") or new_id(IdPrefix.RUN)
    if (
        _TOKEN.fullmatch(token) is None
        or not is_generated_id(library_run_id, IdPrefix.RUN)
        or not is_generated_id(raw_run_id, IdPrefix.RUN)
    ):
        raise ValueError(_INVALID_MESSAGE)
    return token, library_run_id, raw_run_id


def main() -> int:
    """Run the gated library and raw collector probe from section 9.10."""
    environment = os.environ.get("DEPLOYMENT_ENVIRONMENT")
    if environment not in {"tier-a", "inner-loop"}:
        print(_GATE_MESSAGE, file=sys.stderr)
        return 2
    try:
        token, library_run_id, raw_run_id = _settings()
    except ValueError:
        print(_INVALID_MESSAGE, file=sys.stderr)
        return 2
    zone = os.environ.get("DEPLOYMENT_ZONE")
    if zone not in {"local", "cloud"}:
        print(_INVALID_MESSAGE, file=sys.stderr)
        return 2

    print(token)
    print(token, file=sys.stderr)
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", _ENDPOINT_DEFAULT)
    allowlist_path = os.environ.get("TELEMETRY_ALLOWLIST_PATH", str(_ALLOWLIST_DEFAULT))
    raw_status: dict[str, int | None] = {"traces": None, "logs": None, "metrics": None}
    telemetry: Telemetry | None = None
    failed = False
    try:
        telemetry = configure(
            service_name="telemetry-canary",
            environment=environment,
            zone=zone,
            collector_endpoint=endpoint,
            allowlist_path=allowlist_path,
        )
        _emit_library(telemetry, token, library_run_id)
        flushed = all(
            (
                telemetry.tracer_provider.force_flush(10000),
                telemetry.logger_provider.force_flush(10000),
                telemetry.meter_provider.force_flush(10000),
            )
        )
        if not flushed:
            failed = True
        raw_status = _post_raw(endpoint, token, raw_run_id)
        if any(status != 200 for status in raw_status.values()):
            failed = True
    except Exception:
        failed = True
    finally:
        if telemetry is not None:
            for provider in (
                telemetry.tracer_provider,
                telemetry.logger_provider,
                telemetry.meter_provider,
            ):
                try:
                    provider.shutdown()
                except Exception:
                    failed = True

    print(
        json.dumps(
            {
                "token": token,
                "libraryRunId": library_run_id,
                "rawRunId": raw_run_id,
                "raw": raw_status,
            },
            separators=(",", ":"),
        )
    )
    if failed:
        print(_FAILED_MESSAGE, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
