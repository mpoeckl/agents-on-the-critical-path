"""Case creation and settlement in caller-owned transactions, sections 5.2 and 5.6."""

import re
from collections.abc import Iterable

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import actors
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from . import events

_CLOSED_OUTCOMES = frozenset(
    {"reconciled", "no-change", "not-verified", "conflict", "deviation", "handled-outside"}
)
_FINAL_STATES = frozenset({"Closed", "Rejected", "Expired", "Escalated"})
_TRIGGER_ERRORS = {"51020": "refused:unknown-trigger", "51021": "refused:case-has-runs"}


def audit_actor(cursor: Cursor, actor: dict[str, str]) -> dict[str, str]:
    """Resolve an authenticated person to a pseudonymous reference under section 6.3."""
    if set(actor) != {"type", "ref"} or not actor["ref"]:
        raise ContentFreeError("refused:invalid-arguments")
    if actor["type"] == "person":
        return {"type": "person", "ref": actors.reference_for(cursor, actor["ref"])}
    if actor["type"] not in {"workload", "system"}:
        raise ContentFreeError("refused:invalid-arguments")
    return actor


def open_case(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    decision_type: str,
    organisational_unit: str,
    correlation_id: str,
    requesters: Iterable[tuple[str, str]],
    actor: dict[str, str],
) -> str:
    """Open a case with its original requesters and audit it, sections 5.1 and 5.2."""
    entries = tuple(requesters)
    if (
        not decision_type
        or not organisational_unit
        or set(actor) != {"type", "ref"}
        or actor["type"] not in {"workload", "system"}
        or actor["ref"] not in {"workflow-host", "evaluation-runner"}
        or any(not person or kind not in {"opener", "trigger"} for person, kind in entries)
        or len(set(entries)) != len(entries)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    case_id = new_id(IdPrefix.CASE)
    timestamp = utc_timestamp(clock.now())
    cursor.execute(
        "INSERT INTO ops.[case] "
        "(case_id, decision_type, organisational_unit, correlation_id, state, outcome, "
        "created_at, updated_at) VALUES (?, ?, ?, ?, 'Open', NULL, ?, ?)",
        case_id,
        decision_type,
        organisational_unit,
        correlation_id,
        timestamp,
        timestamp,
    )
    for person, kind in entries:
        cursor.execute(
            "INSERT INTO ops.case_requester (case_id, directory_object_id, kind) VALUES (?, ?, ?)",
            case_id,
            person,
            kind,
        )
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=case_id,
            event_type="case.opened",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            actor=audit_actor(cursor, actor),
            to_state="Open",
            versions={"decisionType": decision_type},
            evidence=(),
            outcome="opened",
        ),
        unit=actor["ref"],
    )
    return case_id


def record_trigger(cursor: Cursor, case_id: str, *, source: str, message_id: str) -> None:
    """Record the inbox trigger in the case-opening transaction, sections 4.13 and 7.6."""
    try:
        cursor.execute(
            "INSERT INTO ops.case_trigger (case_id, source, message_id) VALUES (?, ?, ?)",
            case_id,
            source,
            message_id,
        )
    except Exception as error:
        native = getattr(error, "native_error", None)
        match = re.search(r"\b(51020|51021)\b", str(error))
        number = str(native) if isinstance(native, int) else match.group(1) if match else ""
        code = _TRIGGER_ERRORS.get(number)
        if code is None:
            raise
        raise ContentFreeError(code) from None


def settle(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    case_id: str,
    decision_state: str,
    outcome: str,
    actor: dict[str, str],
    evidence_hashes: tuple[str, ...] = (),
    handled_outside: bool = False,
) -> bool:
    """Settle only after decisions, requests and their in-flight runs end, section 5.6."""
    if (
        type(handled_outside) is not bool
        or decision_state not in _FINAL_STATES
        or (decision_state == "Closed" and outcome not in _CLOSED_OUTCOMES)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    row = cursor.execute(
        "SELECT state, decision_type, correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) "
        "WHERE case_id = ?",
        case_id,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    previous, decision_type, correlation_id = row
    if previous == "Closed":
        return False
    if handled_outside and outcome != "handled-outside":
        raise ContentFreeError("refused:invalid-arguments")
    if handled_outside:
        pending_query = (
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM ops.decision WHERE case_id = ? "
            "AND state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated')) "
            "THEN 1 ELSE 0 END"
        )
        pending_parameters: tuple[str, ...] = (case_id,)
    else:
        pending_query = (
            "SELECT CASE WHEN EXISTS (SELECT 1 FROM ops.decision WHERE case_id = ? "
            "AND state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated')) "
            "OR EXISTS (SELECT 1 FROM ops.run_request AS rr WHERE rr.case_id = ? "
            "AND rr.run_id IS NULL AND (rr.decision_id IS NULL OR EXISTS ("
            "SELECT 1 FROM ops.decision AS rd WHERE rd.decision_id = rr.decision_id "
            "AND rd.state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated')))) "
            "OR EXISTS (SELECT 1 FROM ops.run r WHERE r.case_id = ? "
            "AND (r.decision_id IS NULL OR EXISTS (SELECT 1 FROM ops.decision AS rd "
            "WHERE rd.decision_id = r.decision_id "
            "AND rd.state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated'))) "
            "AND NOT EXISTS (SELECT 1 FROM ops.run_outcome o WHERE o.run_id = r.run_id) "
            "AND NOT EXISTS (SELECT 1 FROM ops.proposal_version p WHERE p.run_id = r.run_id)) "
            "THEN 1 ELSE 0 END"
        )
        pending_parameters = (case_id, case_id, case_id)
    pending = cursor.execute(pending_query, *pending_parameters).fetchone()
    if pending is None:
        raise ContentFreeError("refused:database-error")
    if pending[0]:
        return False
    state = "Closed" if decision_state == "Closed" else "Escalated"
    if previous == state:
        return False
    cursor.execute(
        "UPDATE ops.[case] SET state = ?, outcome = ?, updated_at = ? WHERE case_id = ?",
        state,
        outcome if state == "Closed" else None,
        utc_timestamp(clock.now()),
        case_id,
    )
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=case_id,
            event_type="case.closed" if state == "Closed" else "case.escalated",
            zone="local",
            correlation_id=str(correlation_id),
            case_id=case_id,
            actor=audit_actor(cursor, actor),
            from_state=str(previous),
            to_state=state,
            versions={"decisionType": decision_type},
            evidence=evidence_hashes,
            outcome=outcome,
        ),
        unit="decision-service",
    )
    return True
