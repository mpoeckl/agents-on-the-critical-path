"""Record run outcomes and traces under sections 4.4 and 6.6.

Workflow-host removes checkpoints in the outcome transaction; evaluation-runner
does not touch them.
"""

import math
import re
from typing import Protocol, cast

from critical_path.actions import cancel_for_run
from critical_path.core.canonical import canonical_json, is_digest
from critical_path.core.clock import Clock, parse_utc_timestamp, utc_timestamp
from critical_path.core.errors import ContentFreeError
from critical_path.core.outcomes import is_outcome_code
from critical_path.decision_log._database import Cursor
from critical_path.decision_log.records import AuditRecord, chain_id_for
from critical_path.decision_log.writer import AuditWriter

from .workflow import TraceStep

_WRITERS = frozenset({"workflow-host", "evaluation-runner"})
_PROPOSAL_OUTCOMES = frozenset({"proposal", "proposal-incomplete", "no-supported-option"})
_DUPLICATE_KEY = re.compile(r"\b(2601|2627)\b")
_STEP_NAME = re.compile(r"^[a-z][a-z0-9_-]{0,254}$")


class _OutcomeWriter(Protocol):
    def append(self, cursor: Cursor, draft: AuditRecord) -> AuditRecord: ...


def _validate_trace(trace: list[TraceStep]) -> None:
    if not isinstance(trace, list):
        raise ContentFreeError("refused:invalid-arguments")
    for step in trace:
        if (
            not isinstance(step, TraceStep)
            or not isinstance(step.name, str)
            or _STEP_NAME.fullmatch(step.name) is None
            or not is_outcome_code(step.outcome)
            or isinstance(step.duration_ms, bool)
            or not isinstance(step.duration_ms, (int, float))
            or not math.isfinite(step.duration_ms)
            or step.duration_ms < 0
            or not isinstance(step.evidence_hashes, list)
            or not all(is_digest(value) for value in step.evidence_hashes)
        ):
            raise ContentFreeError("refused:invalid-arguments")
        try:
            parse_utc_timestamp(step.start)
        except (TypeError, ValueError):
            raise ContentFreeError("refused:invalid-arguments") from None


def record_outcome(
    cursor: Cursor,
    writer: _OutcomeWriter | AuditWriter,
    clock: Clock,
    *,
    unit: str = "workflow-host",
    run_id: str,
    case_id: str,
    decision_id: str | None,
    decision_type: str,
    workflow: str,
    outcome: str,
    input_snapshot_hash: str | None,
    trace: list[TraceStep],
    fallback_cause: str | None = None,
) -> None:
    """Persist outcome, trace and checkpoint cleanup in one transaction, sections 4.4 and 6.6."""
    if not isinstance(unit, str) or unit not in _WRITERS:
        raise ContentFreeError("refused:invalid-arguments")
    if (
        not is_outcome_code(outcome)
        or fallback_cause is not None
        and (unit != "workflow-host" or not is_outcome_code(fallback_cause))
        or input_snapshot_hash is not None
        and not is_digest(input_snapshot_hash)
    ):
        raise ContentFreeError("refused:invalid-arguments")
    _validate_trace(trace)

    case = cursor.execute(
        "SELECT correlation_id FROM ops.[case] WHERE case_id = ?", case_id
    ).fetchone()
    if case is None:
        raise ContentFreeError("not-found")

    timestamp = utc_timestamp(clock.now())
    try:
        cursor.execute(
            "INSERT INTO ops.run_outcome (run_id, outcome, ended_at, input_snapshot_hash) "
            "VALUES (?, ?, ?, ?)",
            run_id,
            outcome,
            timestamp,
            input_snapshot_hash,
        )
    except Exception as error:
        native_error = getattr(error, "native_error", None)
        if native_error in {2601, 2627} or _DUPLICATE_KEY.search(str(error)):
            raise ContentFreeError("state-conflict") from None
        raise
    for number, step in enumerate(trace, start=1):
        cursor.execute(
            "INSERT INTO ops.run_trace_step "
            "(run_id, step, name, started_at, duration_ms, outcome, evidence_hashes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            run_id,
            number,
            step.name,
            step.start,
            round(step.duration_ms),
            step.outcome,
            canonical_json(step.evidence_hashes).decode("utf-8"),
        )

    if unit == "workflow-host":
        cursor.execute("DELETE FROM ops.workflow_checkpoint WHERE run_id = ?", run_id)
        if outcome not in _PROPOSAL_OUTCOMES:
            cancel_for_run(cursor, cast(AuditWriter, writer), run_id=run_id, reason=outcome)

    if fallback_cause is not None:
        writer.append(
            cursor,
            AuditRecord(
                chain_id=chain_id_for(None, decision_id, case_id, unit),
                event_type="run.fallback",
                zone="local",
                correlation_id=str(case[0]),
                actor={"type": "workload", "ref": unit},
                versions={"decisionType": decision_type, "workflow": workflow},
                evidence=(),
                outcome=fallback_cause,
                occurred_at=timestamp,
                case_id=case_id,
                run_id=run_id,
                decision_id=decision_id,
            ),
        )
    writer.append(
        cursor,
        AuditRecord(
            chain_id=chain_id_for(None, decision_id, case_id, unit),
            event_type="run.completed" if outcome in _PROPOSAL_OUTCOMES else "run.stopped",
            zone="local",
            correlation_id=str(case[0]),
            actor={"type": "workload", "ref": unit},
            versions={"decisionType": decision_type, "workflow": workflow},
            evidence=(input_snapshot_hash,) if input_snapshot_hash is not None else (),
            outcome=outcome,
            occurred_at=timestamp,
            case_id=case_id,
            run_id=run_id,
            decision_id=decision_id,
        ),
    )
