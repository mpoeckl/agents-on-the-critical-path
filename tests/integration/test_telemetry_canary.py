"""Verify the service and collector telemetry filters from section 9.10."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from critical_path.telemetry.allowlist import Allowlist

from tests.integration import test_telemetry_collector as collector_test

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "config/telemetry/allowlist.yaml"
pytestmark = pytest.mark.integration


def _attributes(record: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for attribute in record.get("attributes", []):
        value = attribute["value"]
        if "stringValue" in value:
            result[attribute["key"]] = value["stringValue"]
        elif "intValue" in value:
            result[attribute["key"]] = int(value["intValue"])
    return result


def _positive_controls(
    output: dict[str, list[dict[str, Any]]], run_ids: set[str]
) -> dict[str, set[str]]:
    found = {"traces": set(), "logs": set(), "metrics": set()}
    for payload in output["traces"]:
        for resource, scope in collector_test._resources(
            payload, "resourceSpans", "scopeSpans", Allowlist(ALLOWLIST)
        ):
            service = _attributes(resource.get("resource", {})).get("service.name")
            for span in scope.get("spans", []):
                run_id = _attributes(span).get("cp.run_id")
                if (
                    service == "telemetry-canary"
                    and span.get("name") == "cp.operation"
                    and run_id in run_ids
                ):
                    found["traces"].add(run_id)
    for payload in output["logs"]:
        for resource, scope in collector_test._resources(
            payload, "resourceLogs", "scopeLogs", Allowlist(ALLOWLIST)
        ):
            service = _attributes(resource.get("resource", {})).get("service.name")
            for record in scope.get("logRecords", []):
                run_id = _attributes(record).get("cp.run_id")
                if (
                    service == "telemetry-canary"
                    and record.get("body", {}).get("stringValue") == "cp.event"
                    and _attributes(record).get("cp.event_type") == "run.started"
                    and run_id in run_ids
                ):
                    found["logs"].add(run_id)
    for payload in output["metrics"]:
        for resource, scope in collector_test._resources(
            payload, "resourceMetrics", "scopeMetrics", Allowlist(ALLOWLIST)
        ):
            service = _attributes(resource.get("resource", {})).get("service.name")
            for metric in scope.get("metrics", []):
                if service != "telemetry-canary" or metric.get("name") != "cp.count":
                    continue
                for point in metric.get("sum", {}).get("dataPoints", []):
                    run_id = _attributes(point).get("cp.run_id")
                    if run_id in run_ids:
                        found["metrics"].add(run_id)
    return found


def _dropped_metric(output: dict[str, list[dict[str, Any]]]) -> int:
    dropped = 0
    for payload in output["metrics"]:
        for resource, scope in collector_test._resources(
            payload, "resourceMetrics", "scopeMetrics", Allowlist(ALLOWLIST)
        ):
            service = _attributes(resource.get("resource", {})).get("service.name")
            if service != "telemetry-collector":
                continue
            for metric in scope.get("metrics", []):
                if metric.get("name") == "cp.telemetry.dropped":
                    dropped += sum(
                        int(point.get("asInt", "0"))
                        for point in metric.get("sum", {}).get("dataPoints", [])
                    )
    return dropped


def test_telemetry_canary_inner_loop() -> None:
    try:
        response = httpx.get("http://127.0.0.1:13133/", timeout=3)
        response.raise_for_status()
    except httpx.HTTPError:
        if os.environ.get("INNER_LOOP_REQUIRED") == "1":
            raise
        pytest.skip("Inner-loop collector is unavailable")

    before = {
        signal: len(records) for signal, records in collector_test.read_collector_output().items()
    }
    environment = os.environ.copy()
    environment.update(
        {
            "DEPLOYMENT_ENVIRONMENT": "inner-loop",
            "DEPLOYMENT_ZONE": "local",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://127.0.0.1:4318",
            "TELEMETRY_ALLOWLIST_PATH": str(ALLOWLIST),
        }
    )
    process = subprocess.run(
        [sys.executable, "-m", "critical_path.telemetry.canary"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )
    assert process.returncode == 0, process.stderr
    result = json.loads(process.stdout.splitlines()[-1])
    token = result["token"]
    run_ids = {result["libraryRunId"], result["rawRunId"]}
    assert token in process.stdout and token in process.stderr

    deadline = time.monotonic() + 60
    while True:
        current = collector_test.read_collector_output()
        output = {signal: records[before[signal] :] for signal, records in current.items()}
        controls = _positive_controls(output, run_ids)
        if all(controls[signal] == run_ids for signal in controls) and _dropped_metric(output) > 0:
            break
        assert time.monotonic() < deadline, "Canary controls or dropped metric did not arrive"
        time.sleep(0.2)

    assert token not in json.dumps(output)
    collector_test.check_collector_output(output, Allowlist(ALLOWLIST))
    assert _dropped_metric(output) > 0
