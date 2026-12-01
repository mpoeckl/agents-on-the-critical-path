"""Handle case closure outside the solution under section 5.6."""

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from critical_path.core.clock import Clock
from critical_path.core.errors import ContentFreeError, RecordedRefusal
from critical_path.decision_log import evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases
from critical_path.decisions.handoffs import invalidate
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.transitions import (
    DecisionState,
    LockedDecision,
    transition_command,
)
from critical_path.security.labels import DataClass
from critical_path.security.scope import scope_from_identity
from critical_path.security.user_tokens import UserIdentity


def _config(
    reference: object, decision_types: Mapping[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    if not isinstance(reference, str):
        raise ContentFreeError("refused:database-error")
    name, separator, raw_version = reference.rpartition("@")
    if not separator or not raw_version.isdigit():
        raise ContentFreeError("refused:database-error")
    config = decision_types.get((name, int(raw_version)))
    if config is None:
        raise ContentFreeError("refused:database-error")
    return config


def _denied(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    case_id: str,
    decision_type: str,
    correlation_id: str,
    identity: UserIdentity,
) -> None:
    writer.append(
        cursor,
        AuditRecord(
            chain_id=case_id,
            event_type="access.denied",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            actor=cases.audit_actor(cursor, {"type": "person", "ref": identity.object_id}),
            versions={"decisionType": decision_type},
            evidence=(),
            outcome="not-eligible",
        ),
    )


def close_case_handled_outside_with_cursor(
    cursor: Cursor,
    writer: AuditWriter,
    case_id: str,
    *,
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    clock: Clock,
    cancellations: ActionCancellations,
    reason: str,
) -> bool:
    """Close every open decision and action for an escalation owner, section 5.6."""
    if not isinstance(reason, str) or not reason.strip() or not identity.object_id:
        raise ContentFreeError("refused:invalid-arguments")
    try:
        case = cursor.execute(
            "SELECT decision_type, organisational_unit, correlation_id, state "
            "FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
            case_id,
        ).fetchone()
        if case is None:
            raise ContentFreeError("not-found")
        decision_type, unit, correlation_id, case_state = map(str, case)
        if case_state == "Closed":
            raise ContentFreeError("state-conflict")
        config = _config(decision_type, decision_types)
        try:
            scope = scope_from_identity(identity)
        except ValueError:
            raise ContentFreeError("not-eligible") from None
        if (
            config["escalationOwner"] not in identity.app_roles
            or unit not in scope.organisational_units
        ):
            _denied(
                cursor,
                writer,
                case_id=case_id,
                decision_type=decision_type,
                correlation_id=correlation_id,
                identity=identity,
            )
            raise RecordedRefusal("not-eligible")
        retention = config["retention"]
        days = retention.get("kinds", {}).get("decision-record", retention["days"])
        reason_hash = evidence.put(
            cursor,
            content={"request": {"reason": reason}, "kind": "decision-record"},
            kind="decision-record",
            data_class=DataClass.DC1.name,
            access_attributes={"unit": unit, "restrictions": []},
            case_id=case_id,
            decision_type=config["id"],
            retention_rule=retention["rule"],
            retain_until=clock.now() + timedelta(days=days),
        )
        decisions = cursor.execute(
            "SELECT decision_id, state, state_sequence, current_version FROM ops.decision "
            "WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ? "
            "AND state NOT IN ('Closed', 'Rejected', 'Expired', 'Escalated')",
            case_id,
        ).fetchall()
        for decision_id, state, sequence, version in decisions:
            if (
                not isinstance(state, str)
                or not isinstance(sequence, int)
                or (version is not None and not isinstance(version, int))
            ):
                raise ContentFreeError("refused:database-error")

            def guard(_cursor: Cursor, _locked: LockedDecision) -> None:
                return

            next_sequence = transition_command(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=str(decision_id),
                target=DecisionState.CLOSED,
                event_type="decision.closed",
                outcome="handled-outside",
                guard=guard,
                actor={"type": "person", "ref": identity.object_id},
                person_directory_id=identity.object_id,
                expected_sequence=sequence,
                expected_version=version,
                evidence_hashes=(reason_hash,),
            )
            handoffs = cursor.execute(
                "SELECT handoff_id, version, evidence_hash FROM ops.handoff "
                "WHERE decision_id = ? AND invalidated_at IS NULL",
                decision_id,
            ).fetchall()
            for handoff_id, handoff_version, handoff_hash in handoffs:
                if not isinstance(handoff_version, int):
                    raise ContentFreeError("refused:database-error")
                invalidate(
                    cursor,
                    writer,
                    handoff_id=str(handoff_id),
                    decision_id=str(decision_id),
                    case_id=case_id,
                    correlation_id=correlation_id,
                    version=handoff_version,
                    state_sequence=next_sequence,
                    reason="decision-ended",
                    now=clock.now(),
                    evidence_hash=str(handoff_hash),
                )
        cancellations.cancel_case(cursor, case_id, reason="handled-outside")
        settled = cases.settle(
            cursor,
            writer,
            clock,
            case_id,
            "Closed",
            "handled-outside",
            {"type": "person", "ref": identity.object_id},
            evidence_hashes=(reason_hash,),
            handled_outside=True,
        )
        if not settled:
            raise ContentFreeError("state-conflict")
        return True
    except Exception:
        raise


def close_case_handled_outside(
    connection: Connection,
    writer: AuditWriter,
    case_id: str,
    *,
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    clock: Clock,
    cancellations: ActionCancellations,
    reason: str,
) -> bool:
    """Own the handled-outside case closure transaction under section 5.6."""
    cursor = connection.cursor()
    try:
        result = close_case_handled_outside_with_cursor(
            cursor,
            writer,
            case_id,
            identity=identity,
            decision_types=decision_types,
            clock=clock,
            cancellations=cancellations,
            reason=reason,
        )
        connection.commit()
        return result
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
