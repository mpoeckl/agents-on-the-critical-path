"""Content-free W3C trace context propagation under section 6.7."""

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.propagators import textmap
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator


def _without_trace_state(context: Context | None) -> Context:
    span_context = trace.get_current_span(context).get_span_context()
    safe = trace.SpanContext(
        span_context.trace_id,
        span_context.span_id,
        span_context.is_remote,
        span_context.trace_flags,
    )
    return trace.set_span_in_context(trace.NonRecordingSpan(safe), context)


class TraceparentPropagator(TraceContextTextMapPropagator):
    """Propagate traceparent without untrusted tracestate or baggage (section 6.7)."""

    def extract(
        self,
        carrier: textmap.CarrierT,
        context: Context | None = None,
        getter: textmap.Getter[textmap.CarrierT] = textmap.default_getter,
    ) -> Context:
        """Extract a trace context without forwarding trace state."""
        return _without_trace_state(super().extract(carrier, context, getter))

    def inject(
        self,
        carrier: textmap.CarrierT,
        context: Context | None = None,
        setter: textmap.Setter[textmap.CarrierT] = textmap.default_setter,
    ) -> None:
        """Inject only the traceparent header."""
        super().inject(carrier, _without_trace_state(context), setter)

    @property
    def fields(self) -> set[str]:
        """Return the sole injected header."""
        return {"traceparent"}
