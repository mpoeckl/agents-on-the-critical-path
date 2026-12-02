"""Run requests, registration and renewal in caller transactions, sections 4.6 and 10.7."""

import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.security.labels import DataClass
from critical_path.security.run_tokens import RunTokenClaims, RunTokenKeys, issue
from critical_path.security.scope import AccessScope

from . import cases, events, switches


@dataclass(frozen=True, slots=True)
class RunRequest:
    """A pending request for a run under section 10.7."""

    request_id: str
    case_id: str
    decision_id: str | None
    reason: str
    requesting_scope: AccessScope | None


def _encode_scope(scope: AccessScope) -> str:
    return canonical_json(
        {
            "unit": sorted(scope.organisational_units),
            "clearance": scope.clearance.name,
            "restrictions": sorted(scope.held_restrictions),
        }
    ).decode("utf-8")


def _decode_scope(value: object) -> AccessScope:
    try:
        data = json.loads(str(value))
        units, restrictions, clearance = data["unit"], data["restrictions"], data["clearance"]
        if (
            set(data) != {"unit", "clearance", "restrictions"}
            or not isinstance(units, list)
            or not isinstance(restrictions, list)
            or not all(isinstance(item, str) and item for item in units + restrictions)
        ):
            raise ValueError
        return AccessScope(frozenset(units), DataClass[clearance], frozenset(restrictions))
    except (ValueError, KeyError, TypeError):
        raise ContentFreeError("refused:database-error") from None


