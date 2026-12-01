"""Approval, consent and rejection commands under sections 5.2, 5.6 and 10.3."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from referencing import Registry, Resource

from critical_path.core.canonical import canonical_json
from critical_path.core.clock import Clock, utc_timestamp
from critical_path.core.errors import ContentFreeError, RecordedRefusal
from critical_path.core.ids import IdPrefix, new_id
from critical_path.decision_log import actors, evidence
from critical_path.decision_log._database import Connection, Cursor
from critical_path.decision_log.records import AuditRecord
from critical_path.decision_log.writer import AuditWriter
from critical_path.decisions import cases, events, runs
from critical_path.decisions.interfaces import ActionCancellations
from critical_path.decisions.transitions import DecisionState, LockedDecision, transition_command
from critical_path.security.labels import DataClass, Label
from critical_path.security.scope import scope_from_identity
from critical_path.security.user_tokens import UserIdentity

from . import routing


def _validate_request(
    request: Mapping[str, Any], contracts_dir: Path, definition: str
) -> dict[str, Any]:
    try:
        resources = []
        for path in contracts_dir.rglob("*.schema.json"):
            schema = json.loads(path.read_text(encoding="utf-8"))
            resources.append((schema["$id"], Resource.from_contents(schema)))
        schema = json.loads((contracts_dir / "decision" / "approval.schema.json").read_text())
        validator = Draft202012Validator(
            schema["$defs"][definition], registry=Registry().with_resources(resources)
        )
        value = dict(request)
        if not validator.is_valid(value):
            raise ValueError
        return value
    except Exception:
        raise ContentFreeError("validation") from None


def _timestamp(value: object) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ContentFreeError("refused:database-error") from None
    if not isinstance(value, datetime):
        raise ContentFreeError("refused:database-error")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _json(value: object) -> str:
    return canonical_json(value).decode("utf-8")


def _load(
    cursor: Cursor, decision_id: str
) -> tuple[str, str, str, str, int, int, str, datetime, str, Label, dict[str, Any]]:
    identity = cursor.execute(
        "SELECT case_id FROM ops.decision WHERE decision_id = ?", decision_id
    ).fetchone()
    if identity is None:
        raise ContentFreeError("not-found")
    case_id = str(identity[0])
    case = cursor.execute(
        "SELECT decision_type, organisational_unit, correlation_id, state "
        "FROM ops.[case] WITH (UPDLOCK, HOLDLOCK) WHERE case_id = ?",
        case_id,
    ).fetchone()
    if case is None:
        raise ContentFreeError("not-found")
    case_type, unit, correlation_id, case_state = map(str, case)
    if case_state == "Closed":
        raise ContentFreeError("state-conflict")
    decision = cursor.execute(
        "SELECT state, state_sequence, current_version, content_hash, deadline "
        "FROM ops.decision WITH (UPDLOCK, HOLDLOCK) WHERE decision_id = ? AND case_id = ?",
        decision_id,
        case_id,
    ).fetchone()
    if decision is None:
        raise ContentFreeError("not-found")
    state, sequence, version, content_hash, deadline = decision
    if (
        not isinstance(state, str)
        or not isinstance(sequence, int)
        or not isinstance(version, int)
        or not isinstance(content_hash, str)
    ):
        raise ContentFreeError("refused:database-error")
    proposal_row = cursor.execute(
        "SELECT evidence_hash, label FROM ops.proposal_version "
        "WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    if proposal_row is None or not isinstance(proposal_row[0], str):
        raise ContentFreeError("state-conflict")
    proposal_item = evidence.get(cursor, proposal_row[0])
    if proposal_item is None or not isinstance(proposal_item.content, dict):
        raise ContentFreeError("refused:database-error")
    try:
        label_data = json.loads(str(proposal_row[1]))
        label = Label(DataClass[label_data["dataClass"]], frozenset(label_data["restrictions"]))
    except (ValueError, KeyError, TypeError):
        raise ContentFreeError("refused:database-error") from None
    return (
        case_id,
        case_type,
        str(unit),
        correlation_id,
        sequence,
        version,
        content_hash,
        _timestamp(deadline),
        state,
        label,
        proposal_item.content,
    )


def _config(
    proposal: dict[str, Any], decision_types: Mapping[tuple[str, int], dict[str, Any]]
) -> dict[str, Any]:
    try:
        reference = proposal["versions"]["decisionType"]
        name, _, version = reference.rpartition("@")
        config = decision_types[(name, int(version))]
        if reference != f"{name}@{config['version']}":
            raise ValueError
        return config
    except (KeyError, TypeError, ValueError):
        raise ContentFreeError("refused:database-error") from None


def _security_refusal(
    cursor: Cursor,
    writer: AuditWriter,
    *,
    event_type: str,
    identity: UserIdentity,
    case_id: str,
    decision_id: str,
    correlation_id: str,
    version: int,
    versions: dict[str, Any],
    outcome: str,
) -> None:
    actor_ref = actors.reference_for(cursor, identity.object_id)
    writer.append(
        cursor,
        AuditRecord(
            chain_id=decision_id,
            event_type=event_type,
            zone="local",
            correlation_id=correlation_id,
            case_id=case_id,
            decision_id=decision_id,
            version=version,
            actor={"type": "person", "ref": actor_ref},
            versions=versions,
            evidence=(),
            outcome=outcome,
        ),
    )


def _self_approval(
    cursor: Cursor,
    writer: AuditWriter,
    identity: UserIdentity,
    *,
    case_id: str,
    decision_id: str,
    correlation_id: str,
    version: int,
    config: dict[str, Any],
) -> bool:
    segregation = config["segregationOfDuties"]
    return bool(
        segregation["excludeCaseOpener"]
        and routing.is_requester(cursor, case_id, identity.object_id, "opener")
        or segregation["excludeTriggerSupplier"]
        and routing.is_requester(cursor, case_id, identity.object_id, "trigger")
    )


def _warning_reasons(proposal: dict[str, Any], option_id: str) -> set[str]:
    option = next(
        (
            item
            for item in proposal.get("options", [])
            if isinstance(item, dict) and item.get("optionId") == option_id
        ),
        None,
    )
    if option is None or option.get("feasible") is not True:
        raise ContentFreeError("validation")
    return {
        str(result["reason"])
        for result in option.get("ruleResults", [])
        if result.get("result") == "warning" and isinstance(result.get("reason"), str)
    }


def _requirements_met(
    cursor: Cursor,
    decision_id: str,
    version: int,
    now: datetime,
    option_id: str | None = None,
) -> str | None:
    """Find an option with distinct, current approval and consent records under section 5.2."""
    row = cursor.execute(
        "SELECT required_approvals, required_consents FROM ops.proposal_version "
        "WHERE decision_id = ? AND version = ?",
        decision_id,
        version,
    ).fetchone()
    if row is None:
        raise ContentFreeError("refused:database-error")
    try:
        approvals = json.loads(str(row[0]))
        consents = json.loads(str(row[1]))
        if (
            not isinstance(approvals, list)
            or not isinstance(consents, list)
            or not all(isinstance(item, dict) for item in approvals + consents)
        ):
            raise ValueError
        required = [(item, "approval") for item in approvals] + [
            (item, "consent") for item in consents
        ]
    except (ValueError, TypeError):
        raise ContentFreeError("refused:database-error") from None
    rows = cursor.execute(
        "SELECT selected_option, kind, requirement, actor_ref, valid_until "
        "FROM ops.approval WHERE decision_id = ? AND version = ? "
        "AND replaced_at IS NULL AND valid_until > ?",
        decision_id,
        version,
        utc_timestamp(now),
    ).fetchall()
    try:
        recorded = [
            (
                str(item[0]),
                str(item[1]),
                json.loads(str(item[2])),
                str(item[3]),
            )
            for item in rows
            if _timestamp(item[4]) > now
        ]
    except (ValueError, TypeError, IndexError):
        raise ContentFreeError("refused:database-error") from None
    options = (
        [option_id] if option_id else sorted({str(item["optionId"]) for item, _kind in required})
    )
    for selected in options:
        outstanding = [(item, kind) for item, kind in required if item.get("optionId") == selected]
        if not outstanding:
            continue
        actors_used: set[str] = set()
        for requirement, kind in outstanding:
            match = next(
                (
                    item
                    for item in recorded
                    if item[0] == selected
                    and item[1] == kind
                    and item[2] == requirement
                    and item[3] not in actors_used
                ),
                None,
            )
            if match is None:
                break
            actors_used.add(match[3])
        else:
            return selected
    return None


def _decision_expired(
    cursor: Cursor,
    decision_id: str,
    state: str,
    version: int,
    deadline: datetime,
    now: datetime,
) -> bool:
    if state in {"Proposed", "AwaitingDecision"}:
        return now >= deadline
    return state == "Approved" and _requirements_met(cursor, decision_id, version, now) is None


def _evidence(
    cursor: Cursor,
    *,
    request: dict[str, Any],
    approval_id: str | None,
    kind: str,
    actor_ref: str,
    recorded_at: datetime,
    valid_until: datetime | None,
    unit: str,
    label: Label,
    config: dict[str, Any],
    case_id: str,
    decision_type: str,
) -> str:
    content: dict[str, object] = {
        "request": request,
        "kind": kind,
        "actorRef": actor_ref,
        "recordedAt": utc_timestamp(recorded_at),
    }
    if approval_id is not None:
        content["approvalId"] = approval_id
    if valid_until is not None:
        content["validUntil"] = utc_timestamp(valid_until)
    retention = config["retention"]
    days = retention.get("kinds", {}).get("decision-record", retention["days"])
    return evidence.put(
        cursor,
        content=content,
        kind="decision-record",
        data_class=label.data_class.name,
        access_attributes={
            "unit": unit,
            "restrictions": sorted(label.restrictions),
        },
        case_id=case_id,
        decision_type=decision_type,
        retention_rule=retention["rule"],
        retain_until=recorded_at + timedelta(days=days),
    )


def _due_expiry(
    cursor: Cursor,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    *,
    case_id: str,
    decision_id: str,
    state: str,
    sequence: int,
    version: int,
    actor: dict[str, str],
    correlation_id: str,
) -> None:
    target = DecisionState.EXPIRED

    def guard(_cursor: Cursor, _locked: LockedDecision) -> None:
        return

    transition_command(
        cursor,
        writer,
        clock,
        cancellations,
        case_id=case_id,
        decision_id=decision_id,
        target=target,
        event_type="decision.expired",
        outcome="expired",
        guard=guard,
        actor=actor,
        expected_sequence=sequence,
        expected_version=version,
    )
    cases.settle(cursor, writer, clock, case_id, "Expired", "expired", actor)


def record_approval(
    cursor: Cursor,
    *,
    decision_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_sequence: int,
    kind: str = "approval",
) -> dict[str, Any]:
    """Append an approval or consent without committing, under sections 5.2 and 10.3."""
    if kind not in {"approval", "consent"}:
        raise ContentFreeError("refused:invalid-arguments")
    body = _validate_request(request, contracts_dir, "approvalRequest")
    try:
        (
            case_id,
            case_type,
            unit,
            correlation_id,
            sequence,
            version,
            current_hash,
            deadline,
            state,
            label,
            proposal,
        ) = _load(cursor, decision_id)
        if sequence != expected_sequence:
            raise ContentFreeError("state-conflict")
        config = _config(proposal, decision_types)
        if case_type.rpartition("@")[0] != config["id"]:
            raise ContentFreeError("refused:database-error")
        now = clock.now()
        if _decision_expired(cursor, decision_id, state, version, deadline, now):
            _due_expiry(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                state=state,
                sequence=sequence,
                version=version,
                actor={"type": "system", "ref": "decision-service"},
                correlation_id=correlation_id,
            )
            raise RecordedRefusal("expired")
        if body["version"] != version:
            raise ContentFreeError("superseded")
        if body["contentHash"] != current_hash:
            raise ContentFreeError("hash-mismatch")
        if state != "AwaitingDecision":
            raise ContentFreeError("state-conflict")
        if _self_approval(
            cursor,
            writer,
            identity,
            case_id=case_id,
            decision_id=decision_id,
            correlation_id=correlation_id,
            version=version,
            config=config,
        ):
            _security_refusal(
                cursor,
                writer,
                event_type="self-approval.refused",
                identity=identity,
                case_id=case_id,
                decision_id=decision_id,
                correlation_id=correlation_id,
                version=version,
                versions=proposal["versions"],
                outcome="self-approval",
            )
            raise RecordedRefusal("self-approval")
        reasons = _warning_reasons(proposal, body["selectedOption"])
        if not reasons <= set(body["acknowledgements"]):
            raise ContentFreeError("validation")
        requirements_row = cursor.execute(
            "SELECT required_approvals, required_consents FROM ops.proposal_version "
            "WHERE decision_id = ? AND version = ?",
            decision_id,
            version,
        ).fetchone()
        if requirements_row is None:
            raise ContentFreeError("refused:database-error")
        approval_requirements = json.loads(str(requirements_row[0]))
        consent_requirements = json.loads(str(requirements_row[1]))
        requirements = approval_requirements if kind == "approval" else consent_requirements
        candidates = [
            (item, kind) for item in requirements if item["optionId"] == body["selectedOption"]
        ]
        try:
            scope = scope_from_identity(identity)
        except ValueError:
            scope = None
        selected: tuple[dict[str, Any], str] | None = None
        if scope is not None:
            for requirement, kind in candidates:
                if requirement["role"] not in identity.app_roles:
                    continue
                if routing.eligible(
                    cursor,
                    identity,
                    case_id=case_id,
                    organisational_unit=unit,
                    label=label,
                    decision_type=config,
                    role=requirement["role"],
                ):
                    selected = requirement, kind
                    break
        if selected is None or scope is None:
            _security_refusal(
                cursor,
                writer,
                event_type="access.denied",
                identity=identity,
                case_id=case_id,
                decision_id=decision_id,
                correlation_id=correlation_id,
                version=version,
                versions=proposal["versions"],
                outcome="not-eligible",
            )
            raise RecordedRefusal("not-eligible")
        requirement, kind = selected
        actor_ref = actors.reference_for(cursor, identity.object_id)
        approval_id = new_id(IdPrefix.APPROVAL)
        valid_until = now + timedelta(seconds=config["approvalValiditySeconds"])
        evidence_hash = _evidence(
            cursor,
            request=body,
            approval_id=approval_id,
            kind=kind,
            actor_ref=actor_ref,
            recorded_at=now,
            valid_until=valid_until,
            unit=unit,
            label=label,
            config=config,
            case_id=case_id,
            decision_type=config["id"],
        )
        cursor.execute(
            "UPDATE ops.approval SET replaced_at = ? WHERE decision_id = ? AND version = ? "
            "AND actor_ref = ? AND replaced_at IS NULL",
            utc_timestamp(now),
            decision_id,
            version,
            actor_ref,
        )
        cursor.execute(
            "INSERT INTO ops.approval (approval_id, decision_id, version, content_hash, "
            "selected_option, kind, requirement, actor_ref, access_scope, recorded_at, "
            "valid_until, "
            "replaced_at, evidence_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
            approval_id,
            decision_id,
            version,
            current_hash,
            body["selectedOption"],
            kind,
            _json(requirement),
            actor_ref,
            _json(
                {
                    "unit": sorted(scope.organisational_units),
                    "clearance": scope.clearance.name,
                    "restrictions": sorted(scope.held_restrictions),
                }
            ),
            utc_timestamp(now),
            utc_timestamp(valid_until),
            evidence_hash,
        )
        completed_option = _requirements_met(
            cursor, decision_id, version, now, body["selectedOption"]
        )
        if completed_option is not None:

            def guard(locked_cursor: Cursor, _locked: LockedDecision) -> None:
                if (
                    _requirements_met(
                        locked_cursor, decision_id, version, clock.now(), completed_option
                    )
                    != completed_option
                ):
                    raise ContentFreeError("state-conflict")

            next_sequence = transition_command(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                target=DecisionState.APPROVED,
                event_type="decision.approved" if kind == "approval" else "decision.consented",
                outcome="approved" if kind == "approval" else "consented",
                guard=guard,
                actor={"type": "person", "ref": actor_ref},
                person_directory_id=identity.object_id,
                expected_sequence=sequence,
                expected_version=version,
                selected_option=completed_option,
                evidence_hashes=(evidence_hash,),
            )
        else:
            next_sequence = sequence + 1
            cursor.execute(
                "UPDATE ops.decision SET state_sequence = ?, updated_at = ? "
                "WHERE decision_id = ? AND state_sequence = ?",
                next_sequence,
                utc_timestamp(now),
                decision_id,
                sequence,
            )
            events.record(
                cursor,
                writer,
                AuditRecord(
                    chain_id=decision_id,
                    event_type="decision.consented" if kind == "consent" else "decision.approved",
                    zone="local",
                    correlation_id=correlation_id,
                    case_id=case_id,
                    decision_id=decision_id,
                    version=version,
                    actor={"type": "person", "ref": actor_ref},
                    versions=proposal["versions"],
                    evidence=(evidence_hash,),
                    outcome="consented" if kind == "consent" else "approved",
                    from_state="AwaitingDecision",
                    to_state="AwaitingDecision",
                ),
                unit="decision-service",
                state_sequence=next_sequence,
            )
        return {
            "approvalId": approval_id,
            "version": version,
            "contentHash": current_hash,
            "selectedOption": body["selectedOption"],
            "kind": kind,
            "recordedAt": utc_timestamp(now),
            "validUntil": utc_timestamp(valid_until),
            "actorRef": actor_ref,
        }
    except Exception:
        raise


def approve(
    connection: Connection,
    *,
    decision_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    kind: str = "approval",
) -> dict[str, Any]:
    """Record an approval or consent in its own transaction under sections 5.2 and 10.3."""
    try:
        result = record_approval(
            connection.cursor(),
            decision_id=decision_id,
            request=request,
            identity=identity,
            decision_types=decision_types,
            contracts_dir=contracts_dir,
            writer=writer,
            clock=clock,
            cancellations=cancellations,
            expected_sequence=_current_sequence(connection, decision_id),
            kind=kind,
        )
        connection.commit()
        return result
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise


def _current_sequence(connection: Connection, decision_id: str) -> int:
    row = (
        connection.cursor()
        .execute("SELECT state_sequence FROM ops.decision WHERE decision_id = ?", decision_id)
        .fetchone()
    )
    if row is None or not isinstance(row[0], int):
        raise ContentFreeError("not-found")
    return row[0]


def consent(
    connection: Connection,
    *,
    decision_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
) -> dict[str, Any]:
    """Record consent for the named current version under sections 5.2 and 10.3."""
    return approve(
        connection,
        decision_id=decision_id,
        request=request,
        identity=identity,
        decision_types=decision_types,
        contracts_dir=contracts_dir,
        writer=writer,
        clock=clock,
        cancellations=cancellations,
        kind="consent",
    )


def record_rejection(
    cursor: Cursor,
    *,
    decision_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
    expected_sequence: int,
) -> None:
    """Append a rejection without committing, under sections 5.2 and 5.6."""
    body = _validate_request(request, contracts_dir, "rejectionRequest")
    try:
        (
            case_id,
            _case_type,
            unit,
            correlation_id,
            sequence,
            version,
            current_hash,
            deadline,
            state,
            label,
            proposal,
        ) = _load(cursor, decision_id)
        if sequence != expected_sequence:
            raise ContentFreeError("state-conflict")
        config = _config(proposal, decision_types)
        if _case_type.rpartition("@")[0] != config["id"]:
            raise ContentFreeError("refused:database-error")
        now = clock.now()
        if _decision_expired(cursor, decision_id, state, version, deadline, now):
            _due_expiry(
                cursor,
                writer,
                clock,
                cancellations,
                case_id=case_id,
                decision_id=decision_id,
                state=state,
                sequence=sequence,
                version=version,
                actor={"type": "system", "ref": "decision-service"},
                correlation_id=correlation_id,
            )
            raise RecordedRefusal("expired")
        if body["version"] != version:
            raise ContentFreeError("superseded")
        if body["contentHash"] != current_hash:
            raise ContentFreeError("hash-mismatch")
        if state != "AwaitingDecision":
            raise ContentFreeError("state-conflict")
        if _self_approval(
            cursor,
            writer,
            identity,
            case_id=case_id,
            decision_id=decision_id,
            correlation_id=correlation_id,
            version=version,
            config=config,
        ):
            _security_refusal(
                cursor,
                writer,
                event_type="self-approval.refused",
                identity=identity,
                case_id=case_id,
                decision_id=decision_id,
                correlation_id=correlation_id,
                version=version,
                versions=proposal["versions"],
                outcome="self-approval",
            )
            raise RecordedRefusal("self-approval")
        role = config["approverMapping"]["role"]
        if not isinstance(role, str) or not routing.eligible(
            cursor,
            identity,
            case_id=case_id,
            organisational_unit=unit,
            label=label,
            decision_type=config,
            role=role,
        ):
            _security_refusal(
                cursor,
                writer,
                event_type="access.denied",
                identity=identity,
                case_id=case_id,
                decision_id=decision_id,
                correlation_id=correlation_id,
                version=version,
                versions=proposal["versions"],
                outcome="not-eligible",
            )
            raise RecordedRefusal("not-eligible")
        actor_ref = actors.reference_for(cursor, identity.object_id)
        scope = scope_from_identity(identity)
        evidence_hash = _evidence(
            cursor,
            request=body,
            approval_id=None,
            kind="rejection",
            actor_ref=actor_ref,
            recorded_at=now,
            valid_until=None,
            unit=unit,
            label=label,
            config=config,
            case_id=case_id,
            decision_type=config["id"],
        )
        if body.get("requestNewRun", False):
            runs.request_run(
                cursor,
                clock,
                case_id,
                "person-request",
                requesting_scope=scope,
            )
        no_change = body["outcome"] == "no-change-needed"
        target = DecisionState.CLOSED if no_change else DecisionState.REJECTED
        outcome = "no-change" if no_change else "rejected"
        transition_command(
            cursor,
            writer,
            clock,
            cancellations,
            case_id=case_id,
            decision_id=decision_id,
            target=target,
            event_type="decision.closed" if no_change else "decision.rejected",
            outcome=outcome,
            guard=lambda _cursor, _locked: None,
            actor={"type": "person", "ref": actor_ref},
            person_directory_id=identity.object_id,
            expected_sequence=sequence,
            expected_version=version,
            evidence_hashes=(evidence_hash,),
        )
        cases.settle(
            cursor,
            writer,
            clock,
            case_id,
            target.value,
            outcome,
            {"type": "system", "ref": "decision-service"},
        )
    except Exception:
        raise


def reject(
    connection: Connection,
    *,
    decision_id: str,
    request: Mapping[str, Any],
    identity: UserIdentity,
    decision_types: Mapping[tuple[str, int], dict[str, Any]],
    contracts_dir: Path,
    writer: AuditWriter,
    clock: Clock,
    cancellations: ActionCancellations,
) -> None:
    """Record a rejection in its own transaction under sections 5.2 and 5.6."""
    try:
        record_rejection(
            connection.cursor(),
            decision_id=decision_id,
            request=request,
            identity=identity,
            decision_types=decision_types,
            contracts_dir=contracts_dir,
            writer=writer,
            clock=clock,
            cancellations=cancellations,
            expected_sequence=_current_sequence(connection, decision_id),
        )
        connection.commit()
    except RecordedRefusal:
        connection.commit()
        raise
    except Exception:
        connection.rollback()
        raise
