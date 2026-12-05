"""Exercise the collector boundary and canary controls from sections 6.7 and 9.10."""

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from critical_path.core.ids import IdPrefix, new_id
from critical_path.telemetry.allowlist import Allowlist

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "deploy/inner-loop/collector-output"
ALLOWLIST = ROOT / "config/telemetry/allowlist.yaml"
pytestmark = pytest.mark.integration


def read_collector_output(directory: Path = OUTPUT) -> dict[str, list[dict[str, Any]]]:
    """Read newline-delimited collector JSON for section 9.10 checks."""
    result: dict[str, list[dict[str, Any]]] = {}
    for signal in ("traces", "logs", "metrics"):
        path = directory / f"{signal}.json"
        result[signal] = []
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            for line in lines:
                try:
                    result[signal].append(json.loads(line))
                except json.JSONDecodeError:
                    # The collector may be in the middle of flushing the last line.
                    if line != lines[-1]:
                        raise
    return result


def _attributes(attributes: list[dict[str, Any]], allowlist: Allowlist) -> None:
    for attribute in attributes:
        value = attribute["value"]
        if "stringValue" in value:
            decoded: object = value["stringValue"]
        elif "intValue" in value:
            decoded = int(value["intValue"])
        elif "doubleValue" in value:
            decoded = float(value["doubleValue"])
        else:
            raise AssertionError(f"Unexpected attribute type for {attribute['key']}")
        assert allowlist.allows(attribute["key"], decoded), attribute["key"]


def _resources(
    payload: dict[str, Any], resource_key: str, scope_key: str, allowlist: Allowlist
) -> Any:
    for resource in payload.get(resource_key, []):
        assert not resource.get("schemaUrl")
        _attributes(resource.get("resource", {}).get("attributes", []), allowlist)
        for scope in resource.get(scope_key, []):
            assert not scope.get("schemaUrl")
            instrumentation = scope.get("scope", {})
            assert instrumentation.get("name") == "critical_path"
            assert not instrumentation.get("version")
            assert not instrumentation.get("attributes")
            yield resource, scope


def check_collector_output(output: dict[str, list[dict[str, Any]]], allowlist: Allowlist) -> None:
    """Check all exported signal fields against section 6.7."""
    for payload in output["traces"]:
        for _, scope in _resources(payload, "resourceSpans", "scopeSpans", allowlist):
            for span in scope.get("spans", []):
                assert span["name"] in allowlist.span_names
                assert not span.get("traceState")
                assert not span.get("status", {}).get("message")
                _attributes(span.get("attributes", []), allowlist)
                for event in span.get("events", []):
                    assert event["name"] in allowlist.event_names
                    _attributes(event.get("attributes", []), allowlist)
                for link in span.get("links", []):
                    assert not link.get("traceState")
                    _attributes(link.get("attributes", []), allowlist)
    for payload in output["logs"]:
        for _, scope in _resources(payload, "resourceLogs", "scopeLogs", allowlist):
            for log in scope.get("logRecords", []):
                assert log.get("body", {}).get("stringValue") in allowlist.log_bodies
                assert not log.get("severityText")
                assert not log.get("eventName")
                _attributes(log.get("attributes", []), allowlist)
    for payload in output["metrics"]:
        for _, scope in _resources(payload, "resourceMetrics", "scopeMetrics", allowlist):
            for metric in scope.get("metrics", []):
                assert metric["name"] in allowlist.metric_names
                assert not metric.get("description")
                assert not metric.get("unit")
                for kind in ("sum", "gauge", "histogram", "exponentialHistogram", "summary"):
                    for point in metric.get(kind, {}).get("dataPoints", []):
                        _attributes(point.get("attributes", []), allowlist)
                        assert not point.get("exemplars")


