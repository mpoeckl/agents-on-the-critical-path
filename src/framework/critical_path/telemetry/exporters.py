"""Export-time telemetry filtering under section 6.7."""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from opentelemetry._logs import LogRecord
from opentelemetry.sdk._logs import ReadableLogRecord
from opentelemetry.sdk._logs.export import LogRecordExporter, LogRecordExportResult
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import Link, SpanContext, Status

from critical_path.telemetry.allowlist import Allowlist

_SCOPE = InstrumentationScope("critical_path")


class Filter:
    """Apply the allowlist and count dropped fields (section 6.7)."""

    def __init__(self, allowlist: Allowlist, counter: Any) -> None:
        self.allowlist = allowlist
        self.counter = counter

    def drop(self, count: int = 1) -> None:
        """Count excluded telemetry fields (section 6.7)."""
        if count:
            self.counter.add(count)

    def attributes(self, attributes: Mapping[str, Any] | None) -> dict[str, Any]:
        """Drop attributes whose name, type or value is not allowed (section 6.7)."""
        result = {}
        for name, value in (attributes or {}).items():
            if self.allowlist.allows(name, value):
                result[name] = value
            else:
                self.drop()
        return result

    def resource(self, resource: Resource) -> Resource:
        """Remove resource metadata outside the allowlist (section 6.7)."""
        return Resource(self.attributes(resource.attributes))

    def context(self, context: SpanContext | None) -> SpanContext | None:
        """Discard untrusted trace state while retaining trace identifiers (section 6.7)."""
        if context is None:
            return None
        if context.trace_state:
            self.drop(len(context.trace_state))
        return SpanContext(
            context.trace_id, context.span_id, context.is_remote, context.trace_flags
        )

    def exception_attributes(self, attrs: Mapping[str, Any] | None) -> dict[str, Any]:
        """Reduce an exception event to its class name (section 6.7)."""
        attrs = attrs or {}
        result: dict[str, Any] = {}
        exception_type = attrs.get("exception.type")
        if isinstance(exception_type, str):
            name = exception_type.rsplit(".", 1)[-1]
            if self.allowlist.allows("error.type", name):
                result["error.type"] = name
        self.drop(len(attrs) - (1 if result else 0))
        return result


