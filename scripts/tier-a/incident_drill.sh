#!/usr/bin/env bash
set -euo pipefail
export HOME=/root
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
umask 077

exec python3 - "$@" <<'PY'
import json
import re
import subprocess
import sys
import time
from datetime import datetime

PHASES = {"record", "contain", "preserve", "reinstate", "close"}
STEPS = {
    "record": {"record", "phase"},
    "contain": {"switch-values", "contain", "phase"},
    "preserve": {"hold", "preserve", "phase"},
    "reinstate": {"gate", "reinstate", "phase"},
    "close": {"hold", "switches", "decision", "phase"},
}
ERRORS = {
    "arguments", "configuration", "trust-unavailable", "service-unavailable",
    "timestamp-invalid", "invalid-response", "case-response-invalid",
    "decision-state-invalid", "decision-version-invalid", "version-invalid",
    "no-case", "several-cases", "no-proposal", "agent-step-already-off",
    "switch-readback-failed", "switched-record-missing", "hold-response-invalid",
    "legal-hold-record-missing", "release-record-missing", "gate-failed",
    "gate-invalid", "hold-release-failed", "hold-release-record-missing",
    "switch-restore-failed", "decision-cleanup-failed", "close-failed",
    "etag-missing", "timeout",
}
RUN = re.compile(r"t[0-9a-f]{6}")
ID = re.compile(r"(?:case|dec|lh)-[0-9A-HJKMNP-TV-Z]{26}")
REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
JOB = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
SWITCHES = ("agentStep", "r3", "intake", "suspended")
ENV = {
    "SITE_TEST_RUN": 0,
    "INCIDENT_DRILL_STARTED_AT": 1,
    "INCIDENT_DRILL_DECISION_TYPE": 2,
    "INCIDENT_DRILL_CASE_ID": 3,
    "INCIDENT_DRILL_DECISION_ID": 4,
    "INCIDENT_DRILL_HOLD_ID": 5,
    "INCIDENT_DRILL_SWITCH_AGENTSTEP": 6,
    "INCIDENT_DRILL_SWITCH_R3": 7,
    "INCIDENT_DRILL_SWITCH_INTAKE": 8,
    "INCIDENT_DRILL_SWITCH_SUSPENDED": 9,
    "INCIDENT_DRILL_UNIT": 10,
    "INCIDENT_DRILL_CLEARANCE": 11,
}


class Failure(Exception):
    pass


