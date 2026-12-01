"""Person commands for reconciliation under sections 5.4 and 10.3."""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from referencing import Registry, Resource

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError, RecordedRefusal
from critical_path.decision_log import actors, evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events, runs
from critical_path.decisions.handoffs import invalidate
from critical_path.decisions.interfaces import ActionCancellations, RuleEvaluator
from critical_path.decisions.routing import eligible
from critical_path.decisions.supersession import supersede
from critical_path.decisions.transitions import DecisionState, transition_command
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import scope_from_identity
from critical_path.security.user_tokens import UserIdentity


class _CursorConnection:
    def __init__(self, cursor: Cursor) -> None:
        self._cursor = cursor

    def cursor(self) -> Cursor:
        return self._cursor

    def commit(self) -> None:
        return None

    def rollback(self) -> None:
        return None


def _validate_request(
    request: Mapping[str, Any], contracts_dir: Path, definition: str
) -> dict[str, Any]:
    try:
        resources = []
        for path in contracts_dir.rglob("*.schema.json"):
            schema = json.loads(path.read_text(encoding="utf-8"))
            resources.append((schema["$id"], Resource.from_contents(schema)))
        schema = json.loads(
            (contracts_dir / "decision" / "reconciliation.schema.json").read_text(encoding="utf-8")
        )
        validator = Draft202012Validator(
            {"$ref": f"{schema['$id']}#/$defs/{definition}"},
            registry=Registry().with_resources(resources),
        )
        result = dict(request)
        if not validator.is_valid(result):
            raise ValueError
        return result
    except Exception:
        raise ContentFreeError("validation") from None