def _attr(name: str, value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        encoded = {"stringValue": value}
    elif value is None:
        encoded = {}
    else:
        encoded = value
    return {"key": name, "value": encoded}


def _payloads(token: str, run_id: str) -> dict[str, dict[str, Any]]:
    attrs = [
        _attr("cp.run_id", run_id),
        _attr("cp.case_id", token),
        _attr("http.response.status_code", token),
        _attr("cp.cost", {"doubleValue": "NaN"}),
        _attr("cp.count", None),
        _attr("http.url", f"https://example.invalid/{token}?query={token}"),
        _attr(token, token),
    ]
    resource = {"attributes": [_attr("service.name", "collector-test"), *attrs]}
    scope = {"name": token, "version": token, "attributes": [_attr(token, token)]}
    trace_id = secrets.token_hex(16)
    span_id = secrets.token_hex(8)
    span = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": "cp.operation",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000000000000001",
        "traceState": token,
        "status": {"code": 2, "message": token},
        "attributes": attrs,
        "events": [
            {"name": token, "attributes": attrs},
            {
                "name": "exception",
                "attributes": [
                    _attr("exception.type", f"{token}.ValueError"),
                    _attr("exception.message", token),
                    _attr("exception.stacktrace", token),
                ],
            },
            {"name": "cp.event", "attributes": attrs},
        ],
        "links": [
            {
                "traceId": secrets.token_hex(16),
                "spanId": secrets.token_hex(8),
                "traceState": token,
                "attributes": attrs,
            }
        ],
    }
    bad_span = {**span, "spanId": secrets.token_hex(8), "name": token, "events": []}
    logs = [
        {
            "body": {"stringValue": "cp.event"},
            "severityText": token,
            "eventName": token,
            "attributes": attrs + [_attr("cp.event_type", "run.started")],
        },
        {"body": {"stringValue": token}, "attributes": attrs},
        {"body": {"kvlistValue": {"values": [_attr(token, token)]}}, "attributes": attrs},
    ]
    good_point = {
        "timeUnixNano": "1700000000000000001",
        "asInt": "1",
        "attributes": [_attr("cp.run_id", run_id)],
        "exemplars": [{"asInt": "1", "filteredAttributes": [_attr(token, token)]}],
    }
    bad_point = {
        "timeUnixNano": "1700000000000000001",
        "asInt": "2",
        "attributes": attrs,
    }
    metrics = [
        {
            "name": "cp.count",
            "description": token,
            "unit": token,
            "sum": {
                "aggregationTemporality": 2,
                "isMonotonic": True,
                "dataPoints": [good_point, bad_point],
            },
        },
        {
            "name": "cp.size",
            "summary": {
                "dataPoints": [
                    {
                        "timeUnixNano": "1700000000000000001",
                        "count": "1",
                        "sum": 1.0,
                        "attributes": [_attr("cp.run_id", run_id)],
                    }
                ]
            },
        },
        {
            "name": token,
            "gauge": {"dataPoints": [good_point]},
        },
    ]
    return {
        "traces": {
            "resourceSpans": [
                {
                    "schemaUrl": token,
                    "resource": resource,
                    "scopeSpans": [{"schemaUrl": token, "scope": scope, "spans": [span, bad_span]}],
                }
            ]
        },
        "logs": {
            "resourceLogs": [
                {
                    "schemaUrl": token,
                    "resource": resource,
                    "scopeLogs": [{"schemaUrl": token, "scope": scope, "logRecords": logs}],
                }
            ]
        },
        "metrics": {
            "resourceMetrics": [
                {
                    "schemaUrl": token,
                    "resource": resource,
                    "scopeMetrics": [{"schemaUrl": token, "scope": scope, "metrics": metrics}],
                }
            ]
        },
    }