def command(*args, input=None, timeout=45):
    try:
        result = subprocess.run(
            ["k3s", *args],
            input=input,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise Failure() from None
    if result.returncode:
        raise Failure()
    return result.stdout


def kjson(*args):
    try:
        value = json.loads(command("kubectl", *args))
    except (ValueError, TypeError):
        raise Failure() from None
    if not isinstance(value, dict):
        raise Failure()
    return value


def result(action, run, outcome, **fields):
    print(json.dumps(
        {"action": action, "run": run, "outcome": outcome, **fields},
        separators=(",", ":"), sort_keys=True,
    ))


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except ValueError:
        return False


def valid_id(value, prefix):
    return isinstance(value, str) and bool(ID.fullmatch(value)) and value.startswith(prefix + "-")


def valid_versions(value):
    if not isinstance(value, dict) or set(value) - {
        "decisionType", "workflow", "ruleSets", "agent", "prompt", "model",
    }:
        return False
    if not all(isinstance(value.get(key), str) and len(value[key]) <= 128 for key in
               ("decisionType", "workflow")):
        return False
    if not isinstance(value.get("ruleSets"), list) or not all(
        isinstance(item, str) and len(item) <= 128 for item in value["ruleSets"]
    ):
        return False
    return all(
        isinstance(value[key], str) and len(value[key]) <= 128
        for key in ("agent", "prompt", "model") if key in value
    )


def valid_line(value, run, phase):
    if not isinstance(value, dict) or value.get("run") != run or value.get("phase") != phase:
        return False
    step = value.get("step")
    outcome = value.get("outcome")
    if not isinstance(step, str) or step not in STEPS[phase]:
        return False
    if not isinstance(outcome, str) or outcome not in {"passed", "failed"}:
        return False
    common = {"run", "phase", "step", "outcome"}
    allowed = {
        "record": {
            "severity": lambda v: v == "near-miss",
            "owner": lambda v: v == "use-case-owner",
            "decisionType": lambda v: isinstance(v, str) and len(v) <= 128,
            "caseId": lambda v: valid_id(v, "case"),
            "decisionId": lambda v: valid_id(v, "dec"),
            "proposalVersion": lambda v: type(v) is int and v >= 1,
            "versions": valid_versions,
        },
        "contain": {
            **{key: lambda v: type(v) is bool for key in SWITCHES},
            "recordId": lambda v: isinstance(v, str) and v.startswith("ar-") and len(v) <= 128,
        },
        "preserve": {
            "holdId": lambda v: valid_id(v, "lh"),
            "caseId": lambda v: valid_id(v, "case"),
            "legalHoldRecord": lambda v: type(v) is bool,
            "legalHoldRecordId": lambda v: isinstance(v, str) and v.startswith("ar-")
            and len(v) <= 128,
            "releaseRecordIds": lambda v: isinstance(v, list) and all(
                isinstance(item, str) and item.startswith("ar-") and len(item) <= 128 for item in v
            ),
            "releaseRecordCount": lambda v: type(v) is int and 0 <= v <= 100000,
        },
        "gate": {
            "passed": lambda v: type(v) is bool,
            "measures": lambda v: isinstance(v, dict) and all(
                isinstance(name, str) and isinstance(measure, dict)
                and set(measure) == {"runs", "heldOutRuns", "reported"}
                and type(measure["runs"]) is int and measure["runs"] >= 0
                and type(measure["heldOutRuns"]) is int and measure["heldOutRuns"] >= 0
                and type(measure["reported"]) is bool
                for name, measure in v.items()
            ),
        },
        "reinstate": {
            "agentStep": lambda v: type(v) is bool,
            "recordId": lambda v: isinstance(v, str) and v.startswith("ar-") and len(v) <= 128,
        },
        "hold": {
            "result": lambda v: v in {"set", "released", "none", "failed"},
            "holdId": lambda v: valid_id(v, "lh"),
            "caseId": lambda v: valid_id(v, "case"),
            "recordId": lambda v: isinstance(v, str) and v.startswith("ar-") and len(v) <= 128,
        },
        "switch-values": {**{key: lambda v: type(v) is bool for key in SWITCHES}},
        "switches": {"result": lambda v: v in {"restored", "unchanged", "failed"}},
        "decision": {"result": lambda v: v in {"rejected", "terminal", "none", "timed-out"}},
        "phase": {},
    }[step]
    allowed_keys = common | set(allowed)
    if outcome == "failed":
        allowed_keys.add("code")
        if not isinstance(value.get("code"), str) or value.get("code") not in ERRORS:
            return False
    if set(value) - allowed_keys:
        return False
    if any(not validator(item) for key, validator in allowed.items() if key in value
           for item in [value[key]]):
        return False
    if outcome == "passed":
        required = {
            "record": {"severity", "owner", "decisionType", "caseId", "decisionId",
                       "proposalVersion", "versions"},
            "contain": set(SWITCHES) | {"recordId"},
            "switch-values": set(SWITCHES),
            "preserve": {"holdId", "caseId", "legalHoldRecord", "releaseRecordIds",
                         "legalHoldRecordId", "releaseRecordCount"},
            "gate": {"passed", "measures"},
            "reinstate": {"agentStep", "recordId"},
            "hold": (
                {"result", "holdId", "caseId"}
                if value.get("result") == "set"
                else {"result", "recordId"}
                if value.get("result") == "released"
                else {"result"}
            ),
            "switches": {"result"},
            "decision": {"result"},
            "phase": set(),
        }[step]
        if set(value) - common != required:
            return False
    return True


def job_name(run, phase):
    return f"tier-a-incident-drill-{run}-{phase}"


def validate_settings(run, phase, settings):
    if not RUN.fullmatch(run) or phase not in PHASES or len(settings) != 11:
        raise ValueError()
    started, decision_type, case_id, decision_id, hold_id, *rest = settings
    switches, unit, clearance = rest[:4], rest[4], rest[5]
    if not timestamp(started) or decision_type != "hello-decision":
        raise ValueError()
    if case_id and not valid_id(case_id, "case"):
        raise ValueError()
    if decision_id and not valid_id(decision_id, "dec"):
        raise ValueError()
    if hold_id and not valid_id(hold_id, "lh"):
        raise ValueError()
    if any(value not in {"", "true", "false"} for value in switches):
        raise ValueError()
    if phase in {"preserve", "reinstate"} and (
        not case_id or not decision_id or any(not value for value in switches)
    ):
        raise ValueError()
    if phase == "close" and hold_id and not case_id:
        raise ValueError()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", unit):
        raise ValueError()
    if clearance not in {"DC1", "DC2", "DC3", "DC4"}:
        raise ValueError()
    return dict(zip(ENV, (run, *settings), strict=True))


def start(run, phase, settings):
    values = validate_settings(run, phase, settings)
    cron = kjson("-n", "tier-a-tests", "get", "cronjob", "tier-a-incident-drill", "-o", "json")
    spec = cron["spec"]["jobTemplate"]["spec"]
    template = spec["template"]
    labels = {"critical-path/test-run": run, "critical-path/test-kind": "incident-drill"}
    template.setdefault("metadata", {}).setdefault("labels", {}).update(labels)
    containers = [
        item for item in template["spec"]["containers"] if item.get("name") == "incident-drill"
    ]
    if len(containers) != 1:
        raise Failure()
    container = containers[0]
    container["args"] = [phase]
    entries = container.get("env")
    if not isinstance(entries, list):
        raise Failure()
    for key, value in values.items():
        matched = [entry for entry in entries if entry.get("name") == key]
        if len(matched) != 1 or "valueFrom" in matched[0]:
            raise Failure()
        matched[0]["value"] = value
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": job_name(run, phase),
            "namespace": "tier-a-tests",
            "labels": labels,
        },
        "spec": spec,
    }
    command(
        "kubectl", "-n", "tier-a-tests", "create", "-f", "-",
        input=json.dumps(job, separators=(",", ":")),
    )
    result("start", run, "started", phase=phase)


