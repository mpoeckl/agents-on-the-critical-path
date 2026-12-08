"""Persist and invalidate approved hand-offs under sections 5.3 and 5.4."""

from contextlib import closing
from datetime import datetime

from critical_path.core.clock import utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter

from . import events


def invalidate(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    handoff_id: str,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    state_sequence: int,
    reason: str,
    now: datetime,
    evidence_hash: str | None = None,
) -> bool:
    """Invalidate a hand-off once in the decision transaction, section 5.3."""
    if reason not in {"expired", "superseded", "decision-ended"}:
        raise ContentFreeError("refused:invalid-arguments")
    row = cursor.execute(
        "SELECT invalidated_at FROM ops.handoff WITH (UPDLOCK, HOLDLOCK) "
        "WHERE handoff_id = ? AND decision_id = ? AND version = ?",
        handoff_id,
        decision_id,
        version,
    ).fetchone()
    if row is None:
        raise ContentFreeError("not-found")
    if row[0] is not None:
        return False
    proposal = cursor.execute(
        "SELECT evidence_hash FROM ops.proposal_version WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    if proposal is None:
        raise ContentFreeError("refused:database-error")
    proposal_record = evidence.get(cursor, str(proposal[0]))
    if (
        proposal_record is None
        or not isinstance(proposal_record.content, dict)
        or not isinstance(proposal_record.content.get("versions"), dict)
    ):
        raise ContentFreeError("refused:database-error")
    timestamp = utc_timestamp(now)
    cursor.execute(
        "UPDATE ops.handoff SET invalidated_at = ?, invalidation_reason = ? "
        "WHERE handoff_id = ? AND invalidated_at IS NULL",
        timestamp,
        reason,
        handoff_id,
    )
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id,
            event_type="handoff.invalidated",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor={"type": "workload", "ref": "decision-service"},
            versions=proposal_record.content["versions"],
            evidence=(evidence_hash,) if evidence_hash else (),
            outcome=reason,
        ),
        unit="decision-service",
        state_sequence=state_sequence,
        handoff_id=handoff_id,
    )
    return True


def invalidate_expired(connection: Connection, writer: AuditWriter, now: datetime) -> int:
    """Record expiry of every due hand-off under section 5.3."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ContentFreeError("refused:invalid-arguments")
    count = 0
    try:
        with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
            rows = cursor.execute(
                "SELECT h.handoff_id, h.decision_id, h.version, h.evidence_hash, d.case_id, "
                "d.state_sequence, c.correlation_id FROM ops.handoff AS h "
                "JOIN ops.decision AS d ON d.decision_id = h.decision_id "
                "JOIN ops.[case] AS c ON c.case_id = d.case_id "
                "WHERE h.invalidated_at IS NULL AND h.valid_until <= ? "
                "ORDER BY h.valid_until, h.handoff_id",
                utc_timestamp(now),
            ).fetchall()
        connection.rollback()
        for row in rows:
            handoff_id, decision_id, version, evidence_hash, case_id, sequence, correlation = row
            with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
                case = cursor.execute(
                    "SELECT state FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
                    case_id,
                ).fetchone()
                decision = cursor.execute(
                    "SELECT state, state_sequence, current_version FROM ops.decision "
                    "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ?",
                    decision_id,
                ).fetchone()
                if case is None or decision is None:
                    raise ContentFreeError("refused:database-error")
                if (
                    not isinstance(version, int)
                    or not isinstance(sequence, int)
                    or not isinstance(decision[1], int)
                ):
                    raise ContentFreeError("refused:database-error")
                if decision[2] != version or decision[0] in {
                    "Closed",
                    "Rejected",
                    "Expired",
                    "Escalated",
                }:
                    continue
                if invalidate(
                    cursor,
                    writer,
                    handoff_id=str(handoff_id),
                    decision_id=str(decision_id),
                    case_id=str(case_id),
                    correlation_id=str(correlation),
                    version=version,
                    state_sequence=decision[1],
                    reason="expired",
                    now=now,
                    evidence_hash=str(evidence_hash),
                ):
                    count += 1
                connection.commit()
        return count
    except Exception:
        connection.rollback()
        raise
