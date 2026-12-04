#!/usr/bin/env bash
set -euo pipefail
export HOME=/root
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml
umask 077

exec python3 - "$@" <<'PY'
import ipaddress
import json
import re
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

PHASES = {"idle", "pause", "received", "resume", "delivery", "restore"}
STEPS = {
    "idle": {"idle", "phase"},
    "pause": {"pause", "phase"},
    "received": {"received", "phase"},
    "resume": {"resume", "intake", "decision", "proposal", "hold", "phase"},
    "delivery": {"delivery", "phase"},
    "restore": {"restore", "intake", "decision", "phase"},
}
ERRORS = {
    "arguments", "configuration", "trust-unavailable", "service-unavailable",
    "timestamp-invalid", "invalid-response", "intake-already-off",
    "case-opened-while-paused", "no-received", "no-case", "multiple-cases",
    "decision-count", "terminal-state", "delivered-during-fault", "no-delivery",
    "duplicate-delivery", "queue-record-invalid", "queue-before-fault",
    "record-invalid", "pagination-invalid", "case-response-invalid",
    "etag-missing", "version-invalid", "timeout", "service-error",
    "site-not-idle", "unexpected-traffic", "ambiguous", "correlation-mismatch",
}
ID = re.compile(r"(?:case|dec|msg|cor)-[0-9A-HJKMNP-TV-Z]{26}")
RUN = re.compile(r"t[0-9a-f]{6}")
HOST = re.compile(r"(?=.{1,253}\Z)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
CONTAINER = re.compile(r"containerd://([0-9a-f]{64})")


class Failure(Exception):
    pass


def timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.tzinfo is not None and parsed.utcoffset() is not None
    except ValueError:
        return False


def utc_now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def command(*args, input=None, timeout=45):
    result = subprocess.run(
        ["k3s", *args], input=input, text=True, capture_output=True,
        timeout=timeout, check=False,
    )
    if result.returncode:
        raise Failure()
    return result.stdout


def kjson(*args, timeout=45):
    try:
        return json.loads(command("kubectl", *args, timeout=timeout))
    except ValueError:
        raise Failure() from None


def result(action, run, outcome, **fields):
    value = {"action": action, "run": run, "outcome": outcome, **fields}
    print(json.dumps(value, separators=(",", ":"), sort_keys=True))


def valid_line(value, run, phase):
    if not isinstance(value, dict) or value.get("run") != run or value.get("phase") != phase:
        return False
    if value.get("step") not in STEPS[phase] or value.get("outcome") not in {"passed", "failed"}:
        return False
    validators = {
        "run": lambda v: v == run,
        "phase": lambda v: v == phase,
        "step": lambda v: isinstance(v, str) and v in STEPS[phase],
        "outcome": lambda v: v in {"passed", "failed"},
        "code": lambda v: isinstance(v, str) and v in ERRORS,
        "caseId": lambda v: isinstance(v, str) and bool(ID.fullmatch(v)) and v.startswith("case-"),
        "decisionId": lambda v: isinstance(v, str) and bool(ID.fullmatch(v)) and v.startswith("dec-"),
        "messageId": lambda v: isinstance(v, str) and bool(ID.fullmatch(v)) and v.startswith("msg-"),
        "correlationId": lambda v: isinstance(v, str) and bool(ID.fullmatch(v)) and v.startswith("cor-"),
        "queuedAt": timestamp,
        "logRole": lambda v: v == "Auditor",
        "result": lambda v: v in {"rejected", "terminal", "none", "timed-out", "ambiguous"},
        "count": lambda v: type(v) is int and 0 <= v <= 1000000,
        "duplicates": lambda v: type(v) is int and 0 <= v <= 1000000,
        "seconds": lambda v: type(v) is int and 0 <= v <= 100000000,
        **{key: lambda v: type(v) is bool for key in
           ("agentStep", "r3", "intake", "suspended", "changed")},
    }
    if any(key not in validators or not validators[key](item) for key, item in value.items()):
        return False
    fields = {
        ("pause", "pause"): {"agentStep", "r3", "intake", "suspended"},
        ("received", "received"): {"count", "messageId", "correlationId"},
        ("resume", "intake"): {"intake"},
        ("resume", "decision"): {"caseId", "decisionId"},
        ("resume", "proposal"): {"caseId", "decisionId", "queuedAt", "logRole"},
        ("resume", "hold"): {"seconds", "count"},
        ("delivery", "delivery"): {"messageId", "seconds", "count", "duplicates"},
        ("restore", "intake"): {"changed", "intake"},
        ("restore", "decision"): {"result"},
    }
    extras = set(value) - {"run", "phase", "step", "outcome"}
    if value["outcome"] == "failed":
        allowed = {"code"}
        if (phase, value["step"]) in {("resume", "hold"), ("delivery", "delivery")}:
            allowed |= {"count", "duplicates"}
        if (phase, value["step"]) == ("restore", "decision"):
            allowed |= {"result"}
            if "result" in value and not (
                value["result"] == "timed-out"
                or (value["result"] == "ambiguous" and value.get("code") == "ambiguous")
            ):
                return False
        return "code" in extras and extras <= allowed
    if value.get("result") == "ambiguous":
        return False
    return extras == fields.get((phase, value["step"]), set()) and value["step"] not in {
        "resume", "restore",
    }


def job_name(run, phase):
    return f"tier-a-link-loss-{run}-{phase}"


def start(run, phase, settings):
    started, closed, decision_type, decision, hold, unit, clearance, ended, received, restore, budget, correlation = settings
    if any(value and not timestamp(value) for value in (started, closed, ended)):
        raise ValueError()
    if phase in {"idle", "received", "resume", "delivery", "restore"} and not started:
        raise ValueError()
    if phase in {"resume", "delivery"} and not closed:
        raise ValueError()
    if phase == "delivery" and not ended:
        raise ValueError()
    if (phase == "restore" or budget) and (
        not re.fullmatch(r"[0-9]{1,4}", budget) or int(budget) > 7200
    ):
        raise ValueError()
    if received not in {"none", "may"} or not re.fullmatch(r"[0-9]{1,4}", restore) or int(restore) > 7200:
        raise ValueError()
    if decision_type != "hello-decision" or (decision and not (
        ID.fullmatch(decision) and decision.startswith("dec-")
    )):
        raise ValueError()
    if phase == "delivery" and not decision:
        raise ValueError()
    if (correlation and not (ID.fullmatch(correlation) and correlation.startswith("cor-"))) or (
        phase == "resume" and not correlation
    ):
        raise ValueError()
    if not re.fullmatch(r"[0-9]{1,4}", hold) or int(hold) > 3600:
        raise ValueError()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", unit):
        raise ValueError()
    if clearance not in {"DC1", "DC2", "DC3", "DC4"}:
        raise ValueError()
    cron = kjson("-n", "tier-a-tests", "get", "cronjob", "tier-a-link-loss", "-o", "json")
    spec = cron["spec"]["jobTemplate"]["spec"]
    template = spec["template"]
    labels = {"critical-path/test-run": run, "critical-path/test-kind": "link-loss"}
    template.setdefault("metadata", {}).setdefault("labels", {}).update(labels)
    containers = [c for c in template["spec"]["containers"] if c["name"] == "link-loss"]
    if len(containers) != 1:
        raise Failure()
    container = containers[0]
    container["args"] = [phase, "--budget", budget] if phase == "restore" else [phase]
    entries = container["env"]
    values = dict(zip(
        ("SITE_TEST_RUN", "LINK_LOSS_STARTED_AT", "LINK_LOSS_CLOSED_AT",
         "LINK_LOSS_DECISION_TYPE", "LINK_LOSS_DECISION_ID", "LINK_LOSS_HOLD_SECONDS",
         "LINK_LOSS_UNIT", "LINK_LOSS_CLEARANCE", "LINK_LOSS_ENDED_AT",
         "LINK_LOSS_RECEIVED", "LINK_LOSS_RESTORE_SECONDS", "LINK_LOSS_RESTORE_BUDGET",
         "LINK_LOSS_CORRELATION_ID"),
        (run, *settings), strict=True,
    ))
    for key, value in values.items():
        matched = [entry for entry in entries if entry["name"] == key]
        if len(matched) != 1 or "valueFrom" in matched[0]:
            raise Failure()
        matched[0]["value"] = value
    job = {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": job_name(run, phase), "namespace": "tier-a-tests", "labels": labels},
        "spec": spec,
    }
    command("kubectl", "-n", "tier-a-tests", "create", "-f", "-",
            input=json.dumps(job, separators=(",", ":")))
    result("start", run, "started", phase=phase)


def status(run, phase):
    job = job_name(run, phase)
    raw = command("kubectl", "-n", "tier-a-tests", "get", "job", job,
                  "--ignore-not-found", "-o", "json")
    if not raw.strip():
        result("status", run, "ok", phase=phase, state="missing", lines=[])
        return
    try:
        info = json.loads(raw).get("status", {})
    except ValueError:
        raise Failure() from None
    if not isinstance(info, dict) or any(
        type(info.get(key, 0)) is not int or info.get(key, 0) < 0
        for key in ("succeeded", "failed", "active")
    ):
        raise Failure()
    conditions = info.get("conditions", [])
    if not isinstance(conditions, list) or any(not isinstance(c, dict) for c in conditions):
        raise Failure()
    if any(c.get("type") == "Failed" and c.get("status") == "True" for c in conditions):
        state = "failed"
    elif any(c.get("type") == "Complete" and c.get("status") == "True" for c in conditions) or info.get("succeeded", 0):
        state = "succeeded"
    elif info.get("failed", 0):
        state = "failed"
    elif info.get("active", 0):
        state = "running"
    else:
        state = "pending"
    pods = kjson("-n", "tier-a-tests", "get", "pods", "-l", f"job-name={job}", "-o", "json")["items"]
    if len(pods) > 1:
        raise Failure()
    lines = []
    if pods:
        pod = pods[0]["metadata"]["name"]
        if not isinstance(pod, str) or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", pod):
            raise Failure()
        try:
            log = command("kubectl", "-n", "tier-a-tests", "logs", pod, "-c", "link-loss",
                          "--limit-bytes=65536")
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
    # Preserve the received message, first announced decision and final phase.
    priority = [i for i, line in enumerate(lines) if line["step"] == "decision" and "decisionId" in line][:1]
    priority += [i for i, line in enumerate(lines) if line["step"] == "received" and "correlationId" in line][:1]
    priority += [i for i, line in enumerate(lines) if line["step"] == "phase"][-1:]
    selected = []
    for index in dict.fromkeys(priority + list(range(len(lines)))):
        candidate = sorted(selected + [index])
        output["lines"] = [lines[i] for i in candidate]
        if len(json.dumps(output, separators=(",", ":"), sort_keys=True).encode()) + 1 <= 4096:
            selected = candidate
    output["lines"] = [lines[i] for i in selected]
    print(json.dumps(output, separators=(",", ":"), sort_keys=True))


def remove(run):
    deadline = time.monotonic() + 180
    command("kubectl", "-n", "tier-a-tests", "delete", "jobs", "-l",
            f"critical-path/test-run={run},critical-path/test-kind=link-loss",
            "--ignore-not-found", "--cascade=foreground", "--wait=true", "--timeout=180s",
            timeout=max(0.001, deadline - time.monotonic()))
    while True:
        for phase in sorted(PHASES):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Failure()
            data = kjson("-n", "tier-a-tests", "get", "pods", "-l",
                         f"job-name={job_name(run, phase)}", "-o", "json",
                         timeout=min(45, remaining))
            if not isinstance(data, dict) or not isinstance(data.get("items"), list):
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


def gateway(timeout=45):
    data = kjson("-n", "boundary-gateway", "get", "pods", "-l",
                 "app.kubernetes.io/name=boundary-gateway", "-o", "json", timeout=timeout)
    pods = data["items"]
    if len(pods) != 1:
        raise Failure()
    pod = pods[0]
    matches = [c for c in pod["status"]["containerStatuses"] if c["name"] == "boundary-gateway"]
    if len(matches) != 1:
        raise Failure()
    status = matches[0]
    count = status["restartCount"]
    if type(count) is not int or count < 0:
        raise Failure()
    uid = pod["metadata"]["uid"]
    if not isinstance(uid, str) or not uid:
        raise Failure()
    return uid, status


def close_connections(run):
    uid, before = gateway()
    container = CONTAINER.fullmatch(before.get("containerID", ""))
    if not container or "running" not in before.get("state", {}):
        raise Failure()
    command("crictl", "stop", "--timeout", "30", container.group(1))
    closed_at = utc_now()
    deadline = time.monotonic() + 180
    after_count = before["restartCount"]
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result("close-connections", run, "failed", before=before["restartCount"],
                   after=after_count, state="timeout", closedAt=closed_at)
            raise SystemExit(1)
        try:
            current_uid, after = gateway(timeout=min(45, remaining))
        except subprocess.TimeoutExpired:
            result("close-connections", run, "failed", before=before["restartCount"],
                   after=after_count, state="timeout", closedAt=closed_at)
            raise SystemExit(1) from None
        if current_uid != uid:
            raise Failure()
        after_count = after["restartCount"]
        if after_count > before["restartCount"] and "running" in after.get("state", {}):
            result("close-connections", run, "closed", before=before["restartCount"],
                   after=after_count, state="running", closedAt=closed_at)
            return
        time.sleep(min(5, max(0, deadline - time.monotonic())))


def probe(run, host, address):
    if not HOST.fullmatch(host) or not isinstance(ipaddress.ip_address(address), ipaddress.IPv4Address):
        raise ValueError()
    try:
        resolved = {item[4][0] for item in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
        match = "match" if resolved == {address} else "mismatch"
    except socket.gaierror:
        match = "unresolved"
    try:
        with socket.create_connection((address, 5671), timeout=5):
            port = "open"
    except OSError:
        port = "blocked"
    result("probe", run, "ok", dns=match, ports={"5671": port}, time=utc_now())


def main(args):
    action = args[0] if args and args[0] in {
        "start", "status", "remove", "close-connections", "probe"
    } else "invalid"
    run = args[1] if len(args) > 1 and RUN.fullmatch(args[1]) else ""
    try:
        if not run:
            raise ValueError()
        if action == "start" and len(args) == 15 and args[2] in PHASES:
            start(run, args[2], args[3:])
        elif action == "status" and len(args) == 3 and args[2] in PHASES:
            status(run, args[2])
        elif action == "remove" and len(args) == 2:
            remove(run)
        elif action == "close-connections" and len(args) == 2:
            close_connections(run)
        elif action == "probe" and len(args) == 4:
            probe(run, args[2], args[3])
        else:
            raise ValueError()
    except ValueError:
        result(action, run, "arguments")
        return 2
    except (Failure, OSError, subprocess.SubprocessError, KeyError, TypeError, AttributeError):
        result(action, run, "failed")
        return 1
    return 0


raise SystemExit(main(sys.argv[1:]))
PY