def status(run, phase):
    if not RUN.fullmatch(run) or phase not in PHASES:
        raise ValueError()
    name = job_name(run, phase)
    raw = command(
        "kubectl", "-n", "tier-a-tests", "get", "job", name,
        "--ignore-not-found", "-o", "json",
    )
    if not raw.strip():
        result("status", run, "ok", phase=phase, state="missing", lines=[])
        return
    try:
        info = json.loads(raw).get("status", {})
    except (ValueError, AttributeError):
        raise Failure() from None
    if not isinstance(info, dict):
        raise Failure()
    conditions = info.get("conditions", [])
    if not isinstance(conditions, list) or any(not isinstance(item, dict) for item in conditions):
        raise Failure()
    if any(item.get("type") == "Failed" and item.get("status") == "True" for item in conditions):
        state = "failed"
    elif any(item.get("type") == "Complete" and item.get("status") == "True" for item in conditions):
        state = "succeeded"
    elif info.get("active", 0):
        state = "running"
    else:
        state = "pending"
    pods = kjson(
        "-n", "tier-a-tests", "get", "pods", "-l", f"job-name={name}", "-o", "json",
    ).get("items")
    if not isinstance(pods, list) or len(pods) > 1:
        raise Failure()
    lines = []
    if pods:
        pod_name = pods[0].get("metadata", {}).get("name")
        if not isinstance(pod_name, str) or not JOB.fullmatch(pod_name):
            raise Failure()
        try:
            log = command(
                "kubectl", "-n", "tier-a-tests", "logs", pod_name,
                "-c", "incident-drill", "--limit-bytes=65536",
            )
        except Failure:
            if state not in {"pending", "running"}:
                raise
            log = ""
        for line in log.splitlines():
            if len(line.encode("utf-8")) > 4096:
                continue
            try:
                item = json.loads(line)
                if valid_line(item, run, phase):
                    lines.append(item)
            except (ValueError, TypeError):
                continue
    output = {"action": "status", "run": run, "outcome": "ok",
              "phase": phase, "state": state, "lines": []}
    selected = []
    for index in range(len(lines)):
        candidate = sorted(selected + [index])
        output["lines"] = [lines[item] for item in candidate]
        if len(json.dumps(output, separators=(",", ":"), sort_keys=True).encode()) <= 4096:
            selected = candidate
    output["lines"] = [lines[item] for item in selected]
    print(json.dumps(output, separators=(",", ":"), sort_keys=True))


def remove(run):
    if not RUN.fullmatch(run):
        raise ValueError()
    deadline = time.monotonic() + 180
    command(
        "kubectl", "-n", "tier-a-tests", "delete", "jobs", "-l",
        f"critical-path/test-run={run},critical-path/test-kind=incident-drill",
        "--ignore-not-found", "--cascade=foreground", "--wait=true", "--timeout=180s",
        timeout=max(0.001, deadline - time.monotonic()),
    )
    while True:
        for phase in sorted(PHASES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure()
            data = kjson(
                "-n", "tier-a-tests", "get", "pods", "-l",
                f"job-name={job_name(run, phase)}", "-o", "json",
            )
            if not isinstance(data.get("items"), list):
                raise Failure()
            if data["items"]:
                break
        else:
            result("remove", run, "removed")
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise Failure()
        time.sleep(min(2, remaining))


def main(args):
    if len(args) < 2:
        raise ValueError()
    action, run = args[:2]
    if action == "start" and len(args) == 14:
        start(run, args[2], args[3:])
    elif action == "status" and len(args) == 3:
        status(run, args[2])
    elif action == "remove" and len(args) == 2:
        remove(run)
    else:
        raise ValueError()


try:
    main(sys.argv[1:])
except ValueError:
    run = sys.argv[2] if len(sys.argv) > 2 and RUN.fullmatch(sys.argv[2]) else ""
    result("invalid", run, "arguments")
    raise SystemExit(2)
except Failure:
    run = sys.argv[2] if len(sys.argv) > 2 and RUN.fullmatch(sys.argv[2]) else ""
    result("failed", run, "node-command-failed")
    raise SystemExit(1)
except Exception:
    run = sys.argv[2] if len(sys.argv) > 2 and RUN.fullmatch(sys.argv[2]) else ""
    result("failed", run, "node-command-failed")
    raise SystemExit(1)
PY