def _controls(output: dict[str, list[dict[str, Any]]], run_id: str) -> bool:
    allowlist = Allowlist(ALLOWLIST)
    service = _attr("service.name", "collector-test")
    run = _attr("cp.run_id", run_id)
    found = set()
    for payload in output["traces"]:
        for resource, scope in _resources(payload, "resourceSpans", "scopeSpans", allowlist):
            if service in resource.get("resource", {}).get("attributes", []) and any(
                span.get("name") == "cp.operation" and run in span.get("attributes", [])
                for span in scope.get("spans", [])
            ):
                found.add("traces")
    for payload in output["logs"]:
        for resource, scope in _resources(payload, "resourceLogs", "scopeLogs", allowlist):
            if service in resource.get("resource", {}).get("attributes", []) and any(
                log.get("body", {}).get("stringValue") == "cp.event"
                and run in log.get("attributes", [])
                and _attr("cp.event_type", "run.started") in log.get("attributes", [])
                for log in scope.get("logRecords", [])
            ):
                found.add("logs")
    for payload in output["metrics"]:
        for resource, scope in _resources(payload, "resourceMetrics", "scopeMetrics", allowlist):
            if service in resource.get("resource", {}).get("attributes", []):
                for metric in scope.get("metrics", []):
                    if metric.get("name") == "cp.count" and any(
                        run in point.get("attributes", [])
                        for point in metric.get("sum", {}).get("dataPoints", [])
                    ):
                        found.add("metrics")
    return found == {"traces", "logs", "metrics"}


def test_collector_canary() -> None:
    allowlist = Allowlist(ALLOWLIST)
    token = "canary." + secrets.token_hex(16)
    assert all(not allowlist.allows(name, token) for name in allowlist.attributes)
    run_id = new_id(IdPrefix.RUN)
    try:
        response = httpx.get("http://127.0.0.1:13133/", timeout=3)
        response.raise_for_status()
    except httpx.HTTPError:
        if os.environ.get("INNER_LOOP_REQUIRED") == "1":
            raise
        pytest.skip("Inner-loop collector is unavailable")
    previous = {signal: len(payloads) for signal, payloads in read_collector_output().items()}
    for signal, payload in _payloads(token, run_id).items():
        response = httpx.post(
            f"http://127.0.0.1:4318/v1/{signal}",
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        response.raise_for_status()
        assert not response.json().get("partialSuccess", {}).get("errorMessage")

    deadline = time.monotonic() + 60
    while True:
        output = {
            signal: payloads[previous[signal] :]
            for signal, payloads in read_collector_output().items()
        }
        dropped = []
        for payload in output["metrics"]:
            for resource, scope in _resources(
                payload, "resourceMetrics", "scopeMetrics", allowlist
            ):
                service = resource.get("resource", {}).get("attributes", [])
                for metric in scope.get("metrics", []):
                    if (
                        metric["name"] == "cp.telemetry.dropped"
                        and _attr("service.name", "telemetry-collector") in service
                    ):
                        dropped.extend(metric.get("sum", {}).get("dataPoints", []))
        if _controls(output, run_id) and any(int(p.get("asInt", "0")) > 0 for p in dropped):
            break
        assert time.monotonic() < deadline, "Collector controls did not arrive"
        time.sleep(0.2)
    assert token not in json.dumps(output)
    check_collector_output(output, allowlist)

    trace_text = json.dumps(output["traces"])
    log_text = json.dumps(output["logs"])
    assert "cp.operation" in trace_text and "ValueError" in trace_text
    assert "cp.event" in log_text and "run.started" in log_text
    points = []
    for payload in output["metrics"]:
        for _, scope in _resources(payload, "resourceMetrics", "scopeMetrics", allowlist):
            for metric in scope.get("metrics", []):
                if metric["name"] == "cp.count":
                    points.extend(metric.get("sum", {}).get("dataPoints", []))
    own_points = [
        point for point in points if _attr("cp.run_id", run_id) in point.get("attributes", [])
    ]
    assert len(own_points) == 1 and own_points[0].get("asInt") == "1"
    assert any(int(point.get("asInt", "0")) > 0 for point in dropped)