def _lock_case(cursor: Cursor, case_id: str) -> tuple[object, ...]:
    row = cursor.execute(
        "SELECT state, decision_type, organisational_unit, correlation_id "
        "FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    return row


def _lock_decision(cursor: Cursor, case_id: str, decision_id: str) -> None:
    row = cursor.execute(
        "SELECT state FROM ops.decision WITH (UPDLOCK, HOLDLOCK) "
        "WHERE case_id = ? AND decision_id = ?",
        case_id,
        decision_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    if row[0] in {"Closed", "Rejected", "Expired", "Escalated"}:
        raise ContentFreeError("state-conflict")


def request_run(
    cursor: Cursor,
    clock: Clock,
    case_id: str,
    reason: str,
    *,
    decision_id: str | None = None,
    requesting_scope: AccessScope | None = None,
) -> str:
    """Record a run request with the initiating change, sections 4.13 and 10.7."""
    if reason not in {"person-request", "supersession", "correction"} or (
        (reason == "person-request") != (requesting_scope is not None)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    case = _lock_case(cursor, case_id)
    if case[0] == "Closed":
        raise ContentFreeError("state-conflict")
    if decision_id is not None:
        _lock_decision(cursor, case_id, decision_id)
    request_id = str(uuid.uuid4())
    cursor.execute(
        "INSERT INTO ops.run_request (run_request_id, case_id, decision_id, reason, "
        "requesting_scope, requested_at, run_id) VALUES (?, ?, ?, ?, ?, ?, NULL)",
        request_id,
        case_id,
        decision_id,
        reason,
        _encode_scope(requesting_scope) if requesting_scope is not None else None,
        utc_timestamp(clock.now()),
    )
    return request_id


def open_requests(cursor: Cursor, case_id: str) -> list[RunRequest]:
    """List a case's untaken run requests under section 10.7."""
    rows = cursor.execute(
        "SELECT run_request_id, case_id, decision_id, reason, requesting_scope "
        "FROM ops.run_request AS rr WHERE case_id = ? AND run_id IS NULL "
        "AND (decision_id IS NULL OR EXISTS (SELECT 1 FROM ops.decision AS d "
        "WHERE d.decision_id = rr.decision_id "
        "AND d.state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated'))) "
        "ORDER BY requested_at, run_request_id",
        case_id,
    ).fetchall()
    return [
        RunRequest(
            str(row[0]),
            str(row[1]),
            str(row[2]) if row[2] is not None else None,
            str(row[3]),
            _decode_scope(row[4]) if row[4] is not None else None,
        )
        for row in rows
    ]


def open_run(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    keys: RunTokenKeys,
    case_id: str,
    decision_type: dict[str, Any],
    workflow: str,
    agent: str | None,
    budgets: dict[str, object],
    actor: dict[str, str],
    *,
    decision_types: dict[tuple[str, int], dict[str, Any]],
    request_id: str | None = None,
    lifetime: timedelta = timedelta(minutes=10),
) -> tuple[str, str]:
    """Register a run from released configuration and trusted budgets, sections 4.6 and 4.13."""
    try:
        type_id, version = decision_type["id"], decision_type["version"]
        if not isinstance(type_id, str) or type(version) is not int:
            raise KeyError
        selected_config = decision_types[(type_id, version)]
        current_config = max(
            (config for (name, _), config in decision_types.items() if name == type_id),
            key=lambda config: config["version"],
        )
    except (KeyError, TypeError, ValueError):
        raise ContentFreeError("validation") from None
    # Serialise run opening with insertion of a case trigger.
    case = _lock_case(cursor, case_id)
    if case[0] == "Closed":
        raise ContentFreeError("state-conflict")
    if str(case[1]).split("@", 1)[0] != type_id:
        raise ContentFreeError("state-conflict")
    decision_id: str | None = None
    mapping = selected_config["approverMapping"]
    scope = AccessScope(
        frozenset({str(case[2])}) if "unit" in mapping["attributes"] else frozenset(),
        DataClass[mapping["clearance"]],
        frozenset(mapping["restrictions"]),
    )
    if request_id is not None:
        request = cursor.execute(
            "SELECT decision_id, reason, requesting_scope, run_id FROM ops.run_request "
            "WHERE run_request_id = ? AND case_id = ?",
            request_id,
            case_id,
        ).fetchone()
        if request is None:
            raise ContentFreeError("not-found")
        if request[3] is not None:
            raise ContentFreeError("state-conflict")
        decision_id = str(request[0]) if request[0] is not None else None
        if request[1] == "person-request":
            if request[2] is None:
                raise ContentFreeError("refused:database-error")
            scope = _decode_scope(request[2])
    if decision_id is not None:
        _lock_decision(cursor, case_id, decision_id)
    if switches.get(cursor, current_config, lock=True).suspended:
        raise ContentFreeError("refused:suspended")
    trigger = cursor.execute(
        "SELECT data_class, restrictions FROM ops.case_trigger WHERE case_id = ?", case_id
    ).fetchone()
    run_id = new_id(IdPrefix.RUN)
    reference = f"{type_id}@{version}"
    now = clock.now()
    claims = RunTokenClaims(run_id, case_id, reference, workflow, agent, scope)
    token = issue(claims, keys, lifetime=lifetime, now=now)
    cursor.execute(
        "INSERT INTO ops.run (run_id, case_id, decision_type, decision_id, workflow, agent, "
        "access_scope, budgets, run_request_id, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        run_id,
        case_id,
        reference,
        decision_id,
        workflow,
        agent,
        _encode_scope(scope),
        canonical_json(budgets).decode("utf-8"),
        request_id,
        utc_timestamp(now),
    )
    if trigger is not None:
        cursor.execute(
            "INSERT INTO ops.run_input_label (run_id, data_class, restrictions) VALUES (?, ?, ?)",
            run_id,
            trigger[0],
            trigger[1],
        )
    if request_id is not None:
        cursor.execute(
            "UPDATE ops.run_request SET run_id = ? WHERE run_request_id = ?",
            run_id,
            request_id,
        )
    if decision_id is not None:
        cursor.execute(
            "UPDATE ops.decision SET most_recent_run_id = ?, updated_at = ? WHERE decision_id = ?",
            run_id,
            utc_timestamp(now),
            decision_id,
        )
    versions = {"decisionType": reference, "workflow": workflow}
    if agent is not None:
        versions["agent"] = agent
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id or case_id,
            event_type="run.started",
            zone="local",
            correlation_id=str(case[3]),
            case_id=case_id,
            run_id=run_id,
            decision_id=decision_id,
            actor=cases.audit_actor(cursor, actor),
            versions=versions,
            evidence=(),
            outcome="started",
        ),
        unit="decision-service",
    )
    return run_id, token


def renew_token(
    cursor: Cursor,
    clock: Clock,
    keys: RunTokenKeys,
    run_id: str,
    *,
    lifetime: timedelta = timedelta(minutes=10),
) -> str:
    """Renew only an open, unsubmitted run with unchanged claims, section 4.6."""
    row = cursor.execute("SELECT case_id FROM ops.run WHERE run_id = ?", run_id).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    _lock_case(cursor, str(row[0]))
    row = cursor.execute(
        "SELECT r.case_id, r.decision_type, r.workflow, r.agent, r.access_scope, "
        "CASE WHEN EXISTS (SELECT 1 FROM ops.run_outcome WITH (HOLDLOCK) WHERE run_id = r.run_id) "
        "OR EXISTS (SELECT 1 FROM ops.proposal_version WHERE run_id = r.run_id) "
        "THEN 1 ELSE 0 END FROM ops.run r WHERE r.run_id = ?",
        run_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    if row[5]:
        raise ContentFreeError("state-conflict")
    claims = RunTokenClaims(
        run_id,
        str(row[0]),
        str(row[1]),
        str(row[2]),
        str(row[3]) if row[3] is not None else None,
        _decode_scope(row[4]),
    )
    return issue(claims, keys, lifetime=lifetime, now=clock.now())