def _config(
    proposal: dict[str, Any], decision_types: Mapping[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    try:
        reference = proposal["versions"]["decisionType"]
        name, separator, raw_version = reference.rpartition("@")
        if not separator or not raw_version.isdigit():
            raise ValueError
        config = decision_types[(name, int(raw_version))]
    except (KeyError, TypeError, ValueError):
        raise ContentFreeError("refused:database-error") from None
    return config


def _load(
    cursor: Cursor, decision_id: str, handoff_id: str
) -> tuple[
    str, str, str, int, int, DecisionState, datetime, dict[str, Any], dict[str, Any], dict[str, Any]
]:
    identity = cursor.execute(
        "SELECT case_id FROM ops.decision WHERE decision_id = ?", decision_id
    ).fetchone()
    if identity is None:
        raise ContentFreeError("not-found")
    case_id = str(identity[0])
    case = cursor.execute(
        "SELECT organisational_unit, correlation_id FROM ops.[case] "
        "WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    decision = cursor.execute(
        "SELECT state, state_sequence, current_version, deadline FROM ops.decision "
        "WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
        decision_id,
        case_id,
    ).fetchone()
    if case is None or decision is None:
        raise ContentFreeError("not-found")
    try:
        state = DecisionState(str(decision[0]))
    except ValueError:
        raise ContentFreeError("refused:database-error") from None
    if (
        not isinstance(decision[1], int)
        or not isinstance(decision[2], int)
        or not isinstance(decision[3], datetime)
        or decision[3].tzinfo is None
    ):
        raise ContentFreeError("refused:database-error")
    version = decision[2]
    proposal_row = cursor.execute(
        "SELECT evidence_hash FROM ops.proposal_version WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    handoff_row = cursor.execute(
        "SELECT evidence_hash, invalidated_at FROM ops.handoff "
        "WHERE handoff_id = ? AND decision_id = ? AND version = ?",
        handoff_id,
        decision_id,
        version,
    ).fetchone()
    if proposal_row is None or handoff_row is None:
        raise ContentFreeError("state-conflict")
    proposal_item = evidence.get(cursor, str(proposal_row[0]))
    handoff_item = evidence.get(cursor, str(handoff_row[0]))
    if (
        proposal_item is None
        or not isinstance(proposal_item.content, dict)
        or handoff_item is None
        or not isinstance(handoff_item.content, dict)
    ):
        raise ContentFreeError("refused:database-error")
    reconciliation = cursor.execute(
        "SELECT TOP (1) reconciliation_id, outcome, candidates, committer_reason, disposition, "
        "command_evidence_hashes "
        "FROM ops.reconciliation WHERE handoff_id = ? ORDER BY recorded_at DESC",
        handoff_id,
    ).fetchone()
    if reconciliation is None:
        raise ContentFreeError("state-conflict")
    return (
        case_id,
        str(case[0]),
        str(case[1]),
        int(decision[1]),
        version,
        state,
        decision[3],
        proposal_item.content,
        handoff_item.content,
        {
            "id": str(reconciliation[0]),
            "outcome": str(reconciliation[1]),
            "candidates": json.loads(str(reconciliation[2])),
            "committerReason": reconciliation[3],
            "disposition": reconciliation[4],
            "commandEvidenceHashes": json.loads(str(reconciliation[5])),
        },
    )


def _command_evidence(
    cursor: Cursor,
    *,
    request: dict[str, Any],
    proposal: dict[str, Any],
    config: dict[str, Any],
    case_id: str,
    unit: str,
    now: datetime,
) -> str:
    retention = config["retention"]
    days = retention.get("kinds", {}).get("decision-record", retention["days"])
    label = proposal.get("label", {})
    return evidence.put(
        cursor,
        content={"request": request, "kind": "decision-record", "recordedAt": utc_timestamp(now)},
        kind="decision-record",
        data_class=str(label.get("dataClass", DataClass.DC1.name)),
        access_attributes={
            "unit": unit,
            "restrictions": label.get("restrictions", []),
        },
        case_id=case_id,
        decision_type=config["id"],
        retention_rule=retention["rule"],
        retain_until=now + timedelta(days=days),
    )


def _record_command_hash(cursor: Cursor, reconciliation: dict[str, Any], hash_value: str) -> None:
    hashes = reconciliation["commandEvidenceHashes"]
    if not isinstance(hashes, list) or not all(isinstance(value, str) for value in hashes):
        raise ContentFreeError("refused:database-error")
    hashes.append(hash_value)
    cursor.execute(
        "UPDATE ops.reconciliation SET command_evidence_hashes = ? WHERE reconciliation_id = ?",
        canonical_json(hashes).decode("utf-8"),
        reconciliation["id"],
    )


def _access_denied(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    version: int,
    proposal: dict[str, Any],
    identity: UserIdentity,
) -> None:
    writer.append(
        cursor,
        AuditRecord(
            chain_id=decision_id,
            event_type="access.denied",
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor=cases.audit_actor(cursor, {"type": "person", "ref": identity.object_id}),
            versions=proposal["versions"],
            evidence=(),
            outcome="not-eligible",
        ),
    )


def _record_person_event(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    event_type: str,
    decision_id: str,
    case_id: str,
    correlation_id: str,
    handoff_id: str,
    version: int,
    sequence: int,
    state: DecisionState,
    actor_ref: str,
    proposal: dict[str, Any],
    evidence_hash: str,
    outcome: str,
) -> None:
    events.record(
        cursor,
        writer,
        AuditRecord(
            chain_id=decision_id,
            event_type=event_type,
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor={"type": "person", "ref": actor_ref},
            from_state=state.value,
            to_state=state.value,
            versions=proposal["versions"],
            evidence=(evidence_hash,),
            outcome=outcome,
        ),
        unit="decision-service",
        state_sequence=sequence,
        handoff_id=handoff_id,
    )


def _committer_authorised(identity: UserIdentity, unit: str, config: dict[str, Any]) -> bool:
    try:
        scope = scope_from_identity(identity)
    except ValueError:
        return False
    return config["committerRole"] in identity.app_roles and unit in scope.organisational_units


def record_reason_with_cursor(
    cursor: Cursor,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    expected_sequence: int,
) -> None:
    """Record the committer's reason for a deviation, section 5.4."""
    body = _validate_request(request, contracts_dir, "reasonRequest")
    if body["handoffId"] != handoff_id:
        raise ContentFreeError("validation")
    try:
        (
            case_id,
            unit,
            correlation_id,
            sequence,
            version,
            state,
            _deadline,
            proposal,
            _handoff,
            reconciliation,
        ) = _load(cursor, decision_id, handoff_id)
        config = _config(proposal, decision_types)
        if expected_sequence != sequence:
            raise ContentFreeError("state-conflict")
        if state != DecisionState.COMMITTED_WITH_DEVIATION:
            raise ContentFreeError("state-conflict")
        if not _committer_authorised(identity, unit, config):
            _access_denied(
                cursor,
                writer,
                decision_id=decision_id,
                case_id=case_id,
                correlation_id=correlation_id,
                version=version,
                proposal=proposal,
                identity=identity,
            )
            raise RecordedRefusal("not-eligible")
        if reconciliation["committerReason"] is not None:
            raise ContentFreeError("state-conflict")
        evidence_hash = _command_evidence(
            cursor,
            request=body,
            proposal=proposal,
            config=config,
            case_id=case_id,
            unit=unit,
            now=clock.now(),
        )
        actor_ref = actors.reference_for(cursor, identity.object_id)
        cursor.execute(
            "UPDATE ops.reconciliation SET committer_reason = ? WHERE reconciliation_id = ?",
            body["reason"],
            reconciliation["id"],
        )
        _record_command_hash(cursor, reconciliation, evidence_hash)
        _record_person_event(
            cursor,
            writer,
            event_type="reconciliation.reason-recorded",
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=correlation_id,
            handoff_id=handoff_id,
            version=version,
            sequence=sequence,
            state=state,
            actor_ref=actor_ref,
            proposal=proposal,
            evidence_hash=evidence_hash,
            outcome="recorded",
        )
    except Exception:
        raise


def record_reason(
    connection: Connection,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    expected_sequence: int,
) -> None:
    """Own the reconciliation reason transaction for section 5.4."""
    cursor = connection.cursor()
    try:
        record_reason_with_cursor(
            cursor,
            writer,
            decision_id,
            handoff_id=handoff_id,
            request=request,
            identity=identity,
            decision_types=decision_types,
            contracts_dir=contracts_dir,
            clock=clock,
            expected_sequence=expected_sequence,
        )
        connection.commit()
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise


def _candidate_option(
    proposal: dict[str, Any],
    handoff: dict[str, Any],
    candidates: list[dict[str, Any]],
    config: dict[str, Any],
    option_id: str,
) -> dict[str, Any] | None:
    option = next((item for item in proposal["options"] if item.get("optionId") == option_id), None)
    if not isinstance(option, dict):
        return None
    changed: dict[tuple[str, str], object] = {}
    for candidate in candidates:
        for field in candidate.get("changedFields", []):
            if isinstance(field, dict) and isinstance(field.get("object"), str):
                changed[(field["object"], str(field.get("field")))] = field.get("value")
    template = {item["field"]: item["optionValue"] for item in config["handoffTemplate"]}
    values = option.get("values")
    if not isinstance(values, list):
        return None
    base_objects = {item["object"] for item in handoff["baseVersions"]}
    for handoff_change in handoff["change"]:
        field_name = handoff_change["field"]
        option_value = template.get(field_name)
        if not isinstance(option_value, str):
            return None
        if any((object_id, field_name) not in changed for object_id in base_objects):
            return None
        observed = [changed[(object_id, field_name)] for object_id in sorted(base_objects)]
        if any(value != observed[0] for value in observed):
            return None
        value = next((item for item in values if item.get("name") == option_value), None)
        if not isinstance(value, dict):
            return None
        value["value"] = observed[0]
    return option


def _approver_authorised(
    cursor: Cursor,
    identity: UserIdentity,
    *,
    case_id: str,
    unit: str,
    proposal: dict[str, Any],
    config: dict[str, Any],
) -> bool:
    try:
        label_data = proposal["label"]
        label = Label(DataClass[label_data["dataClass"]], frozenset(label_data["restrictions"]))
        citations = proposal["citations"]
        if not isinstance(citations, list) or not all(
            isinstance(item, dict) and isinstance(item.get("hash"), str) for item in citations
        ):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    return eligible(
        cursor,
        identity,
        case_id=case_id,
        organisational_unit=unit,
        label=label,
        decision_type=config,
        role=config["approverMapping"]["role"],
        cited_hashes=tuple(item["hash"] for item in citations),
    )


def dispose_with_cursor(
    cursor: Cursor,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    cancellations: ActionCancellations,
    rules: RuleEvaluator,
    expected_sequence: int,
) -> None:
    """Apply an eligible reconciliation disposition under section 5.4."""
    body = _validate_request(request, contracts_dir, "dispositionRequest")
    if body["handoffId"] != handoff_id:
        raise ContentFreeError("validation")
    try:
        (
            case_id,
            unit,
            correlation_id,
            sequence,
            version,
            state,
            deadline,
            proposal,
            handoff,
            reconciliation,
        ) = _load(cursor, decision_id, handoff_id)
        config = _config(proposal, decision_types)
        if sequence != expected_sequence:
            raise ContentFreeError("state-conflict")
        decision = body["outcome"]
        required_state = {
            "accepted": DecisionState.COMMITTED_WITH_DEVIATION,
            "correction": DecisionState.COMMITTED_WITH_DEVIATION,
            "closed": state,
            "not-verified": DecisionState.OUTCOME_UNKNOWN,
        }[decision]
        if state != required_state or (
            decision == "closed"
            and state
            not in {
                DecisionState.COMMITTED_WITH_DEVIATION,
                DecisionState.CONFLICT,
            }
        ):
            raise ContentFreeError("state-conflict")
        scope = scope_from_identity(identity)
        if decision == "not-verified":
            authorised = (
                config["escalationOwner"] in identity.app_roles
                and unit in scope.organisational_units
            )
        else:
            authorised = _approver_authorised(
                cursor,
                identity,
                case_id=case_id,
                unit=unit,
                proposal=proposal,
                config=config,
            )
        if not authorised:
            _access_denied(
                cursor,
                writer,
                decision_id=decision_id,
                case_id=case_id,
                correlation_id=correlation_id,
                version=version,
                proposal=proposal,
                identity=identity,
            )
            raise RecordedRefusal("not-eligible")
        if decision == "correction" and clock.now() >= deadline:
            raise ContentFreeError("expired")
        if (
            decision == "closed"
            and state == DecisionState.COMMITTED_WITH_DEVIATION
            and clock.now() < deadline
        ):
            raise ContentFreeError("state-conflict")
        if decision == "accepted":
            option = _candidate_option(
                proposal, handoff, reconciliation["candidates"], config, handoff["optionId"]
            )
            if option is None:
                raise ContentFreeError("rules-failed")
            run_row = cursor.execute(
                "SELECT access_scope FROM ops.run WHERE run_id = ?", proposal["runId"]
            ).fetchone()
            if run_row is None:
                raise ContentFreeError("refused:database-error")
            run_scope = runs._decode_scope(run_row[0])
            evaluation = rules.evaluate(proposal, [option], run_scope)
            if not evaluation or evaluation[0].get("feasible") is not True:
                raise ContentFreeError("rules-failed")
        evidence_hash = _command_evidence(
            cursor,
            request=body,
            proposal=proposal,
            config=config,
            case_id=case_id,
            unit=unit,
            now=clock.now(),
        )
        actor_ref = actors.reference_for(cursor, identity.object_id)
        cursor.execute(
            "UPDATE ops.reconciliation SET disposition = ? WHERE reconciliation_id = ?",
            canonical_json(body).decode("utf-8"),
            reconciliation["id"],
        )
        _record_command_hash(cursor, reconciliation, evidence_hash)
        if state == DecisionState.COMMITTED_WITH_DEVIATION:
            _record_person_event(
                cursor,
                writer,
                event_type="deviation.disposed",
                decision_id=decision_id,
                case_id=case_id,
                correlation_id=correlation_id,
                handoff_id=handoff_id,
                version=version,
                sequence=sequence,
                state=state,
                actor_ref=actor_ref,
                proposal=proposal,
                evidence_hash=evidence_hash,
                outcome=decision,
            )
        if decision == "correction":
            supersede(
                _CursorConnection(cursor),
                decision_id=decision_id,
                reason="correction",
                writer=writer,
                clock=clock,
                cancellations=cancellations,
            )
            return
        close_outcome = {
            "accepted": "reconciled",
            "closed": "deviation"
            if state == DecisionState.COMMITTED_WITH_DEVIATION
            else "conflict",
            "not-verified": "not-verified",
        }[decision]
        target = DecisionState.EXPIRED if decision == "nothing-committed" else DecisionState.CLOSED
        transition_command(
            cursor,
            writer,
            clock,
            cancellations,
            case_id=case_id,
            decision_id=decision_id,
            target=target,
            event_type="decision.expired" if target == DecisionState.EXPIRED else "decision.closed",
            outcome="expired" if target == DecisionState.EXPIRED else close_outcome,
            guard=lambda _cursor, _locked: None,
            actor={"type": "person", "ref": identity.object_id},
            person_directory_id=identity.object_id,
            expected_sequence=sequence,
            expected_version=version,
            handoff_id=handoff_id,
            evidence_hashes=(evidence_hash,),
        )
        if body.get("requestNewRun"):
            runs.request_run(cursor, clock, case_id, "person-request", requesting_scope=scope)
        invalidate(
            cursor,
            writer,
            handoff_id=handoff_id,
            decision_id=decision_id,
            case_id=case_id,
            correlation_id=correlation_id,
            version=version,
            state_sequence=sequence + 1,
            reason="decision-ended",
            now=clock.now(),
            evidence_hash=handoff.get("evidenceHash"),
        )
        if not body.get("requestNewRun"):
            cases.settle(
                cursor,
                writer,
                clock,
                case_id,
                "Expired" if target == DecisionState.EXPIRED else "Closed",
                close_outcome,
                {"type": "person", "ref": identity.object_id},
                evidence_hashes=(evidence_hash,),
            )
    except Exception:
        raise


def dispose(
    connection: Connection,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    cancellations: ActionCancellations,
    rules: RuleEvaluator,
    expected_sequence: int,
) -> None:
    """Own the reconciliation disposition transaction for section 5.4."""
    cursor = connection.cursor()
    try:
        dispose_with_cursor(
            cursor,
            writer,
            decision_id,
            handoff_id=handoff_id,
            request=request,
            identity=identity,
            decision_types=decision_types,
            contracts_dir=contracts_dir,
            clock=clock,
            cancellations=cancellations,
            rules=rules,
            expected_sequence=expected_sequence,
        )
        connection.commit()
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise


def confirm_with_cursor(
    cursor: Cursor,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_sequence: int,
) -> None:
    """Record an unknown-outcome confirmation and schedule its one read-back, section 5.4."""
    body = _validate_request(request, contracts_dir, "confirmationRequest")
    if body["handoffId"] != handoff_id:
        raise ContentFreeError("validation")
    try:
        (
            case_id,
            unit,
            correlation_id,
            sequence,
            version,
            state,
            _deadline,
            proposal,
            handoff,
            reconciliation,
        ) = _load(cursor, decision_id, handoff_id)
        config = _config(proposal, decision_types)
        if sequence != expected_sequence:
            raise ContentFreeError("state-conflict")
        if state != DecisionState.OUTCOME_UNKNOWN:
            raise ContentFreeError("state-conflict")
        if not _committer_authorised(identity, unit, config):
            _access_denied(
                cursor,
                writer,
                decision_id=decision_id,
                case_id=case_id,
                correlation_id=correlation_id,
                version=version,
                proposal=proposal,
                identity=identity,
            )
            raise RecordedRefusal("not-eligible")
        evidence_hash = _command_evidence(
            cursor,
            request=body,
            proposal=proposal,
            config=config,
            case_id=case_id,
            unit=unit,
            now=clock.now(),
        )
        actors.reference_for(cursor, identity.object_id)
        now = clock.now()
        cursor.execute(
            "UPDATE ops.reconciliation SET confirmation = ? WHERE reconciliation_id = ?",
            canonical_json(body).decode("utf-8"),
            reconciliation["id"],
        )
        _record_command_hash(cursor, reconciliation, evidence_hash)
        if body["outcome"] == "committed":
            transition_command(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                target=DecisionState.HANDED_OFF,
                event_type="reconciliation.confirmed",
                outcome="committed",
                guard=lambda _cursor, _locked: None,
                actor={"type": "person", "ref": identity.object_id},
                person_directory_id=identity.object_id,
                expected_sequence=sequence,
                expected_version=version,
                handoff_id=handoff_id,
                evidence_hashes=(evidence_hash,),
            )
            cursor.execute(
                "UPDATE ops.handoff SET next_poll_at = ? WHERE handoff_id = ?",
                utc_timestamp(now),
                handoff_id,
            )
        else:
            transition_command(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                target=DecisionState.EXPIRED,
                event_type="decision.expired",
                outcome="expired",
                guard=lambda _cursor, _locked: None,
                actor={"type": "person", "ref": identity.object_id},
                person_directory_id=identity.object_id,
                expected_sequence=sequence,
                expected_version=version,
                handoff_id=handoff_id,
                evidence_hashes=(evidence_hash,),
            )
            invalidate(
                cursor,
                writer,
                handoff_id=handoff_id,
                decision_id=decision_id,
                case_id=case_id,
                correlation_id=correlation_id,
                version=version,
                state_sequence=sequence + 1,
                reason="decision-ended",
                now=now,
                evidence_hash=handoff.get("evidenceHash"),
            )
            cases.settle(
                cursor,
                writer,
                clock,
                case_id,
                "Expired",
                "expired",
                {"type": "person", "ref": identity.object_id},
                evidence_hashes=(evidence_hash,),
            )
    except Exception:
        raise


def confirm(
    connection: Connection,
    writer: AuditWriter,
    decision_id: str,
    *,
    handoff_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_sequence: int,
) -> None:
    """Own the reconciliation confirmation transaction for section 5.4."""
    cursor = connection.cursor()
    try:
        confirm_with_cursor(
            cursor,
            writer,
            decision_id,
            handoff_id=handoff_id,
            request=request,
            identity=identity,
            decision_types=decision_types,
            contracts_dir=contracts_dir,
            clock=clock,
            cancellations=cancellations,
            expected_sequence=expected_sequence,
        )
        connection.commit()
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