class FilteringSpanExporter(SpanExporter):
    """Filter spans before forwarding them to the zone collector (section 6.7)."""

    def __init__(self, exporter: SpanExporter, filtering: Filter) -> None:
        self.exporter = exporter
        self.filter = filtering

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        """Remove unlisted span fields, events, descriptions and exception content."""
        safe = []
        for span in spans:
            name = span.name
            if name not in self.filter.allowlist.span_names:
                self.filter.drop()
                name = "cp.telemetry.unlisted"
            events = []
            for event in span.events:
                if event.name not in self.filter.allowlist.event_names:
                    self.filter.drop(1 + len(event.attributes or {}))
                    continue
                attrs = (
                    self.filter.exception_attributes(event.attributes)
                    if event.name == "exception"
                    else self.filter.attributes(event.attributes)
                )
                events.append(Event(event.name, attrs, event.timestamp))
            if span.status.description:
                self.filter.drop()
            links = []
            for link in span.links:
                context = self.filter.context(link.context)
                if context is not None:
                    links.append(Link(context, self.filter.attributes(link.attributes)))
            safe.append(
                ReadableSpan(
                    name=name,
                    context=self.filter.context(span.context),
                    parent=self.filter.context(span.parent),
                    resource=self.filter.resource(span.resource),
                    attributes=self.filter.attributes(span.attributes),
                    events=events,
                    links=links,
                    kind=span.kind,
                    status=Status(span.status.status_code),
                    start_time=span.start_time,
                    end_time=span.end_time,
                    instrumentation_scope=_SCOPE,
                )
            )
        return self.exporter.export(safe)

    def shutdown(self) -> None:
        """Shut down the wrapped exporter."""
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the wrapped exporter."""
        return self.exporter.force_flush(timeout_millis)


class FilteringLogExporter(LogRecordExporter):
    """Filter log records before forwarding them to the collector (section 6.7)."""

    def __init__(self, exporter: LogRecordExporter, filtering: Filter) -> None:
        self.exporter = exporter
        self.filter = filtering

    def export(self, batch: Sequence[ReadableLogRecord]) -> LogRecordExportResult:
        """Replace unlisted bodies and remove unlisted log fields."""
        safe = []
        for record in batch:
            source = record.log_record
            body = source.body
            if not isinstance(body, str) or body not in self.filter.allowlist.log_bodies:
                self.filter.drop()
                body = "cp.telemetry.unlisted"
            attrs = self.filter.attributes(source.attributes)
            if source.exception is not None:
                error = type(source.exception).__name__
                if self.filter.allowlist.allows("error.type", error):
                    attrs["error.type"] = error
                self.filter.drop()
            if source.event_name:
                self.filter.drop()
            if source.severity_text:
                self.filter.drop()
            safe.append(
                ReadableLogRecord(
                    log_record=LogRecord(
                        timestamp=source.timestamp,
                        observed_timestamp=source.observed_timestamp,
                        trace_id=source.trace_id,
                        span_id=source.span_id,
                        trace_flags=source.trace_flags,
                        severity_number=source.severity_number,
                        body=body,
                        attributes=attrs,
                    ),
                    resource=self.filter.resource(record.resource),
                    instrumentation_scope=_SCOPE,
                )
            )
        return self.exporter.export(safe)

    def shutdown(self) -> None:
        """Shut down the wrapped exporter."""
        self.exporter.shutdown()  # type: ignore[no-untyped-call]

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        """Flush the wrapped exporter."""
        return self.exporter.force_flush(timeout_millis)


class FilteringMetricExporter(MetricExporter):
    """Filter metric names, metadata and values before export (section 6.7)."""

    def __init__(self, exporter: MetricExporter, filtering: Filter) -> None:
        super().__init__(exporter._preferred_temporality, exporter._preferred_aggregation)
        self.exporter = exporter
        self.filter = filtering

    def export(
        self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
    ) -> MetricExportResult:
        """Filter metric data and discard untrusted descriptions and exemplars."""
        resources = []
        for resource in metrics_data.resource_metrics:
            scopes = []
            for scope in resource.scope_metrics:
                metrics = []
                for metric in scope.metrics:
                    if metric.name not in self.filter.allowlist.metric_names:
                        self.filter.drop()
                        continue
                    if metric.description:
                        self.filter.drop()
                    if metric.unit:
                        self.filter.drop()
                    points = []
                    for point in metric.data.data_points:
                        self.filter.drop(len(point.exemplars))
                        attrs = self.filter.attributes(point.attributes)
                        if len(attrs) != len(point.attributes or {}):
                            self.filter.drop()
                            continue
                        points.append(
                            replace(
                                point,
                                attributes=attrs,
                                exemplars=[],
                            )
                        )
                    metrics.append(
                        replace(
                            metric,
                            description="",
                            unit="",
                            data=replace(metric.data, data_points=points),  # type: ignore[arg-type]
                        )
                    )
                scopes.append(replace(scope, scope=_SCOPE, metrics=metrics, schema_url=""))
            resources.append(
                replace(
                    resource,
                    resource=self.filter.resource(resource.resource),
                    scope_metrics=scopes,
                    schema_url="",
                )
            )
        return self.exporter.export(MetricsData(resources), timeout_millis, **kwargs)

    def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
        """Shut down the wrapped exporter."""
        self.exporter.shutdown(timeout_millis=timeout_millis, **kwargs)

    def force_flush(self, timeout_millis: float = 10000) -> bool:
        """Flush the wrapped exporter."""
        return self.exporter.force_flush(timeout_millis)
