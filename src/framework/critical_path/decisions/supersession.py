"""Core proposal supersession under section 5.2."""

from collections.abc import Mapping
from contextlib import ExitStack, closing

from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import events, runs
from critical_path.decisions.handoffs import invalidate
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.transitions import DecisionState, LockedDecision, transition_command

_REPORT_BATCH_SIZE = 500


def supersede(
    connection: Connection,
    *,
    decision_id: str,
    reason: str,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_version: int | None = None,
) -> str:
    """Supersede an open version before its commit is observed, section 5.2."""
    cursors = ExitStack()
    cursor = cursors.enter_context(closing(connection.cursor()))  # type: ignore[type-var]
    try:
        request_id = supersede_with_cursor(
            cursor,
            decision_id=decision_id,
            reason=reason,
            writer=writer,
            clock=clock,
            cancellations=cancellations,
            expected_version=expected_version,
        )
        connection.commit()
        return request_id
    except Exception:
        connection.rollback()
        raise
    finally:
        cursors.close()


def supersede_with_cursor(
    cursor: Cursor,
    *,
    decision_id: str,
    reason: str,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_version: int | None = None,
) -> str:
    """Supersede an open version without owning its transaction, section 5.2."""
    if reason not in {"supersession", "correction"}:
        raise ContentFreeError("refused:invalid-arguments")
    decision = cursor.execute(
        "SELECT case_id FROM ops.decision WHERE decision_id = ?", decision_id
    ).fetchone()
    if decision is None:
        raise ContentFreeError("not-found")
    case_id = str(decision[0])
    case = cursor.execute(
        "SELECT correlation_id FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    row = cursor.execute(
        "SELECT state, state_sequence, current_version FROM ops.decision "
        "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
        decision_id,
        case_id,
    ).fetchone()
    if case is None or row is None:
        raise ContentFreeError("not-found")
    state, sequence, version = row
    handoff: tuple[object, ...] | None = None
    if (
        state not in {"Proposed", "AwaitingDecision", "Approved", "HandedOff"}
        and not (state == "CommittedWithDeviation" and reason == "correction")
        or not isinstance(sequence, int)
        or not isinstance(version, int)
    ):
        raise ContentFreeError("state-conflict")
    if expected_version is not None:
        if version != expected_version:
            raise ContentFreeError("state-conflict")
        current = cursor.execute(
            "SELECT status FROM ops.proposal_version WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if current is None or current[0] != "current":
            raise ContentFreeError("state-conflict")
    if state in {"HandedOff", "CommittedWithDeviation"}:
        handoff = cursor.execute(
            "SELECT handoff_id, evidence_hash FROM ops.handoff "
            "WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if handoff is None:
            raise ContentFreeError("state-conflict")
        if state == "HandedOff":
            observed = cursor.execute(
                "SELECT TOP (1) commit_ref FROM ops.readback_candidate WHERE handoff_id = ?",
                handoff[0],
            ).fetchone()
            reconciled = cursor.execute(
                "SELECT TOP (1) reconciliation_id FROM ops.reconciliation WHERE handoff_id = ?",
                handoff[0],
            ).fetchone()
            if observed is not None or reconciled is not None:
                raise ContentFreeError("state-conflict")
    actor = {"type": "workload", "ref": "decision-service"}

    def guard(_cursor: Cursor, locked: LockedDecision) -> None:
        if locked.state not in {
            DecisionState.PROPOSED,
            DecisionState.AWAITING_DECISION,
            DecisionState.APPROVED,
            DecisionState.HANDED_OFF,
            DecisionState.COMMITTED_WITH_DEVIATION,
        }:
            raise ContentFreeError("state-conflict")

    if state == "Proposed":
        proposal = cursor.execute(
            "SELECT evidence_hash FROM ops.proposal_version WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if proposal is None:
            raise ContentFreeError("refused:database-error")
        item = evidence.get(cursor, str(proposal[0]))
        if item is None or not isinstance(item.content, dict):
            raise ContentFreeError("refused:database-error")
        versions = item.content.get("versions")
        if not isinstance(versions, dict):
            raise ContentFreeError("refused:database-error")
        cancellations.cancel_version(cursor, decision_id, version, reason=reason)
        next_sequence = sequence + 1
        cursor.execute(
            "UPDATE ops.decision SET state_sequence = ?, updated_at = ? WHERE decision_id = ?",
            next_sequence,
            utc_timestamp(clock.now()),
            decision_id,
        )
        events.record(
            cursor,
            writer,
            AuditRecord(
                chain_id=decision_id,
                event_type="proposal.superseded",
                zone="local",
                correlation_id=str(case[0]),
                case_id=case_id,
                decision_id=decision_id,
                version=version,
                actor=actor,
                from_state=DecisionState.PROPOSED.value,
                to_state=DecisionState.PROPOSED.value,
                versions=versions,
                evidence=(),
                outcome=reason,
            ),
            unit="decision-service",
            state_sequence=next_sequence,
        )
    else:
        transition_command(
            cursor,
            writer,
            clock,
            cancellations,
            case_id=case_id,
            decision_id=decision_id,
            target=DecisionState.PROPOSED,
            event_type="proposal.superseded",
            outcome=reason,
            guard=guard,
            actor=actor,
            expected_sequence=sequence,
            expected_version=version,
        )
    if state in {"HandedOff", "CommittedWithDeviation"} and handoff is not None:
        invalidate(
            cursor,
            writer,
            handoff_id=str(handoff[0]),
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=str(case[0]),
            version=version,
            state_sequence=sequence + 1,
            reason="superseded",
            now=clock.now(),
            evidence_hash=str(handoff[1]),
        )
    cursor.execute(
        "UPDATE ops.proposal_version SET status = 'superseded', superseded_at = ? "
        "WHERE decision_id = ? AND version = ? AND status = 'current'",
        utc_timestamp(clock.now()),
        decision_id,
        version,
    )
    return runs.request_run(cursor, clock, case_id, reason, decision_id=decision_id)


def supersede_dependants(
    connection: Connection,
    writer: AuditWriter,
    *,
    objects: Mapping[str, str] | None = None,
    sources: Mapping[str, str | None] | None = None,
    clock: Clock,
    cancellations: ActionCancellations,
) -> int:
    """Supersede open proposals with older object bases or changed sources, section 5.2."""
    changed_objects = dict(objects or {})
    changed_sources = dict(sources or {})
    if any(not object_id or not version for object_id, version in changed_objects.items()) or any(
        not source or (version is not None and not version)
        for source, version in changed_sources.items()
    ):
        raise ContentFreeError("refused:invalid-arguments")
    if not changed_objects and not changed_sources:
        return 0
    if (
        changed_objects
        and changed_sources
        and 3 * (len(changed_objects) + len(changed_sources)) > 2100
    ):
        return supersede_dependants(
            connection, writer, objects=changed_objects, clock=clock, cancellations=cancellations
        ) + supersede_dependants(
            connection, writer, sources=changed_sources, clock=clock, cancellations=cancellations
        )
    object_items = tuple(changed_objects.items())
    source_items = tuple(changed_sources.items())
    batch_count = max(
        (len(object_items) + _REPORT_BATCH_SIZE - 1) // _REPORT_BATCH_SIZE,
        (len(changed_sources) + _REPORT_BATCH_SIZE - 1) // _REPORT_BATCH_SIZE,
    )
    if batch_count > 1:
        count = 0
        for batch in range(batch_count):
            start = batch * _REPORT_BATCH_SIZE
            count += supersede_dependants(
                connection,
                writer,
                objects=dict(object_items[start : start + _REPORT_BATCH_SIZE]),
                sources=dict(source_items[start : start + _REPORT_BATCH_SIZE]),
                clock=clock,
                cancellations=cancellations,
            )
        return count
    predicates: list[str] = []
    parameters: list[object] = []
    for object_id, current_version in changed_objects.items():
        predicates.append(
            "(dep.kind IN ('object', 'source') AND dep.reference = ? AND "
            "(TRY_CONVERT(bigint, dep.source_version) < TRY_CONVERT(bigint, ?) "
            "OR (TRY_CONVERT(bigint, dep.source_version) IS NULL "
            "AND dep.source_version <> ?)))"
        )
        parameters.extend((object_id, current_version, current_version))
    for source, source_version in changed_sources.items():
        if source_version is None:
            predicates.append("(dep.kind = 'source' AND dep.reference = ?)")
            parameters.append(source)
        else:
            predicates.append(
                "(dep.kind = 'source' AND dep.reference = ? AND "
                "(dep.source_version COLLATE Latin1_General_100_BIN2 <> "
                "? COLLATE Latin1_General_100_BIN2 OR "
                "DATALENGTH(dep.source_version) <> DATALENGTH(CAST(? AS nvarchar(255)))))"
            )
            parameters.extend((source, source_version, source_version))
    query = (  # noqa: S608
        "SELECT DISTINCT d.decision_id, d.current_version FROM ops.decision AS d "  # noqa: S608
        "JOIN ops.proposal_dependency AS dep ON dep.decision_id = d.decision_id "
        "AND dep.version = d.current_version JOIN ops.proposal_version AS pv "
        "ON pv.decision_id = d.decision_id AND pv.version = d.current_version "
        "AND pv.status = 'current' WHERE d.state IN "
        "('Proposed', 'AwaitingDecision', 'Approved', 'HandedOff') AND ("
        + " OR ".join(predicates)  # noqa: S608
        + ") AND NOT EXISTS (SELECT 1 FROM ops.handoff AS h "
        "JOIN ops.reconciliation AS rec ON rec.handoff_id = h.handoff_id "
        "AND h.version = d.current_version "
        "WHERE h.decision_id = d.decision_id)"
    )
    try:
        with closing(connection.cursor()) as cursor:  # type: ignore[type-var]
            rows = cursor.execute(query, *parameters).fetchall()
        connection.rollback()
        count = 0
        for row in rows:
            if not isinstance(row[1], int):
                raise ContentFreeError("refused:database-error")
            try:
                supersede(
                    connection,
                    decision_id=str(row[0]),
                    reason="supersession",
                    writer=writer,
                    clock=clock,
                    cancellations=cancellations,
                    expected_version=row[1],
                )
                count += 1
            except ContentFreeError as error:
                if error.code != "state-conflict":
                    raise
        return count
    except Exception:
        connection.rollback()
        raise
